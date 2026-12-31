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


@pytest.mark.parametrize("claim,quote,ok", [
    ("40 aircraft", "140 aircraft", False),
    ("5 flights", "15 flights", False),
    ("10 percent", "10.3 percent", False),
    ("UA102", "UA1023 returned", False),
    ("10–12 flights", "10-12 flights", True),
    ("10–12 flights", "110-12 flights", False),
    ("A321", "A321neo", False),
    ("F-15E", "three F-15Es", True),
    ("A350-900", "25 Airbus A350-900s", True),
    ("A350F", "five A350Fs", True),
    ("F-15", "F-15S", False),
    ("UA102", "Flight UA 102 returned", True),
    ("2 aircraft", "two aircraft", True),
    ("$74,800.", "$74,800.", True),
    ("150 A321neo aircraft", "150 A321neo aircraft", True),
    ("20,000-foot descent", "20,000-foot descent", True),
])
def test_exact_numbers(claim, quote, ok):
    assert (write.claim_evidence_problem([dict(claim=claim, sourceQuote=quote)]) is None) == ok


@pytest.mark.parametrize("where,copy,quote,reason", [
    ("title", "預計開航", "Plans to launch flights", None),
    ("summary", "已開航", "Plans to launch flights", "scheduled_not_flown"),
    ("flash", "引擎失效", "Engine warning", "warning_not_failure"),
    ("body", "票價漲幅為18%", "Fares rose 8%", "unsupported_percentage"),
    ("body", "跌幅為3個百分點", "Fell by 3%", "unsupported_percentage"),
    ("body", "供應120個座位", "120 flights", "count_unit_conflict"),
    ("summary", "12億美元", "US$1.2 billion", None),
    ("title", "1.2億美元", "USD 1.2 billion", "amount_scale_conflict"),
    ("title", "支出500萬美元", "EUR 5 million", "currency_conflict"),
    ("title", "500萬美元", "$5 million", None),
])
def test_each_surface_uses_its_own_evidence(where, copy, quote, reason):
    row = {"zh": {where: [copy] if where == "body" else copy}}
    if where == "flash":
        row = {"flash": {"zh": copy}}
    assert copy_problem(row, [{"sourceQuote": quote}], []) == reason


def test_syndicated_paragraphs_and_unique_coverage():
    a = "The aircraft overran the end of the runway in heavy rain."
    b = "An investigation has begun."
    row = {"cat": "safety", "en": {"title": "Plane overran runway"}}
    facts = [{"sourceQuote": q, "sourceUrl": u} for u, q in
             [(URL, a), (URL, b), (FAA, b), (FAA, a[:-1])]]
    assert copy_problem(row, facts, [URL, FAA]) == "attribute_incident"
    facts[-1]["sourceQuote"] = "Independent evidence from a recorder."
    assert copy_problem(row, facts, [URL, FAA]) is None
    fields = [(URL, ["the same words"]), (FAA, ["the same words"])]
    assert write._quoted_url({"sourceUrl": FAA}, "the same words", fields) == FAA
    assert write._quoted_url({"sourceUrl": FAA}, "the same words", fields[:1]) == URL


def test_reviewer_cannot_join_unrelated_source_fields():
    import luna_editorial
    issue = dict(sourceQuote="Crew report emergency", draftQuote="Emergency",
                 sourceIndex=0, path="en.title", explanation="Unsupported assertion")
    with pytest.raises(ValueError, match="unverified audit source"):
        luna_editorial.validate({"status": "issues", "issues": [issue]},
                                {"en": {"title": "Emergency"}},
                                [{"text": "Crew report\nemergency drills on Monday"}])


def test_same_occurrence_requires_date_and_distinctive_identifiers():
    article = {"id": "a-first", "publishedUtc": "2026-12-28T23:00Z",
               "en": {"title": "Flight AB123 overran runway on 28 December 2026"}}
    item = {"title": "AB123 班機12月28日衝出跑道"}
    assert write._event_overlap(item, [article]) == "a-first"
    for different in ("AB124 班機12月28日衝出跑道", "AB123 班機12月29日衝出跑道",
                      "AB123 班機衝出跑道", "AB123 班機12月28日正常起飛"):
        assert not write._event_overlap({"title": different}, [article])
    assert not write._recent_events([{"article": dict(article, articleFormat="roundup")}], NOW)
    assert not write._recent_events([{"article": dict(article, publishedUtc="2025-03-01T00:00Z")}], NOW)


def test_new_numeric_boundary_is_local_not_an_extra_repair():
    facts = [dict(claim="40 aircraft", sourceQuote="140 aircraft")]
    assert not write.claim_evidence_problem(facts, defer_ambiguous=True)
    assert write._copy_check({"items": []}, {}, facts) == "unsupported_detail"


def test_final_service_month_requires_two_destinations():
    old = {"id": "a-plan", "en": {"title": "ALPHA schedules final A330 flights"},
           "entities": {"airlines": ["ALPHA"], "locations": ["Osaka", "London"],
                        "event_dates": ["May 2027"]}}
    title = "ALPHA schedules final A330 flights to London and Osaka on May 2, 2027"
    assert write._event_overlap({"title": title}, [old]) == old["id"]
    for word in ("London", "ALPHA", "May", "A330"):
        assert not write._event_overlap({"title": title.replace(word, "OTHER")}, [old])


