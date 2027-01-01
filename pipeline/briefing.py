"""briefing.py — thrice-daily aviation briefing assembler.

Selects already-verified articles (data/articles/) whose source time falls
inside a fixed trailing-24-hour Asia/Taipei window and writes one complete
snapshot per edition to data/briefings/. Events may therefore appear in more
than one edition while they remain inside that edition's 24-hour window;
each morning, afternoon and evening report must be independently readable.
Production uses a briefing-specific Fallback search and one structured writing
batch (at most one correction). Published article evidence is mandatory for
every public story and original-article link. Any model failure retains
complete extractive article copy; image-only changes reuse saved writing.
Optional legacy intro mode remains available for offline compatibility.

Editions (config/briefing_editions.json is the single source of truth):
  morning    07:00 (previous day) <= source_time < 07:00, runs 07:15 TPE
  afternoon  15:00 (previous day) <= source_time < 15:00, runs 15:15 TPE
  evening    23:00 (previous day) <= source_time < 23:00, runs 23:15 TPE
Windows are trailing 24 hours, half-open and fixed: a delayed run never
widens or shifts them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time as monotonic_time
import traceback
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from admin_page import editorial_article  # noqa: E402
from article_schema import briefing_article_digest, normalize_article_record  # noqa: E402
from common import (  # noqa: E402
    ARTICLES_DIR,
    DATA_DIR,
    iso_minute,
    is_google_news_url,
    is_suppressed,
    load_json,
    load_suppressions,
    norm_url,
    now_utc,
    parse_iso,
    save_json,
    squash_text,
)

# Asia/Taipei has had a fixed +08:00 offset with no DST since 1980, so the
# static fallback (Windows without tzdata) is exact.
try:
    from zoneinfo import ZoneInfo

    TPE = ZoneInfo("Asia/Taipei")
except Exception:  # pragma: no cover
    TPE = timezone(timedelta(hours=8), "UTC+8")

ROOT = Path(__file__).resolve().parent.parent
EDITIONS_PATH = ROOT / "config" / "briefing_editions.json"
BRIEFINGS_DIR = DATA_DIR / "briefings"
INDEX_PATH = BRIEFINGS_DIR / "index.json"
EVENT_INDEX_PATH = BRIEFINGS_DIR / "event_index.json"

# GitHub Actions cron (UTC) -> edition. briefing.yml must use the same
# mapping; test_briefing.py cross-checks both against the edition config.
CRON_TO_EDITION = {
    "15 23 * * *": "morning",
    "15 7 * * *": "afternoon",
    "15 15 * * *": "evening",
}

SECTIONS = ("aviation_incidents", "taiwan_aviation", "international_aviation")


def _direct_source_url(value) -> str | None:
    url = str(value or "").strip()
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return None
    if not url or scheme not in ("http", "https") \
            or is_google_news_url(url):
        return None
    return url

# Event-index retention: incidents/investigations/policy keep 30 days for
# update matching; everything else 72 hours (spec minimum).
RETAIN_HOURS_DEFAULT = 72
RETAIN_HOURS_LONG = 30 * 24

_SEVERITY_RANK = {"fatal": 3, "serious": 2, "significant": 1, "routine": 0}


def _int_setting(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        print(f"config: {name}={raw!r} is not an integer; using {default}")
        return default
    if not low <= value <= high:
        print(f"config: {name}={value} outside [{low}, {high}]; "
              f"using {default}")
        return default
    return value


MAX_ITEMS = _int_setting("BRIEFING_MAX_ITEMS", 15, 1, 50)
MAX_ITEMS_PER_SECTION = _int_setting("BRIEFING_MAX_ITEMS_PER_SECTION",
                                     6, 1, 20)
EXTRA_LLM_CALLS_MAX = _int_setting("BRIEFING_EXTRA_LLM_CALLS_MAX", 1, 0, 3)


def _llm_intro_enabled() -> bool:
    return (os.environ.get("BRIEFING_LLM_INTRO", "").strip().lower()
            in ("1", "true", "yes"))


def _include_articles() -> bool:
    """Include verified site articles unless explicitly opted out.

    Grounded search widens coverage, but it must not be a single point of
    failure for the briefing.  BRIEFING_INCLUDE_ARTICLES=false restores the
    search-only bulletin when that behaviour is deliberately wanted.
    """
    return (os.environ.get("BRIEFING_INCLUDE_ARTICLES", "").strip().lower()
            not in ("0", "false", "no"))


def load_editions() -> dict:
    editions = load_json(EDITIONS_PATH, None)
    if not isinstance(editions, dict) or set(editions) != {
            "morning", "afternoon", "evening"}:
        raise SystemExit(f"briefing: bad or missing {EDITIONS_PATH}")
    return editions


# ── fixed window ─────────────────────────────────────────────────────────────

@dataclass
class BriefingWindow:
    edition: str
    date: date  # Taipei calendar date the edition belongs to
    window_start: datetime  # aware, Asia/Taipei
    window_end: datetime
    cutoff_time: datetime
    scheduled_time: datetime
    timezone: str = "Asia/Taipei"

    @property
    def briefing_id(self) -> str:
        return f"{self.date.isoformat()}-{self.edition}"

    def contains(self, dt: datetime) -> bool:
        """Half-open [window_start, window_end) — compared in UTC."""
        if dt.tzinfo is None:
            raise ValueError("briefing window comparisons need aware datetimes")
        t = dt.astimezone(timezone.utc)
        return (self.window_start.astimezone(timezone.utc) <= t
                < self.window_end.astimezone(timezone.utc))


def get_briefing_window(edition: str, taipei_date: date) -> BriefingWindow:
    """Fixed trailing-24-hour window for one edition on one Taipei date.

    Derived only from the edition config and the date — never from the
    clock — so a delayed Actions run keeps the exact same window.
    """
    cfg = load_editions().get(edition)
    if cfg is None:
        raise ValueError(f"unknown edition {edition!r}")
    start_day = taipei_date + timedelta(days=int(cfg["window_start_day_offset"]))
    return BriefingWindow(
        edition=edition,
        date=taipei_date,
        window_start=datetime.combine(
            start_day, time(int(cfg["window_start_hour"])), tzinfo=TPE),
        window_end=datetime.combine(
            taipei_date, time(int(cfg["window_end_hour"])), tzinfo=TPE),
        cutoff_time=datetime.combine(
            taipei_date, time(int(cfg["cutoff_hour"])), tzinfo=TPE),
        scheduled_time=datetime.combine(
            taipei_date,
            time(int(cfg["scheduled_hour"]), int(cfg["scheduled_minute"])),
            tzinfo=TPE),
    )


def scheduled_taipei_date(edition: str, generated_at: datetime) -> date:
    """Resolve the Taipei edition date for a possibly delayed cron run.

    GitHub scheduled jobs can start after the intended local calendar day
    has rolled over.  A run that starts before today's configured scheduled
    time therefore still belongs to the previous Taipei date.  Manual runs
    keep their existing explicit/today behaviour; this helper is used only
    for ``--cron`` invocations.
    """
    local = generated_at.astimezone(TPE)
    today = local.date()
    scheduled_today = get_briefing_window(edition, today).scheduled_time
    return today if local >= scheduled_today else today - timedelta(days=1)


# ── article classification (deterministic, from existing metadata) ──────────

_TAIWAN_MARKERS = (
    "民航局", "臺灣", "台灣", "桃園機場", "桃園國際機場", "松山機場", "小港機場",
    "澎湖", "金門", "馬祖", "中華航空", "華航", "長榮航空", "星宇航空",
    "台灣虎航", "臺灣虎航", "立榮航空", "華信航空", "taiwan", "taoyuan",
    "caa taiwan", "china airlines", "eva air", "starlux", "tigerair taiwan",
    "uni air", "mandarin airlines", "國防部", "臺海", "台海", "國軍",
)
_GROUND_MARKERS = (
    "台鐵", "臺鐵", "高鐵", "捷運", "輕軌", "鐵路", "國道客運", "公路重大",
    "出軌", "railway", "high-speed rail", "metro line", "light rail",
    "train derail",
)
_MARITIME_MARKERS = (
    "港務", "航港", "海運", "商港", "貨輪", "客輪", "渡輪", "船舶",
    "小三通", "船班", "maritime", "ferry", "cargo ship", "container ship",
    "port authority", "vessel",
)
_MILITARY_MARKERS = (
    "軍機", "國軍", "空軍", "軍用機", "共機", "中共軍機", "中共機艦",
    "解放軍", "戰機", "military aircraft", "air force", "fighter jet",
)
_FATAL_MARKERS = (
    "罹難", "死亡", "喪生", "身亡", "fatal", "killed", "fatalities", "died",
)
_SERIOUS_MARKERS = (
    "墜毀", "墜機", "失事", "失聯", "劫機", "迫降", "crash", "crashed",
    "hull loss", "mayday", "hijack", "emergency landing",
)

_IDENT_RE = re.compile(
    r"\b(?:[A-Z]{2}\d{2,4}|B-[A-Z0-9]{4,5}|N\d{2,5}[A-Z]{0,2}"
    r"|9M-[A-Z]{3}|JA\d{3,4}[A-Z]?)\b")


def _entity_values(article: dict) -> list[str]:
    ents = article.get("entities") or {}
    values: list[str] = []
    if isinstance(ents, dict):
        for group in ents.values():
            if isinstance(group, list):
                values.extend(str(v) for v in group if v)
    return values


def _text_blob(article: dict) -> str:
    parts = []
    for lang in ("zh", "en"):
        block = article.get(lang) or {}
        parts.append(str(block.get("title") or ""))
        parts.append(str(block.get("summary") or ""))
    for fact in article.get("facts") or []:
        if isinstance(fact, dict):
            parts.append(str(fact.get("claim") or ""))
    parts.extend(_entity_values(article))
    return squash_text(" ".join(parts))


def _has_marker(blob: str, markers: tuple[str, ...]) -> bool:
    return any(m.casefold() in blob for m in markers)


def classify_section(article: dict) -> str:
    blob = _text_blob(article)
    if _has_marker(blob, _GROUND_MARKERS) or _has_marker(blob, _MARITIME_MARKERS):
        return "ground_and_maritime"
    if (article.get("cat") == "safety"
            or _has_marker(blob, _SERIOUS_MARKERS)
            or _has_marker(blob, ("跑道偏出", "衝出跑道", "runway excursion",
                                  "engine failure", "發動機故障"))):
        return "aviation_incidents"
    if _has_marker(blob, _TAIWAN_MARKERS):
        return "taiwan_aviation"
    return "international_aviation"


def item_category(article: dict, section: str) -> str:
    if section == "aviation_incidents":
        return "aviation_incident"
    if section == "taiwan_aviation":
        return "taiwan_aviation"
    if section == "ground_and_maritime":
        blob = _text_blob(article)
        return ("maritime" if _has_marker(blob, _MARITIME_MARKERS)
                else "ground_transport")
    return "aviation_industry"


def classify_severity(article: dict) -> str:
    blob = _text_blob(article)
    if _has_marker(blob, _FATAL_MARKERS):
        return "fatal"
    if _has_marker(blob, _SERIOUS_MARKERS):
        return "serious"
    if article.get("cat") == "safety":
        return "significant"
    return "routine"


# ── event identity & dedup index ─────────────────────────────────────────────

def article_source_time(article: dict) -> datetime | None:
    """Source-verified time when present, else our verified-publish time.

    Half-open windows partition all time, so every article lands in exactly
    one edition either way; the fallback is our own honest timestamp, never
    an invented source time.
    """
    for key in ("sourcePublishedUtc", "publishedUtc"):
        raw = article.get(key)
        if raw:
            try:
                return parse_iso(str(raw))
            except ValueError:
                continue
    return None


def _canonical_urls(article: dict) -> list[str]:
    urls = []
    for src in article.get("sources") or []:
        url = _direct_source_url((src or {}).get("url"))
        if url:
            urls.append(norm_url(url))
    return sorted(set(urls))


def _fact_keys(article: dict) -> list[str]:
    keys = set()
    for fact in article.get("facts") or []:
        if isinstance(fact, dict) and fact.get("claim"):
            keys.add(squash_text(fact["claim"]))
    return sorted(keys)


def event_fingerprint(article: dict, section: str) -> str:
    """Stable identity for one real-world event.

    Built from category, core entities, locations, vehicle identifiers and
    the event date — never from edition, AI headline, generated_at or list
    position, so the id survives retitles and later editions. Canonical
    source URLs are deliberately NOT hashed (a reprint has a new URL but is
    the same event); they are kept in the index as alternate match keys.
    """
    ents = article.get("entities") or {}

    def _vals(key):
        vals = ents.get(key) if isinstance(ents, dict) else None
        return sorted({squash_text(v) for v in vals or [] if v})[:6]

    src_time = article_source_time(article)
    idents = sorted(set(_IDENT_RE.findall(
        " ".join([str((article.get("en") or {}).get("title") or "")]
                 + [str(f.get("claim") or "") for f in article.get("facts") or []
                    if isinstance(f, dict)]))))
    core = {
        "section": section,
        "organizations": _vals("organizations"),
        "locations": _vals("locations"),
        "idents": idents,
        "event_date": (src_time.astimezone(TPE).date().isoformat()
                       if src_time else None),
        "event_type": article.get("cat"),
    }
    # Without an operator/flight identity, date and category alone can
    # conflate unrelated stories. Exact-source matches still dedupe reprints.
    if not core["organizations"] and not idents:
        core["article_identity"] = article.get("id") or _canonical_urls(article)
    return hashlib.sha256(
        json.dumps(core, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def load_event_index() -> dict:
    data = load_json(EVENT_INDEX_PATH, {})
    events = data.get("events")
    grounded_seen = data.get("grounded_seen")
    return {"events": events if isinstance(events, dict) else {},
            "grounded_seen": (grounded_seen
                              if isinstance(grounded_seen, dict) else {})}


def prune_event_index(index: dict, now: datetime) -> None:
    events = index["events"]
    for event_id in list(events):
        raw = events[event_id].get("retain_until")
        try:
            if raw and parse_iso(raw) < now:
                del events[event_id]
        except ValueError:
            del events[event_id]


def _find_event(index: dict, event_id: str, urls: list[str]):
    events = index["events"]
    if event_id in events:
        return event_id, events[event_id]
    url_set = set(urls)
    for eid, event in events.items():
        if url_set & set(event.get("urls") or []):
            return eid, event
    return None, None


def _retain_until(section: str, cat, now: datetime) -> str:
    hours = (RETAIN_HOURS_LONG
             if section == "aviation_incidents" or cat == "reg"
             else RETAIN_HOURS_DEFAULT)
    return (now + timedelta(hours=hours)).isoformat()


# ── selection & assembly ─────────────────────────────────────────────────────

def load_published_articles() -> tuple[list[dict], list[str]]:
    """Read the same effective published revisions as the site build."""
    articles, warnings = {}, []
    if not ARTICLES_DIR.is_dir():
        return [], warnings
    for path in sorted(ARTICLES_DIR.glob("*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                batch = json.load(fh)
        except (OSError, json.JSONDecodeError):
            warnings.append(f"article batch unreadable: {path.name}")
            continue
        rows = batch.get("articles") if isinstance(batch, dict) else None
        if not isinstance(rows, list):
            warnings.append(f"article batch malformed: {path.name}")
            continue
        for raw in rows:
            resolved = editorial_article(raw, DATA_DIR)
            article = normalize_article_record(resolved)
            if not article or article["archived"]:
                continue
            article_id = article.get("id")
            if not isinstance(article_id, str) or not article_id.strip():
                continue
            try:
                published = parse_iso(str(article.get("publishedUtc")))
            except (TypeError, ValueError):
                continue
            try:
                modified = max(published, parse_iso(str(article.get("updatedUtc"))))
            except (TypeError, ValueError):
                modified = published
            order = (modified, published)
            if article_id not in articles or order > articles[article_id][0]:
                article["_editorial_override"] = resolved is not raw
                articles[article_id] = (order, article)
    return [article for _, article in articles.values()], warnings


def _eligible(article: dict) -> bool:
    zh = article.get("zh") or {}
    return bool(str(zh.get("title") or "").strip()
                and str(zh.get("summary") or "").strip()
                and _canonical_urls(article))


def _build_item(article: dict, section: str, event_id: str,
                item_type: str, previous_event_id, new_information):
    zh = article.get("zh") or {}
    en = article.get("en") or {}
    src_time = article_source_time(article)
    ents = article.get("entities") or {}
    locations = [str(v) for v in (ents.get("locations") or [])
                 if v] if isinstance(ents, dict) else []
    blob = _text_blob(article)
    item = {
        "event_id": event_id,
        "item_type": item_type,
        "previous_event_id": previous_event_id,
        "category": item_category(article, section),
        "headline": str(zh.get("title") or "").strip(),
        "summary": str(zh.get("summary") or "").strip(),
        "headline_en": str(en.get("title") or "").strip(),
        "summary_en": str(en.get("summary") or "").strip(),
        "event_time": None,
        "source_published_at": src_time.isoformat() if src_time else None,
        "source_updated_at": None,
        "location": locations[0] if locations else None,
        "entities": _entity_values(article)[:10],
        "severity": classify_severity(article),
        "taiwan_priority": _has_marker(blob, _TAIWAN_MARKERS),
        "military": _has_marker(blob, _MILITARY_MARKERS),
        "sources": [{"name": str((s or {}).get("name") or ""),
                     "url": url}
                    for s in article.get("sources") or []
                    for url in [_direct_source_url((s or {}).get("url"))]
                    if url],
        "risk_flags": list(article.get("riskFlags") or []),
        "article_id": article.get("id"),
        "article_copy_digest": briefing_article_digest(normalize_article_record(article)),
    }
    if item_type == "update":
        item["new_information"] = list(new_information or [])
    return item


def select_items(articles: list[dict], window: BriefingWindow,
                 event_index: dict, now: datetime,
                 warnings: list[str]) -> list[tuple[str, dict]]:
    """(section, item) pairs for this window; mutates event_index."""
    events = event_index["events"]
    briefing_id = window.briefing_id
    suppressions = load_suppressions()
    in_window = []
    for article in articles:
        titles = " ".join(str((article.get(lang) or {}).get("title") or "")
                          for lang in ("zh", "en"))
        src_urls = [str(s.get("url") or "") for s in article.get("sources") or []
                    if isinstance(s, dict)]
        if is_suppressed(suppressions, title=titles,
                         article_id=str(article.get("id") or "")) or any(
                is_suppressed(suppressions, url=u) for u in src_urls):
            warnings.append(
                f"article {article.get('id')} skipped: editorial suppression")
            continue
        src_time = article_source_time(article)
        if src_time is None or not window.contains(src_time):
            continue
        if not _eligible(article):
            warnings.append(
                f"article {article.get('id')} skipped: missing verified "
                f"headline/summary or source URL")
            continue
        in_window.append((src_time, article))
    in_window.sort(key=lambda pair: pair[0], reverse=True)

    picked: list[tuple[str, dict]] = []
    emitted: set[str] = set()
    for src_time, article in in_window:
        section = classify_section(article)
        if section not in SECTIONS or re.search(r"月球|太空站|space station|lunar", _text_blob(article), re.I):
            continue
        fingerprint = event_fingerprint(article, section)
        event_id = "ev-" + fingerprint[:16]
        urls = _canonical_urls(article)
        facts = _fact_keys(article)
        matched_id, event = _find_event(event_index, event_id, urls)
        if matched_id:
            event_id = matched_id

        if event_id in emitted:
            continue  # one item per event per edition

        if event is None:
            events[event_id] = {
                "fingerprint": fingerprint,
                "urls": urls,
                "section": section,
                "cat": article.get("cat"),
                "first_seen": now.isoformat(),
                "last_seen": now.isoformat(),
                "first_briefing_id": briefing_id,
                "article_ids": [article.get("id")],
                "fact_keys": facts,
                "updates": {},
                "retain_until": _retain_until(section, article.get("cat"), now),
            }
            picked.append((section, _build_item(
                article, section, event_id, "new", None, None)))
            emitted.add(event_id)
            continue

        if event.get("first_briefing_id") == briefing_id:
            # Re-run of the same edition: rebuild the same item.
            picked.append((section, _build_item(
                article, section, event_id, "new", None, None)))
            emitted.add(event_id)
            continue

        prior_updates = event.get("updates") or {}
        if briefing_id in prior_updates:
            # An editor may have withdrawn an old claim since the first run.
            prior_claims = prior_updates[briefing_id].get("new_information") or []
            retained = [claim for claim in prior_claims if squash_text(claim) in facts]
            picked.append((section, _build_item(
                article, section, event_id, "update" if retained else "ongoing",
                event_id, retained)))
            emitted.add(event_id)
            continue

        new_facts = [f for f in facts if f not in set(event.get("fact_keys") or [])]
        if not new_facts:
            # A briefing is a complete 24-hour snapshot, not an incremental
            # change log. Keep the event in later editions while it remains
            # in-window, but do not mislabel a retitle/reprint as an update.
            event["urls"] = sorted(set(event.get("urls") or []) | set(urls))
            event["last_seen"] = now.isoformat()
            picked.append((section, _build_item(
                article, section, event_id, "ongoing", event_id, None)))
            emitted.add(event_id)
            continue

        original_claims = [
            str(f.get("claim")) for f in article.get("facts") or []
            if isinstance(f, dict) and f.get("claim")
            and squash_text(f["claim"]) in set(new_facts)]
        event["fact_keys"] = sorted(set(event.get("fact_keys") or [])
                                    | set(facts))
        event["urls"] = sorted(set(event.get("urls") or []) | set(urls))
        event["last_seen"] = now.isoformat()
        event.setdefault("article_ids", []).append(article.get("id"))
        event.setdefault("updates", {})[briefing_id] = {
            "article_id": article.get("id"),
            "new_information": original_claims,
        }
        picked.append((section, _build_item(
            article, section, event_id, "update", event_id, original_claims)))
        emitted.add(event_id)
    return picked


def arrange_sections(picked: list[tuple[str, dict]],
                     warnings: list[str]) -> dict:
    sections = {name: [] for name in SECTIONS}
    for section, item in picked:
        if section in sections:
            sections[section].append(item)

    def sort_key(item):
        return (-_SEVERITY_RANK.get(item.get("severity"), 0),
                not item.get("taiwan_priority"),
                item.get("source_published_at") or "")

    dropped = 0
    for name in SECTIONS:
        rows = sorted(sections[name], key=sort_key)
        if len(rows) > MAX_ITEMS_PER_SECTION:
            dropped += len(rows) - MAX_ITEMS_PER_SECTION
            rows = rows[:MAX_ITEMS_PER_SECTION]
        sections[name] = rows

    total = sum(len(v) for v in sections.values())
    if total > MAX_ITEMS:
        overflow = total - MAX_ITEMS
        dropped += overflow
        # Trim from the least critical end of the section priority order.
        for name in reversed(SECTIONS):
            while overflow and sections[name]:
                sections[name].pop()
                overflow -= 1
    if dropped:
        warnings.append(f"{dropped} item(s) dropped by "
                        f"BRIEFING_MAX_ITEMS/_PER_SECTION caps")
    return sections


# ── optional single batch LLM intro ──────────────────────────────────────────

INTRO_SCHEMA = {
    "type": "object",
    "properties": {
        "introZh": {"type": "string"},
        "introEn": {"type": "string"},
    },
    "required": ["introZh", "introEn"],
    "additionalProperties": False,
}

INTRO_SYSTEM_PROMPT = (
    "You write a 1-2 sentence neutral intro for a transport-news briefing. "
    "Use ONLY the items given; add no outside facts, numbers, names or "
    "speculation. Return JSON {\"introZh\": \"...\", \"introEn\": \"...\"} — "
    "Traditional Chinese (Taiwan usage) and English. Each 30-160 characters."
)


def _intro_digest(sections: dict) -> str:
    lines = []
    for name in SECTIONS:
        for item in sections[name]:
            lines.append(f"- [{name}] {item['headline']} — {item['summary']}")
    return "\n".join(lines)


def maybe_llm_intro(briefing: dict, sections: dict,
                    warnings: list[str]) -> None:
    """At most EXTRA_LLM_CALLS_MAX (default 1) batch calls per edition.

    Zero items or the flag off → zero calls. Any failure leaves the
    deterministic briefing untouched.
    """
    total = sum(len(v) for v in sections.values())
    if not _llm_intro_enabled() or total == 0 or EXTRA_LLM_CALLS_MAX <= 0:
        return
    try:
        from providers import build_providers

        providers = [p for p in build_providers() if p.available()]
    except Exception as exc:  # provider layer unusable → deterministic
        warnings.append(f"intro skipped: providers unavailable ({exc})")
        return
    calls = 0
    trace_started = monotonic_time.perf_counter()
    attempts = []
    final_model = None
    try:
        for provider in providers:
            if calls >= EXTRA_LLM_CALLS_MAX:
                break
            calls += 1
            attempt_started = monotonic_time.perf_counter()
            attempt_utc = iso_minute(now_utc())
            before_http = int(getattr(provider, "http_calls", 0) or 0)
            before_repair = int(getattr(provider, "repair_calls", 0) or 0)
            try:
                draft = provider.draft(INTRO_SYSTEM_PROMPT,
                                       _intro_digest(sections), INTRO_SCHEMA)
            except Exception as exc:
                try:
                    from providers import (
                        classify_failure,
                        safe_failure_message,
                    )
                    failure_class = classify_failure(exc)
                    failure_message = safe_failure_message(exc)
                except (ImportError, AttributeError):
                    failure_class = (
                        "timeout" if "timeout" in type(exc).__name__.lower()
                        else "unexpected")
                    failure_message = type(exc).__name__[:80]

                attempts.append({
                    "sequence": len(attempts) + 1,
                    "provider": str(provider.name)[:40],
                    "model": str(provider.model)[:160],
                    "label": str(provider.label)[:160],
                    "startedUtc": attempt_utc,
                    "durationMs": max(0, round(
                        (monotonic_time.perf_counter() - attempt_started)
                        * 1000)),
                    "httpCalls": max(
                        0, int(getattr(provider, "http_calls", 0) or 0)
                        - before_http),
                    "repairCalls": max(
                        0, int(getattr(provider, "repair_calls", 0) or 0)
                        - before_repair),
                    "outcome": "failed",
                    "failureClass": failure_class,
                    "failureStage": "draft",
                    "failureMessage": failure_message,
                    "retryPlanned": False,
                    "disabledForRun": False,
                })
                warnings.append(f"intro call failed on {provider.name}: "
                                f"{type(exc).__name__}")
                continue
            if not isinstance(draft, dict):
                attempts.append({
                    "sequence": len(attempts) + 1,
                    "provider": str(provider.name)[:40],
                    "model": str(provider.model)[:160],
                    "label": str(provider.label)[:160],
                    "startedUtc": attempt_utc,
                    "durationMs": max(0, round(
                        (monotonic_time.perf_counter() - attempt_started)
                        * 1000)),
                    "httpCalls": max(
                        0, int(getattr(provider, "http_calls", 0) or 0)
                        - before_http),
                    "repairCalls": max(
                        0, int(getattr(provider, "repair_calls", 0) or 0)
                        - before_repair),
                    "outcome": "refused",
                    "failureClass": "refusal",
                    "failureStage": "draft",
                    "failureMessage": "model refusal",
                    "retryPlanned": False,
                    "disabledForRun": False,
                })
                warnings.append(f"intro refused/empty on {provider.name}")
                continue
            intro_zh = str(draft.get("introZh") or "").strip()
            intro_en = str(draft.get("introEn") or "").strip()
            if not (10 <= len(intro_zh) <= 300
                    and 10 <= len(intro_en) <= 400):
                attempts.append({
                    "sequence": len(attempts) + 1,
                    "provider": str(provider.name)[:40],
                    "model": str(provider.model)[:160],
                    "label": str(provider.label)[:160],
                    "startedUtc": attempt_utc,
                    "durationMs": max(0, round(
                        (monotonic_time.perf_counter() - attempt_started)
                        * 1000)),
                    "httpCalls": max(
                        0, int(getattr(provider, "http_calls", 0) or 0)
                        - before_http),
                    "repairCalls": max(
                        0, int(getattr(provider, "repair_calls", 0) or 0)
                        - before_repair),
                    "outcome": "failed",
                    "failureClass": "validation_failed",
                    "failureStage": "validation",
                    "failureMessage": "intro length outside bounds",
                    "retryPlanned": False,
                    "disabledForRun": False,
                })
                warnings.append("intro discarded: length outside bounds")
                continue
            attempts.append({
                "sequence": len(attempts) + 1,
                "provider": str(provider.name)[:40],
                "model": str(provider.model)[:160],
                "label": str(provider.label)[:160],
                "startedUtc": attempt_utc,
                "durationMs": max(0, round(
                    (monotonic_time.perf_counter() - attempt_started) * 1000)),
                "httpCalls": max(
                    0, int(getattr(provider, "http_calls", 0) or 0)
                    - before_http),
                "repairCalls": max(
                    0, int(getattr(provider, "repair_calls", 0) or 0)
                    - before_repair),
                "outcome": "success",
                "failureClass": None,
                "failureStage": None,
                "failureMessage": None,
                "retryPlanned": False,
                "disabledForRun": False,
            })
            final_model = provider.label
            briefing["intro_zh"] = intro_zh
            briefing["intro_en"] = intro_en
            briefing["generation_mode"] = "llm_assisted"
            briefing["generation_model"] = {"provider": provider.name,
                                            "model": provider.model}
            return
        # all attempts failed → deterministic output stands
    finally:
        try:
            import usage as usage_ledger

            usage_ledger.record_providers(providers)
            if attempts:
                total_ms = max(0, round(
                    (monotonic_time.perf_counter() - trace_started) * 1000))
                usage_ledger.record_run({
                    "startedUtc": attempts[0]["startedUtc"],
                    "finishedUtc": iso_minute(now_utc()),
                    "workflow": "briefing",
                    "taskType": "briefing",
                    "groupId": str(briefing.get("briefing_id") or "")[:160],
                    "eventId": None,
                    "sourceCount": total,
                    "primarySource": "SKYTICAL verified articles",
                    "result": "published",
                    "articleId": None,
                    "finalStatus": (
                        "published_with_llm_intro" if final_model
                        else "published_without_llm_intro"),
                    "finalModel": final_model,
                    "fallbackUsed":
                        len({row["label"] for row in attempts}) > 1,
                    "attemptCount": len(attempts),
                    "httpCallCount":
                        sum(row["httpCalls"] for row in attempts),
                    "repairCallCount":
                        sum(row["repairCalls"] for row in attempts),
                    "durationsMs": {
                        "drafting": sum(
                            row["durationMs"] for row in attempts),
                        "total": total_ms,
                    },
                    "attempts": attempts,
                })
        except Exception:
            pass


# ── assembly, persistence ────────────────────────────────────────────────────

def checked_sources_snapshot() -> tuple[list[dict], list[str]]:
    rows, warnings = [], []
    for src in load_json(DATA_DIR / "sources.json", []) or []:
        if not isinstance(src, dict):
            continue
        if src.get("public") is False:
            # Hidden manufacturer discovery feeds can contribute articles,
            # but are not part of the public source-status inventory.
            continue
        if src.get("kind") == "data":
            # Data platforms (e.g. the optional FlightAware stats API)
            # never feed news candidates; their status is not briefing
            # coverage.
            continue
        row = {"name": src.get("name"), "ok": bool(src.get("ok")),
               "last_fetch_utc": src.get("lastFetchUtc"),
               "url": _direct_source_url(src.get("url"))}
        rows.append(row)
        if not row["ok"]:
            warnings.append(f"source fetch failing: {row['name']} — a fetch "
                            f"failure is a coverage gap, not an absence of "
                            f"events")
    return rows, warnings


_COVERAGE_SOURCE_MARKERS = {
    "aviation_incidents": ("FAA", "NTSB", "The Aviation Herald", "EASA"),
    "taiwan_civil": (
        "CAA Taiwan", "長榮航空 EVA Air", "中央社 CNA 國籍航空"),
    "taiwan_military": ("國防部・軍聞社", "中央社 CNA"),
    "international_aviation": (
        "Airbus", "Boeing", "Reuters", "AeroTime",
        "Aerospace Global News", "IATA", "Eurocontrol"),
    "ground_and_maritime": ("臺灣交通要聞", "中央社 CNA", "Eurocontrol"),
}

_COVERAGE_EMPTY_COPY = {
    "aviation_incidents": (
        "本期 24 小時資料窗口內，已查核來源未收錄符合本站門檻的重大飛安事件通報。",
        "No major safety event meeting the site's inclusion threshold was found in the checked sources during this 24-hour window."),
    "taiwan_civil": (
        "本期 24 小時資料窗口內，已查核來源未收錄臺灣民航事故、重大航班異動或機隊受損通報。",
        "No Taiwan civil-aviation accident, major disruption or fleet-damage report was found in the checked sources during this 24-hour window."),
    "taiwan_military": (
        "本期 24 小時資料窗口內，已查核來源未收錄國軍航空器事故、迫降或人員傷亡通報。",
        "No ROC military-aircraft accident, forced landing or casualty report was found in the checked sources during this 24-hour window."),
    "international_aviation": (
        "本期 24 小時資料窗口內，已查核來源未收錄新的重大訂單、首航、監管措施或航空公司營運危機。",
        "No new major order, inaugural service, regulatory action or airline operating crisis was found in the checked sources during this 24-hour window."),
    "ground_and_maritime": (
        "本期 24 小時資料窗口內，已查核來源未收錄符合本站門檻的重大地面或海運交通事件。",
        "No major ground or maritime transport event meeting the site's threshold was found in the checked sources during this 24-hour window."),
}


def build_coverage_notes(sections: dict, checked_sources: list[dict]) -> dict:
    """Reader-facing, source-scoped empty-state notes for every report area.

    These sentences describe only what this pipeline found in the sources it
    actually checked. They deliberately do not claim that nothing happened.
    """
    empty = {
        "aviation_incidents": not sections.get("aviation_incidents"),
        "taiwan_civil": not any(
            not item.get("military")
            for item in sections.get("taiwan_aviation") or []),
        "taiwan_military": not any(
            item.get("military")
            for item in sections.get("taiwan_aviation") or []),
        "international_aviation": not sections.get("international_aviation"),
    }
    notes = {}
    for scope, is_empty in empty.items():
        if not is_empty:
            continue
        markers = {marker.casefold()
                   for marker in _COVERAGE_SOURCE_MARKERS[scope]}
        sources = []
        for source in checked_sources:
            name = str(source.get("name") or "")
            if (source.get("ok") and source.get("url")
                    and name.casefold() in markers):
                sources.append({"name": name, "url": source["url"]})
        zh, en = _COVERAGE_EMPTY_COPY[scope]
        notes[scope] = {"zh": zh, "en": en, "sources": sources[:5]}
    return notes


def assemble_briefing(window: BriefingWindow, sections: dict,
                      checked_sources: list[dict], warnings: list[str],
                      generated_at: datetime, partial: bool,
                      grounded_info: dict | None = None) -> dict:
    cfg = load_editions()[window.edition]
    total = sum(len(v) for v in sections.values())
    grounded_info = grounded_info or {"used": False, "items": 0}
    generation_mode = ("grounded_assisted"
                       if grounded_info.get("used") else "deterministic")
    generation_model = (
        {"provider": grounded_info.get("provider", "gemini"), "model": grounded_info.get("model")}
        if grounded_info.get("used") else None)
    return {
        "content_type": "daily_transport_briefing",
        "briefing_id": window.briefing_id,
        "date": window.date.isoformat(),
        "edition": window.edition,
        "edition_label": cfg["label_zh_tw"],
        "timezone": window.timezone,
        "window_start": window.window_start.isoformat(),
        "window_end": window.window_end.isoformat(),
        "cutoff_time": window.cutoff_time.isoformat(),
        "scheduled_time": window.scheduled_time.isoformat(),
        "generated_at": generated_at.astimezone(TPE).isoformat(),
        "status": "partial" if partial else "published",
        "item_count": total,
        "sections": sections,
        "coverage_notes": build_coverage_notes(sections, checked_sources),
        "checked_sources": checked_sources,
        "warnings": warnings,
        "generation_mode": generation_mode,
        "generation_model": generation_model,
        "grounded_beta": grounded_info,
    }


def _briefing_changed(old, new) -> bool:
    if not isinstance(old, dict):
        return True
    ignore = ("generated_at",)
    a = {k: v for k, v in old.items() if k not in ignore}
    b = {k: v for k, v in new.items() if k not in ignore}
    return a != b


def upsert_index_row(row: dict) -> None:
    index = load_json(INDEX_PATH, {"briefings": []})
    rows = [r for r in index.get("briefings") or []
            if isinstance(r, dict)
            and r.get("briefing_id") != row["briefing_id"]]
    rows.append(row)
    rows.sort(key=lambda r: (str(r.get("date") or ""),
                             str(r.get("cutoff_time") or "")), reverse=True)
    new = {"briefings": rows}
    if new != index:
        save_json(INDEX_PATH, new)


def complete_briefing(path: Path, briefing_id: str) -> dict | None:
    """Return a complete persisted report, including valid public status."""
    data = load_json(path, None)
    if not isinstance(data, dict):
        return None
    if (data.get("briefing_id") != briefing_id
            or data.get("status") not in ("published", "partial")
            or not isinstance(data.get("sections"), dict)
            or set(data["sections"]) != set(SECTIONS)
            or not all(isinstance(data["sections"][name], list)
                       for name in SECTIONS)
            or not isinstance(data.get("checked_sources"), list)
            or not isinstance(data.get("warnings"), list)
            or not all(key in data for key in (
                "date", "edition", "window_start", "window_end",
                "cutoff_time", "generated_at", "item_count"))):
        return None
    try:
        target_date = date.fromisoformat(str(data["date"]))
        edition = str(data["edition"])
        window = get_briefing_window(edition, target_date)
        if (window.briefing_id != briefing_id
                or data["window_start"] != window.window_start.isoformat()
                or data["window_end"] != window.window_end.isoformat()
                or data["cutoff_time"] != window.cutoff_time.isoformat()):
            return None
        generated_at = parse_iso(str(data["generated_at"]))
        if generated_at is None or generated_at.tzinfo is None:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    try:
        count = sum(len(data["sections"][name]) for name in SECTIONS)
        if int(data["item_count"]) != count:
            return None
    except (TypeError, ValueError):
        return None
    return data


def run_edition(edition: str, taipei_date: date, *,
               skip_existing: bool = False) -> int:
    now = now_utc()
    window = get_briefing_window(edition, taipei_date)
    existing = complete_briefing(
        BRIEFINGS_DIR / f"{window.briefing_id}.json", window.briefing_id)
    if existing and skip_existing:
        upsert_index_row({
            "briefing_id": window.briefing_id,
            "date": window.date.isoformat(),
            "edition": edition,
            "status": existing["status"],
            "cutoff_time": existing["cutoff_time"],
            "generated_at": existing["generated_at"],
            "item_count": existing["item_count"],
        })
        print(f"briefing: {window.briefing_id} already complete; skipped generation")
        return 0
    if now < window.window_end.astimezone(timezone.utc):
        raise RuntimeError(
            f"briefing window has not closed: {window.briefing_id} "
            f"ends {window.window_end.isoformat()}")
    warnings: list[str] = []

    checked_sources, source_warnings = checked_sources_snapshot()
    warnings.extend(source_warnings)

    event_index = load_event_index()
    prune_event_index(event_index, now)
    load_warnings: list[str] = []
    articles, load_warnings = load_published_articles()
    if _include_articles():
        warnings.extend(load_warnings)
        picked = select_items(articles, window, event_index, now, warnings)
        sections = arrange_sections(picked, warnings)
    else:
        # pure bulletin mode: sections are filled by the grounded sweep
        sections = {name: [] for name in SECTIONS}

    # BETA: owner-approved model-assisted search sweep (grounded.py).
    # Only Google-retrieved sources can be cited; any failure degrades to
    # the deterministic briefing with a warning.
    grounded_info = {"used": False, "items": 0}
    grounded_degraded = False
    try:
        import grounded

        if grounded.enabled():
            g_seen = grounded.prune_seen(
                event_index.get("grounded_seen"), now)
            existing_titles = [str(it.get("headline") or "")
                               for sec in sections.values() for it in sec]
            data, shim = grounded.call_grounded(window)
            if data is None:
                # reader-facing copy stays non-technical; details go to CI log
                print("briefing: grounded sweep skipped (no API key)")
                warnings.append("AI 搜尋補充暫時未啟用；本期仍依已查證新聞與來源查核結果彙整")
                grounded_degraded = True
            else:
                g_items, g_warnings = grounded.sanitize_items(
                    data, existing_titles, g_seen, now, window)
                warnings.extend(g_warnings)
                grounded_degraded = bool(g_warnings)
                # Public items require an actual SKYTICAL original article.
                # Link only an exact retrieved source URL to a published record;
                # never let model titles or typed URLs fabricate an internal link.
                source_articles = {url: article for article in articles
                                   for url in _canonical_urls(article)}
                linked = {it.get("article_id") for section in sections.values() for it in section}
                added = 0
                for name in SECTIONS:
                    for item in g_items.get(name) or []:
                        article = next((source_articles.get(norm_url(source["url"])) for source in item.get("sources") or []
                                        if source_articles.get(norm_url(source["url"]))), None)
                        if not article or article.get("id") in linked:
                            continue
                        source_time = article_source_time(article)
                        if not source_time or not window.contains(source_time) or not _eligible(article):
                            continue
                        target = classify_section(article)
                        if target not in SECTIONS:
                            continue
                        sections[target].append(_build_item(article, target, item["event_id"], "new", None, None))
                        linked.add(article["id"])
                        added += 1
                grounded_info = {"used": True,
                                 "provider": getattr(shim, "provider", "gemini"),
                                 "model": getattr(
                                     shim, "model", grounded.GROUNDED_MODEL),
                                 "items": added}
                event_index["grounded_seen"] = g_seen
                if shim is not None and not getattr(shim, "usage_recorded", False):
                    try:
                        import usage as usage_ledger

                        usage_ledger.record_providers([shim])
                    except Exception:
                        pass
    except Exception as exc:
        # reader-facing copy stays non-technical; details go to CI log
        print(f"briefing: grounded sweep failed "
              f"({type(exc).__name__}: {str(exc)[:300]})")
        warnings.append("AI 搜尋補充暫時不穩定；本期仍依已查證新聞與來源查核結果彙整，"
                        "系統將於下一期自動重試")
        grounded_degraded = True

    # partial = our own inputs were degraded, never "no events".
    partial = bool(load_warnings or source_warnings or grounded_degraded)
    sections = arrange_sections([(name, item) for name in SECTIONS for item in sections[name]], warnings)
    briefing = assemble_briefing(window, sections, checked_sources,
                                 warnings, now, partial, grounded_info)
    path = BRIEFINGS_DIR / f"{window.briefing_id}.json"
    old = load_json(path, None)
    if os.environ.get("BRIEFING_WRITER", "").strip().lower() in ("1", "true", "yes"):
        from briefing_writer import write_briefing
        write_briefing(briefing, articles, old)
    else:
        maybe_llm_intro(briefing, sections, warnings)
    if _briefing_changed(old, briefing):
        save_json(path, briefing)
        save_json(EVENT_INDEX_PATH, event_index)
        changed = "written"
    else:
        changed = "unchanged"

    upsert_index_row({
        "briefing_id": window.briefing_id,
        "date": window.date.isoformat(),
        "edition": edition,
        "status": briefing["status"],
        "cutoff_time": briefing["cutoff_time"],
        "generated_at": briefing["generated_at"],
        "item_count": briefing["item_count"],
    })
    print(f"briefing: {window.briefing_id} status={briefing['status']} "
          f"items={briefing['item_count']} mode={briefing['generation_mode']} "
          f"warnings={len(warnings)} ({changed})")
    return 0


def record_failure(edition: str, taipei_date: date, error: str) -> None:
    """A failed run never touches briefing files, and never downgrades an
    edition that already succeeded (a crashing re-run must not hide the
    previously published briefing)."""
    briefing_id = f"{taipei_date.isoformat()}-{edition}"
    for row in load_json(INDEX_PATH, {}).get("briefings") or []:
        if (isinstance(row, dict) and row.get("briefing_id") == briefing_id
                and row.get("status") in ("published", "partial")):
            print(f"briefing: {briefing_id} already succeeded earlier; "
                  f"failure not recorded over it")
            return
    upsert_index_row({
        "briefing_id": briefing_id,
        "date": taipei_date.isoformat(),
        "edition": edition,
        "status": "failed",
        "cutoff_time": None,
        "generated_at": now_utc().astimezone(TPE).isoformat(),
        "item_count": 0,
        "error": error[:300],
    })


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", choices=sorted(CRON_TO_EDITION.values()))
    parser.add_argument("--cron", help="GitHub Actions schedule string; "
                                       "mapped via CRON_TO_EDITION")
    parser.add_argument("--date", help="Taipei date YYYY-MM-DD "
                                       "(default: today in Asia/Taipei)")
    parser.add_argument("--skip-existing", action="store_true",
                        help="skip a complete persisted edition")
    args = parser.parse_args(argv)

    edition = args.edition
    if not edition and args.cron:
        edition = CRON_TO_EDITION.get(args.cron.strip())
        if not edition:
            print(f"briefing: unknown cron {args.cron!r}")
            return 1
    if not edition:
        print("briefing: --edition or --cron required")
        return 1

    if args.date:
        try:
            taipei_date = date.fromisoformat(args.date.strip())
        except ValueError:
            print(f"briefing: bad --date {args.date!r} (want YYYY-MM-DD)")
            return 1
    elif args.cron:
        taipei_date = scheduled_taipei_date(edition, now_utc())
    else:
        taipei_date = now_utc().astimezone(TPE).date()

    try:
        return run_edition(edition, taipei_date,
                           skip_existing=args.skip_existing)
    except Exception as exc:  # never nuke previous briefings on a crash
        traceback.print_exc()
        record_failure(edition, taipei_date, f"{type(exc).__name__}: {exc}")
        print(f"briefing: FAILED {taipei_date}-{edition}; previous "
              f"briefings left untouched")
        return 0


if __name__ == "__main__":
    sys.exit(main())
