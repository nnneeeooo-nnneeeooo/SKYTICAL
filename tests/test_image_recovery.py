"""Offline regressions for publication-aware photo recovery."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from admin_page import override_path
import image_fallbacks
import image_galleries
import image_qa
import images
from image_requests import lookup_session
from image_selection import image_key, model_matches, rejection_reason
import source_images


def story(title, **extra):
    return dict(id="test", publishedUtc=images.now_utc().isoformat(),
                en={"title": title}, sources=[], **extra)


def photo(name):
    return dict(url=f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{name}.jpg",
                link=f"https://commons.wikimedia.org/wiki/File:{name}.jpg",
                credit="Photographer", license="CC BY-SA 4.0",
                licenseUrl="https://creativecommons.org/licenses/by-sa/4.0/",
                provider="Wikimedia Commons", kind="file_photo", description=name,
                photoYear=images.now_utc().year)


def setup_batch(tmp_path, monkeypatch, row):
    directory = tmp_path / "articles"
    directory.mkdir()
    path = directory / "test.json"
    path.write_text(json.dumps({"articles": [row]}), encoding="utf-8")
    for module in (images, image_fallbacks):
        monkeypatch.setattr(module, "ARTICLES_DIR", directory)
    monkeypatch.setattr(images, "CACHE_PATH", tmp_path / "images.json")
    monkeypatch.setattr(image_galleries, "CACHE_PATH", tmp_path / "galleries.json")
    return path


def test_override_owns_entire_batch_row_even_without_parent_lock(tmp_path, monkeypatch):
    row = story("Ryanair adds flights")
    path = setup_batch(tmp_path, monkeypatch, row)
    original = path.read_bytes()
    override = tmp_path / override_path(row["id"])
    override.parent.mkdir()
    edited = dict(row, image=photo("Ryanair_Boeing_737"), editorialImageLocked=True)
    override.write_text(json.dumps(edited), encoding="utf-8")
    queue = image_qa.build_queue(images.now_utc(), articles_dir=path.parent)
    assert queue["items"][0]["image"]["url"] == edited["image"]["url"]
    for value in (edited, dict(edited, image=None), dict(row, articleFormat="roundup",
                  roundupKind="industry", roundupItems=[{"editorialImageLocked": True}])):
        override.write_text(json.dumps(value), encoding="utf-8")
        assert not list(images._recent_batches())
        images.main()
        image_galleries.main()
        image_fallbacks.main()
        assert json.loads(override.read_text(encoding="utf-8")) == value
        assert path.read_bytes() == original
        assert not images.CACHE_PATH.exists()
        assert not image_galleries.CACHE_PATH.exists()


def test_cached_source_does_not_create_success_or_cache_churn(tmp_path, monkeypatch, capsys):
    url = "https://www.aerotime.aero/articles/test"
    image = dict(photo("Ryanair_Boeing_737"), provider="AeroTime", matched="source:aerotime",
                 link=url, sourceCaption="Ryanair Boeing 737")
    row = dict(story("Ryanair adds flights"), sources=[{"url": url}], image=image)
    path = setup_batch(tmp_path, monkeypatch, row)
    old = path.read_bytes()
    cache = {"articles": {"test": {"status": "matched", "image": image, "checked_utc": "old"}},
             "sources": {url: {"image": image, "parser_version": source_images.PARSER_VERSION}}}
    images.CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(images, "lookup_source_photo", Mock(side_effect=AssertionError))
    images.main()
    assert "0 empty slot(s) filled, 0 cover(s) replaced" in capsys.readouterr().out
    assert path.read_bytes() == old
    assert json.loads(images.CACHE_PATH.read_text(encoding="utf-8")) == cache


def test_same_http_result_is_rechecked_per_article_and_run(monkeypatch):
    get = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"query": {"pages": {
        "1": {"title": "File:Ryanair Boeing 737-800.jpg", "imageinfo": [{
            "url": photo("Ryanair_Boeing_737")["url"], "extmetadata": {
                "LicenseShortName": {"value": "CC BY 4.0"}, "Artist": {"value": "Alex"}}}]}}}}))
    monkeypatch.setattr(images.requests, "get", get)
    with lookup_session():
        assert images.lookup_commons("737", [], article=story("Ryanair Boeing 737"))
        assert not images.lookup_commons("737", [], article=story("Delta Air Lines Boeing 737"))
        assert get.call_count == 1
    with lookup_session():
        images.lookup_commons("737", [])
        assert get.call_count == 2


def test_airport_operator_and_exact_subtypes():
    lax = story("LAX Airport expects more holiday passengers", entities={"airports": ["LAX Airport"]})
    assert images.find_airport(lax)[0] == "Los Angeles International Airport"
    assert images.article_is_airport_operations(lax)
    assert images.find_airport(story("Holiday travel", entities={"airports": ["LAX"]})) is None
    jasdf = dict(story("JASDF KC-130H emergency landing"), zh={"title": "日本航空自衛隊KC-130H"},
                 entities={"operators": ["日本航空自衛隊小牧基地"]})
    assert images.find_airline(jasdf) is None
    assert rejection_reason(jasdf, photo("USMC_KC-130H")) == "military-operator-unverified"
    assert not rejection_reason(jasdf, photo("JASDF_KC-130H"))
    rok = story("South Korea receives its first C-390")
    assert rejection_reason(rok, photo("Czech_Air_Force_C-390")) == "military-operator-unverified"
    assert not rejection_reason(rok, photo("ROKAF_C-390"))
    assert model_matches("Airbus A320ceo", "A320-232")
    assert not model_matches("Airbus A320ceo", "A320-271N")
    assert model_matches("Airbus A321neo", "A321-272N")
    assert not model_matches("Airbus A321neo", "A321-231")
    assert model_matches("737-7", "Boeing 737 MAX 7")
    assert not model_matches("737-7", "Boeing 737-700")


def test_archive_does_not_inherit_editorial_trust_or_unrelated_caption(tmp_path):
    image = dict(photo("Ryanair_Boeing_737-800"), curated=True, subject="unrelated prior flight")
    unsafe = dict(photo("Ryanair_Boeing_737-900"), curated=True, license="CC BY-NC 4.0")
    row = story("Old story", images=[image, unsafe, dict(image, kind="event_photo")])
    (tmp_path / "old.json").write_text(json.dumps({"articles": [row]}), encoding="utf-8")
    bank = images.approved_stock_bank(tmp_path)
    assert len(bank) == 1 and "curated" not in bank[0]
    a = story("Ryanair adds flights", entities={"operators": ["Ryanair"]})
    match = images.find_bank_photo(a, images.find_airline(a), bank, {})
    assert match["url"] == image["url"] and "unrelated" not in match["subject"]
    assert not images.find_bank_photo(a, "Ryanair", bank, {image_key(image): 2})
    assert not images.find_bank_photo(story("Ryanair Boeing 737 MAX 7"), "Ryanair", bank, {})


def test_retry_uses_title_search_and_reports_service_errors(monkeypatch):
    get = Mock(return_value=SimpleNamespace(status_code=429))
    monkeypatch.setattr(images.requests, "get", get)
    diagnostics = []
    assert not images.resolve_image(story("United Airlines Airbus A320ceo"),
                                    diagnostics=diagnostics, attempts=1)
    queries = [call.kwargs["params"].get("gsrsearch", "") for call in get.call_args_list]
    assert any('intitle:"Airbus A320ceo"' in q for q in queries)
    assert "commons:http-429" in diagnostics


def test_ministry_file_photo_needs_named_taiwan_authority():
    row = story("Taiwan MND reports activity", entities={"operators": ["國防部"]})
    assert image_fallbacks.topic_image(row)["matched"] == "topic:taiwan-mnd"
    assert not image_fallbacks.topic_image(story("UK Ministry of Defence", entities=row["entities"]))
    assert not image_fallbacks.topic_image(story("Taiwan military training"))
    assert not image_fallbacks.topic_image(story("Taiwan MND receives C-390", entities=row["entities"]))


def test_busy_search_does_not_trigger_daily_backoff_or_duplicate_gallery(tmp_path, monkeypatch):
    setup_batch(tmp_path, monkeypatch, story("United Airlines Airbus A320ceo"))
    get = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {
        "error": {"code": "cirrussearch-too-busy-error"}}))
    monkeypatch.setattr(images.requests, "get", get)
    images.main()
    count = get.call_count
    entry = json.loads(images.CACHE_PATH.read_text(encoding="utf-8"))["articles"]["test"]
    assert "commons:api-error:cirrussearch-too-busy-error" in entry["rejection_reasons"]
    assert entry["attempts"] == 0
    assert (images.parse_iso(entry["next_retry_utc"]) - images.parse_iso(entry["checked_utc"])).total_seconds() == 3600
    image_galleries.main()
    assert get.call_count == count
