"""Dedupe stage: data/raw/*.json -> data/pending.json.

Reads every raw source snapshot, drops stale/untitled items, merges
cross-source coverage into event groups, then suppresses only groups that
contain no new source URL or headline.  Previously published items stay in
an active group as evidence when a later source covers the same event, so
write.py can revise the existing article instead of losing the new material.

data/seen.json is READ-ONLY here — write.py owns it (see CONTRACTS.md).
"""
from __future__ import annotations

import re
from collections import Counter
from news_retry import RetryLedger
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from common import (
    DATA_DIR,
    FUTURE_SKEW_HOURS,
    NEWS_MAX_AGE_HOURS,
    RAW_DIR,
    SOURCES,
    group_has_material,
    is_major_event_story,
    is_major_operational_event,
    is_suppressed,
    is_taiwan_airline_story,
    iso_minute,
    load_json,
    load_suppressions,
    norm_url,
    now_utc,
    parse_iso,
    save_json,
)

MAX_GROUPS = 12          # emitted per run; bounds LLM cost in write.py
MAX_ITEMS_PER_GROUP = 6
# Freshness window: single source of truth in common.NEWS_MAX_AGE_HOURS
# (env NEWS_MAX_AGE_HOURS, validated, default 120).
MAX_ITEM_AGE_HOURS = NEWS_MAX_AGE_HOURS
SEEN_TITLE_DAYS = 21     # only seen.json titles this recent are compared
SEEN_TITLE_SIM = 0.75    # vs seen.json titles -> drop as already covered
GROUP_TITLE_SIM = 0.60   # between fresh items -> same story group
GROUP_TOKEN_COVERAGE = 0.55
GROUP_TOKEN_JACCARD = 0.38

_PUNCT_RE = re.compile(r"[^\w\s]|_")
_WS_RE = re.compile(r"\s+")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SOURCE_ORDER = {key: i for i, key in enumerate(SOURCES)}
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+'-]*|[\u3400-\u9fff]{2,}")
_EVENT_STOPWORDS = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is",
    "are", "was", "were", "its", "with", "as", "at", "by", "from", "after",
    "before", "new", "latest", "report", "reports", "says", "said", "set",
    "about", "more", "will", "could", "would", "into", "over", "amid",
    "航空", "飛機", "客機", "宣布", "表示", "報導", "最新",
    # Boilerplate in occurrence-feed headlines.  These tokens describe the
    # template, not the identity of an event.
    "incident", "accident", "near", "aug", "sep", "oct", "nov", "dec",
    "jan", "feb", "mar", "apr", "may", "jun", "jul",
}
_EVENT_ACTIONS = {
    "order", "orders", "ordered", "purchase", "buys", "delivery",
    "deliveries", "delivers", "delivered", "certification", "certified",
    "approval", "approved", "launch", "launches", "launched", "flight",
    "flights", "route", "routes", "service", "base", "profit", "loss",
    "revenue", "results", "crash", "incident", "emergency", "diversion",
    "investigation", "inspection", "contract", "agreement", "lease",
    "upgrade", "expands", "expansion", "adds", "additional", "test",
    "testing", "first", "maiden", "訂單", "增購", "交付", "認證", "核准",
    "航線", "首航", "事故", "調查", "合約", "協議", "測試", "財報",
}
_DATE_TOKEN_RE = re.compile(
    r"(?:19|20)\d{2}|\d{1,2}(?:st|nd|rd|th)", re.I)
_AVHERALD_INCIDENT_RE = re.compile(r"^\s*incident\s*:", re.I)


def norm_title(title: str) -> str:
    """Normalize a headline for fuzzy matching: lowercase, punctuation
    stripped, whitespace collapsed, trailing " - <source>" dropped."""
    text = title.strip()
    head, sep, tail = text.rpartition(" - ")
    if sep and head.strip() and 0 < len(tail.strip()) <= 40:
        text = head
    text = _PUNCT_RE.sub(" ", text.lower())
    return _WS_RE.sub(" ", text).strip()


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


