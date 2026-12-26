"""Regression checks for SKYTICAL news freshness and time semantics."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import build  # noqa: E402
import common  # noqa: E402


def _article(*, published: str, source_published: str) -> dict:
    return {
        "id": "a-20261001-1200-freshness-test",
        "publishedUtc": published,
        "sourcePublishedUtc": source_published,
        "cat": "biz",
        "primarySource": "Test source",
        "zh": {
            "title": "測試新聞",
            "summary": "測試來源時間與補收錄標示。",
            "body": ["這是一則測試新聞。"],
        },
        "en": {
            "title": "Freshness test",
            "summary": "Tests source-time ordering and backfill semantics.",
            "body": ["This is a test story."],
        },
        "sources": [{"name": "Test source", "url": "https://example.com/news"}],
    }


def main() -> None:
    # Official discovery coverage for previously missed high-value sources.
    for key in ("starluxnews", "americannews", "bfu"):
        assert key in common.SOURCES
        source = common.SOURCES[key]
        assert source["kind"] == "official"
        assert source["type"] == "rss"
        assert "news.google.com/rss/search" in source["endpoint"]

    # First site publication drives reader-facing chronology.
    late = build.prep_article(_article(
        published="2026-10-01T12:00Z",
        source_published="2026-09-29T10:00Z",
    ))
    assert late is not None
    assert late["news_dt"].isoformat().startswith("2026-10-01T12:00")
    assert late["source_meta_ts"].startswith("2026-09-29")
    assert late["published_dt"].isoformat().startswith("2026-10-01T12:00")
    assert late["late_ingest"] is True

    fresh = build.prep_article(_article(
        published="2026-10-01T12:00Z",
        source_published="2026-10-01T08:00Z",
    ))
    assert fresh is not None
    assert fresh["late_ingest"] is False

    article_template = (ROOT / "templates" / "article.html").read_text(encoding="utf-8")
    assert "t.lateIngestLabel" in article_template
    assert '"publishedLabel": "SKYTICAL 發布"' in (
        ROOT / "pipeline" / "build.py").read_text(encoding="utf-8")
    assert '"publishedLabel": "SKYTICAL published"' in (
        ROOT / "pipeline" / "build.py").read_text(encoding="utf-8")

    hourly = (ROOT / ".github" / "workflows" / "hourly.yml").read_text(encoding="utf-8")
    briefing = (ROOT / ".github" / "workflows" / "briefing.yml").read_text(encoding="utf-8")
    assert "group: skytical-paid-api-${{ github.ref }}" in hourly
    assert "group: skytical-paid-api-${{ github.ref }}" in briefing
    assert hourly.count("group: skytical-pages-publish") == 1
    # A queued run must start from the branch tip, or its data commit replays
    # hours-old files over manual edits; the site is built after the rebase.
    update = hourly[hourly.index("\n  update:\n"):hourly.index("\n  deploy:\n")]
    assert update.count("uses: actions/checkout@v5\n        with:") == 1
    assert "ref: ${{ github.ref }}" in update
    assert 'git checkout "origin/${GITHUB_REF_NAME}" -- "$path"' not in hourly
    rebase = update.index('git pull --rebase -X theirs origin "${GITHUB_REF_NAME}"')
    assert update.index("python pipeline/paid_budget_sync.py persist\n") < rebase
    assert rebase < update.index("python pipeline/build.py")
    for name in ("copilot.yml", "manual-draft.yml", "rare-aircraft-monitor.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "ref: ${{ github.ref }}" in text, name
    assert briefing.count("group: skytical-pages-publish") == 1

    manual = (ROOT / ".github/workflows/manual-article-deploy.yml").read_text(encoding="utf-8")
    assert "\n  push:" not in hourly.split("jobs:", 1)[0]
    assert 'cron: "45 * * * *"' in hourly and "  workflow_dispatch:" in hourly
    push = manual.split("  push:", 1)[1].split("jobs:", 1)[0]
    for path in (".github/deploy-trigger", "data/articles/scheduled-*.json",
                 "templates/**", "static/**", "public/**", "config/**",
                 "pipeline/**", "requirements.txt"):
        assert f'"{path}"' in push
    assert '"data/**"' not in push
    assert "pipeline/write.py" not in manual and "pipeline/fetch.py" not in manual
    assert "OPENAI_API_KEY" not in manual
    assert 'git fetch --no-tags --depth=1 --filter=blob:none origin "$BASE"' in manual
    assert 'python pipeline/scheduled_news.py --chronology-base "$BASE"' in manual
    publishing = manual.split("\n  deploy:\n", 1)[1]
    assert publishing.index("group: skytical-pages-publish") < publishing.index("ref: ${{ github.ref }}")
    assert publishing.index("python pipeline/scheduled_news.py") < publishing.index("python pipeline/build.py")
    assert publishing.index("python pipeline/build.py") < publishing.index("actions/deploy-pages@v5")

    print("test_news_freshness: OK")


if __name__ == "__main__":
    main()
