"""Offline selection and rendered-link checks for the homepage right rail."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import build
from site_snapshot import ensure_site


def test_taiwan_sidebar_selection():
    now = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)

    def article(title, hours, body=""):
        return {
            "id": title, "published_dt": now - timedelta(hours=hours),
            "source": "Test source",
            "zh": {"title": title, "summary": "", "body": [body]},
            "en": {"title": title, "summary": "", "body": [body]},
        }

    local = [article(f"星宇航空新增航線 {index}", index) for index in range(7)]
    excluded = [
        article("Taiwan airport old announcement", 169),
        article("華航未來消息", -1),
        article("Cathay Pacific announces new London flights", 1),
        article("US TSA announces security policy", 1),
        article("Boeing quarterly earnings", 1, body="臺灣、Taiwan"),
    ]
    selected = build.taiwan_sidebar_articles(list(reversed(local)) + excluded, now)
    assert selected == local[:5]
    assert build.taiwan_sidebar_articles(excluded, now) == []
    assert build.taiwan_sidebar_articles([], now) == []
    boundary = article("EVA Air fleet update", 168)
    assert build.taiwan_sidebar_articles([boundary], now) == [boundary]


def test_mobile_feed_date_uses_taipei_publication_day():
    article = build.prep_article({
        "id": "a-mobile-date", "publishedUtc": "2026-10-30T17:30:00Z",
        "sortDateOnly": True,
        "cat": "ops", "zh": {"title": "臺灣航空新聞", "body": ["正文"]},
        "sources": [{"name": "Test", "url": "https://example.com/news"}],
    })
    zh = build.art_view(article, "zh")
    en = build.art_view(article, "en")
    assert zh["time"] == en["time"] == "10/31"
    assert zh["published_iso"] == article["published_iso"]


def test_rendered_sidebar():
    ensure_site(build)
    for lang, prefix in (("zh", ""), ("en", "en/")):
        path = build.SITE_DIR / prefix / "index.html"
        soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        rows = soup.select(".home-feed-row")
        news_path = build.SITE_DIR / prefix / "news" / "index.html"
        news = BeautifulSoup(news_path.read_text(encoding="utf-8"), "html.parser")
        for listing, cards, source_selector, category_selector, time_selector in (
            (soup, rows, ".feed-source", ".feed-time + .feed-category", ".feed-time"),
            (news, news.select(".feed-row--illustrated"), ".news-story-source",
             ".news-story-meta > .tag:has(+ .news-story-time)", ".news-story-time"),
        ):
            assert cards
            assert not listing.select_one(".feed-day-heading, [data-feed-day]")
            for card in cards:
                assert card.select_one(":scope > .news-thumbnail img[data-fallback]")
                assert card.select_one(source_selector).get_text(strip=True)
                assert not card.select_one(".news-image-credit")
                assert card.select_one(category_selector).get_text(strip=True)
                assert card.select_one(time_selector).get_text(strip=True)
        filters = soup.select("[data-filter-cat]")
        assert len(filters) > 1
        assert [button["data-filter-cat"] for button in filters if button["aria-pressed"] == "true"] == ["all"]
        assert soup.select_one(".nav-link-briefing")
        rail = soup.select_one(".rail-right")
        assert rail.select_one("#taiwan-focus-heading").text == build.L[lang]["taiwanFocusTitle"]
        assert rail.select_one("#explore-topics-heading").text == build.L[lang]["exploreTopics"]
        assert len(rail.select(".rail-story")) <= 5
        assert rail.select(".rail-story") or rail.select_one(".rail-empty")
        topics = rail.select(".rail-topics a")
        assert len(topics) == len(build.TOPICS)
        for link in rail.select(".rail-story, .rail-more, .rail-topics a"):
            url = link["href"]
            assert url.startswith(f"/{prefix}")
            assert (build.SITE_DIR / url.lstrip("/") / "index.html").is_file()
        for timestamp in rail.select(".rail-story time"):
            assert build.parse_iso(timestamp["datetime"])


def test_compact_attribution_preserves_article_references():
    import json
    raw = json.loads((ROOT / "data" / "articles" /
                     "manual-cal-b18306-lease-return-20261021.json").read_text())
    article = raw["articles"][0]
    assert article["primarySource"] == "Flightradar24"
    assert len(article["sources"]) == 3
    assert article["sources"][0]["url"].endswith("/b-18306")
    for prefix in ("", "en/"):
        home = BeautifulSoup((build.SITE_DIR / prefix / "index.html").read_text(
            encoding="utf-8"), "html.parser")
        public_id = build.public_article_id(article["id"])
        row = home.select_one(f'.feed-row[href="/{prefix}news/{public_id}/"]')
        if row:  # This report eventually ages out of the homepage feed.
            assert row.select_one(".feed-source").text.strip() == "Flightradar24"
        page = build.SITE_DIR / prefix / "news" / public_id / "index.html"
        soup = BeautifulSoup(page.read_text(encoding="utf-8"), "html.parser")
        for source in article["sources"]:
            assert soup.find("a", href=source["url"])


if __name__ == "__main__":
    test_taiwan_sidebar_selection()
    test_mobile_feed_date_uses_taipei_publication_day()
    test_rendered_sidebar()
    test_compact_attribution_preserves_article_references()
    print("test_home_sidebar: 4 passed")
