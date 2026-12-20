"""Evidence-based image gate shared by selection, cache repair and rendering.

Search queries and generated subjects are NOT evidence of what a photo shows.
This module performs no network I/O; uncertain automatic images fail closed.
"""
from __future__ import annotations

import re
from collections import Counter
from html import unescape
from urllib.parse import unquote, urlsplit

POLICY_VERSION = 2
MAX_STOCK_REUSE = 2  # per rolling seven-day news window; brand art is exempt


def normalized(value):
    return re.sub(r"[^\w]+", " ", unquote(unescape(str(value or ""))).casefold(),
                  flags=re.UNICODE).replace("_", " ").strip()


def phrase(value, text):
    value, text = normalized(value), normalized(text)
    if not value:
        return False
    if re.search(r"[一-鿿]", value):
        return value in text
    return f" {value} " in f" {text} "


def image_key(image):
    """Collapse Commons thumbnail hosts/sizes and safe CDN resize variants."""
    url = image.get("url", "") if isinstance(image, dict) else image
    try:
        p = urlsplit(str(url or ""))
    except ValueError:
        return ""
    path = unquote(p.path)
    if p.hostname in {"upload.wikimedia.org", "thumb.wikimedia.org"}:
        path = path.replace("/thumb/", "/")
        path = re.sub(r"/\d+px-[^/]+$", "", path)
        return "commons:" + path
    path = re.sub(r"-(?:\d{2,4}x\d{2,4}|scaled)(?=\.[^.]+$)", "", path)
    # Keep query parameters that may identify distinct files (CAA attachments).
    from urllib.parse import parse_qsl, urlencode
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query)
                             if not k.startswith("utm_")
                             and k not in {"w", "h", "width", "height", "quality"}))
    return f"{p.hostname or ''}{path}" + (f"?{query}" if query else "")


def manual_image(article, image):
    return (str(article.get("writer") or "").split(":")[0] == "manual"
            or isinstance(image, dict) and (image.get("provider") == "manual"
                                            or image.get("curated") is True))


def prepare_image(article, image, captions=None):
    """Promote a legacy source URL only with its exact-image source caption."""
    if isinstance(image, dict) or not image or manual_image(article, image):
        return image
    if captions is None:
        from common import DATA_DIR, load_json
        captions = load_json(DATA_DIR / "image-captions.json", {}).get("images", {})
    cached = captions.get(image) or {}
    sources = {s.get("url") for s in article.get("sources", []) if isinstance(s, dict)}
    if (cached.get("link") not in sources or not cached.get("subject")
            or cached.get("captionSource") not in
            {"source-image-metadata", "og:image:alt"}):
        return None
    return {"url": image, "link": cached["link"], "provider": cached.get("provider"),
            "subject": cached["subject"], "sourceCaption": cached["subject"],
            "kind": "file_photo", "matched": "source:caption",
            "captionSource": cached["captionSource"]}


def evidence(image):
    """Only source-owned metadata, never our matched query or subject label."""
    if image.get("provider") in {"Wikimedia Commons", "Planespotters.net"}:
        parts = [image.get("description", "")]
        for key in ("url", "link"):
            try:
                path = unquote(urlsplit(str(image.get(key) or "")).path)
            except ValueError:
                continue
            parts.append(path.replace("_", " "))
        return " ".join(parts)
    return str(image.get("sourceCaption") or "")


