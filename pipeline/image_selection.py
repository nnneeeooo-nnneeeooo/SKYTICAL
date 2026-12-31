"""Evidence-based image gate shared by selection, cache repair and rendering.

Search queries and generated subjects are NOT evidence of what a photo shows.
This module performs no network I/O; uncertain automatic images fail closed.
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from html import unescape
from urllib.parse import unquote, urlsplit

from image_policy import article_headline_text, article_lead_text

POLICY_VERSION = 3
MAX_STOCK_REUSE = 2  # per rolling seven-day news window; brand art is exempt

_EVENTS = {
    "press": r"記者會|發表會|說明會|法說會|媒體聯訪|\b(?:press|news) (?:conference|briefing)\b|media briefing",
    "award": r"獲獎|得獎|獲頒|榮獲|頒獎|領獎|獎項|大獎|旅遊獎|航空獎|捧獎|"
             r"\bawards?\b(?! (?:tickets?|travel|miles|space|seats?|flights?|contracts?|\$))|\btroph(?:y|ies)\b",
    "signing": r"簽約|簽署|簽訂|簽字|合作備忘錄|\bsigning\b|\b(?:signs?|signed)\b.{0,55}\b(?:mou|agreement|deal|pact|contract|lease|memorandum)\b",
    "ambassador": r"代言人?|(?:形象|品牌|航線|宣傳|觀光)大使|\b(?:brand |route )?ambassador\b",
    "conference": r"論壇|[峰峯]會|研討會|旅展|博覽會|\b(?:summit|forum|travel fair|expo)\b",
    "opening": r"剪綵|揭牌|開幕典禮|啟用典禮|動土典禮|ribbon.cutting|opening ceremony|groundbreaking ceremony",
    "inaugural": r"首航|開航儀式|\binaugural (?:flight|service|ceremony)\b",
    "delivery": r"交機|交付儀式|接機典禮|\b(?:takes? delivery|delivery ceremony|handover)\b",
}
_EVENT_PATTERNS = {key: re.compile(pattern, re.I) for key, pattern in _EVENTS.items()}
_FILE_OR_ARTWORK = re.compile(
    r"資料照|檔案照|示意|合成|模擬圖|去年|往年|歷屆|非本次|"
    r"\b(?:file (?:image|photo)|archive[ds]?|stock (?:image|photo)|illustration|"
    r"rendering|mockup|last year|previous edition|logo|poster|shutterstock|getty images)\b", re.I)


def event_topics(text):
    return {key for key, pattern in _EVENT_PATTERNS.items() if pattern.search(text)}


def event_focus(article):
    """Only a headline event displaces stock. A briefing in the body may just be a source."""
    head = article_headline_text(article)
    focus = event_topics(head) - {"inaugural", "delivery"}
    if focus == {"signing"} and not re.search(r"儀式|典禮|ceremony", head, re.I):
        # An order for a specific aircraft is also a story about that aircraft.
        import images
        if images.headline_aircraft_types(article):
            return set()
    return focus


def event_detail(head, caption, aliases):
    """Independent detail beyond company and event type, for uncited releases."""
    def details(text):
        for alias in sorted(aliases, key=len, reverse=True):
            text = re.sub(re.escape(alias), " ", text, flags=re.I)
        for pattern in _EVENT_PATTERNS.values():
            text = pattern.sub(" ", text)
        return re.sub(r"宣布|宣佈|舉辦|出席|舉行|合作|持續|航空公司|航空|今年|正式|共同|首次|首度|活動|現場|擔任", " ", text)
    title, description = details(head), details(caption)
    return any(term in description for term in re.findall(r"(?=([一-鿿]{3}))", title))


def event_caption_matches(article, caption):
    """An image's own caption must identify both the action and a participant."""
    import images
    topics = event_topics(caption)
    if not topics or _FILE_OR_ARTWORK.search(caption):
        return False
    head = article_headline_text(article)
    focus = event_focus(article) or event_topics(head) or event_topics(article_lead_text(article))
    if not focus.intersection(topics):
        return False
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", caption))
    if years and not years.intersection({str(images._article_year(article)),
                                        *re.findall(r"(?<!\d)20\d{2}(?!\d)", head)}):
        return False
    airline = images.find_airline(article)
    aliases = images._airline_aliases(airline) if airline else []
    entities = article.get("entities") or {}
    named = [name for key in ("organizations", "airports", "manufacturers")
             for name in entities.get(key) or []
             if isinstance(name, str) and phrase(name, head)]
    if re.search(r"民航局|民用航空局|\bCAA\b", head, re.I):
        named.extend(("民航局", "民用航空局", "CAA"))
    if not any(phrase(name, caption) for name in (aliases or named)):
        return False
    if "award" in focus:
        for names in (("Skytrax",), ("APEX",), ("World Travel Awards", "世界旅遊獎"), ("AirlineRatings",)):
            if any(phrase(n, head) for n in names) and not any(phrase(n, caption) for n in names):
                return False
    if "ambassador" in focus and re.search("[一-鿿]", caption) and re.search("[一-鿿]", head):
        if not event_detail(head, caption, aliases):
            return False
    for key in ("people", "persons", "locations"):
        subjects = [s for s in entities.get(key) or [] if isinstance(s, str) and phrase(s, head)]
        if subjects and not any(phrase(s, caption) for s in subjects):
            # A caption in the other language cannot disprove a named entity.
            if any(bool(re.search("[一-鿿]", s)) == bool(re.search("[一-鿿]", caption)) for s in subjects):
                return False
    return True