class _Title:
    """Prepare the left side once, without caching headlines between runs."""

    def __init__(self, text: str):
        self.text = text
        self.positions = {}
        # Bound mask sizes even for malformed feed entries.
        if len(text) <= 512:
            for i, char in enumerate(text):
                self.positions[char] = self.positions.get(char, 0) | (1 << i)

    def score(self, other: str, floor: float) -> float:
        """Return the original ratio, or zero if it cannot reach the floor.

        SequenceMatcher's ordered, non-overlapping matching blocks form a
        common subsequence. Their combined length cannot exceed the length
        of a longest common subsequence (LCS). Neither bound proves a match.
        """
        required = floor * (len(self.text) + len(other))
        if 2 * min(len(self.text), len(other)) < required:
            return 0.0
        if self.positions:
            # Bit-parallel LCS: bit i marks an increase at column i of the
            # current LCS row. Subtraction selects the first available match
            # in each interval between increases of the previous row.
            row = 0
            for char in other:
                candidates = row | self.positions.get(char, 0)
                row = candidates & ~(candidates - ((row << 1) | 1))
            if 2 * row.bit_count() < required:
                return 0.0
        return _similar(self.text, other)


def _event_tokens(item: dict) -> set[str]:
    """Significant headline tokens plus a short excerpt.

    The excerpt helps when two publishers lead with different actors, while
    the stopword/action gates below keep generic same-company stories apart.
    """
    text = (
        f"{item.get('title') or ''} "
        f"{str(item.get('summary') or '')[:280]}"
    )
    return {
        token.casefold()
        for token in _TOKEN_RE.findall(text)
        if token.casefold() not in _EVENT_STOPWORDS
        and not _DATE_TOKEN_RE.fullmatch(token)
        and (len(token) >= 3 or any(ch.isdigit() for ch in token))
    }


def _identifier_tokens(tokens: set[str]) -> set[str]:
    """Model, flight, registration and other digit-bearing event anchors."""
    return {token for token in tokens if any(ch.isdigit() for ch in token)}


class _Event:
    def __init__(self, item: dict):
        self.title = _Title(norm_title(str(item.get("title") or "")))
        self.tokens = _event_tokens(item)


def same_event(a: dict, b: dict) -> bool:
    """Conservative deterministic event match beyond headline edit distance."""
    return _same_event(_Event(a), _Event(b))


def _same_event(a: _Event, b: _Event) -> bool:
    tokens_a, tokens_b = a.tokens, b.tokens
    overlap = tokens_a & tokens_b
    # With fewer than three shared tokens only a strong title match counts.
    floor = GROUP_TITLE_SIM if len(overlap) >= 3 else 0.75
    title_similarity = (a.title.score(b.title.text, floor)
                        if a.title.text and b.title.text else 0.0)
    if title_similarity >= 0.75:
        return True
    if len(overlap) < 3:
        return False
    smaller = min(len(tokens_a), len(tokens_b))
    union = len(tokens_a | tokens_b)
    if not smaller or not union:
        return False
    coverage = len(overlap) / smaller
    jaccard = len(overlap) / union
    shared_identifier = bool(
        _identifier_tokens(tokens_a) & _identifier_tokens(tokens_b)
    )
    shared_action = bool(overlap & _EVENT_ACTIONS)
    return (
        (
            title_similarity >= GROUP_TITLE_SIM
            and (shared_identifier or shared_action)
        )
        or
        (shared_identifier and len(overlap) >= 3 and coverage >= 0.45)
        or (
            shared_action
            and len(overlap) >= 4
            and (
                coverage >= GROUP_TOKEN_COVERAGE
                or jaccard >= GROUP_TOKEN_JACCARD
            )
        )
    )


