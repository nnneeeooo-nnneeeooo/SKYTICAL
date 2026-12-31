"""Persistent, source-keyed news retry budgets across hourly runs.

No prompts, generated copy or exception text are persisted. Exhausted rows
are the failure register; a genuinely new source URL reopens a story.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from common import DATA_DIR, group_has_material, iso_minute, load_json, norm_url, parse_iso, save_json
from editorial_policy import news_policy

MAX_RETRIES_PER_RUN = 2
RETRY_HOURS = (2, 6, 24)
RETENTION_DAYS = 30


def source_urls(group):
    return sorted({norm_url(str(item["url"]))
                   for item in group.get("items", [])
                   if isinstance(item, dict) and not item.get("backgroundCompanion") and item.get("url")})


def evidence_digest(group):
    """Compare current material only, ignoring group IDs and feed ordering."""
    rows = sorted(tuple(str(item.get(k) or "").strip() for k in
                        ("url", "title", "summary", "fulltext", "publishedUtc", "source"))
                  for item in group.get("items", [])
                  if isinstance(item, dict) and not item.get("backgroundCompanion"))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def _discovery_items(group):
    fields = ("url", "title", "summary", "publishedUtc", "source", "sourceKey")
    return [{**{key: item.get(key) for key in fields},
             **({"dateInferred": True} if item.get("dateInferred") else {})}
            for item in group.get("items") or []
            if isinstance(item, dict) and not item.get("backgroundCompanion")]


def _same_discovery(group, row):
    before = {item.get("url"): item for item in row.get("items", [])}
    items = _discovery_items(group)
    return bool(items) and all(before.get(item["url"]) == item for item in items)


class RetryLedger:
    def __init__(self, now):
        self.now = now
        self.path = DATA_DIR / "news-retry.json"
        payload = load_json(self.path, {})
        rows = payload.get("stories", {}) if isinstance(payload, dict) else {}
        self.rows = {}
        self._keys_by_url = {}
        self._order = {}
        self._serial = 0
        for key, row in rows.items() if isinstance(rows, dict) else []:
            if (not isinstance(row, dict) or not isinstance(row.get("sourceUrls"), list)
                    or not all(isinstance(url, str) for url in row["sourceUrls"])):
                continue
            try:
                updated = parse_iso(str(row.get("updatedUtc")))
                for field in ("contentFailures", "serviceFailures"):
                    if not isinstance(row.get(field), int) or row[field] < 0:
                        raise ValueError("invalid failure counter")
                if row.get("nextRetryUtc"):
                    parse_iso(str(row["nextRetryUtc"]))
            except (ValueError, TypeError):
                continue
            if updated >= now - timedelta(days=RETENTION_DAYS):
                self._insert(key, row)

    def _insert(self, key, row):
        # A source can occur in several rows. Preserve insertion order as the
        # tie-breaker when a group spans equally severe retry histories.
        self.rows[key] = row
        self._order[key] = self._serial
        self._serial += 1
        for url in row["sourceUrls"]:
            self._keys_by_url.setdefault(url, set()).add(key)

    def _remove(self, key):
        row = self.rows.pop(key)
        del self._order[key]
        for url in set(row["sourceUrls"]):
            keys = self._keys_by_url[url]
            keys.remove(key)
            if not keys:
                del self._keys_by_url[url]

    def _matching_keys(self, urls):
        keys = {key for url in urls for key in self._keys_by_url.get(url, ())}
        return sorted(keys, key=self._order.__getitem__)

    def save(self):
        save_json(self.path, {"schemaVersion": 1, "stories": self.rows})

    def state(self, group):
        urls = set(source_urls(group))
        matches = [(key, self.rows[key]) for key in self._matching_keys(urls)]
        if not matches:
            return None, None
        # Joining previously separate groups cannot bypass either retry cap.
        key, row = max(matches, key=lambda entry: (
            entry[1].get("status") == "exhausted", entry[1]["contentFailures"]))
        known = set().union(*(set(r["sourceUrls"]) for _, r in matches))
        if urls - known:
            history = list(row.get("history") or [])[-4:]
            history.append({k: row.get(k) for k in (
                "status", "contentFailures", "serviceFailures", "updatedUtc")})
            row = {"sourceUrls": sorted(known | urls), "contentFailures": 0,
                   "serviceFailures": 0, "status": "ready", "history": history,
                   "updatedUtc": iso_minute(self.now), "nextRetryUtc": None}
            for old_key, _ in matches:
                self._remove(old_key)
            self._insert(key, row)
        return key, row

    def plan(self, groups, limit):
        fresh, retries, deferred = [], [], []
        retry_rows = {}
        for group in groups:
            _, row = self.state(group)
            if (row and (row.get("editorialHold") or {}).get("check")
                    and _same_discovery(group, row)):
                # A deterministic failure needs new evidence, not another paid attempt.
                # Protected revisions live only in the editor ledger. They
                # must not occupy a capped automatic discovery slot.
                if row["editorialHold"]["check"] != "protected_update":
                    deferred.append(group)
            elif row is None or not (row["contentFailures"] or row["serviceFailures"]):
                fresh.append(group)
            elif row.get("status") == "exhausted" or (
                    row.get("nextRetryUtc") and
                    parse_iso(row["nextRetryUtc"]) > self.now):
                deferred.append(group)
            else:
                retries.append(group)
                retry_rows[id(group)] = row
        # Reserve up to two slots for the oldest niche stories, including one
        # while regular discovery is busy. Keep the global old-retry cap.
        def policy(g):
            return news_policy(g)

        def oldest(g):
            items = g.get("items", [])
            return min((str(i.get("publishedUtc") or "") for i in items), default="")

        # Preserve evidence-rich candidates ahead of bare headlines. Use
        # the other retry slot to rotate feeds within the same urgency.
        def feed(g):
            first = (g.get("items") or [{}])[0]
            return first.get("sourceKey") or first.get("source")

        def retry_rank(g):
            row = retry_rows[id(g)]
            return (policy(g).priority != "urgent", not group_has_material(g),
                    row.get("failureClass") == "source_insufficient"
                    and row["serviceFailures"] > 1)

        retries.sort(key=retry_rank)
        if retries and feed(retries[0]):
            first = retries[0]
            for idx, g in enumerate(retries[1:], 1):
                if policy(g).priority != policy(first).priority:
                    continue
                if feed(g) and feed(g) != feed(first):
                    retries.insert(1, retries.pop(idx))
                    break
        candidates = fresh + retries
        retry_ids = {id(g) for g in retries}
        niche = sorted((g for g in candidates if policy(g).priority == "niche"), key=oldest)
        regular = [g for g in candidates if policy(g).priority != "niche"]
        regular.sort(key=lambda g: policy(g).priority != "urgent")
        # Urgent fresh events must not lose every slot to routine retries or
        # the niche reservation. Preserve cooldowns and the old-retry cap.
        urgent = [g for g in regular if policy(g).priority == "urgent"]
        chosen = []
        for group in urgent + retries:
            if (len(chosen) >= limit or any(group is g for g in chosen)
                    or (id(group) in retry_ids and sum(
                        id(g) in retry_ids for g in chosen) >= MAX_RETRIES_PER_RUN)):
                continue
            chosen.append(group)
        if (niche and len(chosen) < limit
                and (id(niche[0]) not in retry_ids or sum(
                    id(g) in retry_ids for g in chosen) < MAX_RETRIES_PER_RUN)
                and not any(policy(g).priority == "niche" for g in chosen)):
            chosen.append(niche[0])
        for group in regular + niche:
            if (any(group is g for g in chosen) or len(chosen) >= limit
                    or (id(group) in retry_ids
                        and sum(id(g) in retry_ids for g in chosen) >= MAX_RETRIES_PER_RUN)
                    or (policy(group).priority == "niche"
                        and sum(policy(g).priority == "niche" for g in chosen) >= 2)):
                continue
            chosen.append(group)
        # Service a niche slot early enough to survive the run's wall clock.
        selected = {id(g) for g in chosen}
        high = [g for g in regular if id(g) in selected]
        low = [g for g in niche if id(g) in selected]
        urgent = [g for g in high if policy(g).priority == "urgent"]
        high = [g for g in high if policy(g).priority != "urgent"]
        chosen = urgent + high[:2] + low[:1] + high[2:] + low[1:]
        selected_ids = {id(g) for g in chosen}
        # Discovery fills its visible queue from this list. Never put
        # cooling stories in front of due work that missed the retry cap.
        overflow = [g for g in candidates if id(g) not in selected_ids]
        return chosen, overflow + deferred

    def exhausted(self, group):
        _, row = self.state(group)
        return bool(row and row.get("status") == "exhausted")

    def failure(self, group, *, content, transport=False, protected=False):
        key, row = self.state(group)
        urls = source_urls(group)
        if not urls:
            return  # a title alone is not a stable retry identity
        if row is None:
            key = hashlib.sha256(urls[0].encode()).hexdigest()[:24]
            row = {"sourceUrls": urls, "contentFailures": 0,
                   "serviceFailures": 0, "history": []}
        row["sourceUrls"] = sorted(set(row["sourceUrls"]) | set(urls))
        row.pop("editorialHold", None)
        if protected:
            # An editorial lock is not a failed attempt. Keep prior counts,
            # including any exhausted budget, and never spend another try.
            row.update(updatedUtc=iso_minute(self.now), failureClass="editorial_protected",
                       status=row.get("status") if row.get("status") == "exhausted" else "waiting",
                       nextRetryUtc=None)
            if key not in self.rows:
                self._insert(key, row)
            return
        field = "contentFailures" if content else "serviceFailures"
        row[field] += 1
        row["updatedUtc"] = iso_minute(self.now)
        row["failureClass"] = "content_validation" if content else "provider_failure"
        row["status"] = "exhausted" if row["contentFailures"] > len(RETRY_HOURS) else "waiting"
        row["nextRetryUtc"] = (None if row["status"] == "exhausted" else
            iso_minute(self.now + timedelta(hours=RETRY_HOURS[min(row[field] - 1, 2)])))
        if transport and row["status"] == "waiting":
            row["nextRetryUtc"] = iso_minute(self.now + timedelta(hours=1))
            row["failureClass"] = "transport"
            row["items"] = _discovery_items(group)
        row["title"] = str((group.get("items") or [{}])[0].get("title") or "")[:300]
        if key not in self.rows:
            self._insert(key, row)
        else:
            # Joining two known sources can extend a row without reopening it.
            for url in urls:
                self._keys_by_url[url].add(key)

    def hold_for_editor(self, group, status, *, existing=False, protected=False):
        """Share only source metadata with the scheduled prepublication editor."""
        self.failure(group, content=status == "issues", transport=status == "unavailable",
                     protected=protected)
        _, row = self.state(group)
        if row is not None and row["status"] == "waiting":
            row["items"] = _discovery_items(group)
            row["editorialHold"] = {
                "groupId": str(group.get("id") or "")[:160],
                "reason": status,
                "groupKind": group.get("groupKind") or "event",
                "revision": bool(existing),
            }

    def hold_quality(self, group, check, *, existing=False, article_id=None):
        """Keep the source in the editor queue; no draft, feedback or model retry."""
        self.hold_for_editor(group, "issues", existing=existing, protected=check == "protected_update")
        _, row = self.state(group)
        if row and row.get("editorialHold"):
            row["editorialHold"]["check"] = check
            if article_id:
                row["editorialHold"]["articleId"] = article_id

    def unchanged_evidence(self, group):
        _, row = self.state(group)
        if not row or row.get("failureClass") != "source_insufficient":
            return False
        try:
            until = parse_iso(row["recheckDraftUtc"])
        except (KeyError, TypeError, ValueError, AttributeError):
            return False
        return self.now < until and row.get("evidenceDigest") == evidence_digest(group)

    def insufficient(self, group, *, deferred=False):
        """Missing evidence gets backoff, never terminal content exhaustion."""
        self.failure(group, content=False)
        key, row = self.state(group)
        if row is not None:
            if not deferred:
                row["evidenceDigest"] = evidence_digest(group)
                row["recheckDraftUtc"] = iso_minute(self.now + timedelta(hours=24))
            row["failureClass"] = "source_insufficient"
            row["status"] = "waiting"
            row["nextRetryUtc"] = iso_minute(self.now + timedelta(hours=6))
            # RSS feeds roll over. Keep original discovery metadata so the
            # next dedupe pass can rediscover an unseen retry without its feed.
            row["items"] = _discovery_items(group)

    def complete(self, group):
        urls = set(source_urls(group))
        for key in self._matching_keys(urls):
            self._remove(key)