def test_final_service_is_not_another_carriers_flight():
    old = {"id": "a-plan", "en": {"title": "ALPHA schedules A330-300 service through May 2, 2027"}}
    title = "ALPHA schedules final A330-300 flights on 2027-05-02"
    assert write._event_overlap({"title": title}, [old]) == old["id"]
    for other in (title.replace("ALPHA", "BRAVO"), title.replace("05-02", "05-03"),
                  title.replace("A330", "A350"), title.replace("final", "new")):
        assert not write._event_overlap({"title": other}, [old])


def test_background_does_not_authorize_a_revision_or_advance_news_clock():
    group = {"updateCandidate": True, "items": [
        dict(url=FAA, title="FAA investigates Denver airport excursion", publishedUtc="2026-12-30T18:00Z"),
        dict(url=URL, title="Airline reports annual profits", publishedUtc="2026-12-31T03:00Z"),
        dict(url=URL + "/bg", title="Archived event", backgroundCompanion=True)]}
    record = {"article": {"id": "a-bg"}, "urls": {URL + "/bg"}, "titles": ["archived event"]}
    assert not write._match_existing_article(group, [record])
    draft = {"en": {"title": "FAA investigates runway excursion"}, "cat": "safety"}
    article = write.build_article(draft, group, NOW, set(), "test", [{"sourceUrl": FAA}])
    assert article["sourcePublishedUtc"] == "2026-12-30T18:00Z"


def test_protected_revision_survives_without_a_second_paid_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(news_retry, "DATA_DIR", tmp_path)
    group = {"id": "new", "items": [{"url": FAA, "title": "New investigation evidence"}]}
    ledger = news_retry.RetryLedger(NOW)
    ledger.hold_quality(group, "protected_update", existing=True, article_id="a-locked")
    ledger.save()
    ledger = news_retry.RetryLedger(NOW)
    assert ledger.plan([group], 2) == ([], [])
    assert ledger.state(group)[1]["editorialHold"]["articleId"] == "a-locked"
    group["items"].append({"url": URL, "title": "New source"})
    assert ledger.plan([group], 2)[0] == [group]


def test_live_and_digest_follow_reviewed_target_once():
    article = build.prep_article({
        "id": "a-current", "publishedUtc": "2026-12-30T12:00Z",
        "zh": {"title": "航班異動", "summary": "班機延誤。", "body": ["班機延誤。"]},
        "en": {"title": "Flight update", "summary": "Flight delayed.", "body": ["Flight delayed."]},
        "sources": [{"url": FAA, "name": "FAA"}]})
    lookup = {"a-current": article}
    redirects = {"a-old": "a-current"}
    old = {"articleId": "a-old", "timeUtc": "2026-12-31T00:00Z", "zh": "停飛", "en": "Cancelled"}
    kwargs = dict(redirects=redirects, article_lookup=lookup)
    flashes = build.prep_flashes([old, old], set(lookup), **kwargs)
    assert len(flashes) == 1 and flashes[0]["dt"] == article["news_dt"]
    direct = dict(old, articleId="a-current", en="Direct")
    assert build.prep_flashes([old, direct], set(lookup), **kwargs)[0]["en"] == "Direct"
    entry = {"article_id": "a-old", "headline": "停飛", "headline_en": "Cancelled"}
    brief = {"briefing_id": "2026-12-31-morning", "edition": "morning",
             "date": "2026-12-31", "sections": {"aviation_incidents": [entry, entry]}}
    for lang in ("zh", "en"):
        view = build.brief_view(brief, lang, build.L[lang], set(lookup), **kwargs)
        assert view["total"] == 1
        item = view["sections"][0]["items"][0]
        assert item["headline"] == flashes[0][lang] == article[lang]["title"]
        assert "a-current" in item["url"] and item["sources"][0]["url"] == FAA
    assert entry["article_id"] == old["articleId"] == "a-old"


@pytest.mark.parametrize("url", ["http:///missing", "https://user:pass@example.com/a",
                                "https://example.com:99999/a", "https://example.com/\npath"])
def test_invalid_external_links_are_not_rendered(url):
    assert not build._safe_web_url(url)
    assert not build.normalize_image({"url": url, "subject": "Airliner"})


def test_unlicensed_event_cannot_displace_licensed_gallery_photo(monkeypatch):
    import image_galleries
    event = dict(url=URL, subject="Aircraft", matched="source:caption", provider="www.simpleflying.com")
    licensed = dict(event, license="CC BY 4.0", url=FAA)
    monkeypatch.setattr(image_galleries, "verified", lambda article, candidates, cache: candidates[:1])
    assert build.article_image_gallery({}, [event, licensed])[0]["url"] == FAA
    assert not build.normalize_image(dict(event, provider="", link="https://aerotime.aero/story"))
    assert not build.article_image_gallery({}, [event])
