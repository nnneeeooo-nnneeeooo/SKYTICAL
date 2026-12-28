"""Select up to five verified results, ranked for article carousels.

The network budget limits jobs; each article displays at most five photos.
Manual galleries use the same `images` list; `image` remains the feed cover.
"""
from datetime import timedelta
from urllib.parse import urlsplit

from common import DATA_DIR, load_json, now_utc, parse_iso, save_json
from image_selection import (event_caption_matches, event_focus, image_key, manual_image,
                             prepare_image, rejection_reason, stock_usage)

CACHE_PATH = DATA_DIR / "image-galleries.json"
VERSION = 4
MAX_IMAGES = 5
JOBS_PER_RUN = 8


def direct_event(article, image):
    return (image.get("kind") in {"event_photo", "source_image"}
            and event_caption_matches(article, image.get("sourceCaption") or ""))


def rank(article, image):
    """Event > exact registration > airline/model > location > generic stock."""
    import images
    from image_selection import evidence, model_matches, phrase
    text = evidence(image)
    registration = images.find_registration(article)
    airline, model = images.find_airline(article), images.find_aircraft_type(article)
    same_airline = bool(airline and any(phrase(alias, text) for alias in images._airline_aliases(airline)))
    same_model = bool(model and model_matches(model, text))
    return (direct_event(article, image), image.get("kind") == "event_photo",
            bool(registration and phrase(registration, text)),
            same_airline and same_model, same_model, same_airline,
            image.get("link") in {s.get("url") for s in article.get("sources", []) if isinstance(s, dict)})


def verified(article, candidates, captions=None):
    """Fail closed for every photo, deduplicate resize variants, keep stable ties."""
    found = {}
    for raw in candidates:
        image = prepare_image(article, raw, captions)
        if not isinstance(image, dict) or rejection_reason(article, image, captions):
            continue
        key = image_key(image)
        if not key:
            continue
        try:
            if urlsplit(str(image.get("url", ""))).scheme not in {"http", "https"}:
                continue
        except ValueError:
            continue
        if key not in found or (direct_event(article, image) and not direct_event(article, found[key])):
            found[key] = image
    limit = 1 if article.get("_galleryLimit") == 1 else MAX_IMAGES
    photos = sorted(found.values(), key=lambda image: rank(article, image), reverse=True)
    if photos and direct_event(article, photos[0]) and not article.get("editorialImageLocked"):
        photos = [im for im in photos if direct_event(article, im) or manual_image(article, im)]
    return photos[:limit]