def _published(item: dict) -> datetime | None:
    try:
        return parse_iso(str(item["publishedUtc"]))
    except (KeyError, TypeError, ValueError):
        return None


def _source_label(source: dict, item: dict) -> str:
    """Use Google News' publisher only for explicitly marked discovery feeds."""
    publisher = str(item.get("publisher") or "").strip()
    if source.get("publisher_passthrough") and publisher:
        return publisher
    return str(source["name"])


def _load_raw_items() -> list[dict]:
    """All items from data/raw/<key>.json snapshots, each annotated with the
    source display name and key. ok=false snapshots are NOT skipped: fetch.py
    carries the previous items forward on failure so unpublished stories
    survive a flapping source (staleness is bounded by the 48h age filter)."""
    items: list[dict] = []
    for key, source in SOURCES.items():
        snapshot = load_json(RAW_DIR / f"{key}.json", None)
        if not isinstance(snapshot, dict):
            continue
        raw_items = snapshot.get("items")
        if not isinstance(raw_items, list):
            continue
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item["source"] = _source_label(source, item)
            item["sourceKey"] = key
            items.append(item)
    # Explicit editorial recovery inputs are bounded by an expiry and retain
    # the source's original date. They are still subject to unseen, source,
    # prompt-injection and evidence gates; no article is published here.
    recovery = load_json(DATA_DIR / "news-recovery.json", {})
    if isinstance(recovery, dict):
        try:
            until = parse_iso(str(recovery.get("expiresUtc") or ""))
        except (TypeError, ValueError):
            until = None
        if until is not None and now_utc() < until:
            for raw in recovery.get("items") or []:
                if (not isinstance(raw, dict)
                        or not str(raw.get("url") or "").startswith("https://")
                        or not raw.get("source") or not raw.get("sourceKey")):
                    continue
                item = dict(raw)
                item["_recoveryUntilUtc"] = iso_minute(until)
                items.append(item)
    # Evidence and transport retries survive rolling feeds. They still pass the normal
    # freshness, scope, seen, grouping and retry-scheduling gates below.
    ledger = load_json(DATA_DIR / "news-retry.json", {})
    rows = ledger.get("stories") if isinstance(ledger, dict) else None
    known_urls = {norm_url(str(item.get("url") or "")) for item in items}
    for row in (rows.values() if isinstance(rows, dict) else []):
        if (not isinstance(row, dict) or row.get("status") != "waiting"
                or row.get("failureClass") == "editorial_protected"
                or (row.get("failureClass") not in {"source_insufficient", "transport"}
                    and not row.get("editorialHold"))):
            continue
        for item in row.get("items") or []:
            if (not isinstance(item, dict) or not item.get("source")
                    or not item.get("sourceKey")
                    or not str(item.get("url") or "").startswith("https://")):
                continue
            key = norm_url(item["url"])
            if key not in known_urls:
                items.append(dict(item))
                known_urls.add(key)
    # Search contributes fetched source text only; model summaries are excluded.
    import news_search
    items.extend(news_search.cached_items(path=DATA_DIR / 'news-search.json'))
    return items


def _load_seen(now: datetime) -> tuple[set[str], list[str]]:
    """Normalized URLs plus normalized titles (last SEEN_TITLE_DAYS only)
    from data/seen.json. Malformed entries are skipped."""
    seen = load_json(DATA_DIR / "seen.json", {})
    if not isinstance(seen, dict):
        seen = {}
    urls = {norm_url(str(url)) for url in (seen.get("urls") or {})}
    # Manual recovery can publish a queued source between hourly runs.
    for path in (DATA_DIR / "articles").glob("scheduled-*.json"):
        for article in load_json(path, {}).get("articles", []):
            if article.get("scheduledNews") and not article.get("archived"):
                urls.update(norm_url(source["url"]) for source in article.get("sources", [])
                            if isinstance(source, dict) and source.get("url"))
    cutoff = now - timedelta(days=SEEN_TITLE_DAYS)
    titles: list[str] = []
    for entry in seen.get("titles") or []:
        try:
            title, first_seen = str(entry[0]), parse_iso(str(entry[1]))
        except (LookupError, TypeError, ValueError):
            continue
        normalized = norm_title(title)
        if normalized and first_seen >= cutoff:
            titles.append(normalized)
    return urls, titles