def model_matches(model, text):
    """Preserve variants: A350-900 != -1000, Gripen F != NG, MAX 7 != MAX 8."""
    # Chinese adjacent to an aircraft identifier is a lexical boundary, just
    # like a space in English. Keep Latin letters, digits and subtype suffixes
    # together so 787-9 never becomes compatible with 787-10.
    text = re.sub(r"(?<=[\u3400-\u9fff])(?=[A-Za-z0-9])|"
                  r"(?<=[A-Za-z0-9])(?=[\u3400-\u9fff])", " ", text)
    model = re.sub(r"^(?:Airbus|Boeing|Embraer|Bombardier)\s+", "", model, flags=re.I)
    # A320-2xx is the ceo series; neo customer codes contain an N suffix.
    if model.casefold() == "a320ceo":
        return bool(re.search(r"\bA320(?:ceo|[- ]2\d{2})\b(?![- ]?neo)", text, re.I))
    if model.casefold() == "a321neo":
        return bool(re.search(r"\bA321(?:neo|[- ]2\d{2}NX?)\b", text, re.I))
    if model.casefold() in {"737-7", "737 max 7"}:
        return bool(re.search(r"\bB?737(?:-7|[- ]MAX[- ]?7)\b", text, re.I))
    # Manufacturer subtype digits are compatible within the named series.
    model = re.sub(r"(A\d{3})-([2389])\d{2}\b", r"\g<1>-\g<2>00", model)
    text = re.sub(r"(A\d{3})[ _-]([2389])\d{2}\b", r"\g<1>-\g<2>00", text, flags=re.I)
    aliases = {"MH-139A Grey Wolf": ["MH-139A", "Grey Wolf"],
               "MH-60S Seahawk": ["MH-60S"], "B737 MAX": ["737 MAX"],
               "F-15EX Eagle II": ["F-15EX", "F15EX"],
               "F-4 Phantom": ["F-4 Phantom", "F-4E Phantom"]}
    if any(phrase(a, text) for a in aliases.get(model, [])):
        return True
    text = re.sub(r"\bB(7\d7)(?=F|\b)", r"\1", text, flags=re.I)
    if phrase(model, text):
        return True
    # A bare family is valid only if the article itself names just that family.
    if re.fullmatch(r"A\d{3}|7\d7", model, re.I):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(model)}(?=[\W_]|neo|F\b|$)", text, re.I))
    if model.lower() == "a330neo":
        return bool(re.search(
            r"\bA330(?:neo|[- ](?:8|9)\d{2}(?:neo)?)\b", text, re.I))
    return False


def verified_cargo_model(article):
    """True only when structured entities name a freighter subtype."""
    entities = article.get("entities") or {}
    models = (entities.get("aircraft_models")
              if isinstance(entities, dict) else []) or []
    return any(re.search(
        r"(?:P2F|BCF|BDSF|ERF|freighter|cargo)|(?:[/ -]|\d)C?F\)?$",
        str(model), re.I) for model in models)


def airline_matches(article, airline, image, evidence_text):
    """Require the target carrier and reject an explicit competing carrier."""
    import images
    aliases = images._airline_aliases(airline)
    named_airlines = images._image_named_airlines(image)
    target_is_named = any(
        any(phrase(alias, named) or phrase(named, alias) for alias in aliases)
        for named in named_airlines
    )
    if (named_airlines and not target_is_named
            and not images._secondary_image_airline_allowed(
                article, named_airlines)):
        return False
    if any(phrase(alias, evidence_text) for alias in aliases):
        return True
    return any(
        images._secondary_image_airline_allowed(article, [name])
        and any(phrase(alias, evidence_text)
                for alias in images._airline_aliases(str(name)))
        for name in images.article_airlines(article))


