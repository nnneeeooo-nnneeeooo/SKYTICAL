"""Offline regressions for the December editorial reviews."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import news_retry
import write
from admin_page import override_path
from scheduled_news import copy_problem

NOW = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
SOURCE = "https://example.org/a"


def story(zh, en):
    return {"zh": {"title": zh}, "en": {"title": en}}


@pytest.mark.parametrize("claim,quote,reason", [
    ("Qantas launched the service.", "Qantas is set to launch a service.", "scheduled_not_flown"),
    ("Qantas plans to launch a service.", "Qantas is set to launch a service.", None),
    ("The engine failed.", "Pilots received an engine warning.", "warning_not_failure"),
    ("Pilots received an engine warning.", "Pilots received an engine warning.", None),
])
def test_certainty(claim, quote, reason):
    assert copy_problem({}, [{"claim": claim, "sourceQuote": quote}], []) == reason


@pytest.mark.parametrize("zh,en,reason", [
    ("加寬座位", "Extra legroom", "pitch_not_width"),
    ("座距而非座寬", "Seat pitch, not seat width", None),
    ("永久停航", "Seasonal route", "seasonal_not_permanent"),
    ("並非永久停航", "Shorter seasonal service", None),
    ("美國航空重啟50座客機", "US airlines revive small jets", "industry_not_carrier"),
    ("美國航空業重啟50座客機", "US airlines revive small jets", None),
    ("美國航空增班", "American Airlines adds flights", None),
])
def test_bilingual_scope(zh, en, reason):
    assert copy_problem(story(zh, en), [], []) == reason


def test_percentage_scope_and_attribution():
    facts = [dict(claim="proposal for a 10 percent duty")]
    assert not copy_problem(story("擬課10%關稅", "Proposed tariff"), facts, [SOURCE])
    row = story("虛構航空準點率88.88%居首", "Fictional Air tops Cirium rankings")
    quote = {"sourceQuote": "88.88% on time"}
    assert copy_problem(row, [dict(quote, evidenceScope="archive")], [SOURCE]) == "unsupported_percentage"
    assert copy_problem(row, [quote], ["https://cirium.com.example.org/"]) == "attribute_ranking"
    assert not copy_problem(row, [quote], ["https://www.cirium.com/"])
    row["zh"]["title"] = "媒體報導虛構航空準點率88.88%居首"
    assert copy_problem(row, [quote], [SOURCE]) == "attribute_ranking"
    row["en"]["title"] = "Report: Fictional Air tops Cirium rankings"
    assert not copy_problem(row, [quote], [SOURCE])


def test_civil_booking_not_military():
    row = story("交通部民用航空局規劃離島加班機", "CAA announces extra flights")
    assert copy_problem(dict(row, cat="mil"), [], []) == "civil_category"
    assert not copy_problem(dict(row, cat="ops"), [], [])


@pytest.mark.parametrize("text,reason", [
    ("Guangzhou, March 22, 2004 – Embraer today announced", "stale_release"),
    ("The company announced today", "missing_release_date"),
    ("December 30, 2026 – Company announced", None),
    ("Deliveries by December 30, 2026 are planned", "unclear_dateline"),
])
def test_release_date_not_feed(text, reason):
    item = dict(url="https://www.embraer.com/media-center/en/?mediatype=NEWS&detail=31392",
                fulltext=text, publishedUtc=NOW.isoformat())
    assert write._release_date_problem({"items": [item]}, NOW) == reason
    assert not write._release_date_problem({"items": [dict(item, backgroundCompanion=True)]}, NOW)


def test_two_sources_one_directive():
    existing = dict(story("適航指令2026-26-02", "FAA orders Boeing 757 inspections for wing cracks"),
                    id="old", publishedUtc=NOW.isoformat())
    text = "FAA requires 757-200 wing crack inspections"
    assert write._directive_overlap(text, [{"article": existing}], [], NOW) == "old"
    assert write._directive_overlap("AD 2026-26-02", [], [existing], NOW) == "old"
    assert not write._directive_overlap(text + " AD 2026-26-03", [], [existing], NOW)
    assert not write._directive_overlap(text.replace("757", "737"), [], [existing], NOW)
    assert not write._directive_overlap(text, [], [existing], NOW + timedelta(days=8))


def test_local_hold_not_rebilled_on_same_feed(tmp_path, monkeypatch):
    monkeypatch.setattr(news_retry, "DATA_DIR", tmp_path)
    item = {"title": "Flight", "url": SOURCE, "fulltext": "private source content"}
    group = {"id": "one", "items": [item]}
    ledger = news_retry.RetryLedger(NOW)
    ledger.hold_quality(group, "scheduled_not_flown")
    ledger.save()
    assert "private source content" not in ledger.path.read_text()
    ledger = news_retry.RetryLedger(NOW + timedelta(hours=7))
    retry = {"id": "two", "items": [{"title": "Flight", "url": SOURCE}]}
    assert not ledger.plan([retry], 1)[0]
    retry["items"][0]["title"] += " confirmed"
    assert ledger.plan([retry], 1)[0]
    retry["items"].append({"url": SOURCE + "2"})
    assert ledger.plan([retry], 1)[0]


def test_override_with_original_byline_is_protected(tmp_path, monkeypatch):
    monkeypatch.setattr(write, "ARTICLES_DIR", tmp_path / "articles")
    monkeypatch.setattr(write, "DATA_DIR", tmp_path)
    write.ARTICLES_DIR.mkdir()
    base = {"id": "a-test", "writer": "openai:test"}
    (write.ARTICLES_DIR / "test.json").write_text(json.dumps({"articles": [base]}))
    path = tmp_path / override_path(base["id"])
    path.parent.mkdir()
    path.write_text(json.dumps(base))
    assert write._is_editorially_managed(write._load_existing_articles()[0]["article"])
    assert not write._is_editorially_managed(base)
    assert write._is_editorially_managed(dict(base, writer="editorial:ChatGPT"))


def test_embedded_photo_needs_permission():
    import build
    photo = dict(provider="AeroTime", matched="source:aerotime",
                 url="https://example.org/photo.jpg", subject="Air Canada 787")
    assert build.normalize_image(photo) is None
    assert build.normalize_image(dict(photo, license="CC BY 4.0")) is not None


def test_incident_follows_verified_archive_without_changing_source():
    import build

    redirects = build.article_redirects([{"id": "a-live", "redirect_from": ["a-old"]}])
    original = [{"date": "2026-12-29", "articleId": "a-old"},
                {"date": "2026-12-29", "articleId": "a-missing"}]
    rows = build.prep_incidents(original, redirects)
    assert original[0]["articleId"] == "a-old"
    for lang in ("zh", "en"):
        views = build.inc_view(rows, lang, NOW, {"a-live"})
        assert views[0]["url"] == build.page_url(lang, "news/a-live/")
        assert views[1]["url"] is None


def test_secondary_incident_requires_attribution_in_both_previews():
    row = dict(story("班機折返", "Flight turns back"), cat="safety")
    urls = ["https://simpleflying.com/story", "https://www.simpleflying.com/update"]
    row["zh"]["summary"] = "航司表示班機已折返。"
    row["en"]["body"] = ["The airline said the aircraft returned."]
    assert copy_problem(row, [], urls) == "attribute_incident"
    assert not copy_problem(row, [], urls + ["https://www.faa.gov/release"])
    assert not copy_problem(row, [], ["https://simpleflying.com.example.org/story"])
    row["en"]["summary"] = "The airline said the aircraft returned."
    assert not copy_problem(row, [], urls)
    row["zh"]["summary"] = "班機已折返。"
    assert copy_problem(row, [], urls) == "attribute_incident"
    assert not copy_problem(dict(row, cat="biz"), [], urls)
    design = story("增設兩扇緊急出口", "Boeing added two emergency exits")
    assert not copy_problem(dict(design, cat="feature"), [], urls)
    event = story("班機宣告緊急", "Pilot declared an emergency")
    assert copy_problem(dict(event, cat="ops"), [], urls) == "attribute_incident"


def test_english_only_percentage_needs_evidence():
    assert copy_problem(story("成長", "Growth of 10 percent"), [], []) == "unsupported_percentage"
