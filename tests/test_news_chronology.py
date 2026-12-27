"""Chronological feeds and search must agree with the displayed news time."""
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader, StrictUndefined

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import build


def test_news_chronology():
    def article(id, published, source=None, sort=None):
        row = {
            "id": id, "publishedUtc": published, "cat": "ops",
            "zh": {"title": "台灣虎航接收A320neo客機", "body": ["交機新聞。"]},
            "sources": [{"name": "Test", "url": "https://example.com/news"}],
        }
        if source is not None:
            row["sourcePublishedUtc"] = source
        if sort is not None:
            row["sortUtc"] = sort
        return row

    rows = [
        article("older-late-generated", "2026-10-01T02:00:00Z",
                "2026-09-28T08:00:00Z"),
        article("newer-manual", "2026-09-30T08:50:00Z",
                "2026-09-30T08:50:00Z", "2026-09-20T00:00:00Z"),
        article("no-source-time", "2026-09-29T08:00:00Z"),
        article("invalid-source-time", "2026-09-27T08:00:00Z", "invalid"),
        article("date-only-source", "2026-10-01T03:00:00Z",
                "2026-09-26T00:00:00Z", "2026-09-26T00:00:00Z")
        | {"sourceDateOnly": True, "sortDateOnly": True},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "fixture.json").write_text(json.dumps({"articles": rows}))
        with (patch.object(build, "ARTICLES_DIR", folder),
              patch.object(build, "normalize_article_record",
                           wraps=build.normalize_article_record) as normalize):
            collected = build.collect_articles()
        assert normalize.call_count == len(rows)
    assert [a["id"] for a in collected] == [
        "older-late-generated", "no-source-time", "invalid-source-time",
        "date-only-source", "newer-manual",
    ]
    by_id = {a["id"]: a for a in collected}
    date_only = by_id["date-only-source"]
    assert date_only["meta_ts"] == date_only["source_meta_ts"] == "2026-09-26"
    assert date_only["news_iso"] == "2026-09-26"
    assert date_only["published_meta_ts"] == "2026-10-01 11:00 AM UTC+8"
    assert by_id["invalid-source-time"]["source_meta_ts"] is None
    for prepared in collected:
        indexed = build.search_index_item(prepared, [])
        assert build.parse_iso(indexed["published"]) == prepared["news_dt"]
    assert by_id["newer-manual"]["published_iso"] == "2026-09-30T08:50:00Z"
    revised = rows[-1] | {"updatedUtc": "2026-10-02T08:00:00Z",
                          "sourcePublishedUtc": "2026-10-02T01:00:00Z",
                          "sourceDateOnly": False}
    followup = build.prep_article(revised)
    assert followup["news_dt"] == date_only["news_dt"]
    assert followup["news_iso"] == date_only["news_iso"]
    assert followup["show_news_time"]
    flashes = build.prep_flashes([
        {"timeUtc": a["published_iso"], "articleId": a["id"], "zh": a["id"]}
        for a in collected
    ], set(by_id), {a["id"]: (a["news_dt"], a["news_date_only"]) for a in collected})
    assert [flash["articleId"] for flash in flashes] == list(by_id)


def test_wsi_opening_article_public_and_searchable():
    # Regression: a source file existing is not enough; users must be able to
    # find the opening by the airport's name and IATA code.
    repository = Path(__file__).resolve().parents[1]
    canonical_path = repository / "data" / "articles" / "scheduled-western-sydney-airport-opens-20261025.json"
    duplicate_path = repository / "data" / "articles" / "2026-10-25T10.json"
    canonical = json.loads(canonical_path.read_text(encoding="utf-8"))["articles"][0]
    duplicate = json.loads(duplicate_path.read_text(encoding="utf-8"))["articles"][0]
    assert canonical["id"] == "a-western-sydney-airport-opens-20261025"
    assert canonical.get("archived") is not True
    assert duplicate.get("archived") is True
    assert "西雪梨國際機場" in canonical["zh"]["title"]
    assert "WSI" in canonical["zh"]["title"]
    assert "10月25日" in canonical["zh"]["title"]
    assert "1,000萬" in canonical["zh"]["summary"]
    assert "8,000萬" in canonical["zh"]["summary"]
    assert "7月下旬" in " ".join(canonical["zh"]["body"])
    prepared = build.prep_article(canonical)
    assert prepared is not None
    assert build.prep_article(duplicate) is None
    source_urls = {source["url"] for source in canonical["sources"]}
    assert all(fact["sourceUrl"] in source_urls for fact in canonical["scheduledNews"]["facts"])
    record = build.search_index_item(prepared, [])
    assert record["id"] == canonical["id"]
    assert "WSI" in record["title"]["zh"]
    assert "西雪梨國際機場" in record["title"]["zh"]
    assert record["url"]["zh"].endswith("/news/a-western-sydney-airport-opens-20261025/")
    assert build.parse_iso(record["published"]).date().isoformat() == "2026-10-25"


