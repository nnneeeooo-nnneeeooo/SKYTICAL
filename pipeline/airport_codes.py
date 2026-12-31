"""airport_codes.py — enforce IATA codes on each named airport surface.

Owner editorial rule: whenever an article names an airport that has an IATA
three-letter location code, the first headline mention and the first body
mention must each carry that code in parentheses in both Traditional Chinese
and English. This is deliberately a code-level publishing rule, not a request
for the writer model to remember or invent airport codes.

The resolver uses the bundled ``airportsdata`` package (no runtime network
request), SKYTICAL's reviewed Taiwan-airport configuration, and a small
reviewed alias table for genuinely ambiguous/common source names. Exact or
uniquely resolvable names are accepted; ambiguous names are never guessed.
Exact source name/code quotes are retained independently of model output;
checked short names remain scoped to the article carrying that evidence.
The stage is idempotent and may safely run before every site build, including
against already-published recent articles.
"""
from __future__ import annotations

import re
import sys
import unicodedata
from collections import defaultdict
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

import airportsdata

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ARTICLES_DIR, is_editorially_managed, load_json, now_utc,
                    override_path, parse_iso, save_json)  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAX_ARTICLE_AGE_DAYS = 30

_GENERIC_WORDS = {
    "airport", "airports", "international", "intl", "regional", "municipal",
    "aerodrome", "airfield", "terminal", "aeroporto", "aeropuerto",
    "aéroport", "flughafen",
}
_ZH_AIRPORT_RE = re.compile(
    r"[\u3400-\u9fffA-Za-z0-9·．・\-]{2,36}?(?:國際)?機場"
)
_EN_GENERIC_AIRPORT_RE = re.compile(
    r"\b[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ0-9'’.-]*(?:\s+"
    r"[A-ZÀ-ÖØ-Þa-zà-öø-ÿ0-9'’.-]+){0,7}?\s+Airport\b",
    re.I,
)
_GENERIC_ZH = {
    "當地機場", "主要機場", "次要機場", "相關機場", "國際機場", "一座機場", "多座機場",
    "該座機場", "這座機場", "英國機場", "該繁忙機場", "最繁忙的機場",
    "目的地機場", "起降機場", "出發機場", "抵達機場", "備降機場",
}
_MILITARY_BASE_RE = re.compile(
    r"\b(?:air force|air national guard|air base|air station|"
    r"military base|radar site|afb)\b|空軍基地|軍事基地|雷達站",
    re.I,
)
_AIRPORT_IDENTITY_RE = re.compile(
    r"\b(?:airport|airports)\b|機場",
    re.I,
)


def _console_safe(value: object) -> str:
    """Render diagnostics even when Windows stdout uses a narrow code page."""
    text = str(value)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        return text.encode(encoding, errors="backslashreplace").decode(encoding)
    except (LookupError, UnicodeError):
        return text.encode("ascii", errors="backslashreplace").decode("ascii")