def _is_fresh(item: dict, now: datetime, stats: dict) -> bool:
    title = str(item.get("title") or "").strip()
    # Google News sometimes emits only a publisher suffix for a login,
    # feedback or sharing endpoint. Apply this to restored retries too.
    publisher_only = re.fullmatch(
        r"[-–—]\s*(?:NTSB(?:\s*\(\.gov\))?|The Aviation Herald|Embraer)", title, re.I)
    if not title or publisher_only:
        stats["skipped_untitled"] += 1
        return False
    published = _published(item)
    if published is not None:
        if now - published > timedelta(hours=MAX_ITEM_AGE_HOURS):
            try:
                recovery_until = parse_iso(str(item.get("_recoveryUntilUtc") or ""))
            except (TypeError, ValueError):
                recovery_until = None
            if recovery_until is None or now >= recovery_until:
                stats["skipped_too_old"] += 1
                return False
        if published - now > timedelta(hours=FUTURE_SKEW_HOURS):
            # Beyond timezone/parse skew: a source clock error, not news.
            stats["skipped_future_date"] += 1
            return False
    return True


def _ascii_counts(text: str) -> int:
    """Encode each ASCII character's frequency as up to 16 consecutive ones.

    XOR then counts unmatched occurrences. Ignoring non-ASCII characters
    and capping each count can only lower that bound, keeping the mask
    within 128 * 16 bits even for pathological feed entries.
    """
    width = 16
    mask = 0
    for char, count in Counter(text).items():
        if char.isascii():
            mask |= ((1 << min(count, width)) - 1) << (width * ord(char))
    return mask


class _SeenTitles:
    """Keep the historical counts in input order for one run only."""

    def __init__(self, titles: list[str]):
        self.entries = [(title, _ascii_counts(title)) for title in titles]

    def matches(self, title: str) -> bool:
        prepared = _Title(title)
        counts = _ascii_counts(title)
        for other, other_counts in self.entries:
            unmatched = (counts ^ other_counts).bit_count()
            if unmatched > (1 - SEEN_TITLE_SIM) * (len(title) + len(other)):
                continue
            if prepared.score(other, SEEN_TITLE_SIM) >= SEEN_TITLE_SIM:
                return True
        return False


def _is_unseen(
    item: dict, seen_urls: set[str], seen_titles: list[str] | _SeenTitles,
) -> tuple[bool, bool]:
    """Return (is_new_evidence, title_matches_seen).

    A new URL remains useful even when its headline resembles an existing
    article: that is exactly how later cross-source coverage is discovered.
    """
    url = str(item.get("url") or "").strip()
    if url and norm_url(url) in seen_urls:
        return False, False
    normalized = norm_title(str(item.get("title") or ""))
    if not normalized:
        return bool(url), False
    if not isinstance(seen_titles, _SeenTitles):
        seen_titles = _SeenTitles(seen_titles)
    matched = seen_titles.matches(normalized)
    return bool(url) or not matched, matched


def _group(items: list[dict]) -> list[list[dict]]:
    """Union-find: same normalized URL or deterministic event match."""
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    urls = [norm_url(str(item.get("url") or "")) for item in items]
    events = [_Event(item) for item in items]

    first_by_url: dict[str, int] = {}
    for i, url in enumerate(urls):
        if not url:
            continue
        if url in first_by_url:
            union(first_by_url[url], i)
        else:
            first_by_url[url] = i

    for i in range(len(items)):
        if not events[i].title.text:
            continue
        for j in range(i + 1, len(items)):
            if events[j].title.text and _same_event(events[i], events[j]):
                union(i, j)

    grouped: dict[int, list[dict]] = {}
    for i, item in enumerate(items):
        grouped.setdefault(find(i), []).append(item)
    return list(grouped.values())