def test_flash_dates_and_marquee_accessibility():
    # Taipei has crossed midnight while UTC is still on the previous day.
    now = datetime(2026, 10, 24, 16, 30, tzinfo=timezone.utc)
    rows = [
        {"timeUtc": "2026-10-24T16:15Z", "articleId": "today",
         "zh": "今日快訊", "en": "Today's flash", "hot": True},
        {"timeUtc": "2026-10-24T15:59Z", "articleId": "yesterday",
         "zh": "昨日快訊", "en": "Yesterday's flash"},
        {"timeUtc": "2026-10-22T10:54Z", "articleId": "older",
         "zh": "舊快訊", "en": "Older flash"},
    ]
    with patch.object(build, "now_utc", return_value=now):
        flashes = build.prep_flashes(rows, {"today", "yesterday", "older"})
    assert [f["time"] for f in flashes] == ["12:15 AM", "10/24", "10/22"]
    env = Environment(loader=FileSystemLoader(build.TEMPLATES_DIR),
                      undefined=StrictUndefined, autoescape=True)
    for lang in ("zh", "en"):
        ticker = build.flash_view(flashes, lang, {"today"})
        assert ticker[0]["hot"] and ticker[0]["priority"]
        assert ticker[1]["url"] == build.page_url(lang, "news/yesterday/")
        context = build.base_ctx(
            lang, "home", "", title="Test", description="Test", ticker=ticker,
            build={"date": "2026-10-25", "utc_hm": "4:30 PM",
                   "tpe_hm": "12:30 AM", "stamp": "2026-10-24 4:30 PM"})
        soup = BeautifulSoup(env.get_template("base.html").render(**context),
                             "html.parser")
        original, duplicate = soup.select(".ticker-pass")
        assert not original.has_attr("aria-hidden")
        assert duplicate["aria-hidden"] == "true"
        assert len(original.select("a")) == len(duplicate.select("a")) == 3
        assert all(a.get("tabindex") is None for a in original.select("a"))
        assert all(a.get("tabindex") == "-1" for a in duplicate.select("a"))
        assert [a["href"] for a in original.select("a")] == [
            a["href"] for a in duplicate.select("a")]
        assert [t.text for t in original.select(".ticker-time")] == [
            "12:15 AM", "10/24", "10/22"]


def test_live_flash_uses_editorial_titles_without_rewriting_custom_copy():
    now = datetime(2026, 10, 24, 16, 30, tzinfo=timezone.utc)
    rows = [
        {"timeUtc": "2026-10-24T16:15Z", "articleId": "edited",
         "zh": "更正前的快訊", "en": "Old flash", "hot": True, "pinned": True},
        {"timeUtc": "2026-10-24T16:14Z", "articleId": "custom",
         "zh": "自訂快訊", "en": "Custom flash"},
        {"timeUtc": "2026-10-24T16:13Z",
         "zh": "未連結快訊", "en": "Unlinked flash"},
        {"timeUtc": "2026-10-24T16:12Z", "articleId": "zh-only",
         "zh": "舊標題", "en": "Not available", "availableLanguages": ["zh"]},
        {"timeUtc": "2026-10-24T16:11Z", "articleId": "archived",
         "zh": "已封存", "en": "Archived"},
    ]
    editorial = {
        "edited": {"available_languages": ["zh", "en"],
                   "zh": {"title": "更正後的標題"},
                   "en": {"title": "Corrected title"}},
        "zh-only": {"available_languages": ["zh"], "zh": {"title": "中文更正"}},
    }
    known = {"edited", "custom", "zh-only"}
    with patch.object(build, "now_utc", return_value=now):
        original = build.prep_flashes(rows, known)
        corrected = build.prep_flashes(rows, known, editorial_articles=editorial)

    fields = ("time", "dt", "hot", "pinned", "articleId", "available_languages")
    assert [[f[k] for k in fields] for f in corrected] == [
        [f[k] for k in fields] for f in original]
    assert [f["text"] for f in build.flash_view(corrected, "zh")] == [
        "更正後的標題", "自訂快訊", "未連結快訊", "中文更正"]
    assert [f["text"] for f in build.flash_view(corrected, "en")] == [
        "Corrected title", "Custom flash", "Unlinked flash"]
    assert rows[0]["en"] == "Old flash"


if __name__ == "__main__":
    test_news_chronology()
    test_wsi_opening_article_public_and_searchable()
    test_flash_dates_and_marquee_accessibility()
    test_live_flash_uses_editorial_titles_without_rewriting_custom_copy()
    print("PASS news chronology, flash dates and marquee accessibility")
