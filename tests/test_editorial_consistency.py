"""Offline boundary checks for source, draft and publication consistency."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import build
import fetch
import news_retry
import write
from scheduled_news import copy_problem

NOW = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
URL = "https://simpleflying.com/example"
FAA = "https://www.faa.gov/example"


def test_archive_uses_reviewed_evidence_and_rejects_removed_sources(tmp_path):
    from admin_page import override_path
    from archive_context import _qualified_facts, load_archive_articles, prepare_archive
    raw = {"id": "a-test", "sources": [{"name": "FAA", "url": FAA}]}
    articles = tmp_path / "articles"
    articles.mkdir()
    (articles / "batch.json").write_text(json.dumps({"articles": [raw]}))
    reviewed = dict(raw, archived=True, redirectToArticleId="a-corrected")
    path = tmp_path / override_path(raw["id"])
    path.parent.mkdir()
    path.write_text(json.dumps(reviewed))
    assert load_archive_articles(articles) == [reviewed]
    assert prepare_archive([reviewed])[0][2] == "withdrawn or superseded"
    fact = {"claim": "Flight landed", "sourceQuote": "The flight landed safely."}
    for removed in (URL, "broken"):
        assert not _qualified_facts({"facts": [dict(fact, sourceUrl=removed)]}, raw["sources"])
    assert _qualified_facts({"facts": [fact]}, raw["sources"])[0]["source_url"] == FAA


def test_search_version_tracks_content_not_clock(tmp_path):
    index = tmp_path / "search-index.json"
    payload = {"version": 2, "items": [{"title": "中文"}], "generatedUtc": "2026-12-31T15:59Z"}
    version = build.write_search_index(index, payload)
    assert json.loads(index.read_bytes()) == payload
    payload["generatedUtc"] = "2026-12-31T16:00Z"
    assert build.write_search_index(index, payload) == version
    payload["items"][0]["title"] = "補正"
    assert build.write_search_index(index, payload) != version


def test_field_scoped_numbers():
    facts = [{"factId": "F1", "sourceQuote": "Traffic up 12.00 percent", "sourceUrl": URL},
             {"factId": "F2", "sourceQuote": "Fares up 17%", "sourceUrl": FAA}]
    row = {"headlineSupportedBy": ["F1"], "summarySupportedBy": ["F2"],
           "zh": {"title": "運量增加12％"}, "en": {"summary": "Fares up 17%"}}
    assert not copy_problem(row, facts, [URL, FAA])
    for bad in (dict(row, zh={"title": "運量增加17％"}),
                dict(row, en={"summary": "Fares up 12%"}),
                dict(row, flash={"zh": "票價漲19%"}),
                dict(row, flash={"en": "Fares up 17 percentage points"})):
        assert copy_problem(bad, facts, [URL, FAA]) == "unsupported_percentage"


@pytest.mark.parametrize("title,quote,reason", [
    ("Capacity cut by 50%", "Carrier halved capacity", None),
    ("運能削減50％", "Capacity halved", None),
    ("Capacity rose 50%", "Carrier halved capacity", "unsupported_percentage"),
    ("Capacity fell 50%", "First half traffic fell", "unsupported_percentage"),
    ("新增180班", "Offers 180 seats", "count_unit_conflict"),
    ("新增12條航線", "12 destinations", "count_unit_conflict"),
    ("新增1,300席", "1,300 seats", None),
    ("完成273架次", "273 flights", None),
    ("MC-21 aircraft", "The MC-21 seats 211 passengers", None),
    ("SJ-100 aircraft", "SJ-100 flight tests", None),
    ("新闢3條航線、每週3班", "3 routes, 3 flights", None),
])
def test_count_scope(title, quote, reason):
    assert copy_problem({"zh": {"title": title}}, [{"sourceQuote": quote}], []) == reason


def test_secondary_syndication_and_unrelated_sources():
    quote = "Officials are investigating the reported incident involving two aircraft on the taxiway."
    row = {"cat": "safety", "zh": {"title": "飛機滑行時發生事故"},
           "en": {"title": "Incident during taxi"}}
    fact = {"factId": "F1", "sourceQuote": quote, "sourceUrl": URL}
    urls = [URL, FAA]
    assert copy_problem(row, [fact], urls) == "attribute_incident"
    other = dict(fact, factId="F2", sourceUrl=FAA)
    assert copy_problem(row, [fact, other], urls) == "attribute_incident"
    other["sourceQuote"] = "The FAA has opened an independent investigation."
    assert not copy_problem(row, [fact, other], urls)
    row.update(headlineSupportedBy=["F1"], summarySupportedBy=["F1"])
    assert copy_problem(row, [fact, other], urls) == "attribute_incident"


def test_date_source_priority_and_retry():
    update = NOW.timetuple()
    entry = {"title": "Notice", "link": FAA, "updated_parsed": update}
    published = dict(entry, published="2026-11-01T01:30:00-04:00")
    assert fetch._entry_datetime(published).astimezone(timezone.utc).hour == 5
    assert fetch._entry_datetime(dict(published, published="2026-11-01T01:30:00-05:00")).astimezone(timezone.utc).hour == 6
    rows = fetch._rss_items(None, "test", [entry], FAA)
    first = fetch._finalize(rows, "2026-12-31T10:02Z", None)
    assert first[0]["dateInferred"]
    rows[0]["updated"] = datetime(2027, 1, 1, tzinfo=timezone.utc)
    again = fetch._finalize(rows, "2027-01-01T01:00Z", {"items": first})
    assert again == first
    retry = news_retry._discovery_items({"items": again})
    assert retry[0]["dateInferred"] is True


def test_archived_source_can_only_confirm_a_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(write, "DATA_DIR", tmp_path)
    monkeypatch.setattr(write, "ARTICLES_DIR", tmp_path)
    first = {"id": "a-first", "sources": [{"url": FAA}], "editorialLocked": True}
    old = {"id": "a-old", "archived": True, "redirectToArticleId": "a-first",
           "en": {"title": "New directive"}, "sources": [{"url": URL}],
           "sourcePublishedUtc": "2026-12-30T12:00Z"}
    path = tmp_path / "batch.json"
    path.write_text(json.dumps({"articles": [first, old]}))
    records = write._load_existing_articles()
    index = write._source_index(records)
    item = {"url": URL + "?utm_source=test", "title": "New directive",
            "publishedUtc": old["sourcePublishedUtc"]}
    group = {"items": [item]}
    record = write._match_existing_article(group, records, index)
    assert record["article"] == first
    assert write._already_published_without_new_coverage(group, record)
    assert URL not in record["urls"]
    for changed in (dict(item, publishedUtc="2026-12-31T01:00Z"),
                    dict(item, title="New directive withdrawn"),
                    dict(item, publishedUtc=None)):
        assert not write._match_existing_article({"items": [changed]}, records, index)
    assert not write._match_existing_article(dict(group, updateCandidate=True), records, index)
    assert not write._match_existing_article({"items": [item, dict(item, url=FAA)]}, records, index)


def test_one_occurrence_one_card_without_collapsing_roundups():
    item = {"date": "2026-12-29", "sev": "acc", "articleId": "a-old", "desc": "stale"}
    raw = [item, dict(item, articleId="a-current"), dict(item, date="2026-12-28"),
           dict(item, articleId="a-round"), dict(item, articleId="a-round", desc="different")]
    article = {"editorial_override": True, "available_languages": ["zh", "en"],
               "zh": {"summary": "編輯更正"}, "en": {"summary": "Corrected"},
               "incident_details": {"date": item["date"], "aircraft": {"zh": "軍機", "en": "Military"},
                                    "status": "open", "sev": "inc", "articleId": "a-wrong"},
               "sources": [{"name": "Investigator"}]}
    lookup = {"a-current": article, "a-round": dict(article, article_format="roundup")}
    rows = build.prep_incidents(raw, {"a-old": "a-current"}, lookup)
    assert len(rows) == 4 and item["articleId"] == "a-old"
    for lang in ("zh", "en"):
        view = build.inc_view(rows, lang, NOW, set(lookup), lookup)
        assert view[0]["desc"] == article[lang]["summary"]
        assert view[0]["src"] == "Investigator"
        assert view[0]["ac"] == article["incident_details"]["aircraft"][lang]
        assert view[0]["sev_key"] == "acc" and "a-current" in view[0]["url"]
        assert view[0]["st"] == build.ST["open"][lang]
        assert all(x["ac"] == "—" for x in view[1:])
        assert [r["desc"] for r in view[-2:]] == ["stale", "different"]


def test_clipping_an_image_does_not_establish_reuse_rights():
    photo = {"url": URL, "curated": True, "subject": "Airliner",
             "matched": "editorial:source-article-media"}
    assert not build.normalize_image(photo)
    assert build.normalize_image(dict(photo, license="CC BY 4.0"))


def test_weekly_stats_follow_direct_redirects(tmp_path, monkeypatch):
    for name in ("STATS_PATH", "INCIDENTS_PATH", "FLIGHTAWARE_RAW_PATH"):
        monkeypatch.setattr(write, name, tmp_path / name)
    rows = [{"date": "2026-12-29", "sev": "acc", "articleId": name}
            for name in ("a-older", "a-old", "a-current")]
    write.INCIDENTS_PATH.write_text(json.dumps(rows))
    archived = [{"id": name, "redirectToArticleId": "a-current"}
                for name in ("a-old", "a-older")]
    write.refresh_stats(NOW, [{"id": "a-current"}], archived)
    assert json.loads(write.STATS_PATH.read_text())["seriousThisWeek"] == 1
    assert json.loads(write.INCIDENTS_PATH.read_text()) == rows
