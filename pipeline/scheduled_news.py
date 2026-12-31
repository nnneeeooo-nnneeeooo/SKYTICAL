"""Validate ChatGPT-authored articles without a model API or network access.

This checks the publication contract, not the truth of source claims. The
scheduled agent must read and verify original sources before writing a file.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
ID_RE = re.compile(r"a-[A-Za-z0-9._-]+\Z")
ARTICLE_CLOCKS = (
    "publishedUtc", "sortUtc", "sortDateOnly", "sourcePublishedUtc", "sourceDateOnly", "updatedUtc",
)
IMAGE_FIELDS = ("image", "images", "attachments", "sourceImageCandidates", "imageContext")


def _image_fields(row):
    items = row.get("roundupItems") or []
    return (
        *(row.get(key) for key in IMAGE_FIELDS),
        tuple(tuple(item.get(key) for key in IMAGE_FIELDS)
              for item in items if isinstance(item, dict)),
    )


def _article_copy(row):
    text_fields = ("title", "summary", "body")
    return (
        *(tuple((row.get(lang) or {}).get(key) or "" for key in text_fields)
          for lang in ("zh", "en")),
        row.get("primarySource"), row.get("sources") or [],
        [{key: value for key, value in item.items()
          if key not in IMAGE_FIELDS and key != "editorialImageLocked"}
         for item in row.get("roundupItems") or [] if isinstance(item, dict)],
    )


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return result


def validate_chronology(row, previous=None, *, manual=False, now=None):
    """Check new or modified date fields without rewriting the legacy archive."""
    now = now or datetime.now(timezone.utc)
    changed = {key for key in ARTICLE_CLOCKS
               if previous is None or row.get(key) != previous.get(key)}
    if previous is not None:
        check_time_changed = (
            (row.get("scheduledNews") or {}).get("checkedUtc")
            != (previous.get("scheduledNews") or {}).get("checkedUtc")
            or row.get("checkedUtc") != previous.get("checkedUtc")
        )
        same_copy = _article_copy(row) == _article_copy(previous)
        if same_copy and _image_fields(row) != _image_fields(previous):
            if changed or check_time_changed:
                raise ValueError("image-only edits must preserve article timestamps")
        if not same_copy and changed.intersection({"publishedUtc", "sortUtc", "sortDateOnly"}):
            raise ValueError("content updates must preserve first publication and sort time")
        if not changed:
            return
    if manual and previous is None and not row.get("sortUtc"):
        raise ValueError("new manual or scheduled articles require sortUtc")

    publication = timestamp(row.get("publishedUtc"))
    sort_time = timestamp(row["sortUtc"]) if row.get("sortUtc") else publication
    update = timestamp(row["updatedUtc"]) if row.get("updatedUtc") else publication
    source = timestamp(row["sourcePublishedUtc"]) if row.get("sourcePublishedUtc") else None
    if sort_time > publication:
        raise ValueError("sortUtc must be at or before publishedUtc")
    if update < publication:
        raise ValueError("updatedUtc must be at or after publishedUtc")
    if source and source > update:
        raise ValueError("sourcePublishedUtc must be at or before publication or update")
    if update > now + timedelta(minutes=5):
        raise ValueError("future publication or update time")
    if "sourceDateOnly" in row and (type(row["sourceDateOnly"]) is not bool or source is None):
        raise ValueError("sourceDateOnly requires a boolean and a source timestamp")
    if manual and source and "sourceDateOnly" not in row and (
            previous is None or "sourcePublishedUtc" in changed):
        raise ValueError("sourceDateOnly must record the source's time precision")
    if row.get("sourceDateOnly") and source.astimezone(timezone.utc).time() != datetime.min.time():
        raise ValueError("date-only sources use 00:00:00Z on the reported date")
    if "sortDateOnly" in row and (type(row["sortDateOnly"]) is not bool or not row.get("sortUtc")):
        raise ValueError("sortDateOnly requires a boolean and a sort timestamp")
    if row.get("sortDateOnly") and sort_time.astimezone(timezone.utc).time() != datetime.min.time():
        raise ValueError("date-only timeline entries use 00:00:00Z on the reported date")
    if manual and previous is None and row.get("sourceDateOnly") and sort_time == source:
        if row.get("sortDateOnly") is not True:
            raise ValueError("a date-only timeline entry must preserve sortDateOnly")


# Also used by hourly write. Keep this module stdlib-only: chronology CI
# checks it out without the rest of the pipeline or third-party packages.
_PLANNED = re.compile(
    r"\b(?:is set|plans?|expects?|is scheduled|is slated) to (?:launch|resume|start|begin|operate)"
    r"|\bwill (?:launch|resume|start|operate)|預計|預定|計畫復航", re.I)
_FLOWN = re.compile(
    r"\b(?:launched|resumed|took off|departed|has begun|began operating)\b"
    r"|已(?:經)?(?:起飛|首航|復航|開航|啟航)|正式(?:開航|復航)", re.I)
_ATTRIBUTION = re.compile(r"據報|媒體|報導|引述|轉述|據.{1,24}指出|\breport(?:s|ed|edly)?\b|according to|\bsays?\b", re.I)
_RANKING = re.compile(r"airlineratings|cirium", re.I)
_AD = re.compile(r"(?:\bAD|airworthiness directive|適航指令)\s*(?:no\.?\s*|編號\s*)?[:：#]?\s*(20\d\d[-‑–]\d\d[-‑–]\d\d)(?!\d)", re.I)


def directive_ids(text):
    return {key.replace("‑", "-").replace("–", "-") for key in _AD.findall(text)}


_SECONDARY_OUTLETS = {"simpleflying.com", "aerotime.aero", "aerospaceglobalnews.com", "reuters.com"}
_INCIDENT = re.compile(
    r"\b(?:airstrikes?|shot down|shoots? down|friendly fire|bomb threat)\b"
    r"|\b(?:declar(?:e[ds]?|ing) (?:an )?emergency|medical emergency|emergency (?:landing|diversion)|evacuated)\b"
    r"|誤擊|空襲|擊落|傷亡|受傷|炸彈|遭襲", re.I)
_ZH_SOURCE = re.compile(r"報導|報道|引述|指出|表示|通報|透露|宣布|稱|聲明|發言人|公告|據報|根據|證實|路透")
_EN_SOURCE = re.compile(
    r"\b(?:says?|said|saying|told|according to|statement|spokes\w+|claims?|claimed|confirmed|announced"
    r"|reports|reported that|reportedly|citing|cited|wrote|Reuters|Simple Flying|AeroTime|Aerospace Global News)\b", re.I)


def _secondary(url):
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    return next((domain for domain in _SECONDARY_OUTLETS
                 if host == domain or host.endswith("." + domain)), None)


def _unattributed_incident(row, urls, lead):
    # Search and alert readers may see only the title and summary. A single
    # secondary account should not appear as independent confirmation.
    if row.get("cat") != "safety" and not _INCIDENT.search(lead):
        return False
    hosts = {_secondary(url) for url in urls}
    if len(hosts) != 1 or None in hosts:
        return False
    for lang, pattern in (("zh", _ZH_SOURCE), ("en", _EN_SOURCE)):
        side = row.get(lang) or {}
        if not pattern.search(f"{side.get('title', '')} {side.get('summary', '')}"):
            return True
    return False


_RATE = re.compile(
    r"(?<![\d.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:(percentage\s+points?|個?百分點)|[%％]|per\s*cent\b)", re.I)
_AMOUNT = re.compile(
    r"(?:(?P<pre>US\$|USD|EUR|€|GBP|£|NT\$|TWD)\s*"
    r"(?P<en>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>million|billion|trillion|(?:mn?|bn?|k)(?![a-z])|萬|億)?"
    r"|(?<![\d.])(?P<zh>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>萬|億)?\s*(?P<post>美元|歐元|英鎊|新臺幣|新台幣))", re.I)
_CURRENCY = {"US$": "USD", "美元": "USD", "€": "EUR", "歐元": "EUR", "£": "GBP",
             "英鎊": "GBP", "NT$": "TWD", "新臺幣": "TWD", "新台幣": "TWD"}
_SCALE = {"萬": 10**4, "億": 10**8, "million": 10**6, "billion": 10**9,
          "trillion": 10**12, "k": 1000, "m": 10**6, "mn": 10**6, "b": 10**9, "bn": 10**9}


def _quantities(text):
    rates = {(Decimal(n.replace(",", "")), bool(points)) for n, points in _RATE.findall(text)}
    amounts = set()
    for hit in _AMOUNT.finditer(text):
        unit = (hit["pre"] or hit["post"]).upper()
        number = (hit["en"] or hit["zh"]).replace(",", "")
        scale = (hit["scale"] or hit["unit"] or "").lower()
        if len(number) <= 24:
            amounts.add((_CURRENCY.get(unit, unit), Decimal(number) * _SCALE.get(scale, 1)))
    return rates, amounts


def _rounded_amount(text, currency, value, evidence):
    """Allow same-currency decimal display rounding, never an FX conversion."""
    for hit in _AMOUNT.finditer(text):
        number = (hit["en"] or hit["zh"]).replace(",", "")
        scale = (hit["scale"] or hit["unit"] or "").lower()
        unit = (hit["pre"] or hit["post"]).upper()
        if ("." not in number or len(number) > 24 or scale not in _SCALE
                or _CURRENCY.get(unit, unit) != currency):
            continue
        factor = _SCALE[scale]
        display = Decimal(number)
        if display * factor != value or display < 1:
            continue
        precision = Decimal(1).scaleb(display.as_tuple().exponent)
        for code, amount in evidence:
            if code == currency and abs(amount - value) <= factor * precision / 2:
                if (amount / factor).quantize(precision, rounding=ROUND_HALF_UP) == display:
                    return True
    return False


def _quantity_problem(row, facts):
    # Compare each surface to its own current evidence, not to the union
    # of the story and its background. Scheduled notes may lack verbatim quotes.
    for field, binding in (("title", "headlineSupportedBy"), ("summary", "summarySupportedBy"),
                           ("flash", None)):
        block = row.get("flash") or {}
        values = [str((block.get(lang) if field == "flash" else
                       (row.get(lang) or {}).get(field)) or "") for lang in ("zh", "en")]
        if not any(re.search(r"\d", v) for v in values):
            continue
        refs = row.get(binding) if binding else None
        relevant = [f for f in facts if not refs or f.get("factId") in refs]
        rates, amounts = set(), set()
        for fact in relevant:
            quoted = str(fact.get("sourceQuote") or fact.get("claim") or "")
            r, m = _quantities(quoted)
            rates.update(r)
            amounts.update(m)
        for text in values:
            r, m = _quantities(text)
            missing = r - rates
            if ((Decimal(50), False) in missing
                    and re.search(r"\b(?:cut[s]?|reduc\w*|slashe[sd]|drop\w*|fell)\b|減少|削減|減班", text, re.I)
                    and any(re.search(r"\b(?:halves|halved|halving|cut in half)\b|減半",
                                      str(f.get("sourceQuote") or f.get("claim") or ""), re.I)
                            for f in relevant)):
                missing.discard((Decimal(50), False))
            if missing and (field == "title" or rates or any(f.get("sourceQuote") for f in relevant)):
                return "unsupported_percentage"
            # A bare dollar sign is ambiguous. Compare explicit currencies
            # only when the source provides an unambiguous amount as well.
            if amounts and any(not _rounded_amount(text, code, amount, amounts)
                               for code, amount in m - amounts):
                return "amount_mismatch"
    return None


def _lead_urls(row, facts, urls):
    """Only evidence bound to the lead can establish an independent source."""
    refs = set(row.get("headlineSupportedBy") or []) | set(row.get("summarySupportedBy") or [])
    selected = [f for f in facts if not refs or f.get("factId") in refs]
    bound = {f.get("sourceUrl") for f in selected if f.get("sourceUrl") in urls}
    if not bound:
        return urls
    # A matching wire passage on several domains is still a single account.
    # Collapse only verbatim, substantial evidence, never unrelated short facts.
    excerpts = {}
    for fact in selected:
        url = fact.get("sourceUrl")
        if url in bound:
            excerpt = " ".join(str(fact.get("sourceQuote") or "").casefold().split())
            excerpts.setdefault(url, set()).add(excerpt)
    if len(bound) > 1 and all(len(q) >= 60 for quotes in excerpts.values() for q in quotes):
        if all(quotes == next(iter(excerpts.values())) for quotes in excerpts.values()):
            for url in sorted(bound):
                if _secondary(url):
                    return [url]
    return sorted(bound)


def copy_problem(row, facts, urls):
    """Return an editorial reason, never excerpts. Compare like-for-like evidence."""
    zh, en = row.get("zh") or {}, row.get("en") or {}
    heads = [str(side.get("title") or "") for side in (zh, en)]
    lead = " ".join(heads + [str(side.get("summary") or "") for side in (zh, en)])
    body = " ".join(str(p) for side in (zh, en) for p in side.get("body") or [])
    copy = lead + " " + body
    facts = [f for f in facts if f.get("evidenceScope", "source") == "source"]
    urls = _lead_urls(row, facts, urls)
    for fact in facts:
        quote, claim = str(fact.get("sourceQuote") or ""), str(fact.get("claim") or "")
        if (_PLANNED.search(quote) and not re.search(r"subsequently|since then|later confirmed|其後證實", quote, re.I)
                and _FLOWN.search(claim) and not _PLANNED.search(claim)):
            return "scheduled_not_flown"
        if (re.search(r"warning|indication|alert|警示", quote, re.I)
                and not re.search(r"failure|failed|故障", quote, re.I)
                and re.search(r"confirmed failure|engine failed|確認故障|引擎失效", claim, re.I)):
            return "warning_not_failure"
    evidence = " ".join(str(f.get("sourceQuote") or f.get("claim") or "") for f in facts)
    if re.search(r"(?<!非)(?<!不是)座寬|加寬座位|(?<!not )seat width", copy, re.I):
        if (re.search(r"seat pitch|legroom|座距|腿部空間", copy + " " + evidence, re.I)
                and not re.search(r"seat width|inches wide|座寬", evidence, re.I)):
            return "pitch_not_width"
    permanent = re.search(r"(?<!非)(?<!不是)永久停航|(?<!not )permanently discontinue", copy, re.I)
    early_end = re.search(r"提前(?:停航|結束)", lead) and "不再提供服務" in body
    if (early_end or (permanent and re.search(r"seasonal|季節性", copy, re.I))):
        if not re.search(r"permanent|永久", evidence, re.I):
            return "seasonal_not_permanent"
    if (re.match(r"U\.?S\.? (?:airlines|carriers)\b", heads[1], re.I)
            and re.match(r"美國航空(?!業|公司|界|各)", heads[0])):
        return "industry_not_carrier"
    if row.get("cat") == "mil" and re.search(r"民(?:用航空|航)局.{0,35}(?:加班機|離島)", lead):
        return "civil_category"
    # The internal list of facts can be correct even when one public
    # rendering upgrades a warning or a scheduled service to a certainty.
    for field, binding in (("title", "headlineSupportedBy"), ("summary", "summarySupportedBy"),
                           ("flash", None)):
        refs = row.get(binding) if binding else None
        quotes = " ".join(str(f.get("sourceQuote") or "") for f in facts
                          if not refs or f.get("factId") in refs)
        if not quotes:
            continue
        for lang in ("zh", "en"):
            value = str(((row.get("flash") or {}).get(lang) if field == "flash"
                         else (row.get(lang) or {}).get(field)) or "")
            if (_PLANNED.search(quotes) and not _FLOWN.search(quotes)
                    and _FLOWN.search(value) and not _PLANNED.search(value)
                    and not re.search(r"尚未|未曾|has not|hasn.t|not yet", value, re.I)):
                return "scheduled_not_flown"
            if (re.search(r"warning|indication|alert|警示", quotes, re.I)
                    and not re.search(r"fail(?:ed|ure)|故障|失效", quotes, re.I)
                    and re.search(r"confirmed failure|engine failed|確認故障|引擎失效", value, re.I)
                    and not re.search(r"未確認|並非|未證實|no confirmed|unconfirmed|not confirmed", value, re.I)):
                return "warning_not_failure"
    reason = _quantity_problem(row, facts)
    if reason:
        return reason
    ranking = _RANKING.search(lead)
    if ranking and re.search(r"排名|榜首|評比|rankings?|safest|most punctual", lead, re.I):
        try:
            hosts = {(urlsplit(u).hostname or "").lower() for u in urls}
        except ValueError:
            return "attribute_ranking"
        brand = ranking[0].lower() + ".com"
        if not any(h == brand or h.endswith("." + brand) for h in hosts):
            if any(not _ATTRIBUTION.search(title) for title in heads):
                return "attribute_ranking"
    if _unattributed_incident(row, urls, lead):
        return "attribute_incident"
    return None


def validate_chronology_diff(base):
    def git(*args, check=True):
        result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
        if check and result.returncode:
            raise ValueError(result.stderr.strip())
        return result.stdout if result.returncode == 0 else ""

    directories = ("data/articles", "data/editorial-overrides")
    paths = set(git("diff", "--name-only", base, "--", *directories).splitlines())
    paths.update(git("ls-files", "--others", "--exclude-standard", "--", *directories).splitlines())

    def rows(content):
        data = json.loads(content) if content else {}
        if isinstance(data, dict):
            return {row["id"]: row for row in data.get("articles", [data])
                    if isinstance(row, dict) and isinstance(row.get("id"), str)}
        return {}

    count = 0
    for name in sorted(paths):
        path = ROOT / name
        if path.suffix != ".json" or not path.is_file():
            continue
        overriding = name.startswith("data/editorial-overrides/")
        previous = rows(git("show", f"{base}:{name}", check=False))
        for article_id, row in rows(path.read_text(encoding="utf-8")).items():
            original = previous.get(article_id)
            if overriding and original is None:
                matches = git("grep", "-lF", "-e", f'"{article_id}"', base,
                              "--", "data/articles", check=False)
                for location in matches.splitlines():
                    original = rows(git("show", location)).get(article_id)
                    if original:
                        break
            if original == row or row.get("archived") is True:
                continue
            manual = (path.name.startswith(("manual-", "scheduled-"))
                      or str(row.get("writer", "")).startswith(("manual:", "scheduled:"))
                      or "scheduledNews" in row)
            if original is None and not manual:
                continue
            try:
                validate_chronology(row, original, manual=manual)
                if (not overriding and row.get("scheduledNews") and
                        (not original or _article_copy(original) != _article_copy(row))):
                    validate_article(row)
                    reason = copy_problem(row, row["scheduledNews"]["facts"],
                                          [source["url"] for source in row["sources"]])
                    if reason:
                        raise ValueError(f"editorial check: {reason}")
            except ValueError as exc:
                raise ValueError(f"{name} ({article_id}): {exc}") from exc
            count += 1
    return count


def web_url(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None and parsed.port != 0
                and "\\" not in value and not re.search(r"[\s\x00-\x1f\x7f]", value)
                and parsed.hostname not in {"news.google.com", "www.google.com"})
    except ValueError:
        return False


def validate_article(row, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(row, dict):
        raise ValueError("article must be an object")
    if not ID_RE.fullmatch(str(row.get("id", ""))):
        raise ValueError("invalid article id")
    meta = row.get("scheduledNews")
    if not isinstance(meta, dict) or meta.get("version") != 1:
        raise ValueError("scheduledNews.version must be 1")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{5,159}", str(meta.get("eventKey", ""))):
        raise ValueError("invalid eventKey")
    checked = timestamp(meta.get("checkedUtc"))
    publication = timestamp(row.get("publishedUtc"))
    source_time = timestamp(row.get("sourcePublishedUtc"))
    # A follow-up keeps publishedUtc; its newer sources are bounded by updatedUtc.
    latest = publication
    if row.get("updatedUtc") is not None:
        latest = max(publication, timestamp(row["updatedUtc"]))
    if any(t > now + timedelta(minutes=5)
           for t in (checked, publication, source_time, latest)):
        raise ValueError("future timestamp")
    if source_time > latest or checked > latest + timedelta(minutes=5):
        raise ValueError("source/check time after publication or update")
    if row.get("cat") not in {"safety", "reg", "biz", "ops", "mil", "feature"}:
        raise ValueError("invalid category")
    if row.get("availableLanguages") != ["zh", "en"]:
        raise ValueError("both zh and en required")
    for lang in ("zh", "en"):
        side = row.get(lang)
        if not isinstance(side, dict):
            raise ValueError(f"missing {lang}")
        for key in ("title", "summary"):
            if not isinstance(side.get(key), str) or not side[key].strip():
                raise ValueError(f"missing {lang}.{key}")
        body = side.get("body")
        if (not isinstance(body, list) or len(body) < 2
                or any(not isinstance(p, str) or not p.strip() for p in body)):
            raise ValueError(f"invalid {lang}.body")
    models = row.get("writerModels")
    if (not isinstance(models, list) or not models
            or any(not isinstance(m, str) or not m.strip() for m in models)
            or row.get("writer") != "scheduled:" + models[0]):
        raise ValueError("explicit, consistent model attribution required")
    sources = row.get("sources")
    if (not isinstance(sources, list) or not sources
            or any(not isinstance(s, dict) or not s.get("name")
                   or not web_url(s.get("url")) for s in sources)):
        raise ValueError("original HTTPS sources required")
    if not row.get("primarySource"):
        raise ValueError("primarySource required")
    source_urls = {s["url"] for s in sources}
    facts = meta.get("facts")
    if (not isinstance(facts, list) or not facts
            or any(not isinstance(f, dict)
                   or not isinstance(f.get("claim"), str) or not f["claim"].strip()
                   or f.get("sourceUrl") not in source_urls for f in facts)):
        raise ValueError("source-bound fact notes required")


def validate_directory(directory, now=None):
    ids, events = {}, {}
    count = 0
    for path in sorted(Path(directory).glob("*.json")):
        scheduled = path.name.startswith("scheduled-")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            if scheduled:
                raise ValueError(f"{path.name}: invalid JSON")
            continue
        rows = payload.get("articles") if isinstance(payload, dict) else None
        if scheduled and (not isinstance(rows, list) or not rows):
            raise ValueError(f"{path.name}: nonempty articles array required")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                if scheduled:
                    raise ValueError(f"{path.name}: article must be an object")
                continue
            if row.get("archived") is True:
                continue
            is_scheduled = scheduled or "scheduledNews" in row
            article_id = row.get("id")
            if not isinstance(article_id, str):
                if is_scheduled:
                    validate_article(row, now)
                continue
            if article_id in ids and (is_scheduled or ids[article_id][1]):
                raise ValueError(f"duplicate article id: {article_id}")
            ids[article_id] = (path.name, is_scheduled)
            if is_scheduled:
                validate_article(row, now)
                event = row["scheduledNews"]["eventKey"]
                if event in events:
                    raise ValueError(f"duplicate scheduled event: {event}")
                events[event] = path.name
                count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--articles-dir", type=Path, default=ROOT / "data/articles")
    parser.add_argument("--chronology-base", help="validate changes from this Git ref")
    args = parser.parse_args()
    try:
        if args.chronology_base:
            count = validate_chronology_diff(args.chronology_base)
            print(f"news chronology: {count} changed articles validated")
            return
        count = validate_directory(args.articles_dir)
    except ValueError as exc:
        parser.exit(1, f"scheduled news validation failed: {exc}\n")
    print(f"scheduled news: {count} validated")


if __name__ == "__main__":
    main()
