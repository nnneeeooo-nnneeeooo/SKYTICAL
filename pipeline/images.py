"""images.py — attach a real, matching photo to published articles.

Runs after write.py. Official airline/airport photos and captioned publisher
photos from cited sources are checked before provisional Commons fallbacks.
Source lookups have a separate bounded budget and retry failures after
six hours within the same seven-day freshness window.
For each remaining recent article without an image it tries,
in order:

  1. An event photo attached to a supported official source release.
     Taiwan CAA attachments are tied to the exact cited news item and are
     labelled as event photos.
  2. planespotters.net public photos API (no key) by aircraft
     registration found in the article — a photo of the SAME airframe
     (kind "airframe_photo"). Free with photographer credit + backlink,
     which the site renders under the image.
  3. Wikimedia Commons API (no key) with a conservative query built only
     from entities the article actually verified (airline + aircraft
     type, else airport, airline or agency). Only freely-licensed results
     (CC*/public domain) with required title tokens are accepted. Generic
     airline fallbacks additionally reject cabin/interior titles; generic
     airline/agency fallbacks also need a recent documented capture year.

The photo is embedded by URL from the origin service (no files are
committed); a match is stored on the article JSON and cached in
data/images.json. No confident match -> the article simply keeps no
image. Any network failure is logged and skipped: this stage may never
fail the pipeline, never calls a model, and never requires an API key.
Existing automatic images are revalidated inside the same seven-day article
window.  A stale or semantically unsafe match is removed before a replacement
is attempted; the neutral site fallback is preferable to a misleading photo.
"""
from __future__ import annotations

import re
import sys
from datetime import timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from admin_page import editorial_article
from image_requests import fetch, lookup_session
from common import (  # noqa: E402
    ARTICLES_DIR,
    DATA_DIR,
    USER_AGENT,
    load_json,
    now_utc,
    parse_iso,
    save_json,
)
from image_policy import (  # noqa: E402
    BAD_AIRCRAFT_TITLE_RE,
    BAD_AIRLINE_INTERIOR_RE,
    BAD_AIRPORT_TITLE_RE,
    article_is_airport_operations,
    article_context_text,
    article_headline_text,
    article_is_incident,
    article_lead_text,
    image_provenance,
)
from requests.exceptions import RequestException
from source_images import (PARSER_VERSION as SOURCE_IMAGE_PARSER_VERSION,
                           can_upgrade, lookup_source_photo, source_cache_key, supported_source)
from image_selection import (rejection_reason, prepare_image, enforce_recent,
                             event_focus, image_key, stock_usage, MAX_STOCK_REUSE)

ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = DATA_DIR / "images.json"
TIMEOUT = (10, 30)
HEADERS = {"User-Agent": USER_AGENT}

# Politeness caps per run; scale within a bounded range when due no-image
# articles accumulate, then back off negative matches while they remain fresh.
BASE_LOOKUPS_PER_RUN = 12
MAX_LOOKUPS_PER_RUN = 36
LOOKUP_BACKLOG_DIVISOR = 3
FAST_RETRY_ATTEMPTS = 3
RETRY_AFTER_HOURS = 6
LONG_RETRY_AFTER_HOURS = 24
MAX_ARTICLE_AGE_DAYS = 7  # scan only the user-facing seven-day news window
GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS = 10
GENERIC_ORG_MAX_PHOTO_AGE_YEARS = 10
MAX_PROFILE_MODEL_QUERIES = 2


def _retry_after_hours(attempts: int) -> int:
    """Use short initial retries, then a daily retry until the article ages out."""
    return (RETRY_AFTER_HOURS if attempts <= FAST_RETRY_ATTEMPTS
            else LONG_RETRY_AFTER_HOURS)

PLANESPOTTERS_URL = "https://api.planespotters.net/pub/photos/reg/{reg}"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"

_FREE_LICENSE_RE = re.compile(r"\b(cc[ -]|cc0|public domain|pd-)", re.I)
_DOCUMENTED_LICENSE = re.compile(
    r"https?://creativecommons\.org/(?:licenses/by(?:-sa)?/[1-4]\.0|publicdomain/zero/1\.0)"
    r"(?:/deed(?:\.[a-zA-Z-]+)?)?/?")
# never attach maps, logos, seals etc. as a news photo
_BAD_TITLE_RE = re.compile(
    r"map|logo|diagram|schematic|seal|icon|flag|emblem|coat of arms|"
    r"chart|plan\b|mairie|municipal|town hall|city hall|residential|"
    r"\bhouse\b|\bmemorial\b|statue",
    re.I)
