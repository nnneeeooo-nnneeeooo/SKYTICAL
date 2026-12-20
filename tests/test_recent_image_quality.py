"""Fail closed when the current seven-day data contains an unsafe image."""
from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import images  # noqa: E402
from admin_page import editorial_article
from image_galleries import verified
from image_selection import image_key, MAX_STOCK_REUSE, manual_image  # noqa: E402
from collections import Counter
from image_policy import (  # noqa: E402
    article_is_airport_operations,
    article_is_drone_story,
)


def main() -> int:
    cutoff = images.now_utc() - timedelta(days=images.MAX_ARTICLE_AGE_DAYS)
    total = with_image = structured = filtered = 0
    failures: list[str] = []
    usage = Counter()
    for path in sorted(images.ARTICLES_DIR.glob("*.json")):
        batch = json.loads(path.read_text(encoding="utf-8"))
        from roundup_images import ImageBatch
        visible = []
        for raw in batch.get("articles") or []:
            resolved = editorial_article(raw, images.ARTICLES_DIR.parent)
            if not resolved.get("archived"):
                visible.extend((job, resolved is not raw)
                               for job in ImageBatch([resolved]).articles)
        for article, overridden in visible:
            try:
                published = images.parse_iso(str(article.get("publishedUtc")))
            except (TypeError, ValueError):
                continue
            if published < cutoff:
                continue
            total += 1
            image = article.get("image")
            if overridden:
                # The renderer filters editorial candidates too. A blocked
                # override is a fallback, never a successful automatic match.
                gallery = verified(article, [image, *(article.get("images") or [])])
                if image and not gallery:
                    filtered += 1
                    print(f"blocked editorial image: {article['id']}")
                image = gallery[0] if gallery else None
            if not image:
                continue
            with_image += 1
            if isinstance(image, dict):
                structured += 1
            matched = str(image.get("matched") or "") if isinstance(image, dict) else ""
            valid = images.existing_image_matches(article, image)
            if (isinstance(image, dict) and image.get("kind") == "file_photo"
                    and not manual_image(article, image)):
                usage[image_key(image)] += 1
                valid = valid and usage[image_key(image)] <= MAX_STOCK_REUSE
            if matched.casefold().startswith("airport:"):
                valid = valid and article_is_airport_operations(article)
            if matched.casefold().startswith("topic:drone"):
                valid = valid and article_is_drone_story(article)
            if not valid:
                failures.append(str(article.get("id") or path.name))

    print(
        f"recent image audit: {total} article(s), {with_image} with image, "
        f"{structured} structured, {len(failures)} unsafe, {filtered} editorial fallback(s)"
    )
    if failures:
        print("unsafe: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