def _is_avherald_incident(item: dict) -> bool:
    """Whether one item is an independent Aviation Herald incident notice."""
    return (
        item.get("sourceKey") == "avherald"
        and bool(_AVHERALD_INCIDENT_RE.match(str(item.get("title") or "")))
    )


def _incident_key(url: str) -> str:
    # Feed links for one notice can change host spelling or display options.
    match = re.fullmatch(r"https?://(?:www\.)?avherald\.com/h\?article=([0-9a-f]+)(?:&opt=\d+)?",
                         norm_url(url), re.I)
    return "avherald:" + match[1].lower() if match else norm_url(url)


def _group_with_kind(items: list[dict], *, seen_urls=(), stats=None) -> list[tuple[list[dict], str]]:
    """Build event groups, then intentionally collect thin safety notices.

    Aviation Herald headlines use a repeated ``Incident: ... on Aug ...``
    template.  Generic dates and boilerplate must not make them the same
    event.  We may still publish them together, but only as an explicitly
    labelled roundup of independent events.
    """
    ordinary: list[tuple[list[dict], str]] = []
    roundup_items: list[dict] = []
    # Only an independent notice is a roundup component. Keep ordinary
    # cross-source groups intact so an actual follow-up can revise its story.
    covered = {_incident_key(url) for url in seen_urls if "avherald.com/" in url}
    for members in _group(items):
        if all(_is_avherald_incident(item) for item in members):
            for item in members:
                url = str(item.get("url") or "").strip()
                key = _incident_key(url) if url else ""
                if key and (key in covered or norm_url(url) in seen_urls):
                    if stats is not None:
                        stats["skipped_seen_url"] += 1
                    continue
                if key:
                    covered.add(key)
                roundup_items.append(item)
        else:
            ordinary.append((members, "event"))

    roundup_items.sort(key=lambda item: _published(item) or _EPOCH,
                       reverse=True)
    if len(roundup_items) < 2:
        ordinary.extend(([item], "event") for item in roundup_items)
        return ordinary
    for start in range(0, len(roundup_items), MAX_ITEMS_PER_GROUP):
        chunk = roundup_items[start:start + MAX_ITEMS_PER_GROUP]
        ordinary.append((chunk, "safety_roundup"
                         if len(chunk) > 1 else "event"))
    return ordinary


def _best_first(members: list[dict]) -> list[dict]:
    """Longest summary first; ties broken by SOURCES registry order."""
    return sorted(
        members,
        key=lambda item: (
            -len(str(item.get("summary") or "")),
            _SOURCE_ORDER.get(item.get("sourceKey"), len(_SOURCE_ORDER)),
        ),
    )