def _norm(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _name_core(value: str) -> str:
    words = [word for word in _norm(value).split() if word not in _GENERIC_WORDS]
    return " ".join(words)


def _add_alias(index: dict[str, set[str]], alias: str, code: str) -> None:
    key = _norm(alias)
    if len(key) >= 3:
        index[key].add(code)


@lru_cache(maxsize=1)
def _registry() -> tuple[dict[str, dict], dict[str, set[str]], dict[str, dict]]:
    """Return (IATA rows, normalized alias -> codes, Taiwan rows by code)."""
    rows = {
        str(code).upper(): dict(row)
        for code, row in airportsdata.load("IATA").items()
        if re.fullmatch(r"[A-Z]{3}", str(code).upper())
    }
    aliases: dict[str, set[str]] = defaultdict(set)

    for code, row in rows.items():
        name = str(row.get("name") or "").strip()
        city = str(row.get("city") or "").strip()
        icao = str(row.get("icao") or "").strip().upper()
        if name:
            _add_alias(aliases, name, code)
            core = _name_core(name)
            if len(core) >= 4:
                _add_alias(aliases, core, code)
        if city:
            # City-only aliases are intentionally not added. "London" or
            # "Tokyo" can refer to several airports. The explicit "X Airport"
            # form is accepted only when it resolves uniquely after indexing.
            _add_alias(aliases, f"{city} Airport", code)
            _add_alias(aliases, f"{city} International Airport", code)
        if icao:
            _add_alias(aliases, icao, code)

    tw_rows: dict[str, dict] = {}
    cfg = load_json(ROOT / "config" / "tw_civil_airports.json", {})
    for row in cfg.get("airports") or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("iata") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            continue
        tw_rows[code] = dict(row)
        for key in ("name_zh", "name_en", "icao"):
            value = str(row.get(key) or "").strip()
            if value:
                _add_alias(aliases, value, code)

    return rows, aliases, tw_rows


@lru_cache(maxsize=1)
def _reviewed_aliases() -> dict[str, str]:
    cfg = load_json(ROOT / "config" / "airport_iata_aliases.json", {})
    out = {}
    for alias, code in (cfg.get("aliases") or {}).items():
        normalized = _norm(str(alias))
        code = str(code or "").strip().upper()
        if normalized and re.fullmatch(r"[A-Z]{3}", code):
            out[normalized] = code
    return out


@lru_cache(maxsize=32)
def _reviewed_alias_values(code: str) -> tuple[str, ...]:
    """Return every reviewed display alias for one IATA code."""
    cfg = load_json(ROOT / "config" / "airport_iata_aliases.json", {})
    target = str(code or "").strip().upper()
    names = []
    for alias, alias_code in (cfg.get("aliases") or {}).items():
        if str(alias_code or "").strip().upper() != target:
            continue
        value = str(alias or "").strip()
        if value:
            names.append(value)
    return tuple(names)


@lru_cache(maxsize=32)
def _reviewed_alias_names(code: str) -> tuple[str, ...]:
    """Return reviewed Traditional Chinese aliases for one IATA code."""
    return tuple(value for value in _reviewed_alias_values(code)
                 if re.search(r"[\u3400-\u9fff]", value))


def _strip_iata_annotation(value: str) -> str:
    """Remove a trailing parenthesized or bare IATA token from an entity."""
    text = str(value or "").strip()
    text = re.sub(r"\s*[（(]\s*[A-Z]{3}\s*[)）]\s*$", "", text)
    text = re.sub(r"\s+\b[A-Z]{3}\b\s*$", "", text)
    return text.strip()


@lru_cache(maxsize=2048)
def _identity_name(value: str) -> str:
    # JFK is part of the reviewed name "New York JFK", not a removable
    # annotation that would make the city "New York" an airport alias.
    return (value if _norm(value) in _reviewed_aliases()
            else _strip_iata_annotation(value))


def _row_for_code(code: str, rows: dict[str, dict], tw_rows: dict[str, dict]):
    code = str(code or "").strip().upper()
    if code not in rows and code not in tw_rows:
        return None
    row = dict(rows.get(code) or {})
    row.update(tw_rows.get(code) or {})
    row["code"] = code
    return row


def resolve_airport(entity: str) -> dict | None:
    """Resolve a verified airport entity without fuzzy guessing."""
    rows, aliases, tw_rows = _registry()
    raw = str(entity or "").strip()
    if not raw:
        return None

    # Resolve the textual identity before trusting an embedded code.  Source
    # metadata has previously paired a correct airport name with another
    # airport's code (for example Philadelphia International Airport (PNE)).
    # The name is the authoritative part when it resolves uniquely.
    identity = _strip_iata_annotation(raw)
    reviewed_aliases = _reviewed_aliases()
    reviewed_code = reviewed_aliases.get(_norm(identity))
    if not reviewed_code and identity != raw:
        # Some reviewed source names contain the IATA token as part of the
        # airport name (for example, "New York JFK"). Check the exact
        # reviewed spelling after the stripped identity fails to resolve.
        reviewed_code = reviewed_aliases.get(_norm(raw))
    if reviewed_code:
        row = _row_for_code(reviewed_code, rows, tw_rows)
        if row:
            return row
        # Reviewed aliases may intentionally cover a retired or newly named
        # airport that is not present in the bundled airportsdata release.
        return {"code": reviewed_code, "name": identity,
                "name_en": identity}

    if re.fullmatch(r"[A-Z]{3}", raw):
        return _row_for_code(raw, rows, tw_rows)
    # The registry's name-core index intentionally supports full names such
    # as "San Francisco International Airport", but that core must not turn
    # a city-only entity into an airport identity.
    if not (_AIRPORT_IDENTITY_RE.search(identity)
            or re.search(r"[機場]", identity)):
        return None

    key = _norm(identity)
    candidates = aliases.get(key, set())
    # Physical municipalities need not match the city served. A unique
    # full international name outranks synthetic aliases. Keep a generic
    # "X Airport" ambiguous even if one airport uses it as its official name.
    if len(candidates) > 1 and key.endswith(" international airport"):
        exact = {code for code in candidates if _norm(rows.get(code, {}).get("name")) == key}
        if len(exact) == 1:
            return _row_for_code(next(iter(exact)), rows, tw_rows)
    elif candidates and key.endswith(" airport") and not key.endswith(" international airport"):
        # "X Airport" may describe an international airport located in
        # a different municipality. Do not silently select a city heliport.
        full = key.removesuffix(" airport") + " international airport"
        if any(code not in candidates and _norm(rows.get(code, {}).get("name")) == full
               for code in aliases.get(full, ())):
            return None
    if len(candidates) == 1:
        return _row_for_code(next(iter(candidates)), rows, tw_rows)

    # An embedded annotation does not verify an otherwise unknown name.
    # Code-only entities were already resolved above.
    return None


def _looks_like_airport_entity(name: str) -> bool:
    """Decide whether an unresolved entity merits an editorial warning.

    City-only mentions and named military installations are common entity
    extraction noise.  They are not treated as missing civilian IATA codes
    unless the value explicitly identifies an airport or carries a code.
    """
    text = str(name or "").strip()
    if not text:
        return False
    if re.search(r"\b[A-Z]{3}\b", text):
        return True
    if _MILITARY_BASE_RE.search(text):
        return bool(_AIRPORT_IDENTITY_RE.search(text))
    return bool(_AIRPORT_IDENTITY_RE.search(text)
                or re.search(r"[機場]", text))


def _source_names(row: dict) -> set[str]:
    """Names allowed only beside this airport's explicit source code.

    City names are deliberately scoped to quoted source pairs. They never
    enter the global airport resolver (London alone still has no code).
    """
    names = {str(row.get(key) or "").strip()
             for key in ("name", "name_en", "name_zh", "city")}
    names.update(_reviewed_alias_values(row["code"]))
    names.update(re.sub(r"\s+(?:International\s+)?Airport$", "", name,
                        flags=re.I) for name in list(names))
    return {name for name in names if len(name) >= 3
            and not re.fullmatch(r"[A-Z]{3,4}", name)}


def collect_source_codes(items: list[dict]) -> list[dict]:
    """Keep exact, registry-checked name/code quotes independently of the LLM."""
    rows, _aliases, tw_rows = _registry()
    evidence = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or item.get("backgroundCompanion"):
            continue
        url = str(item.get("url") or "")
        if not url.startswith("https://"):
            continue
        for key in ("title", "summary", "fulltext"):
            text = str(item.get(key) or "")
            for annotation in re.finditer(r"[（(]\s*([A-Z]{3})\s*[)）]", text):
                code = annotation.group(1)
                row = _row_for_code(code, rows, tw_rows)
                if not row:
                    continue
                prefix = text[max(0, annotation.start() - 160):annotation.start()]
                for name in sorted(_source_names(row), key=len, reverse=True):
                    match = re.search(r"(?<![A-Za-z])" + re.escape(name)
                                      + r"\s*$", prefix, re.I)
                    if not match:
                        continue
                    value = match.group(0).strip()
                    # A resolvable airport name outranks an incorrect code
                    # in the source; never preserve an inconsistent pair.
                    identity = resolve_airport(value)
                    if identity and identity["code"] != code:
                        break
                    marker = (url, _norm(value), code)
                    if marker not in seen:
                        seen.add(marker)
                        start = annotation.start() - len(prefix) + match.start()
                        evidence.append({"name": value, "code": code,
                                         "sourceQuote": text[start:annotation.end()],
                                         "sourceUrl": url})
                    break
    return evidence


def _resolved_airports(article: dict):
    """Share the same identities and checked source aliases with the guard."""
    entities = article.get("entities") or {}
    airports = entities.get("airports", []) if isinstance(entities, dict) else []
    if not isinstance(airports, list):
        airports = []
    visible = _visible_airport_names(article)
    resolved, unresolved = {}, []
    for value in [*airports, *visible]:
        name = str(value or "").strip()
        row = resolve_airport(name)
        if row:
            resolved.setdefault(row["code"], {"entity": name, "row": row,
                                             "code": row["code"]})
        elif name and _looks_like_airport_entity(name):
            unresolved.append(name)

    source_urls = {source.get("url") for source in (article.get("sources") or [])
                   if isinstance(source, dict)}
    aliases = defaultdict(set)
    checked = []
    for evidence in article.get("airportCodeEvidence") or []:
        if not isinstance(evidence, dict) or evidence.get("sourceUrl") not in source_urls:
            continue
        # Re-parse persisted evidence instead of trusting model-written keys.
        pairs = collect_source_codes([{"url": evidence["sourceUrl"],
                                       "summary": evidence.get("sourceQuote")}])
        if evidence not in pairs:
            continue
        checked.append(evidence)
        aliases[_norm(evidence["name"])].add(evidence["code"])
    rows, _aliases, tw_rows = _registry()
    for evidence in checked:
        code = evidence["code"]
        if len(aliases[_norm(evidence["name"])]) != 1:
            continue  # conflicting source pairs cannot turn a city into an airport
        row = _row_for_code(code, rows, tw_rows)
        item = resolved.setdefault(code, {"entity": row.get("name_en") or row["name"],
                                          "row": row, "code": code})
        if _norm(evidence["name"]) == _norm(row.get("city")):
            city_airport = resolve_airport(f"{row['city']} Airport")
            if not city_airport or city_airport["code"] != code:
                continue  # a source city must not swallow another named airport
        item["row"].setdefault("sourceAliases", []).append(evidence["name"])
    return list(resolved.values()), unresolved, visible


def _slots(article: dict, lang: str):
    block = article.get(lang)
    if not isinstance(block, dict):
        return []
    # The article page renders title + body.  Summaries are index/search
    # metadata and must not consume the first-mention code invisibly.
    out = [("title", None, str(block.get("title") or ""))]
    for index, paragraph in enumerate(block.get("body") or []):
        out.append(("body", index, str(paragraph or "")))
    return out


def _set_slot(article: dict, lang: str, key: str, index: int | None,
              value: str) -> None:
    if key == "body":
        article[lang]["body"][int(index)] = value
    else:
        article[lang][key] = value


def _airport_patterns(entity: str, row: dict) -> list[re.Pattern]:
    values = []
    entity_value = _identity_name(str(entity or "").strip())
    for value in (entity_value, row.get("name_en"), row.get("name"),
                  *row.get("sourceAliases", []),
                  *_reviewed_alias_values(str(row.get("code") or ""))):
        raw_value = str(value or "").strip()
        stripped_value = _identity_name(raw_value)
        for candidate in (raw_value, stripped_value):
            # An ICAO/IATA-only entity is metadata, not the visible airport
            # identity. Matching it first would place TPE after "ICAO code
            # RCTP" instead of after the airport name.
            if (candidate == entity_value
                    and re.fullmatch(r"[A-Z]{3,4}", candidate)):
                continue
            if candidate and candidate not in values:
                values.append(candidate)
    patterns = []
    for value in values:
        variants = {value}
        # Accept normal source punctuation variants such as
        # London-Gatwick/London Gatwick and Leipzig/Halle/Leipzig-Halle,
        # without broadening a named airport into every airport in that city.
        spaced = re.sub(r"\s*[-–—/]\s*", " ", value)
        if spaced:
            variants.add(spaced)
        for variant in variants:
            patterns.append(re.compile(r"(?<![A-Za-z])" + re.escape(variant)
                                       + r"(?![A-Za-z])", re.I))
    return patterns


def _find_en_match(article: dict, entity: str, row: dict):
    patterns = _airport_patterns(entity, row)
    for key, index, text in _slots(article, "en"):
        hits = []
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                hits.append(match)
        if hits:
            match = min(hits, key=lambda m: (m.start(), -len(m.group(0))))
            return key, index, match.start(), match.end()
    return None


def _zh_candidates(text: str):
    matches = []
    for match in _ZH_AIRPORT_RE.finditer(text):
        if match.group(0) not in _GENERIC_ZH:
            matches.append(match)
    return matches


def _zh_identity_patterns(entity: str, row: dict):
    """Build patterns for known identities without translation guessing."""
    values = []
    for value in (entity, row.get("name_zh"), row.get("name_en"),
                  *row.get("sourceAliases", []),
                  row.get("name"), *_reviewed_alias_values(
                      str(row.get("code") or ""))):
        value = _identity_name(str(value or "").strip())
        if (value and not re.fullmatch(r"[A-Z]{3,4}", value)
                and value not in values):
            values.append(value)

    patterns = []
    for value in values:
        patterns.append(re.compile(re.escape(value)))
        if not value.endswith("機場"):
            patterns.append(re.compile(re.escape(value + "國際機場")))
            patterns.append(re.compile(re.escape(value + "機場")))
    return patterns


def _find_zh_identity_match(text: str, entity: str, row: dict):
    hits = [match for pattern in _zh_identity_patterns(entity, row)
            if (match := pattern.search(text))]
    return min(hits, key=lambda m: (m.start(), -len(m.group(0)))) if hits else None


def _insert_code(text: str, start: int, end: int, code: str, lang: str) -> str:
    tail = text[end:]
    if lang == "zh":
        # Chinese copy often places the English airport name in a second
        # parenthetical immediately after the Chinese name. Merge the IATA
        # code into that existing bilingual parenthetical instead of creating
        # adjacent or nested parentheses.
        bilingual_existing = re.match(
            r"(?P<space>\s*)[（(]\s*(?P<old>[A-Z]{3})\s*[；;]\s*"
            r"(?P<content>[^()（）]*[A-Za-z][^()（）]*)[)）]",
            tail,
        )
        if bilingual_existing:
            content = bilingual_existing.group("content").strip()
            leading = bilingual_existing.group("space")
            if bilingual_existing.group("old") == code:
                return text
            return (text[:end] + leading + f"（{code}；{content}）"
                    + tail[bilingual_existing.end():])
        bilingual_after_code = re.match(
            r"(?P<space>\s*)[（(]\s*(?P<old>[A-Z]{3})\s*[)）]"
            r"\s*[（(](?P<content>[^()（）]*[A-Za-z][^()（）]*)[)）]",
            tail,
        )
        if bilingual_after_code:
            content = bilingual_after_code.group("content").strip()
            if not re.fullmatch(r"[A-Z]{3}", content):
                return (text[:end] + f"（{code}；{content}）"
                        + tail[bilingual_after_code.end():])
        bilingual_nested = re.match(
            r"(?P<space>\s*)[（(](?P<content>[^()（）]*[A-Za-z][^()（）]*)"
            r"[（(]\s*(?P<old>[A-Z]{3})\s*[)）]\s*[)）]",
            tail,
        )
        if bilingual_nested:
            content = bilingual_nested.group("content").strip()
            if not re.fullmatch(r"[A-Z]{3}", content):
                return (text[:end] + f"（{code}；{content}）"
                        + tail[bilingual_nested.end():])
        bilingual_plain = re.match(
            r"(?P<space>\s*)[（(](?P<content>[^()（）]*[A-Za-z][^()（）]*)[)）]",
            tail,
        )
        if bilingual_plain:
            content = bilingual_plain.group("content").strip()
            if (not re.fullmatch(r"[A-Z]{3}", content)
                    and not re.search(r"\b(?:IATA|ICAO)\b", content, re.I)):
                return (text[:end] + f"（{code}；{content}）"
                        + tail[bilingual_plain.end():])
    nested = re.match(
        r"(?P<space>\s*)[（(]\s*(?P<outer>[A-Z]{3})\s*"
        r"[（(]\s*(?P=outer)\s*[)）]\s*[)）]",
        tail,
    )
    if nested:
        leading = nested.group("space")
        replacement = (leading + f"（{code}）" if lang == "zh"
                       else (leading or " ") + f"({code})")
        return text[:end] + replacement + tail[nested.end():]
    immediate = re.match(
        r"(?P<space>\s*)(?:[（(]\s*[A-Z]{3}\s*[)）])"
        r"(?:\s*[（(]\s*[A-Z]{3}\s*[)）])*",
        tail,
    )
    if immediate:
        codes = re.findall(r"[（(]\s*([A-Z]{3})\s*[)）]",
                           immediate.group(0))
        if len(codes) == 1 and codes[0] == code:
            return text
        leading = immediate.group("space")
        replacement = (leading + f"（{code}）" if lang == "zh"
                       else (leading or " ") + f"({code})")
        return text[:end] + replacement + tail[immediate.end():]
    token = f"（{code}）" if lang == "zh" else f" ({code})"
    return text[:end] + token + text[end:]


def _code_annotation_pattern(code: str) -> re.Pattern:
    return re.compile(
        rf"(?P<leading>\s*)[（(]\s*{re.escape(code)}\s*"
        r"(?:(?:[；;])\s*(?P<content>[^()（）]*))?[)）]"
    )


def _surface_identity_anchors(article: dict, lang: str, entity: str,
                              row: dict):
    """Return the first exact identity in the headline and body surfaces."""
    anchors = []
    for surface in ("title", "body"):
        for key, index, text in _slots(article, lang):
            if key != surface:
                continue
            if lang == "en":
                hits = [match for pattern in _airport_patterns(entity, row)
                        for match in pattern.finditer(text)]
                match = (min(hits, key=lambda hit: (
                    hit.start(), -len(hit.group(0)))) if hits else None)
            else:
                match = _find_zh_identity_match(text, entity, row)
            if match:
                anchors.append((key, index, match.start(), match.end()))
                break
    return anchors


def _ensure_surface_codes(article: dict, lang: str, code: str, entity: str,
                          row: dict) -> bool:
    """Annotate the first headline and body mentions independently."""
    changed = False
    for key, index, start, end in _surface_identity_anchors(
            article, lang, entity, row):
        text = _slot_text(article, lang, key, index)
        new_text = _insert_code(text, start, end, code, lang)
        new_text = _clean_punctuation_spacing(new_text)
        if new_text != text:
            _set_slot(article, lang, key, index, new_text)
            changed = True
    return changed


def _dedupe_code(article: dict, lang: str, code: str, entity: str,
                 row: dict) -> None:
    """Keep one code on each reader-visible headline/body surface."""
    pattern = _code_annotation_pattern(code)
    anchors = _surface_identity_anchors(article, lang, entity, row)
    if not anchors:
        # Code-only entities such as route endpoints may already be correctly
        # annotated in the copy even though no full airport name is present.
        # Without an identity anchor there is no safe basis for deleting any
        # existing annotation.
        return
    targets = set()
    for key, index, _start, end in anchors:
        text = _slot_text(article, lang, key, index)
        immediate = pattern.match(text[end:])
        if immediate:
            targets.add((key, index, end + immediate.start()))

    for key, index, text in _slots(article, lang):
        def repl(match):
            if (key, index, match.start()) in targets:
                return match.group(0)
            content = match.group("content")
            if content is not None:
                return f"（{content.strip()}）"
            return ""

        cleaned = pattern.sub(repl, text)
        if cleaned != text:
            _set_slot(article, lang, key, index, cleaned)


def _clean_punctuation_spacing(text: str) -> str:
    """Remove source-copy spaces left immediately before punctuation."""
    return re.sub(r"[ \t]+([,.;:!?，。；：！？])", r"\1", text)


def _visible_has_code(article: dict, lang: str, code: str) -> bool:
    pattern = _code_annotation_pattern(code)
    return any(pattern.search(text) for _key, _index, text in
               _slots(article, lang))


@lru_cache(maxsize=1)
def _reviewed_alias_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Compile the raw display aliases once per pipeline process."""
    cfg = load_json(ROOT / "config" / "airport_iata_aliases.json", {})
    patterns = []
    for name in cfg.get("aliases") or {}:
        pattern = (re.escape(name) if re.search(r"[\u3400-\u9fff]", name)
                   else r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])")
        patterns.append((name, re.compile(pattern, re.I)))
    return tuple(patterns)


def _visible_airport_names(article: dict) -> list[str]:
    """Discover names in visible copy independently of extracted metadata.

    Known short aliases are allowed, but city-only endpoints are never added.
    Unknown explicit airport names remain review items instead of inheriting
    another airport's code. Resolve suffixes to exclude surrounding prose.
    """
    found = set()
    # Filter only impossible literals. Keep individual regexes for overlapping
    # names and boundaries. Python re.I also pairs ASCII i with İ and ı.
    visible = "\n".join(text for lang in ("zh", "en")
                        for _, _, text in _slots(article, lang))
    folded = visible.replace("İ", "i").replace("ı", "i").casefold()
    reviewed = [(name, pattern) for name, pattern in _reviewed_alias_patterns()
                if not name.isascii() and not re.fullmatch(r"[\u3400-\u9fff]+", name)
                or name.casefold() in folded]
    for lang in ("zh", "en"):
        for _key, _index, text in _slots(article, lang):
            known_spans = []
            for name, pattern in reviewed:
                for match in pattern.finditer(text):
                    found.add(name)
                    known_spans.append((match.start(), match.end()))
            candidates = (_ZH_AIRPORT_RE.finditer(text) if lang == "zh"
                          else _EN_GENERIC_AIRPORT_RE.finditer(text))
            for match in candidates:
                name = match.group(0)
                if any(start < match.end() and end > match.start()
                       for start, end in known_spans):
                    continue
                suffixes = ([name[i:] for i in range(len(name) - 2)]
                            if lang == "zh" else
                            [name[m.start():] for m in re.finditer(r"\b\w", name)])
                resolved = next((value for value in suffixes
                                 if resolve_airport(value)), None)
                if resolved:
                    found.add(resolved)
                elif lang == "zh" and not any(
                        name == generic or (generic != "國際機場"
                                            and name.endswith(generic))
                        for generic in _GENERIC_ZH):
                    found.add(name)
                elif lang == "en" and re.search(r"[A-Z]\w+.* Airport$", name):
                    found.add(name)
    return sorted(found)


def enforce_article(article: dict) -> tuple[bool, list[str]]:
    """Add headline/body IATA codes; return (changed, unresolved entities)."""
    resolved, unresolved, _visible = _resolved_airports(article)

    if not resolved:
        return False, unresolved

    # Only an identified name may receive a code. Paragraph order, a lone
    # resolved entity, and an existing code are not proof of airport identity.
    changed = False
    # A headline and the article body are separate reader-visible surfaces.
    # Annotate the first airport identity in each even when an earlier stage
    # already placed the same code in the headline.
    for item in resolved:
        for lang in ("zh", "en"):
            changed |= _ensure_surface_codes(
                article, lang, item["code"], item["entity"], item["row"])

    for item in resolved:
        for lang in ("zh", "en"):
            before = "\n".join(value for _k, _i, value in _slots(article, lang))
            _dedupe_code(article, lang, item["code"], item["entity"],
                         item["row"])
            after = "\n".join(value for _k, _i, value in _slots(article, lang))
            changed |= before != after

    return changed, unresolved


def _slot_text(article: dict, lang: str, key: str, index: int | None) -> str:
    return next(
        (value for k, i, value in _slots(article, lang)
         if k == key and i == index),
        "",
    )


def _has_immediate_code(text: str, end: int, code: str) -> bool:
    match = re.match(
        r"\s*[（(]\s*([A-Z]{3})\s*(?:[；;][^()（）]*)?[)）]",
        text[end:],
    )
    return bool(match and match.group(1) == code)


def _code_precedes(article: dict, lang: str, key: str,
                   index: int | None, start: int, code: str,
                   entity: str, row: dict) -> bool:
    """Return whether an earlier visible identity already carries the code."""
    slots = _slots(article, lang)
    current = next(
        (position for position, (slot_key, slot_index, _text)
         in enumerate(slots) if slot_key == key and slot_index == index),
        None,
    )
    if current is None:
        return False
    annotation = _code_annotation_pattern(code)
    for position, slot_key, slot_index, text in (
            (position, *slot) for position, slot in enumerate(slots)):
        if position > current:
            break
        limit = start if position == current else len(text)
        if lang == "en":
            identity_patterns = _airport_patterns(entity, row)
            matches = [match for pattern in identity_patterns
                       for match in pattern.finditer(text[:limit])]
            if any(_has_immediate_code(text, match.end(), code)
                   for match in matches):
                return True
        else:
            match = _find_zh_identity_match(text[:limit], entity, row)
            if match and annotation.match(text[match.end():]):
                return True
    return False


def validate_article(article: dict) -> list[str]:
    """Return resolved airport mentions still missing their visible code.

    Only title/body slots rendered by ``templates/article.html`` are checked.
    An entity that is not actually present in a visible translation is not a
    violation; the extractor may have retained background metadata.
    """
    resolved, _unresolved, visible_names = _resolved_airports(article)

    violations = [f"unresolved airport: {name}" for name in visible_names
                  if not resolve_airport(name)]
    reported = set()

    def report(item, lang: str, key: str, index: int | None) -> None:
        marker = (item["code"], lang, key, index)
        if marker in reported:
            return
        reported.add(marker)
        violations.append(
            f"{item['entity']} ({item['code']}) in {lang}:{key}"
        )

    # Headline and body must each introduce a named airport with its code.
    # Do not let a correctly annotated headline mask a missing body code.
    for item in resolved:
        for lang in ("zh", "en"):
            for key, index, _start, end in _surface_identity_anchors(
                    article, lang, item["entity"], item["row"]):
                text = _slot_text(article, lang, key, index)
                if not _has_immediate_code(text, end, item["code"]):
                    report(item, lang, key, index)

    for item in resolved:
        for lang in ("zh", "en"):
            patterns = (_airport_patterns(item["entity"], item["row"])
                        if lang == "en" else
                        _zh_identity_patterns(item["entity"], item["row"]))
            for key, index, text in _slots(article, lang):
                for pattern in patterns:
                    for match in pattern.finditer(text):
                        annotation = re.match(r"\s*[（(]\s*([A-Z]{3})\s*[)）]",
                                              text[match.end():])
                        if annotation and annotation.group(1) != item["code"]:
                            report(item, lang, key, index)
    return violations


def main() -> int:
    if not ARTICLES_DIR.is_dir():
        print("airport_codes: no articles yet")
        return 0

    cutoff = now_utc() - timedelta(days=MAX_ARTICLE_AGE_DAYS)
    updated = 0
    unresolved_total = 0
    violation_total = 0
    for path in sorted(ARTICLES_DIR.glob("*.json"), reverse=True):
        batch = load_json(path, None)
        if not isinstance(batch, dict):
            continue
        changed = False
        for index, original in enumerate(batch.get("articles") or []):
            if not isinstance(original, dict):
                continue
            try:
                if parse_iso(str(original.get("publishedUtc"))) < cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            # Stage just the fields _set_slot can edit. A neighbouring row
            # in this batch may need saving even when this row is locked.
            article = original.copy()
            for lang in ("zh", "en"):
                block = original.get(lang)
                if isinstance(block, dict):
                    article[lang] = block.copy()
                    if isinstance(block.get("body"), list):
                        article[lang]["body"] = block["body"].copy()
            article_changed, unresolved = enforce_article(article)
            if unresolved:
                unresolved_total += len(unresolved)
                print(
                    _console_safe(
                        "::warning::airport_codes: pending airport identity review: "
                        + ", ".join(unresolved)
                        + f" in {article.get('id') or path.name}"
                    )
                )
            # Unknown names are explicit review warnings, not proven code
            # placement errors. Never stop all news for a generic airport
            # reference or an untranslated name in an older article.
            violations = [issue for issue in validate_article(article)
                          if not issue.startswith("unresolved airport:")]
            if violations:
                violation_total += len(violations)
                print(
                    _console_safe(
                        "airport_codes: visible first-mention code violation: "
                        + "; ".join(violations)
                        + f" in {article.get('id') or path.name}"
                    )
                )
            if article_changed:
                article_id = str(original.get("id") or "")
                if (is_editorially_managed(original) or
                        (article_id and (ARTICLES_DIR.parent / override_path(article_id)).is_file())):
                    print(_console_safe(
                        f"::warning::airport_codes: proposed code edit needs editorial review in {article_id}"))
                    continue
                batch["articles"][index] = article
                changed = True
                updated += 1
        if changed:
            save_json(path, batch)

    print(
        f"airport_codes: {updated} article(s) updated; "
        f"{unresolved_total} unresolved airport entit{'y' if unresolved_total == 1 else 'ies'}; "
        f"{violation_total} visible placement violation(s)"
    )
    return 1 if violation_total else 0


if __name__ == "__main__":
    raise SystemExit(main())
