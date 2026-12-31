"""Local checks for source clocks, evidence binding and protected revisions."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import build
import common
import fetch
import images
import news_retry
import write
from scheduled_news import copy_problem

NOW = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
URL = "https://example.org/notice"


def test_feed_update_does_not_replace_published_or_refresh_an_old_entry():
    changed = "Thu, 31 Dec 2026 08:00:00 GMT"
    parsed = NOW.utctimetuple()
    assert fetch._entry_datetime(dict(updated_parsed=parsed)) is None
    old = dict(published="2024-11-03T01:30:00-04:00", updated_parsed=parsed)
    assert common.iso_minute(fetch._entry_datetime(old)) == "2024-11-03T05:30Z"
    old["published"] = "2024-11-03T01:30:00-05:00"
    assert common.iso_minute(fetch._entry_datetime(old)) == "2024-11-03T06:30Z"
    old["published"] = "2027-01-01T01:00:00+08:00"
    assert common.iso_minute(fetch._entry_datetime(old)) == "2026-12-31T17:00Z"
    entry = dict(title="Aviation notice", link=URL, updated=changed)
    items = fetch._rss_items(None, "faa", [entry], URL, max_items=1)
    result = fetch._finalize(items, common.iso_minute(NOW), None)
    assert result[0]["dateInferred"] and result[0]["publishedUtc"] == "2026-12-31T08:00Z"
    result[0]["publishedUtc"] = "2023-01-02T00:00Z"
    assert fetch._finalize(items, common.iso_minute(NOW), {"items": result}) == result


@pytest.mark.parametrize("field,lang,value,reason", [
    ("title", "zh", "營收年增9%", "unsupported_percentage"),
    ("summary", "en", "Revenue rose 8 percentage points", "unsupported_percentage"),
    ("flash", "en", "Revenue rose 10 percent", "unsupported_percentage"),
    ("flash", "zh", "營收成長8.00％", None),
    ("title", "zh", "營收達12億美元", None),
    ("summary", "zh", "營收達12億歐元", "amount_mismatch"),
    ("flash", "en", "Revenue at USD 1.2 million", "amount_mismatch"),
    ("title", "en", "Revenue reaches US$1,200 million", None),
])
def test_surface_binding(field, lang, value, reason):
    facts = [dict(factId="F1", sourceQuote="Revenue rose 8 percent to USD 1.2 billion"),
             dict(factId="F2", sourceQuote="Fuel costs rose 9%"),
             dict(factId="F3", sourceQuote="Revenue rose 10%", evidenceScope="archive")]
    row = dict(headlineSupportedBy=["F1"], summarySupportedBy=["F1"])
    row.update({lang: {field: value}} if field != "flash" else {"flash": {lang: value}})
    assert copy_problem(row, facts, []) == reason


@pytest.mark.parametrize("text,quote,reason", [
    ("The engine failed", "There was a warning light", "warning_not_failure"),
    ("已首航", "The carrier is set to launch service", "scheduled_not_flown"),
    ("尚未起飛", "The carrier will launch service", None),
    ("The carrier plans to resume flights", "The carrier will resume flights", None),
])
def test_public_copy_can_disagree_with_a_correct_fact(text, quote, reason):
    row = {"flash": {"en": text}}
    assert copy_problem(row, [{"sourceQuote": quote, "claim": quote}], []) == reason


def test_unused_primary_source_and_syndicated_copies_are_not_corroboration():
    media = "https://news.reuters.com/story"
    other = "https://another.example/story"
    passage = "The airline said both pilots were safe after the runway collision at the airport."
    row = {"cat": "safety", "en": {"title": "Both pilots safe"}, "zh": {"title": "兩名飛行員平安"}}
    facts = [dict(factId="F1", sourceQuote=passage, sourceUrl=media),
             dict(factId="F2", sourceQuote=passage, sourceUrl=other)]
    assert copy_problem(row, facts, [media, other]) == "attribute_incident"
    facts[1]["sourceQuote"] = "A separate on-site account confirmed that both pilots survived."
    assert not copy_problem(row, facts, [media, other])
    assert copy_problem(dict(row, headlineSupportedBy=["F1"]), facts, [media, other]) == "attribute_incident"


def test_redirect_requires_live_target_and_never_supplies_facts():
    old = dict(id="a-old", redirectToArticleId="a-live",
               sources=[dict(url=URL), dict(url=URL + "2", name="Archive: report")])
    assert not write._archived_sources([old], set())
    archived = write._archived_sources([old], {"a-live"})
    assert archived == {URL: "a-live"}
    group = {"items": [dict(url=URL + "?utm_source=copy", title="New headline")]}
    assert write._overlap(group, [], [], [], archived, NOW) == ("archived_source", "a-live")
    group["items"][0]["backgroundCompanion"] = True
    assert not write._overlap(group, [], [], [], archived, NOW)


def test_overlap_is_not_an_automatic_merge():
    a = dict(id="a-original", publishedUtc=NOW.isoformat(), entities={
        "locations": ["Edmonton"], "aircraft_models": ["F-18"], "registration_numbers": ["C-FABC"]},
        en={"title": "Two F-18 aircraft collide at Edmonton"})
    def match(text, age=0):
        return write._event_overlap({"items": [{"title": text}]}, [a], NOW + timedelta(days=age))
    assert match("Edmonton collision involving F-18 fighters") == "a-original"
    assert match("C-FABC collided on the ground") == "a-original"
    assert not match("F-18 collision in Ottawa")
    assert not match("Edmonton collision involving F-16 jets")
    assert not match("C-FABC resumes operations")
    assert not match("C-FABC collided on the ground", age=6)


def test_last_flight_requires_carrier_model_destinations_and_year():
    a = dict(id="a-schedule", en={"title": "Example Air final flights to Lima and Quito in 2028"},
             entities={"airlines": ["Example Air"], "aircraft": ["A330"], "locations": ["Lima", "Quito"]})
    title = "Example Air sets final A330 flights to Quito and Lima for 2028"
    def match(value):
        return write._event_overlap({"items": [{"title": value}]}, [a], NOW)
    assert match(title) == a["id"]
    for old, new in [("Lima", "Boston"), ("2028", "2029"), ("sets", "operated"),
                     ("A330", "A340"), ("Example", "Other")]:
        assert not match(title.replace(old, new))


def test_canonical_incidents_preserve_independent_events_and_inputs():
    rows = [dict(articleId=key, date="2026-12-29", sev="acc", desc={"zh": key})
            for key in ("a-first", "a-second", "a-live")]
    raw = json.dumps(rows)
    redirects = {"a-first": "a-live", "a-second": "a-live"}
    article = dict(article_format="full", editorial_override=True, source="Agency",
                   zh={"summary": "補正摘要"}, en={"summary": "Corrected summary"})
    result = build.prep_incidents(rows, redirects, {"a-live": article})
    assert len(result) == 1 and result[0]["desc"]["zh"] == "補正摘要"
    assert result[0]["sources"] == ["Agency"]
    assert json.dumps(rows) == raw
    assert len(build.prep_incidents(rows, redirects, {"a-live": dict(article, article_format="roundup")})) == 3
    rows[0]["date"] = "2026-12-30"
    assert len(build.prep_incidents(rows, redirects, {"a-live": article})) == 2


def test_tracking_only_change_does_not_rebill(tmp_path, monkeypatch):
    monkeypatch.setattr(news_retry, "DATA_DIR", tmp_path)
    group = dict(items=[dict(url=URL, title="Notice", dateInferred=True)])
    ledger = news_retry.RetryLedger(NOW)
    ledger.hold_quality(group, "event_overlap", existing=True, target="a-live")
    ledger.save()
    ledger = news_retry.RetryLedger(NOW + timedelta(hours=7))
    group["items"][0]["url"] += "?utm_source=copy"
    assert ledger.state(group)[1]["editorialHold"]["targetArticleId"] == "a-live"
    assert not ledger.plan([group], 1)[0]
    group["items"][0]["title"] = "Confirmed update"
    assert ledger.plan([group], 1)[0]


def test_photo_cache_never_leaks_mutations():
    models = ["A350-900"]
    first = images._aircraft_types_in_text("Aircraft A350-900", models)
    assert first
    first.clear()
    assert images._aircraft_types_in_text("Aircraft A350-900", models)


def test_equal_values_and_direction():
    assert not copy_problem({"en": {"title": "US$330M"}}, [{"sourceQuote": "USD 330 million"}], [])
    half = [{"sourceQuote": "Airline halves its flights"}]
    assert not copy_problem({"en": {"summary": "Airline cuts flights by 50%"}}, half, [])
    assert copy_problem({"en": {"summary": "Flights up 50%"}}, half, []) == "unsupported_percentage"


def test_directive_ids_do_not_merge_through_a_generic_headline():
    import dedupe
    base = "FAA orders wing crack inspections on selected Boeing 737 jets"
    a, b, c = [{"title": base + suffix} for suffix in
               (" AD 2026-08-01", "", " AD 2026-08-02")]
    assert not dedupe.same_event(a, c)
    assert dedupe.same_event(a, {"title": "適航指令2026-08-01 涉及機翼"})
    groups = dedupe._group([a, b, c])
    assert len(groups) == 2 and not any(a in g and c in g for g in groups)
    original = dict(id="a-original", en={"title": a["title"]})
    record = dict(article=original, titles=write._article_titles(original), urls={URL})
    assert write._match_existing_article(
        dict(updateCandidate=True, items=[dict(c, url=URL)]), [record]) is None


@pytest.mark.parametrize("value", [
    "https:missing-host", "https://name:password@example.org/",
    "https://example.org:invalid/a", "https://example.org/path\nwith-break",
])
def test_links_need_valid_authority_and_no_credentials(value):
    import scheduled_news
    assert not build._safe_web_url(value)
    assert not scheduled_news.web_url(value)


def test_decimal_headline_rounding_respects_currency_scale_and_precision():
    facts = [{"sourceQuote": "The budget is NT$32.19381 billion."}]
    for text in ("NT$32.19 billion", "TWD 321.94億"):
        assert not copy_problem({"en": {"title": text}}, facts, [])
    for text in ("NT$32.20 billion", "NT$32.19 million", "USD 32.19 billion", "NT$32 billion"):
        assert copy_problem({"en": {"title": text}}, facts, []) == "amount_mismatch"


def test_search_url_tracks_actual_index_changes_instead_of_the_clock(tmp_path):
    path = tmp_path / "index.json"
    payload = dict(version=2, generatedUtc="2026-12-30T12:00Z", items=[{"zh": "航空"}])
    first = build.write_search_index(path, payload)
    payload["generatedUtc"] = "2026-12-31T12:00Z"
    assert build.write_search_index(path, payload) == first
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    payload["items"][0]["zh"] = "飛安"
    changed = build.write_search_index(path, payload)
    assert changed != first
    assert build.write_search_index(path, dict(payload, airlineCodes={"iata": {}})) != changed


def test_only_explicit_dated_occurrence_links_consolidate_coverage():
    latest = dict(date="2026-12-11", articleId="a-result")
    first = dict(date=latest["date"], articleId="a-search", sameOccurrenceAs="a-result")
    for rows in ([first, latest], [latest, first]):
        assert common.canonical_incidents(rows, {}, set()) == [latest]
    for rows in ([first], [first, dict(latest, date="2026-12-12")],
                 [first, latest, latest], [first, dict(latest, sameOccurrenceAs="a-search")]):
        assert common.canonical_incidents(rows, {}, set()) == rows
    generated = write.build_incident({"incident": first}, {}, first["articleId"])
    assert "sameOccurrenceAs" not in generated


def test_airport_registry_names_outrank_synthetic_city_aliases():
    from airport_codes import resolve_airport
    assert resolve_airport("Vancouver International Airport (CXH)")["code"] == "YVR"
    assert resolve_airport("Vancouver Harbour Airport")["code"] == "CXH"
    assert resolve_airport("Vancouver Airport") is None
    assert resolve_airport("Vancouver") is None
    assert resolve_airport("Tokyo International Airport")["code"] == "HND"
    assert resolve_airport("Portland International Airport")["code"] == "PDX"
    assert resolve_airport("Portland Airport") is None


def test_airport_batch_respects_both_edit_locks_and_preserves_other_corrections(tmp_path, monkeypatch, capsys):
    import airport_codes
    directory = tmp_path / "articles"
    directory.mkdir()
    monkeypatch.setattr(airport_codes, "ARTICLES_DIR", directory)
    rows = [dict(id=key, publishedUtc=airport_codes.now_utc().isoformat(),
                 entities={"airports": ["Vancouver International Airport"]},
                 en=dict(title="Vancouver International Airport", body=["Vancouver International Airport"]))
            for key in ("managed", "overridden", "normal")]
    rows[0]["writer"] = "editorial:desk"
    override = tmp_path / common.override_path("overridden")
    override.parent.mkdir()
    override.write_text(json.dumps(rows[1]))
    batch = directory / "batch.json"
    batch.write_text(json.dumps(dict(articles=rows)))
    assert airport_codes.main() == 0
    saved = json.loads(batch.read_text())["articles"]
    assert saved[:2] == rows[:2]
    assert saved[2]["en"]["body"] == ["Vancouver International Airport (YVR)"]
    assert capsys.readouterr().out.count("needs editorial review") == 2