def normalized(value):
    return _normalized(str(value or ""))


@lru_cache(maxsize=512)
def _normalized(value):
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
    if p.hostname == "www.aerotime.aero":
        path = re.sub(r"(\.(?:jpe?g|png))\.webp$", r"\1", path, flags=re.I)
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
    from image_policy import (article_context_text,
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
    if im.get("matched") == "source:cna-business":
        from source_images import business_photo_bound
        if not business_photo_bound(article, im):
            return "publisher-image-rights-unverified"
        source_bound = True
    if im.get("matched") == "source:boeing":
        from source_images import boeing_photo_bound
        if not boeing_photo_bound(im):
            return "publisher-image-rights-unverified"
    focus = event_focus(article)
    # A named agency's headquarters can remain a disclosed fallback; its
    # supplier's or a member airline's aircraft cannot stand in for the event.
    event = (im.get("kind") == "event_photo" or
             ("ambassador" in focus and im.get("kind") == "source_image"
              and im.get("matched") in {"source:official", "source:cna-business"}))
    if (focus and not event
            and not (im.get("provider") == "Wikimedia Commons" and images.find_org(article)
                     and re.search(r"\bheadquarters\b|總部", ev, re.I))):
        return "event-not-depicted"
    reg = images.find_registration(article)
    # "United Aircraft Corporation" is not United Airlines.
    if (re.search(r"(?<![A-Za-z])S?SJ[- ]?100(?![0-9])", head, re.I)
            and re.search(r"United Airlines", ev, re.I)
            and not re.search(r"United Airlines", head, re.I)):
        return "airline-mismatch"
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
    if event and not source_bound:
        return "unbound-event-photo"
    # A publisher caption and credit identify a photo, but do not grant reuse.
    # CNA explicitly reserves its images; do not publish an unlicensed embed.
    if im.get("provider") == "中央社 CNA" and not im.get("license"):
        return "publisher-image-rights-unverified"
    if event and (focus or im.get("matched") in {"source:cna-business", "source:boeing", "source:official"}):
        from source_images import official_provider
        if not event_caption_matches(article, ev):
            return "event-caption-unverified"
        official = (official_provider(im.get("link")) or
                    (im.get("provider") == "交通部民用航空局"
                     and urlsplit(im["link"]).hostname in images._CAA_HOSTS))
        if not im.get("credit") or not (official or im.get("license")):
            return "publisher-image-rights-unverified"
    stock = not event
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
    if event:
        event_evidence = ev if focus else f"{ev} {im.get('subject') or ''}"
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


def enforce_recent(articles_dir=None, cache_path=None, *, batches=None):
    """Repair every fresh image before budgets; invalidate rejected cache entries."""
    import images
    from common import DATA_DIR, load_json, save_json
    captions = load_json(DATA_DIR / "image-captions.json", {}).get("images", {})
    cache_path = cache_path or images.CACHE_PATH
    cache = load_json(cache_path, {})
    entries = cache.setdefault("articles", {})
    previous_count = len(entries)
    if batches is None:
        batches = list(images._recent_batches() if articles_dir is None
                       else images._recent_batches(articles_dir))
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
        if a.get("images") and not manual_image(a, raw) and event_focus(a):
            # Repair both fields even when lookup budgets are exhausted.
            # A valid body photo may already be behind a stale stock cover.
            from image_galleries import verified
            photos = verified(a, [raw, *a["images"]], captions)
            if photos != a["images"] or (photos and photos[0] != raw):
                a["images"] = photos
                if photos:
                    a["image"] = raw = photos[0]
                entries.pop(a.get("id"), None)
                changed.add(p)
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
    if len(entries) != previous_count:
        save_json(cache_path, cache)
    print(f"image selection: {len(rows)} recent articles; {len(decisions)} rejected; {len(changed)} batches repaired")
    return decisions


if __name__ == "__main__":
    enforce_recent()