def collect(article, usage=None):
    import images
    from source_images import lookup_source_photos
    candidates = [article.get("image"), *(article.get("images") or [])]
    try:
        candidates.extend(lookup_source_photos(article))
    except Exception as exc:
        print(f"gallery: source lookup: {type(exc).__name__}")
    if event_focus(article) or any(isinstance(im, dict) and direct_event(article, im) for im in candidates):
        photos = verified(article, candidates)
        if event_focus(article) or (photos and direct_event(article, photos[0])):
            return photos
    airline = images.find_airline(article)
    model = images.find_aircraft_type(article)
    airport = images.find_airport(article)
    queries = []
    generic_exterior = False
    if images.prefer_airport(article, airport, model):
        query, tokens, subject = airport
        queries.append((query, tokens, dict(subject=subject, require_all=True,
                                            reject_title_re=images.BAD_AIRPORT_TITLE_RE)))
    elif model:
        query = images.aircraft_query(article, airline, model)
        queries.append((query, [airline] if airline else [],
                        dict(subject=query.removesuffix(" aircraft"), require_all=True,
                             prefer_landscape=True, reject_title_re=(
                                 images.BAD_AIRCRAFT_TITLE_RE if airline else images._BAD_AIRLINE_IMAGE_RE))))
    elif airline:
        models = images.preferred_airline_models(article, airline)
        for representative in models[:images.MAX_PROFILE_MODEL_QUERIES]:
            queries.append((f"{airline} {representative}", [airline],
                            dict(subject=f"{airline} {representative}", require_all=True,
                                 required_model=representative, prefer_recent=True,
                                 prefer_landscape=True,
                                 min_year=images._article_year(article)-images.GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
                                 reject_title_re=images._BAD_AIRLINE_IMAGE_RE)))
        if not models and images.airline_visual_role(article) != "cargo":
            generic_exterior = True
            queries.append((f"{airline} aircraft exterior", [airline],
                            dict(subject=airline, prefer_recent=True,
                                 min_year=images._article_year(article)-images.GENERIC_AIRLINE_MAX_PHOTO_AGE_YEARS,
                                 reject_title_re=images._BAD_AIRLINE_IMAGE_RE)))
    for query, tokens, kwargs in queries:
        try:
            candidates.extend(images.lookup_commons(query, tokens, article=article,
                                                     usage=usage, all_matches=True, **kwargs) or [])
        except Exception as exc:
            print(f"gallery: Commons lookup: {type(exc).__name__}")
    photos = verified(article, candidates)
    if generic_exterior and not photos:
        try:
            photos = verified(article, images.lookup_commons_airline_exterior(
                article, airline, usage=usage, all_matches=True) or [])
        except Exception as exc:
            print(f"gallery: Commons airline lookup: {type(exc).__name__}")
    if not photos and (airline or model or airport):
        try:
            photos = verified(article, list(images.commons_stock_candidates(article, usage=usage)))
        except Exception as exc:
            print(f"gallery: Commons category lookup: {type(exc).__name__}")
    return photos


def main(*, recent=None):
    import images
    from roundup_images import expand_batches
    batches = expand_batches(images._recent_batches() if recent is None else recent)
    cache = load_json(CACHE_PATH, {})
    covers = load_json(images.CACHE_PATH, {}).get("articles", {})
    now = now_utc()
    usage = stock_usage([a for _, _, adapter in batches for a in adapter.articles])
    attempted = filled = 0
    changed_batches = [False] * len(batches)
    # Schedule empty slots first across every recent batch, preserving the
    # adapter/article order within each priority class.
    jobs = [(batch_index, article)
            for batch_index, (_, _, adapter) in enumerate(batches)
            for article in adapter.articles
            if not article.get("editorialImageLocked")
            and not manual_image(article, article.get("image"))
            and article.get("articleFormat") != "roundup"]
    jobs.sort(key=lambda job: bool(job[1].get("image") or job[1].get("images")))
    for batch_index, article in jobs:
        art_id = article.get("id")
        entry = cache.get(art_id) or {}
        try:
            if entry.get("version") == VERSION and parse_iso(entry["retryUtc"]) > now:
                continue
            # A negative cover lookup has already tried stock. Only a cited
            # publisher can still expose additional captioned body pictures.
            cover = covers.get(art_id) or {}
            if (not article.get("image") and not article.get("images")
                    and cover.get("status") == "none" and not images.source_cache_key(article)
                    and parse_iso(cover["next_retry_utc"]) > now):
                continue
        except (KeyError, TypeError, ValueError):
            pass
        if attempted >= JOBS_PER_RUN:
            break
        attempted += 1
        photos = collect(article, usage)
        cache[art_id] = {"version": VERSION, "checkedUtc": now.isoformat(),
                         "retryUtc": (now + timedelta(hours=24 if photos else 6)).isoformat()}
        if photos and (article.get("images") != photos or article.get("image") != photos[0]):
            filled += not article.get("image")
            previous_usage = stock_usage([article])
            article["images"], article["image"] = photos, photos[0]
            article.pop("imageSelection", None)
            usage.subtract(previous_usage)
            usage.update(stock_usage([article]))
            changed_batches[batch_index] = True
    for index, (path, batch, adapter) in enumerate(batches):
        if adapter.sync() or changed_batches[index]:
            save_json(path, batch)
    if attempted:
        save_json(CACHE_PATH, cache)
    print(f"gallery: checked {attempted} image jobs; {filled} empty slot(s) filled")
    return 0