# A generic airline story should show the carrier's aircraft exterior, not a
# cabin product. Stories with an explicit aircraft type may still use an
# interior image when the article is specifically about that cabin product.
# Kept as a module-level alias for existing tests and callers.
_BAD_AIRLINE_INTERIOR_RE = BAD_AIRLINE_INTERIOR_RE
_BAD_AIRLINE_IMAGE_RE = re.compile(
    rf"(?:{_BAD_AIRLINE_INTERIOR_RE.pattern})|"
    rf"(?:{BAD_AIRCRAFT_TITLE_RE.pattern})|"
    r"\b(?:landing gear|refueling pod|warning system|wingtip|close[- ]?up|"
    r"antenna|air deflector|drogue|loading ramp|cargo door|ceiling|tail bottom)\b",
    re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_CAA_ATTACHMENT_RE = re.compile(
    r'<a\b(?=[^>]*\bclass=["\'][^"\']*download-filebase)'
    r'(?=[^>]*\bhref=["\'](?P<href>[^"\']+))'
    r'(?=[^>]*\btitle=["\'](?P<title>[^"\']+\.(?:jpe?g|png))["\'])'
    r'[^>]*>', re.I)
_CAA_HOSTS = {"caa.gov.tw", "www.caa.gov.tw"}
# Registrations, kept deliberately conservative to avoid false hits in
# prose (e.g. plain "N95" is NOT matched): TW B-#####, US N-regs with a
# letter suffix or 4-5 digits, JA####, and common hyphenated prefixes.
_REG_RE = re.compile(
    r"\b(B-\d{4,5}|N\d{2,4}[A-Z]{1,2}|N\d{4,5}|JA\d{3,4}[A-Z]?"
    r"|(?:HL|VH|HS|9S|9V|9M|D|F|G|PH|EI|OE|VT|A6|A7|TC)-[A-Z]{3,4})\b")
_ENTITY_REG_RE = re.compile(
    r"^(?:B-\d{4,5}|N\d{2,5}[A-Z]{0,2}|JA\d{3,4}[A-Z]?|"
    r"[A-Z0-9]{1,2}-[A-Z0-9]{3,5})$", re.I)

# Location wording -> Taiwan airport photo query. Articles about island
# routes say 澎湖/金門/馬祖, never the airport's registry name, so the
# config-name match below rarely fires on its own.
_AIRPORT_ALIASES = (
    ("桃園機場", "Taoyuan International Airport", ("Taoyuan",), "桃園國際機場"),
    ("桃園國際機場", "Taoyuan International Airport", ("Taoyuan",), "桃園國際機場"),
    ("松山機場", "Taipei Songshan Airport", ("Songshan",), "臺北松山機場"),
    ("小港機場", "Kaohsiung International Airport", ("Kaohsiung",), "高雄國際機場"),
    ("高雄國際機場", "Kaohsiung International Airport", ("Kaohsiung",), "高雄國際機場"),
    ("澎湖", "Magong Airport Penghu", ("Magong",), "澎湖馬公機場"),
    ("馬公", "Magong Airport Penghu", ("Magong",), "澎湖馬公機場"),
    ("金門", "Kinmen Airport", ("Kinmen",), "金門機場"),
    ("馬祖", "Matsu Nangan Airport", ("Nangan", "Matsu"), "馬祖南竿機場"),
    ("南竿", "Matsu Nangan Airport", ("Nangan", "Matsu"), "馬祖南竿機場"),
    ("北竿", "Matsu Beigan Airport", ("Beigan", "Matsu"), "馬祖北竿機場"),
    ("花蓮機場", "Hualien Airport", ("Hualien",), "花蓮機場"),
    ("臺東機場", "Taitung Airport", ("Taitung",), "臺東機場"),
    ("台東機場", "Taitung Airport", ("Taitung",), "臺東機場"),
)

# Official-agency fallback: a story about a regulator with no aircraft/
# airport entity gets an honest agency file photo. ASCII keys match on
# word boundaries; CJK keys as substrings.
_ORG_QUERIES = (
    ("faa", "Federal Aviation Administration headquarters",
     ("Federal Aviation",), "美國聯邦航空總署（FAA）總部"),
    ("ntsb", "National Transportation Safety Board",
     ("NTSB", "National Transportation Safety"), "美國國家運輸安全委員會（NTSB）"),
    ("icao", "International Civil Aviation Organization headquarters",
     ("ICAO", "International Civil Aviation"), "國際民航組織（ICAO）總部"),
    ("iata", "International Air Transport Association",
     ("IATA",), "國際航空運輸協會（IATA）"),
    ("easa", "European Union Aviation Safety Agency",
     ("EASA",), "歐盟航空安全局（EASA）"),
    ("eurocontrol", "Eurocontrol headquarters", ("Eurocontrol",),
     "歐洲空管組織（Eurocontrol）總部"),
    ("民用航空局", "交通部民用航空局", ("民用航空局", "Civil Aeronautics"),
     "交通部民用航空局"),
)

# Only explicit commercial subjects, not passing mentions of a manufacturer.
_COMPANY_NAMES = ("Airbus", "Boeing", "Embraer", "Bombardier", "GE Aerospace",
                  "Chapman Freeborn", "Lockheed Martin", "Rolls-Royce")
_CARRIER_ALIASES = {
    "Ryanair": ("瑞安航空",),
    "UPS Airlines": ("UPS",),
    "All Nippon Airways": ("ANA", "全日空"),
}

_airlines = [
    a for a in (load_json(ROOT / "config" / "airline_icao_codes.json", {})
                .get("airlines") or [])
    if isinstance(a, dict) and a.get("airline_name_en")
]
_types = {
    str(k): str(v)
    for k, v in (load_json(ROOT / "config" / "aircraft_types.json", {})
                 .get("types") or {}).items()
}
_tw_airports = [
    a for a in (load_json(ROOT / "config" / "tw_civil_airports.json", {})
                .get("airports") or [])
    if isinstance(a, dict)
]
_visual_profile_rows = [
    row
    for row in (load_json(ROOT / "config" / "airline_visual_profiles.json", {})
                .get("profiles") or [])
    if isinstance(row, dict) and row.get("airline")
]
_visual_profiles = {
    str(name).strip().casefold(): row
    for row in _visual_profile_rows
    for name in [row.get("airline"), *(row.get("aliases") or [])]
    if str(name or "").strip()
}

_CARGO_VISUAL_RE = re.compile(
    r"貨機|貨運|航空貨運|全貨機|客改貨|\bcargo\b|\bfreight(?:er)?\b", re.I)
_REGIONAL_VISUAL_RE = re.compile(
    r"國內線|區域航線|短程航線|離島航線|\bdomestic\b|\bregional\b|\bshort[- ]haul\b",
    re.I,
)


def _article_text(article: dict) -> str:
    parts = []
    for lang in ("zh", "en"):
        block = article.get(lang) or {}
        parts.append(str(block.get("title") or ""))
        parts.append(str(block.get("summary") or ""))
        parts.extend(str(p) for p in block.get("body") or [])
    for fact in article.get("facts") or []:
        if isinstance(fact, dict):
            parts.append(str(fact.get("claim") or ""))
            parts.append(str(fact.get("sourceQuote") or ""))
    ents = article.get("entities") or {}
    if isinstance(ents, dict):
        for group in ents.values():
            if isinstance(group, list):
                parts.extend(str(v) for v in group if v)
    return " ".join(parts)


def airline_visual_profile(airline: str | None) -> dict | None:
    """Return a verified profile; absence must never be filled by guessing."""
    return _visual_profiles.get(str(airline or "").casefold())


def airline_visual_role(article: dict) -> str:
    """Classify only broad roles that are safe for a generic airline photo."""
    lead = f"{article_headline_text(article)} {article_lead_text(article)}"
    if _CARGO_VISUAL_RE.search(lead):
        return "cargo"
    if _REGIONAL_VISUAL_RE.search(lead):
        return "regional"
    return "flagship"


def preferred_airline_models(article: dict, airline: str | None) -> list[str]:
    """Verified representative models for an airline-only story.

    Exact article-named models bypass this function.  A cargo story with no
    verified cargo profile deliberately returns no passenger substitute.
    """
    profile = airline_visual_profile(airline)
    if not profile:
        return []
    role = airline_visual_role(article)
    values = profile.get(role) or (
        [] if role == "cargo" else profile.get("flagship"))
    return [str(value).strip() for value in values or [] if str(value).strip()]


def profiled_airline_stock_reason(article: dict, airline: str,
                                  evidence_text: str) -> str | None:
    """Reject a generic stock photo outside the airline's verified role."""
    if find_aircraft_type(article):
        return None
    profile = airline_visual_profile(airline)
    if not profile:
        return None
    from image_selection import model_matches
    role = airline_visual_role(article)
    allowed = preferred_airline_models(article, airline)
    if role == "cargo" and not allowed:
        return "airline-cargo-profile-unavailable"
    if any(model_matches(str(model), evidence_text)
           for model in profile.get("excluded_generic") or []):
        return "nonrepresentative-airline-stock"
    if allowed and not any(model_matches(model, evidence_text)
                           for model in allowed):
        return "airline-role-mismatch"
    return None


def find_registration(article: dict) -> str | None:
    lead = article_lead_text(article)
    entities = article.get("entities") or {}
    registrations = (entities.get("registration_numbers")
                     if isinstance(entities, dict) else []) or []
    for value in registrations:
        candidate = str(value or "").strip().upper()
        if (_ENTITY_REG_RE.fullmatch(candidate)
                and re.search(
                    rf"(?<![A-Z0-9]){re.escape(candidate)}(?![A-Z0-9])",
                    lead, re.I)):
            return candidate
    match = _REG_RE.search(lead)
    return match.group(1) if match else None


def _is_airline_operator(name: object) -> bool:
    """Exclude military, manufacturer and agency names from operator entities."""
    value = str(name or "").strip()
    if not value or re.search(r"\bair\s+force\b|空軍|海軍|陸軍|航空自衛隊", value, re.I):
        return False
    if value in _CARRIER_ALIASES:
        return True
    if re.search(r"\bair(?:lines?|ways)?\b|\baviation\b|航空", value, re.I):
        return True
    if airline_visual_profile(value):
        return True
    return any(value.casefold() in {
        str(airline.get("airline_name_en") or "").casefold(),
        str(airline.get("airline_name_zh_tw") or "").casefold(),
    } for airline in _airlines)


def article_airlines(article: dict) -> list:
    """Use the same verified carriers in primary and secondary image gates."""
    entities = article.get("entities") or {}
    if not isinstance(entities, dict):
        return []
    return entities.get("airlines") or [
        name for name in entities.get("operators") or []
        if _is_airline_operator(name)]


def find_airline(article: dict) -> str | None:
    """Return the article's primary airline, never a background mention.

    ``entities.airlines`` is normally relevance-ordered, but some source
    drafts put a comparison carrier first.  A carrier named first in the
    headline wins; entity order is the tie-breaker.  Unknown but verified
    airline entities are retained instead of falling back to a coincidental
    dictionary match elsewhere in the article. Scheduled drafts may instead
    use ``entities.operators``; military and non-airline operators are excluded.
    """
    entity_airlines = article_airlines(article)

    def canonical(entity) -> str:
        raw = str(entity or "").strip()
        raw_low = raw.casefold()
        for name, aliases in _CARRIER_ALIASES.items():
            if raw in aliases:
                return name
        for airline in _airlines:
            en = str(airline.get("airline_name_en") or "").strip()
            zh = str(airline.get("airline_name_zh_tw") or "").strip()
            if (raw_low in {en.casefold(), zh.casefold()}
                    or (len(raw) >= 2 and raw_low in zh.casefold())):
                return en or zh or raw
        profile = airline_visual_profile(raw)
        if profile:
            return str(profile.get("airline") or raw)
        return raw

    def aliases(name: str) -> list[str]:
        return _airline_aliases(name)

    headline_parts = []
    for lang in ("zh", "en"):
        block = article.get(lang) or {}
        headline_parts.append(str(block.get("title") or ""))
    headline = " ".join(headline_parts)
    summary_parts = []
    for lang in ("zh", "en"):
        block = article.get(lang) or {}
        summary_parts.append(str(block.get("summary") or ""))
    summary = " ".join(summary_parts)

    ranked = []
    for index, entity in enumerate(entity_airlines):
        name = canonical(entity)
        if not name:
            continue
        positions = [
            position for value in aliases(name)
            for text, rank in ((headline, 0), (summary, 1))
            if (position := text.casefold().find(value.casefold())) >= 0
        ]
        if positions:
            # Headline order is the strongest signal, then summary order.
            title_positions = [
                headline.casefold().find(value.casefold())
                for value in aliases(name)
                if headline.casefold().find(value.casefold()) >= 0
            ]
            if title_positions:
                ranked.append((0, min(title_positions), index, name))
                continue
            summary_positions = [
                summary.casefold().find(value.casefold())
                for value in aliases(name)
                if summary.casefold().find(value.casefold()) >= 0
            ]
            ranked.append((1, min(summary_positions), index, name))
    if ranked:
        if min(ranked)[0] > 0 and find_aircraft_type({"en": {"title": headline}}):
            return None
        return min(ranked)[3]

    # No verified entity: only inspect the headline and summary.  Searching
    # the full body is how comparison carriers became false primary matches.
    for text in (headline, summary):
        ranked = []
        text_low = text.casefold()
        if match := re.search(r"\bRyanair\b|瑞安航空", text, re.I):
            ranked.append((match.start(), -7, 0, "Ryanair"))
        for index, airline in enumerate(_airlines):
            names = [str(airline.get(key) or "").strip()
                     for key in ("airline_name_en", "airline_name_zh_tw")]
            zh = names[1]
            if zh == "日本航空" and "日本航空自衛隊" in text:
                names.remove(zh)
            if zh in {"星宇航空", "長榮航空", "立榮航空", "華信航空"}:
                names.append(zh[:-2])
            positions = [
                text_low.find(name.casefold())
                for name in names if name and text_low.find(name.casefold()) >= 0
            ]
            if positions:
                ranked.append((min(positions), -len(names[0]), -index,
                               names[0] or names[1]))
        if ranked:
            return min(ranked)[3]
    return None


def _aircraft_types_in_text(text: str, models=()) -> list[str]:
    """Return distinct aircraft types in textual order, preserving variants."""
    candidates = []
    for hit in re.finditer(r"(?<![A-Za-z0-9])(?:C-390|KC-130H|DA42(?:NG)?)(?![A-Za-z0-9])", text, re.I):
        candidates.append((hit.start(), -len(hit.group()), hit.group().upper()))
    # Skip impossible ASCII literals before scanning the text for word
    # boundaries. Python re.I also matches four non-ASCII letters against
    # [a-z]; leave those texts and all non-ASCII models to the original regex.
    lowered = None if any(ch in text for ch in "İıſK") else text.lower()
    for value in list(models) + list(_types.values()) + list(_types):
        value = str(value or "").strip()
        needle = value.lower()
        if not needle or needle in {"aircraft", "airplane", "unknown"}:
            continue
        if lowered is not None and value.isascii() and needle not in lowered:
            continue
        hit = re.search(
            rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", text, re.I)
        if hit:
            candidates.append((hit.start(), -len(value), _types.get(value, value)))
    # Preserve the entire suffix (including MAX numbers and neo/XLR).
    for hit in re.finditer(
            r"(?<![A-Za-z0-9])(?:A\d{3}(?:-\d{3,4}|neo|ceo|XLR)?|"
            r"7\d7(?:-\d{1,3}(?:ER|F)?|\s+MAX(?:\s+\d{1,2})?)?)"
            r"(?![A-Za-z0-9])", text, re.I):
        value = hit.group()
        candidates.append((
            hit.start(), -len(value),
            ("Airbus " if value.upper().startswith("A") else "Boeing ") + value))
    found = []
    seen = set()
    for _, _, value in sorted(candidates):
        key = str(value).casefold()
        if key not in seen:
            seen.add(key)
            found.append(value)
    return found


def article_aircraft_models(article: dict) -> list[str]:
    """Read both aircraft entity fields used by published articles."""
    entities = article.get("entities") or {}
    return list(entities.get("aircraft_models") or []) + list(entities.get("aircraft") or [])


def headline_aircraft_types(article: dict) -> list[str]:
    """Return only aircraft types explicitly present in either headline."""
    models = article_aircraft_models(article)
    return _aircraft_types_in_text(article_headline_text(article), models)


def find_aircraft_type(article: dict) -> str | None:
    """Title before summary; longest model at the same position wins."""
    models = article_aircraft_models(article)
    for text in (article_headline_text(article), article_context_text(article)):
        candidates = _aircraft_types_in_text(text, models)
        if candidates:
            return candidates[0]
    # A route announcement may name its equipment only in the body. Use that
    # evidence only when it identifies one unambiguous model, never background
    # comparisons or a roundup's unrelated aircraft.
    if article.get("articleFormat") != "roundup":
        body = " ".join(str(p) for lang in ("zh", "en")
                        for p in (article.get(lang) or {}).get("body", []))
        candidates = _aircraft_types_in_text(body, models)
        canonical = {re.sub(r"^(?:Airbus|Boeing)\s+", "", c, flags=re.I).casefold()
                     for c in candidates}
        if len(canonical) == 1:
            return candidates[0]
    return None


def find_airport(article: dict):
    """Choose a named headline airport before a summary/background airport."""
    from image_selection import phrase
    from airport_codes import resolve_airport
    candidates = []
    for marker, query, tokens, subject in _AIRPORT_ALIASES:
        candidates.append(([marker], query, list(tokens), subject))
    for ap in _tw_airports:
        name = str(ap.get("name_en") or "")
        if name:
            candidates.append(([name, ap.get("name_zh", "")], name,
                               [name.split()[0]], ap.get("name_zh") or name))
    generic = {"airport", "international", "intl", "terminal", "airfield"}
    for value in (article.get("entities") or {}).get("airports") or []:
        name = str(value or "").strip()
        aliases = [name]
        code = re.fullmatch(r"([A-Z]{3})(?: Airport|機場)?", name)
        row = resolve_airport(code[1] if code else name)
        if code and row and row.get("name"):
            name = row["name"]
        words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]+", name)
        tokens = [w for w in words if len(w) >= 4 and w.casefold() not in generic][:3]
        if not tokens and not re.search(r"[一-鿿]", name):
            continue
        if row:
            aliases.extend([row.get("name", ""), row.get("code", "")])
        # Distinctive name tokens help locate translated/shortened headlines;
        # the image itself still needs the entire token set or registry match.
        aliases.extend(tokens)
        candidates.append((aliases, name, tokens or [name], name))
    for text in (article_headline_text(article), article_context_text(article)):
        ranked = []
        for index, (aliases, query, tokens, subject) in enumerate(candidates):
            positions = [text.casefold().find(a.casefold()) for a in aliases if a and phrase(a, text)]
            if positions:
                ranked.append((min(positions), index, query, tokens, subject))
        if ranked:
            _, _, query, tokens, subject = min(ranked)
            return query, tokens, subject
    return None


def find_org(article: dict):
    """(commons_query, required_title_tokens, subject_zh) for an agency."""
    text = article_context_text(article)
    low = text.casefold()
    headline = article_headline_text(article)
    if re.search(r"\b(?:buyback|shares?|earnings|headquarters|profits?|factory|plant|awards?)\b"
                 r"|股票回購|總部|財報|獲獎|工廠", headline, re.I):
        for name in _COMPANY_NAMES:
            if re.search(rf"\b{re.escape(name)}\b", headline, re.I):
                return f"{name} headquarters", [name], f"{name} 總部"
    for marker, query, tokens, subject in _ORG_QUERIES:
        if re.search(r"[一-鿿]", marker):
            hit = marker in text
        else:
            hit = re.search(rf"\b{re.escape(marker)}\b", low) is not None
        if hit:
            return query, list(tokens), subject
    return None


def _strip_html(value: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", unescape(value))).strip()


def _commons_photo_year(metadata: dict) -> int | None:
    """Return the documented capture year, never the later upload year."""
    value = _strip_html(str(
        (metadata.get("DateTimeOriginal") or {}).get("value") or ""))
    match = re.search(r"\b((?:19|20)\d{2})\b", value)
    return int(match.group(1)) if match else None


def _article_year(article: dict) -> int:
    try:
        return parse_iso(str(article.get("publishedUtc"))).year
    except (TypeError, ValueError):
        return now_utc().year


def _normalized_phrase(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _image_named_airlines(image: dict) -> list[str]:
    """Return configured carrier names found in image provenance."""
    provenance = _normalized_phrase(image_provenance(image))
    found = []
    for airline in _airlines:
        en = str(airline.get("airline_name_en") or "").strip()
        zh = str(airline.get("airline_name_zh_tw") or "").strip()
        aliases = [_normalized_phrase(value) for value in (en, zh) if value]
        if any(alias and alias in provenance for alias in aliases):
            found.append(en or zh)
    return found


def _airline_aliases(name: str) -> list[str]:
    normalized = name.casefold()
    values = [name, *_CARRIER_ALIASES.get(name, ())]
    canonical_name = name
    for airline in _airlines:
        en = str(airline.get("airline_name_en") or "").strip()
        zh = str(airline.get("airline_name_zh_tw") or "").strip()
        if normalized in {en.casefold(), zh.casefold()}:
            canonical_name = en or zh
            values.extend((
                en, zh,
                zh[:-2] if zh in {"星宇航空", "長榮航空", "立榮航空", "華信航空"}
                else "",
            ))
            break
    profile = airline_visual_profile(canonical_name)
    if profile:
        values.extend([profile.get("airline"), *(profile.get("aliases") or [])])
    if name.endswith(" Express"):
        values.append(name.removesuffix(" Express"))
    aliases = []
    seen = set()
    for value in values:
        value = str(value or "").strip()
        if value and value.casefold() not in seen:
            seen.add(value.casefold())
            aliases.append(value)
    return aliases


def _secondary_image_airline_allowed(article: dict,
                                     named_airlines: list[str]) -> bool:
    """Allow a secondary carrier only for explicit multi-carrier headlines."""
    entity_values = article_airlines(article)
    if not entity_values:
        return False
    headline = article_headline_text(article).casefold()
    context = article_context_text(article)
    weather_multi = re.search(
        r"typhoon|storm|weather|颱風|天氣|豪雨|航班調整|班機調整|"
        r"取消航班|航班取消",
        context,
        re.I,
    ) is not None
    for name in named_airlines:
        aliases = _airline_aliases(name)
        mentioned_in_headline = any(
            alias and alias.casefold() in headline for alias in aliases)
        if mentioned_in_headline or weather_multi:
            # Only permit the secondary image if the carrier is itself one of
            # the verified entities, not merely a dictionary match.
            for entity in entity_values:
                entity_low = str(entity or "").casefold()
                if any(
                        alias and (alias.casefold() == entity_low
                                   or entity_low in alias.casefold()
                                   or alias.casefold() in entity_low)
                        for alias in aliases):
                    return True
    return False


def existing_image_matches(article: dict, image) -> bool:
    """Shared source-evidence gate for new, cached and rendered images."""
    return rejection_reason(article, image) is None


# ── providers ────────────────────────────────────────────────────────────────

def lookup_official_source_photo(article: dict) -> dict | None:
    """Return an event photo attached to a supported official source."""
    for source in article.get("sources") or []:
        if not isinstance(source, dict):
            continue
        source_url = str(source.get("url") or "")
        try:
            if urlsplit(source_url).hostname not in _CAA_HOSTS:
                continue
        except ValueError:
            continue
        resp = requests.get(source_url, headers=HEADERS, timeout=TIMEOUT)
        if resp.status_code != 200:
            continue
        if getattr(resp, "url", source_url).rstrip("/") != source_url.rstrip("/"):
            continue
        match = _CAA_ATTACHMENT_RE.search(str(resp.text or ""))
        if not match:
            continue
        title = _strip_html(unescape(match.group("title")))
        return {
            "url": urljoin(source_url, unescape(match.group("href"))),
            "link": source_url,
            "credit": "交通部民用航空局",
            "license": None,
            "provider": "交通部民用航空局",
            "kind": "event_photo",
            "matched": str(article.get("id") or title),
            "subject": title.rsplit(".", 1)[0],
            "sourceCaption": title.rsplit(".", 1)[0],
            "photoYear": _article_year(article),
        }
    return None

def lookup_planespotters(reg: str, *, article=None) -> dict | None:
    """Photo of the exact airframe by registration; None when unavailable."""
    resp = requests.get(PLANESPOTTERS_URL.format(reg=reg),
                        headers=HEADERS, timeout=TIMEOUT)
    if resp.status_code != 200:
        return None
    photos = (resp.json() or {}).get("photos") or []
    for photo in photos:
        thumb = ((photo.get("thumbnail_large") or photo.get("thumbnail"))
                 or {}).get("src")
        link = photo.get("link")
        if not thumb or not link:
            continue
        description = " ".join(str(photo.get(key) or "").strip()
                               for key in ("airline", "aircraft", "reg"))
        description = " ".join(description.split())
        candidate = {
            "url": str(thumb),
            "link": str(link),
            "credit": str(photo.get("photographer") or "").strip() or None,
            "license": None,  # per-photographer; the backlink is the record
            "provider": "Planespotters.net",
            "kind": "airframe_photo",
            "matched": reg,
            "subject": description or f"註冊號 {reg}",
            "description": description,
        }
        if article is None or existing_image_matches(article, candidate):
            return candidate
    return None


def lookup_commons(query: str, require_tokens: list[str],
                   subject: str | None = None,
                   require_all: bool = False,
                   min_year: int | None = None,
                   prefer_recent: bool = False, prefer_landscape: bool = False,
                   required_model: str | None = None,
                   reject_title_re=None, article=None, usage=None,
                   all_matches=False, require_documented_aircraft=False,
                   require_documented_license=False, required_title_re=None,
                   diagnostics=None):
    """First freely-licensed Commons bitmap matching the query.

    require_tokens: title tokens used to reject unrelated search results.
    When require_all is true, every token must appear; airline-and-aircraft
    queries use this stricter mode so matching only ``A350`` can never attach
    another carrier's aircraft.
    """
    resp = fetch(requests.get, COMMONS_API, headers=HEADERS, timeout=TIMEOUT,
                        params={
                            "action": "query", "format": "json",
                            "generator": "search", "gsrnamespace": 6,
                            "gsrlimit": 20,
                            "gsrsearch": f"filetype:bitmap {query}",
                            "prop": "imageinfo",
                            "iiprop": "url|size|extmetadata",
                            "iiurlwidth": 1280,
                        })
    if resp.status_code != 200:
        if diagnostics is not None:
            diagnostics.append(f"commons:http-{resp.status_code}")
        return None
    payload = resp.json() or {}
    pages = (payload.get("query") or {}).get("pages") or {}
    if diagnostics is not None and not pages:
        error = payload.get("error") or {}
        diagnostics.append(f"commons:api-error:{error.get('code', 'unknown')}" if error else "commons:empty")
    tokens = [t.casefold() for t in require_tokens if t]
    candidates = []
    for page in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        title = str(page.get("title") or "")
        if _BAD_TITLE_RE.search(title):
            continue
        if reject_title_re is not None and reject_title_re.search(title):
            continue
        if required_title_re is not None and not required_title_re.search(title):
            continue
        from image_selection import phrase
        token_hits = [phrase(t, title) for t in tokens]
        if tokens and (not all(token_hits) if require_all
                       else not any(token_hits)):
            continue
        if required_model:
            from image_selection import model_matches
            if not model_matches(required_model, title):
                continue
        for info in page.get("imageinfo") or []:
            meta = info.get("extmetadata") or {}
            license_name = _strip_html(
                str((meta.get("LicenseShortName") or {}).get("value") or ""))
            if not _FREE_LICENSE_RE.search(license_name) or re.search(r"\b(?:NC|ND)\b", license_name, re.I):
                if diagnostics is not None:
                    diagnostics.append("commons:license")
                continue
            photo_year = _commons_photo_year(meta)
            if min_year is not None and (
                    photo_year is None or photo_year < min_year):
                continue
            thumb = info.get("thumburl") or info.get("url")
            if not thumb:
                continue
            artist = _strip_html(
                str((meta.get("Artist") or {}).get("value") or ""))[:80]
            license_url = str((meta.get("LicenseUrl") or {}).get("value") or "")
            if require_documented_aircraft and not _aircraft_types_in_text(title):
                continue
            documented = require_documented_aircraft or require_documented_license
            if documented and (
                    not artist
                    or urlsplit(str(thumb)).hostname not in {
                        "upload.wikimedia.org", "thumb.wikimedia.org"}
                    or urlsplit(str(info.get("descriptionurl") or
                                    info.get("descriptionshorturl") or "")).hostname
                    != "commons.wikimedia.org"
                    or not _DOCUMENTED_LICENSE.fullmatch(license_url)):
                if diagnostics is not None:
                    diagnostics.append("commons:missing-attribution")
                continue
            candidate = {
                "url": str(thumb),
                "link": str(info.get("descriptionshorturl")
                            or info.get("descriptionurl") or thumb),
                "credit": artist or None,
                "license": license_name or None,
                "provider": "Wikimedia Commons",
                "kind": "file_photo",
                "matched": query,
                "subject": subject or None,
                "description": title.removeprefix("File:").rsplit(".", 1)[0].replace("_", " "),
                "photoYear": photo_year,
            }
            if _DOCUMENTED_LICENSE.fullmatch(license_url):
                candidate["licenseUrl"] = license_url
            if article is not None:
                reason = rejection_reason(article, candidate)
                if reason:
                    if diagnostics is not None:
                        diagnostics.append(f"commons:{reason}")
                    continue
            count = (usage or {}).get(image_key(candidate), 0)
            if count >= MAX_STOCK_REUSE:
                if diagnostics is not None:
                    diagnostics.append("commons:stock-reuse-limit")
                continue
            if not all_matches and not prefer_recent and not prefer_landscape and not usage:
                return candidate
            try:
                width = int(info.get("width") or 0)
                height = int(info.get("height") or 0)
                ratio = width / height if height else 0
            except (TypeError, ValueError, ZeroDivisionError):
                width, ratio = 0, 0
            landscape = int(1.25 <= ratio <= 2.5) if prefer_landscape else 0
            resolution = min(width, 4000) if prefer_landscape else 0
            candidates.append((-count, landscape, resolution,
                               photo_year or 0 if prefer_recent else 0,
                               -int(page.get("index", 99)), candidate))
    if pages and not candidates and diagnostics is not None:
        diagnostics.append("commons:all-filtered")
    if all_matches:
        return [row[-1] for row in sorted(candidates, key=lambda row: row[:-1], reverse=True)]
    return max(candidates, key=lambda row: row[:-1])[-1] if candidates else None


def lookup_commons_airline_exterior(article, airline, *, usage=None, all_matches=False):
    title_name = airline.replace('"', " ").strip()
    if not title_name:
        return [] if all_matches else None
    return lookup_commons(
        f'intitle:"{title_name}"', [airline], subject=airline,
        min_year=_article_year(article)-GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
        prefer_recent=True, prefer_landscape=True,
        reject_title_re=_BAD_AIRLINE_IMAGE_RE, article=article, usage=usage,
        all_matches=all_matches, require_documented_aircraft=True)


def _search_commons_category(subject):
    try:
        response = fetch(requests.get, COMMONS_API, headers=HEADERS, timeout=TIMEOUT,
                                params={"action": "query", "format": "json",
                                        "list": "search", "srnamespace": 14,
                                        "srlimit": 1, "srsearch": subject})
        if response.status_code == 200:
            results = ((response.json() or {}).get("query") or {}).get("search") or []
            if results:
                title = str(results[0].get("title") or "")
                if title.startswith("Category:"):
                    return title.removeprefix("Category:").replace('"', " ").strip()
    except (RequestException, ValueError):
        return None
    return None


def prefer_airport(article, airport, model):
    if not airport or not article_is_airport_operations(article):
        return False
    # A runway mentioned in the narrative is not the subject of a flight incident.
    return not (model and (article_is_incident(article) or
                           re.search(r"\bflight\s+\d+|航班.{0,8}\d+|\d+便",
                                     article_headline_text(article), re.I)))


def commons_stock_candidates(article, *, usage=None, include_text=False, diagnostics=None):
    """Find category candidates; category membership is not subject evidence."""
    if article.get("cat") == "mil" or article.get("articleFormat") == "roundup":
        return
    airline = find_airline(article)
    model = find_aircraft_type(article)
    airport = find_airport(article)
    registration = find_registration(article)
    headline = article_headline_text(article)
    from image_selection import phrase
    carrier_in_headline = airline and any(phrase(alias, headline)
                                          for alias in _airline_aliases(airline))
    if re.search(
            r"\b(?:appoints?|hires?|names?|chief executive|CEO|passenger data|exposed data|"
            r"lawsuit|elevator|headquarters|forest conservation|cadet intake|"
            r"\d+-length|\d+-sized)\b|任命|執行長|個資|電梯",
            headline, re.I):
        return
    options = {}
    airport_story = prefer_airport(article, airport, model)
    if airport_story:
        subject, tokens, label = airport
        options.update(
            reject_title_re=BAD_AIRPORT_TITLE_RE,
            required_title_re=re.compile(r"\b(?:terminal|runway|aerial|taxiway|control tower)\b", re.I))
    elif model:
        carrier_route = carrier_in_headline and re.search(
            r"\b(?:routes?|flights?|resumes? service|launches? service)\b|航線|航班|開航|復航",
            headline, re.I)
        if not registration and (
                len(re.sub(r"[^a-z0-9]", "", model.casefold())) < 4
                or not (headline_aircraft_types(article) or carrier_route)):
            return
        subject, tokens, label = model, [airline] if airline else [], model
        options.update(
            required_model=model, reject_title_re=_BAD_AIRLINE_IMAGE_RE,
            required_title_re=re.compile(
                r"\b(?:aircraft|airliner|airbus|boeing|beechcraft|bombardier|cessna|"
                r"embraer|gulfstream|piper|de havilland|atr|comac|dassault|pilatus|"
                r"lockheed|JASDF|ROKAF)\b|"
                + _REG_RE.pattern, re.I))
    elif airline and airline_visual_role(article) != "cargo":
        if not carrier_in_headline:
            return
        subject, tokens, label = airline, [airline], airline
        options.update(
            min_year=_article_year(article) - GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
            require_documented_aircraft=True, reject_title_re=_BAD_AIRLINE_IMAGE_RE)
    elif registration:
        subject, tokens, label = registration, [], registration
        options.update(require_documented_aircraft=True, reject_title_re=BAD_AIRCRAFT_TITLE_RE)
    else:
        org = find_org({"en": {"title": headline}})
        if not org:
            return
        facility, tokens, label = org
        subject = facility.removesuffix(" headquarters")
        options.update(
            min_year=_article_year(article) - GENERIC_ORG_MAX_PHOTO_AGE_YEARS,
            required_title_re=re.compile(r"headquarters?|entrance|總部", re.I))
    category = subject.replace('"', " ").strip()
    queries = [f'deepcat:"{category}"'] if subject != registration else []
    if include_text and (model or airport_story or not airline):
        queries.insert(0, f'intitle:"{category}"')
    if registration:
        queries = list(dict.fromkeys([f'intitle:"{registration}"', *queries]))
        tokens = [*tokens, registration]
    def search(query):
        if airline and model and not airport_story:
            carrier = airline.replace('"', " ").strip()
            query = f'{query} intitle:"{carrier}"'
        yield from lookup_commons(
            query, tokens, subject=label, require_all=True, prefer_recent=True,
            prefer_landscape=True, article=article, usage=usage, all_matches=True,
            require_documented_license=True, diagnostics=diagnostics, **options) or []

    found = False
    for query in queries:
        for candidate in search(query):
            found = True
            yield candidate
    if not found and category and subject != registration:
        resolved = _search_commons_category(category)
        if resolved and resolved.casefold() != category.casefold():
            yield from search(f'deepcat:"{resolved}"')


def lookup_commons_category(article, *, usage=None, include_text=False, diagnostics=None):
    return next(commons_stock_candidates(article, usage=usage, include_text=include_text,
                                         diagnostics=diagnostics), None)


def aircraft_query(article, airline, model):
    headline = article_headline_text(article)
    if not airline and re.search(r"JASDF|航空自衛隊", headline, re.I):
        return f"JASDF {model}"
    if not airline and model == "C-390" and re.search(r"South Korea|南韓|韓國", headline, re.I):
        return f"ROKAF {model}"
    return f"{airline} {model}" if airline else f"{model} aircraft"


def alternate_aircraft_query(airline, model):
    """Use subtype spellings in Commons filenames, without relaxing verification."""
    short = re.sub(r"^(?:Boeing|Airbus|Diamond)\s+", "", model, flags=re.I)
    term = {"A320ceo": "A320-232", "A321neo": "A321-272N",
            "737-7": "737 MAX 7", "737 MAX 7": "737-7"}.get(short, short)
    carrier = {"All Nippon Airways": "ANA", "FedEx Express": "FedEx"}.get(airline, airline)
    return f'{carrier} {term}'


def approved_stock_bank(directory):
    """Index reviewed Commons file photos, not event photos or editorial labels."""
    found = {}
    for path in sorted(directory.glob("*.json"), reverse=True):
        for raw in (load_json(path, {}) or {}).get("articles") or []:
            article = editorial_article(raw, directory.parent)
            if article.get("archived"):
                continue
            for image in [article.get("image"), *(article.get("images") or [])]:
                if not (isinstance(image, dict) and image.get("curated") is True
                        and image.get("provider") == "Wikimedia Commons"
                        and image.get("kind") == "file_photo"
                        and str(image.get("credit") or "").strip()
                        and re.fullmatch(r"CC (?:BY(?:-SA)? [1-4]\.0|0)|CC0", image.get("license") or "", re.I)
                        and _DOCUMENTED_LICENSE.fullmatch(image.get("licenseUrl") or "")
                        and re.match(r"https://commons\.wikimedia\.org/wiki/", image.get("link") or "")
                        and re.match(r"https://(?:upload|thumb)\.wikimedia\.org/wikipedia/commons/",
                                     image.get("url") or "")):
                    continue
                terms = image["license"].casefold().removeprefix("cc ").replace(" ", "/")
                expected = "publicdomain/zero/1.0" if terms in {"0", "cc0"} else "licenses/" + terms
                if not urlsplit(image["licenseUrl"]).path.startswith("/" + expected):
                    continue
                key = image_key(image)
                filename = key.split("/")[-1].replace("_", " ")
                if (key in found or not re.search(r"\.jpe?g$", filename, re.I)
                        or _BAD_TITLE_RE.search(filename) or _BAD_AIRLINE_IMAGE_RE.search(filename)
                        or not _aircraft_types_in_text(filename)):
                    continue
                # A previous caption or curated flag must never certify a new use.
                candidate = {k: image[k] for k in ("url", "link", "provider", "credit", "license",
                                                    "licenseUrl", "kind", "photoYear") if k in image}
                found[key] = dict(candidate, description=filename.rsplit(".", 1)[0],
                                  matched="archive:commons")
    return list(found.values())


def find_bank_photo(article, airline, bank, usage):
    from image_selection import phrase
    aliases = _airline_aliases(airline)
    if not any(phrase(alias, article_headline_text(article)) for alias in aliases):
        return None
    for image in bank:
        if (not any(phrase(alias, image["description"]) for alias in aliases)
                or (usage or {}).get(image_key(image), 0) >= MAX_STOCK_REUSE):
            continue
        try:
            if not _article_year(article) - 10 <= int(image.get("photoYear")) <= _article_year(article):
                continue
        except (ValueError, TypeError):
            continue
        if existing_image_matches(article, image):
            return dict(image, subject=f"資料照：{image['description']}",
                        subjectEn=f"File photo: {image['description']}")
    return None


def resolve_image(article: dict, *, usage=None, diagnostics=None, attempts=0, bank=(),
                  source_checked=False) -> dict | None:
    """Try independently failing providers; never relax subject constraints."""
    if article.get("articleFormat") == "roundup" or article.get("editorialImageLocked"):
        return None
    def attempt(fn, *args, **kwargs):
        label = getattr(fn, "__name__", "provider")
        try:
            photo = fn(*args, **kwargs)
            if not photo:
                if diagnostics is not None:
                    diagnostics.append(f"{label}:no-result")
                return None
            reason = rejection_reason(article, photo)
            if not reason:
                if photo.get("kind") == "file_photo" and (usage or {}).get(image_key(photo), 0) >= MAX_STOCK_REUSE:
                    if diagnostics is not None:
                        diagnostics.append(f"{label}:stock-reuse-limit")
                    return None
                return photo
            if diagnostics is not None:
                diagnostics.append(f"{label}:{reason}")
        except (RequestException, OSError, ValueError, TypeError, KeyError) as exc:
            if diagnostics is not None:
                diagnostics.append(
                    f"{label}:lookup-error:{type(exc).__name__}")
            print(f"images: {label}: {type(exc).__name__}")
        return None
    # Batch callers check the same sources under a separate retry budget.
    if not source_checked and can_upgrade(article) and source_cache_key(article):
        photo = attempt(lookup_source_photo, article)
        if photo:
            return photo
    photo = attempt(lookup_official_source_photo, article)
    if photo:
        return photo
    if event_focus(article):
        if diagnostics is not None:
            diagnostics.append("event:no-verified-photo")
        return None
    reg = find_registration(article)
    if reg:
        # Validate once in ``attempt`` so the precise reason is retained.
        photo = attempt(lookup_planespotters, reg)
        if photo:
            return photo
    airline, actype, airport = find_airline(article), find_aircraft_type(article), find_airport(article)
    org = None
    airport_story = prefer_airport(article, airport, actype)
    if attempts and airline and bank and not airport_story:
        photo = find_bank_photo(article, airline, bank, usage)
        if photo:
            return photo

    def commons(query, tokens, **kwargs):
        return attempt(lookup_commons, query, tokens, article=article, usage=usage,
                       diagnostics=diagnostics, **kwargs)
    photo = None
    if airport_story:
        query, tokens, subject = airport
        photo = commons(query, tokens, subject=subject, require_all=True, reject_title_re=BAD_AIRPORT_TITLE_RE)
    elif actype:
        query = aircraft_query(article, airline, actype)
        # The shared model gate handles manufacturer subtypes (A350-941 is
        # within A350-900); an exact phrase prefilter would discard them first.
        photo = commons(query, [airline] if airline else [],
                        subject=query.removesuffix(" aircraft"), require_all=True,
                        prefer_landscape=True,
                        reject_title_re=BAD_AIRCRAFT_TITLE_RE if airline else _BAD_AIRLINE_IMAGE_RE)
        if not photo and airline:
            alternate = alternate_aircraft_query(airline, actype)
            if alternate != query:
                photo = commons(alternate, [], subject=query, required_model=actype,
                                require_documented_license=True, prefer_landscape=True,
                                reject_title_re=BAD_AIRCRAFT_TITLE_RE)
    elif airline:
        profile = airline_visual_profile(airline)
        role = airline_visual_role(article)
        preferred = preferred_airline_models(article, airline)
        for representative in preferred[:MAX_PROFILE_MODEL_QUERIES]:
            photo = commons(
                f"{airline} {representative}", [airline],
                subject=f"{airline} {representative}", require_all=True,
                required_model=representative,
                min_year=_article_year(article)-GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
                prefer_recent=True, prefer_landscape=True,
                reject_title_re=_BAD_AIRLINE_IMAGE_RE)
            if photo:
                break
        # Unprofiled cargo carriers still receive a cargo-specific query.  A
        # profiled passenger airline with no verified cargo fleet fails closed.
        if not preferred and (role != "cargo" or not profile):
            generic_query = (f"{airline} cargo aircraft"
                             if role == "cargo"
                             else f"{airline} aircraft exterior")
            photo = commons(
                generic_query, [airline], subject=airline,
                min_year=_article_year(article)-GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
                prefer_recent=True, prefer_landscape=True,
                reject_title_re=_BAD_AIRLINE_IMAGE_RE)
            if not photo and role != "cargo":
                photo = attempt(lookup_commons_airline_exterior, article, airline, usage=usage)
    else:
        org = find_org(article)
        if org:
            query, tokens, subject = org
            photo = commons(query, tokens, subject=subject,
                            min_year=_article_year(article)-GENERIC_ORG_MAX_PHOTO_AGE_YEARS,
                            prefer_recent=True)
    if photo:
        return photo
    if not attempts and airline and bank and not airport_story:
        photo = find_bank_photo(article, airline, bank, usage)
        if photo:
            return photo
    if airline or actype or airport_story or reg or org:
        photo = attempt(lookup_commons_category, article, usage=usage,
                        include_text=bool(attempts % 2 or (actype and not airline)),
                        diagnostics=diagnostics)
        if photo:
            return photo
    elif diagnostics is not None:
        diagnostics.append("commons:no-search-subject")
    # Vetted topic candidates are subject to the identical evidence/reuse gate.
    from image_fallbacks import topic_image
    return attempt(topic_image, article, allow_airport_lookup=False)


# ── batch update ─────────────────────────────────────────────────────────────

def _recent_batches(articles_dir=None):
    """Only originals that can actually reach the site are writable here."""
    directory = articles_dir or ARTICLES_DIR
    cutoff = now_utc() - timedelta(days=MAX_ARTICLE_AGE_DAYS)
    for path in sorted(directory.glob("*.json"), reverse=True):
        batch = load_json(path, None)
        if not isinstance(batch, dict):
            continue
        articles = []
        for a in batch.get("articles") or []:
            if not isinstance(a, dict) or a.get("archived") is True:
                continue
            try:
                if parse_iso(str(a.get("publishedUtc"))) < cutoff:
                    continue
            except (ValueError, TypeError):
                continue
            # build.collect_articles replaces the entire row, including all
            # roundup slots. Never mutate the shadowed row or the editor's copy.
            if editorial_article(a, directory.parent) is a:
                articles.append(a)
        if articles:
            yield path, batch, articles


def _lookup_budget(articles, entries, now) -> int:
    """Scale lookups with due no-image backlog without becoming unbounded."""
    due = 0
    for article in articles:
        if (article.get("articleFormat") == "roundup" or article.get("image")
                or article.get("editorialImageLocked")):
            continue
        entry = entries.get(str(article.get("id") or "")) or {}
        try:
            if (entry.get("status") == "none" and entry.get("next_retry_utc")
                    and parse_iso(entry["next_retry_utc"]) > now):
                continue
        except (TypeError, ValueError):
            pass
        due += 1
    base = min(BASE_LOOKUPS_PER_RUN, MAX_LOOKUPS_PER_RUN)
    demand = (due + LOOKUP_BACKLOG_DIVISOR - 1) // LOOKUP_BACKLOG_DIVISOR
    return min(MAX_LOOKUPS_PER_RUN, max(base, demand))


def main(*, recent=None) -> int:
    if not ARTICLES_DIR.is_dir():
        print("images: no articles yet")
        return 0
    if recent is None:
        enforce_recent()
        recent = list(_recent_batches())
    else:
        enforce_recent(batches=recent)
    from roundup_images import expand_batches
    recent_batches = [(p, b, adapter.articles, adapter)
                      for p, b, adapter in expand_batches(recent)]
    usage = stock_usage([a for _, _, aa, _ in recent_batches for a in aa])
    cache = load_json(CACHE_PATH, {})
    entries = cache.get("articles")
    if not isinstance(entries, dict):
        entries = {}
    source_entries = cache.get("sources") or {}
    cache = {"articles": entries, "sources": source_entries}
    now = now_utc()
    cutoff = now - timedelta(days=MAX_ARTICLE_AGE_DAYS)
    lookup_budget = _lookup_budget(
        [a for _, _, aa, _ in recent_batches for a in aa], entries, now)
    lookups = source_lookups = filled = replaced = 0
    bank = captions = None

    for path, batch, articles, adapter in recent_batches:
        changed = False
        before = [image_key(a["image"]) if a.get("image") else None for a in articles]
        for article in articles:
            if article.get("editorialImageLocked") is True:
                continue
            art_id = str(article.get("id") or "")
            if not art_id:
                continue
            try:
                if parse_iso(str(article.get("publishedUtc"))) < cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            if article.get("articleFormat") == "roundup":
                if article.pop("image", None) is not None:
                    changed = True
                entries.pop(art_id, None)
                continue
            rejection_reasons = []
            # Exact-source caption recovery outranks Commons, but a caption
            # still has to identify this article's primary visual subject.
            for candidate in (article.get("sourceImageCandidates") or []) if can_upgrade(article) else []:
                bound = dict(article, sources=candidate.get("sources") or [])
                if captions is None:
                    captions = load_json(DATA_DIR / "image-captions.json", {}).get("images", {})
                source_image = prepare_image(bound, candidate.get("url"), captions)
                reason = rejection_reason(bound, candidate.get("url"), captions)
                if reason:
                    rejection_reasons.append(f"source-candidate:{reason}")
                if (source_image and not reason
                        and usage[image_key(source_image)] < MAX_STOCK_REUSE):
                    if source_image != article.get("image"):
                        article["image"] = source_image
                        article.pop("imageSelection", None)
                        usage[image_key(source_image)] += 1
                        changed = True
                    break
            # A stock fallback is provisional: RSS often omits the publisher's
            # body photo. Check the exact cited page before keeping that fallback.
            source_key = source_cache_key(article) if can_upgrade(article) else None
            if source_key:
                source_entry = source_entries.get(source_key) or {}
                source_image = source_entry.get("image")
                parser_stale = (
                    source_entry.get("parser_version")
                    != SOURCE_IMAGE_PARSER_VERSION)
                if parser_stale:
                    source_image = None
                if source_image and not existing_image_matches(article, source_image):
                    source_image = None
                retry_due = True
                try:
                    retry_due = (
                        parser_stale
                        or parse_iso(source_entry["next_retry_utc"]) <= now
                    )
                except (KeyError, TypeError, ValueError):
                    pass
                provisional = (source_image and source_image.get("kind") == "file_photo"
                               and source_entry.get("next_retry_utc"))
                if (not source_image or provisional) and retry_due and source_lookups < lookup_budget:
                    source_lookups += 1
                    source_reason = "no-event-photo"
                    try:
                        source_image = lookup_source_photo(article)
                    except Exception as exc:
                        source_reason = f"lookup-error:{type(exc).__name__}"
                        print(f"images: source lookup failed for {art_id}: {type(exc).__name__}")
                    if source_image:
                        source_reason = rejection_reason(article, source_image)
                        if source_reason:
                            source_image = None
                    source_entries[source_key] = {
                        "image": source_image,
                        "rejection_reason": source_reason,
                        "parser_version": SOURCE_IMAGE_PARSER_VERSION,
                        "next_retry_utc": (now + timedelta(hours=6)).isoformat(),
                    }
                    if source_reason:
                        rejection_reasons.append(f"source-photo:{source_reason}")
                if source_image and existing_image_matches(article, source_image):
                    if source_image == article.get("image"):
                        continue
                    article["image"] = source_image
                    article.pop("imageSelection", None)
                    entries[art_id] = {"status": "matched", "image": source_image,
                                       "checked_utc": now.isoformat()}
                    changed = True
                    continue
            if article.get("image"):
                if existing_image_matches(article, article["image"]):
                    continue
                print(f"images: stale airline-mismatched photo removed for "
                      f"{art_id}")
                article.pop("image", None)
                entries.pop(art_id, None)
                changed = True
            entry = entries.get(art_id) or {}
            if entry.get("status") == "none":
                try:
                    if (entry.get("next_retry_utc")
                            and parse_iso(entry["next_retry_utc"]) > now):
                        continue
                except ValueError:
                    pass
            if entry.get("status") == "matched" and entry.get("image"):
                if (existing_image_matches(article, entry["image"])
                        and usage[image_key(entry["image"])] < MAX_STOCK_REUSE):
                    article["image"] = entry["image"]
                    if entry["image"].get("kind") == "file_photo":
                        usage[image_key(entry["image"])] += 1
                    changed = True
                    continue
                entries.pop(art_id, None)
                entry = {}
            if lookups >= lookup_budget:
                continue
            lookups += 1
            try:
                if bank is None and find_airline(article):
                    bank = approved_stock_bank(ARTICLES_DIR)
                image = resolve_image(article, usage=usage, source_checked=True,
                                      attempts=entry.get("attempts", 0), bank=bank,
                                      diagnostics=rejection_reasons)
            except Exception as exc:  # enhancement only: never fail the run
                print(f"images: lookup failed for {art_id}: "
                      f"{type(exc).__name__}: {exc}")
                continue
            if image and existing_image_matches(article, image):
                if image.get("kind") == "file_photo":
                    usage[image_key(image)] += 1
                article.pop("imageSelection", None)
                article["image"] = image
                changed = True
                entries[art_id] = {"status": "matched", "image": image,
                                   "checked_utc": now.isoformat()}
            else:
                temporary = any(reason.startswith(("commons:api-error:", "commons:http-429",
                                                   "commons:http-5", "lookup_commons:lookup-error:"))
                                for reason in rejection_reasons)
                attempts = entry.get("attempts", 0) + (0 if temporary else 1)
                wait_hours = 1 if temporary else _retry_after_hours(attempts)
                entries[art_id] = {
                    "status": "none", "attempts": attempts,
                    "rejection_reasons": list(dict.fromkeys(
                        rejection_reasons or ["no-suitable-image"])),
                    "checked_utc": now.isoformat(),
                    "next_retry_utc":
                        (now + timedelta(hours=wait_hours))
                        .isoformat(),
                }
        for article, previous in zip(articles, before):
            if not article.get("image") or previous == image_key(article["image"]):
                continue
            from image_galleries import verified
            photos = verified(article, [article["image"], *(article.get("images") or [])])
            if photos:
                article["images"], article["image"] = photos, photos[0]
                if previous is None:
                    filled += 1
                elif previous != image_key(photos[0]):
                    replaced += 1
        if adapter.sync() or changed:
            save_json(path, batch)

    if cache != load_json(CACHE_PATH, {"articles": {}, "sources": {}}):
        save_json(CACHE_PATH, cache)
    print(f"images: budget {lookup_budget}; {lookups} stock lookup(s), "
          f"{source_lookups} source lookup(s), "
          f"{filled} empty slot(s) filled, {replaced} cover(s) replaced")
    return 0


def run_with_galleries() -> int:
    """Read one snapshot. Rebuild adapters after each stage syncs its edits."""
    from image_galleries import main as gallery_main
    recent = list(_recent_batches())
    result = main(recent=recent)
    return result or gallery_main(recent=recent)


if __name__ == "__main__":
    with lookup_session() as responses:
        result = run_with_galleries()
        print(f"images: {len(responses)} distinct Commons/source request(s)")
    sys.exit(result)