def main() -> None:
    now = now_utc()
    raw_items = _load_raw_items()
    seen_urls, titles = _load_seen(now)
    seen_titles = _SeenTitles(titles)
    stats = {key: 0 for key in (
        "skipped_untitled", "skipped_seen_url", "skipped_too_old",
        "skipped_future_date", "skipped_seen_title")}
    eligible = [
        item
        for item in raw_items
        if _is_fresh(item, now, stats)
    ]

    # Rank Taiwan national-carrier coverage first so it cannot be crowded out
    # of the MAX_GROUPS cap. A conservative major-event signal comes next so
    # a consequential official title-only release survives long enough for
    # write.py/fulltext.py to retrieve its evidence. Within those tiers,
    # material groups come before ordinary title-only groups, then
    # cross-source coverage and recency.
    ranked: list[
        tuple[bool, bool, bool, bool, datetime, list[dict], bool, str]
    ] = []
    active_items = 0
    suppressions = load_suppressions()
    for members, group_kind in _group_with_kind(eligible, seen_urls=seen_urls, stats=stats):
        if any(is_suppressed(suppressions,
                             url=str(m.get("url") or ""),
                             title=str(m.get("title") or ""))
               for m in members):
            stats["skipped_suppressed"] = stats.get("skipped_suppressed", 0) + len(members)
            continue
        novelty = [_is_unseen(item, seen_urls, seen_titles) for item in members]
        if not any(is_new for is_new, _matched in novelty):
            stats["skipped_seen_url"] += sum(
                1 for item in members
                if str(item.get("url") or "").strip()
            )
            stats["skipped_seen_title"] += sum(
                1 for item, (_is_new, matched) in zip(members, novelty)
                if not str(item.get("url") or "").strip() and matched
            )
            continue
        update_candidate = any(
            norm_url(str(item.get("url") or "")) in seen_urls
            for item in members
            if str(item.get("url") or "").strip()
        ) or any(matched for _is_new, matched in novelty)
        members = _best_first(members)[:MAX_ITEMS_PER_GROUP]
        active_items += len(members)
        newest = max((_published(m) or _EPOCH for m in members), default=_EPOCH)
        multi = len({m["sourceKey"] for m in members}) > 1
        material = (
            group_kind == "safety_roundup"
            or group_has_material({"items": members})
        )
        must_report = (is_major_operational_event({"items": members})
                       or is_taiwan_airline_story({"items": members}))
        major = is_major_event_story({"items": members})
        ranked.append((must_report, major, material, multi, newest, members,
                       update_candidate, group_kind))
    ranked.sort(
        key=lambda entry: (entry[0], entry[1], entry[2], entry[3], entry[4]),
        reverse=True,
    )
    major_groups = sum(1 for entry in ranked if entry[1])
    retry_ledger = RetryLedger(now)
    # Schedule before the discovery cap so cooling or exhausted major
    # stories cannot displace fresh news every hour.
    candidates = [{"items": entry[5], "rank": entry} for entry in ranked]
    eligible, deferred = retry_ledger.plan(candidates, MAX_GROUPS)
    selected = [g["rank"] for g in eligible]
    # Keep cooling rows visible in pending, within the existing queue cap.
    selected += [g["rank"] for g in deferred
                 if not retry_ledger.exhausted(g)][:MAX_GROUPS - len(selected)]
    retry_ledger.save()
    selected_material_groups = sum(1 for entry in selected if entry[2])
    selected_major_groups = sum(1 for entry in selected if entry[1])

    stamp = now.strftime("%Y%m%d-%H%M")
    payload = {
        "generatedUtc": iso_minute(now),
        "groups": [
            {
                "id": f"g-{stamp}-{n}",
                "primarySource": members[0]["source"],
                "items": members,
                "updateCandidate": update_candidate,
                "mustReport": must_report,
                "editorialPriority": "major" if major else "standard",
                "groupKind": group_kind,
                "independentEvents": group_kind == "safety_roundup",
            }
            for n, (
                must_report, major, _material, _multi, _newest, members,
                update_candidate, group_kind
            ) in enumerate(
                selected, start=1
            )
        ],
    }
    save_json(DATA_DIR / "pending.json", payload)
    print(
        f"dedupe: {len(raw_items)} raw items -> {active_items} fresh "
        f"-> {len(payload['groups'])} groups"
    )
    print(
        "dedupe stats: window={}h sources={} {} "
        "groups_with_material={}/{} major_candidates={} "
        "major_retained={} major_deferred={}".format(
            MAX_ITEM_AGE_HOURS, len(SOURCES),
            " ".join(f"{k}={v}" for k, v in stats.items()),
            selected_material_groups, len(payload["groups"]),
            major_groups, selected_major_groups,
            max(0, major_groups - selected_major_groups),
        )
    )


if __name__ == "__main__":
    main()