def rejection_reason(article, raw, captions=None):
    from image_policy import (article_context_text, article_headline_text,
                              article_is_airport_operations, article_is_cabin_story,
                              article_is_drone_story, article_is_incident)
    import images
    if article.get("roundupKind") == "industry" and isinstance(raw, dict):
        from roundup_images import context
        for index, item in enumerate(article.get("roundupItems") or []):
            if isinstance(item.get("image"), dict) and item["image"].get("url") == raw.get("url"):
                return rejection_reason(context(article, item, index), raw, captions)
    if article.get("articleFormat") == "roundup" and not (
            isinstance(raw, dict) and raw.get("curated") is True
            and raw.get("kind") in {"source_image", "file_photo"}
            and raw.get("description")):
        return "roundup"
    if manual_image(article, raw):
        return None
    im = prepare_image(article, raw, captions)
    if not isinstance(im, dict) or not im.get("url"):
        return "missing-source-evidence"
    ctx = article_context_text(article)
    head = article_headline_text(article)
    ev = evidence(im)
    source_urls = {s.get("url") for s in article.get("sources", []) if isinstance(s, dict)}
    source_bound = im.get("link") in source_urls and bool(im.get("sourceCaption"))
    reg = images.find_registration(article)
    if im.get("provider") == "Planespotters.net":
        # Registration identifies an airframe, not its current livery/product.
        if not reg or im.get("matched") != reg:
            return "registration-mismatch"
        if article_is_airport_operations(article) and not article_is_incident(article):
            return "airframe-not-airport-facility"
        if re.search(r"彩繪|藝術機|塗裝|\blivery\b|客艙|座椅", head, re.I):
            return "airframe-role-unverified"
        if (re.search(r"貨機|貨運|freighter|cargo", head, re.I)
                and not verified_cargo_model(article)):
            return "airframe-role-unverified"
        carrier = images.find_airline(article)
        if carrier and not airline_matches(article, carrier, im, ev):
            return "airframe-operator-unverified"
        return None
    if not ev.strip():
        return "missing-source-evidence"
    # Documented event images have their own caption, not a generic stock label.
    if im.get("kind") == "event_photo" and not source_bound:
        return "unbound-event-photo"
    # A publisher caption and credit identify a photo, but do not grant reuse.
    # CNA explicitly reserves its images; do not publish an unlicensed embed.
    if im.get("provider") == "中央社 CNA" and not im.get("license"):
        return "publisher-image-rights-unverified"
    stock = not source_bound or im.get("kind") != "event_photo"
    if stock and re.search(r"\b(?:map|logo|diagram|schematic|wreckage|debris|statue|"
                           r"museum|kabiin|mock up|mockup|rendering|model kit)\b|muuseum", normalized(ev)):
        return "non-documentary-stock"
    cabin = article_is_cabin_story(article)
    cabin_evidence = re.search(r"cabin|interior|seat|suite|economy|business.class|頭墊|座椅|客艙|套房", ev, re.I)
    if stock and cabin_evidence and not cabin and not re.search(r"Qsuite|套房|頭等艙|腿部空間", ctx, re.I):
        return "unrelated-interior"
    airline = images.find_airline(article)
    model = images.find_aircraft_type(article)
    # A carrier's aircraft does not depict a tourism visit or trade meeting.
    # This was the failure mode for the Pingtung/EVA Air German tourism story.
    if (stock and airline and not model
            and re.search(r"踩線|旅遊業者|觀光|tourism|travel agents|travel trade|familiarization", head, re.I)
            and re.search(r"aircraft|aeroplane|airplane|boeing|airbus|\b[7A]\d{2,3}[- ]\d+\b|客機|飛機", ev, re.I)):
        return "tourism-event-aircraft-stock"
    if (stock and airline and not model and im.get("selectionModel") in {"gpt-6.1-terra", "gpt-6-luna"}
            and im.get("provider") == "Wikimedia Commons"
            and re.search(r"踩線|旅遊業者|觀光|tourism|travel agents|travel trade|familiarization", head, re.I)):
        # A visually reviewed Commons destination/activity photo may illustrate
        # the place, with the normal file-photo disclosure. Its file title must
        # independently contain a named place or participant from the headline.
        en_head = str((article.get("en") or {}).get("title") or "")
        excluded = {"tourism", "travel", "operators", "operator", "german",
                    "market", "growth", "host", "hosts", "european", "air",
                    "airlines", "visitors", "visit", "county", "government"}
        proper = {word for word in re.findall(r"\b[A-Z][a-z]{4,}\b", en_head)
                  if word.casefold() not in excluded}
        if any(phrase(word, ev) for word in proper):
            return None
    headline_models = images.headline_aircraft_types(article)
    eligible_models = headline_models or ([model] if model else [])
    # The G-IV-derived G400 predates the clean-sheet G400 that first flew in
    # 2024. Their shared name is not enough to establish a photo match.
    if (str(model or "").casefold() in {"g400", "gulfstream g400"} and
            not re.search(r"\bG[- ]?IV(?:[- ]?SP)?\b", ctx, re.I)):
        old_airframe = re.search(r"\bG[- ]?IV(?:[- ]?SP)?\b", ev, re.I)
        try:
            predates_first_flight = int(im.get("photoYear")) < 2024
        except (TypeError, ValueError):
            predates_first_flight = False
        if old_airframe or predates_first_flight:
            return "g400-generation-mismatch"
    airport = images.find_airport(article)
    matched = str(im.get("matched") or "")
    if matched == "topic:taiwan-mnd":
        named = re.search(r"\bTaiwan(?:'s)? (?:MND|Ministry of National Defense|military)\b"
                          r"|(?:臺灣|台灣|我國)國防部", head, re.I)
        operators = (article.get("entities") or {}).get("operators") or []
        if (not named or model or airline or reg
                or not any(name in ("國防部", "國防部軍備局") for name in operators)
                or not phrase("ROC-MND Dazhi Boai Camp", ev)):
            return "defense-ministry-unverified"
        return None
    # Exact event caption can describe seats/ceremony without repeating model.
    if source_bound and im.get("kind") == "event_photo":
        event_evidence = f"{ev} {im.get('subject') or ''}"
        if airline and not airline_matches(
                article, airline, im, event_evidence):
            return "source-airline-unverified"
        caption_models = images._aircraft_types_in_text(event_evidence)
        structured_models = [str(value) for value in images.article_aircraft_models(article)
                             if str(value or "").strip()]
        event_models = structured_models or eligible_models
        if (event_models and caption_models
                and not any(model_matches(candidate, event_evidence)
                            for candidate in event_models)):
            return "source-aircraft-model-unverified"
        return None
    headline_model = images.find_aircraft_type({"en": {"title": head},
                                              "entities": article.get("entities") or {}})
    headline_org_verified = False
    # A customer, certifier or comparison model in the summary must not replace
    # a named headline organization (e.g. JCB Aero -> generic Boeing 737).
    if not airline and not headline_model:
        organizations = (article.get("entities") or {}).get("organizations") or []
        named = [str(o) for o in organizations if phrase(o, head)]
        if named:
            primary = min(named, key=lambda o: (normalized(head).find(normalized(o)), -len(o)))
            if not phrase(primary, ev) and matched not in {
                    "topic:drone", "topic:volcano:anak-krakatau"}:
                return "headline-organization-unverified"
            headline_org_verified = phrase(primary, ev)
    if (re.search(r"新.*座椅|套房|頭等艙|premium economy|first class|\bsuites?\b", head, re.I)
            and not cabin_evidence):
        return "cabin-product-unverified"
    if matched == "topic:volcano:anak-krakatau":
        from image_policy import ANAK_KRAKATAU_RE
        return None if ANAK_KRAKATAU_RE.search(head) and ANAK_KRAKATAU_RE.search(ev) else "volcano-mismatch"
    if matched == "topic:drone":
        if (not article_is_drone_story(article) or model or
                re.search(r"military|defen[cs]e|attack|combat|delivery|logistics|medical|cargo|freight|Amazon|軍|國防|攻擊|作戰|配送|物流|醫藥|醫療|貨運", ctx, re.I)):
            return "generic-drone-mismatch"
        return None if re.search(r"quadcopter|drone", ev, re.I) else "drone-unverified"
    # Specific livery, cargo conversion and national operators need evidence too.
    if stock and re.search(r"彩繪|藝術機|塗裝|\blivery\b|\bliveries\b|Sorayama", head, re.I):
        if not re.search(r"livery|liveries|Sorayama|Mountain Ascent|ski|彩繪|塗裝", ev, re.I):
            return "special-livery-unverified"
    if stock and re.search(r"freighter|cargo|客改貨|貨機|貨運", head, re.I):
        if not re.search(r"freighter|cargo|P2F|BCF|BDSF|7\d7[- ]?\d*(?:F|ERF)\b|貨", ev, re.I):
            return "cargo-role-unverified"
    if model:
        if (not any(model_matches(candidate, ev) for candidate in eligible_models)
                and not (reg and phrase(reg, ev))):
            return "aircraft-model-mismatch"
        if re.search(r"JASDF|Japan Air Self-Defense Force|航空自衛隊", head, re.I):
            if not re.search(r"\bJASDF\b|Japan Air Self[- ]Defense Force|航空自衛隊", ev, re.I):
                return "military-operator-unverified"
        if re.search(r"\bC-390\b", head, re.I) and re.search(r"South Korea|南韓|韓國", head, re.I):
            if not re.search(r"\bROKAF\b|Republic of Korea Air Force|South Korean Air Force", ev, re.I):
                return "military-operator-unverified"
        for pattern, required in (
            (r"Turkish|Türkiye|土耳其", r"Turkish|Turkey|Türk|土耳其"),
            (r"Greek|Greece|希臘", r"Greek|Greece|Hellenic|希臘"),
            (r"Taiwan|臺灣|台灣", r"Taiwan|ROC|Republic of China|臺灣|台灣"),
        ):
            if re.search(r"fighter|F-?\d|戰機", head, re.I) and re.search(pattern, head, re.I) and not re.search(required, ev, re.I):
                return "military-operator-unverified"
    if airline:
        if not airline_matches(article, airline, im, ev):
            return "airline-mismatch"
        if stock and not model:
            quality_reason = images.profiled_airline_stock_reason(
                article, airline, ev)
            if quality_reason:
                return quality_reason
        if not model and im.get("provider") == "Wikimedia Commons":
            try:
                if not images._article_year(article)-10 <= int(im.get("photoYear")) <= images._article_year(article):
                    return "stock-age"
            except (TypeError, ValueError):
                return "stock-age-unknown"
        return None
    if model:
        return None
    if airport and (article_is_airport_operations(article) or
                    re.search(r"機場|\bairport\b", head, re.I)):
        tokens = airport[1]
        if all(phrase(t, ev) for t in tokens):
            return None
        # Resolve the full captioned name through the same reviewed registry.
        from airport_codes import resolve_airport
        target = resolve_airport(airport[0])
        if target and target.get("code"):
            for caption in (im.get("description"), im.get("sourceCaption")):
                row = resolve_airport(str(caption or ""))
                if row and row.get("code") == target["code"]:
                    return None
        return "airport-mismatch"
    # A source-bound file photo can illustrate a non-aircraft story when its
    # own caption verifies the primary headline organization, or when a short
    # named subject is reproduced verbatim in the headline.  Long descriptive
    # stock captions and indirect consequence photos do not qualify.
    source_caption = str(im.get("sourceCaption") or "").strip()
    caption_words = re.findall(r"[A-Za-z0-9]+", source_caption)
    short_named_subject = (
        2 <= len(caption_words) <= 5 and phrase(source_caption, head))
    if source_bound and (headline_org_verified or short_named_subject):
        return None
    org = images.find_org(article)
    if org:
        if not any(phrase(t, ev) for t in org[1]):
            return "organization-mismatch"
        if not re.search(r"headquarters|headquarter|總部|entrance|civil aeronautics administration|NTSB", ev, re.I):
            return "organization-subject-unverified"
        try:
            if not images._article_year(article)-10 <= int(im.get("photoYear")) <= images._article_year(article):
                return "stock-age"
        except (TypeError, ValueError):
            return "stock-age-unknown"
        return None
    return "no-primary-visual-entity"


def stock_usage(articles):
    usage = Counter()
    for article in articles:
        seen = set()
        for image in [article.get("image"), *(article.get("images") or [])]:
            if (isinstance(image, dict) and image.get("kind") == "file_photo"
                    and not manual_image(article, image)):
                seen.add(image_key(image))
        usage.update(seen)
    return usage


def enforce_recent(articles_dir=None, cache_path=None):
    """Repair every fresh image before budgets; invalidate rejected cache entries."""
    import images
    from common import DATA_DIR, load_json, save_json
    captions = load_json(DATA_DIR / "image-captions.json", {}).get("images", {})
    cache_path = cache_path or images.CACHE_PATH
    cache = load_json(cache_path, {})
    entries = cache.setdefault("articles", {})
    if articles_dir is None:
        batches = list(images._recent_batches())
    else:
        batches = list(images._recent_batches(articles_dir))
    from roundup_images import expand_batches
    adapters = expand_batches(batches)
    rows = []
    for p, b, adapter in adapters:
        aa = adapter.articles
        for a in aa:
            try:
                if images.parse_iso(a["publishedUtc"]) >= images.now_utc()-images.timedelta(days=7):
                    rows.append((a, p, b))
            except (KeyError, TypeError, ValueError):
                continue
    rows.sort(key=lambda row: (row[0].get("publishedUtc", ""), row[0].get("id", "")), reverse=True)
    usage, changed, decisions = Counter(), set(), []
    for a, p, b in rows:
        if a.get("editorialImageLocked") is True:
            continue
        raw = a.get("image")
        if not raw:
            continue
        reason = rejection_reason(a, raw, captions)
        im = prepare_image(a, raw, captions)
        key = image_key(im)
        is_stock = isinstance(im, dict) and im.get("kind") == "file_photo" and not manual_image(a, im)
        if not reason and is_stock and usage[key] >= MAX_STOCK_REUSE:
            reason = "stock-reuse-limit"
        if reason:
            # Retain source candidates for later caption recovery/retries.
            if isinstance(raw, str) and not manual_image(a, raw):
                a.setdefault("sourceImageCandidates", [{"url": raw, "sources": a.get("sources", [])}])
            a.pop("image", None)
            entries.pop(a.get("id"), None)
            a["imageSelection"] = {"policyVersion": POLICY_VERSION, "status": "fallback", "reason": reason}
            changed.add(p)
            decisions.append({"id": a.get("id"), "reason": reason})
        else:
            if is_stock:
                usage[key] += 1
            if im != raw:
                a["image"] = im
                changed.add(p)
            if a.pop("imageSelection", None) is not None:
                changed.add(p)
    for p, b, adapter in adapters:
        if adapter.sync() or p in changed:
            save_json(p, b)
    if decisions and cache != load_json(cache_path, {}):
        save_json(cache_path, cache)
    print(f"image selection: {len(rows)} recent articles; {len(decisions)} rejected; {len(changed)} batches repaired")
    return decisions


if __name__ == "__main__":
    enforce_recent()
