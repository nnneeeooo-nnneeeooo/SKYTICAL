"""Offline reproductions of airline stock displacing a release's own pictures."""
import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import build
import image_galleries as galleries
import images
import source_images as source
from image_selection import image_key, rejection_reason
from roundup_images import ImageBatch


KLM = "https://news.klm.com/announcement/"
BOEING = "https://boeing.mediaroom.com/2026-12-13-Boeing-Vietnam-Airlines-to-Advance-Sustainable-Aviation"
RELEASE = "https://www.cna.com.tw/business/chinese/453275"
ASSET = "https://imgcdn.cna.com.tw/www/postwrite/2026/20261217/00453275.202612171939324032M.jpg"
POST = f"""<span id="comp_nickname">星宇航空</span>
<article class="article-box"><div class="pic"><figure>
<picture><img data-src="{ASSET}"></picture>
<figcaption>星宇航空正式宣佈由「台灣隊長」陳傑憲擔任高雄航線大使！</figcaption>
</figure></div></article>"""


def pages(monkeypatch, contents):
    def get(url, **kwargs):
        html = contents[url]
        if isinstance(html, Exception):
            raise html
        return SimpleNamespace(text=html, url=url, raise_for_status=lambda: None)
    mock = Mock(side_effect=get)
    monkeypatch.setattr(source.requests, "get", mock)
    return mock


def story(title="KLM holds a press conference in Taipei"):
    return {"id": "press", "en": {"title": title}, "zh": {}, "cat": "biz",
            "publishedUtc": images.now_utc().isoformat(), "sources": [{"url": KLM}],
            "entities": {"airlines": ["KLM"], "locations": ["Taipei"]}}


def stock():
    return {"url": "https://upload.wikimedia.org/wikipedia/commons/example.jpg",
            "provider": "Wikimedia Commons", "kind": "file_photo",
            "description": "KLM Airbus A350-900", "photoYear": images.now_utc().year}


def test_original_beats_og_stock_and_failed_citation_even_with_only_one_slot(monkeypatch):
    article = story("KLM takes delivery of Airbus A350-900")
    article["sources"].insert(0, {"url": "https://klm.com/unavailable/"})
    article["image"] = stock()
    html = """<meta property="og:image" content="/plane.jpg">
    <main><img src="/plane.jpg" alt="KLM Airbus A350-900">
    <figure><img data-src="/delivery.jpg" alt="KLM aircraft">
    <figcaption>KLM Airbus A350-900 delivery ceremony. Photo credit: Alex</figcaption></figure>
    <aside><img src="/old.jpg" alt="KLM delivery ceremony"></aside></main>"""
    pages(monkeypatch, {KLM: html, article["sources"][0]["url"]: TimeoutError()})
    commons = Mock(return_value=[stock()])
    monkeypatch.setattr(images, "lookup_commons", commons)
    photo = source.lookup_source_photo(article)
    assert photo["kind"] == "event_photo" and photo["url"].endswith("/delivery.jpg")
    assert "Alex" in photo["credit"]
    assert images.resolve_image(article) == photo
    assert galleries.collect(article) == [photo]
    assert galleries.verified(article, [dict(photo, kind="file_photo"), stock(), photo]) == [photo]
    assert galleries.collect(dict(article, _galleryLimit=1)) == [photo]
    commons.assert_not_called()


@pytest.mark.parametrize("caption", [
    "KLM Airbus A350-900", "KLM", "EVA Air press conference in Taipei",
    "KLM press conference in London", "KLM press conference in Taipei, file photo",
    "KLM press conference in Taipei in 2016", "KLM awards ceremony in Taipei",
])
def test_article_subject_never_attests_the_scene(caption):
    article = story()
    candidate = {"provider": "KLM", "link": KLM, "url": KLM + "photo.jpg",
                 "credit": "KLM", "subject": article["en"]["title"],
                 "kind": "event_photo", "sourceCaption": caption}
    assert rejection_reason(article, candidate) == "event-caption-unverified"


def test_no_generic_plane_for_event_but_aircraft_stories_keep_stock(monkeypatch):
    article = story()
    article["en"]["summary"] = "KLM will introduce its Airbus A350-900."
    assert rejection_reason(article, stock()) == "event-not-depicted"
    assert rejection_reason(article, dict(stock(), provider="Planespotters.net", kind="airframe_photo"))
    monkeypatch.setattr(source, "lookup_source_photos", lambda _: [])
    lookup = Mock(return_value=[stock()])
    monkeypatch.setattr(images, "lookup_commons", lookup)
    assert not galleries.collect(dict(article, image=stock()))
    assert images.resolve_image(article) is None
    lookup.assert_not_called()
    for title in ("KLM Airbus A350-900 incident", "KLM Airbus A350-900 award tickets",
                  "KLM signs agreement to purchase Airbus A350-900 aircraft",
                  "KLM takes delivery of Airbus A350-900"):
        operational = story(title)
        operational["en"]["body"] = ["KLM held a press conference in Taipei."]
        assert rejection_reason(operational, stock()) is None


def test_boeing_release_download_binds_the_signing_not_an_unrelated_jet(monkeypatch):
    article = story("Boeing and Vietnam Airlines sign MoU for sustainable aviation fuel")
    article.update(sources=[{"url": BOEING}], entities={"airlines": ["Vietnam Airlines"]})
    html = """<div class="wd_newsfeed_releases-detail"><div class="wd_gallery_asset">
    <a href="/download/photo-hq.jpg">Download File</a>
    <div class="wd_title_overlay">Boeing and Vietnam Airlines today signed a memorandum
    of understanding. Pictured from left: airline representatives.</div></div></div>"""
    pages(monkeypatch, {BOEING: html})
    photo = source.lookup_source_photo(article)
    assert photo["url"] == "https://boeing.mediaroom.com/download/photo-hq.jpg"
    assert photo["link"] == BOEING and photo["licenseUrl"] and photo["credit"] == "Boeing"
    assert "Pictured" in photo["description"] and "Pictured" not in photo["subject"]
    assert rejection_reason(article, dict(photo, licenseUrl=None))
    assert rejection_reason(article, dict(photo, url=ASSET))
    assert rejection_reason(dict(article, sources=[]), photo) == "unbound-event-photo"


def test_business_submission_is_not_a_cna_newsroom_license(monkeypatch):
    article = {"zh": {"title": "星宇航空邀陳傑憲任高雄航線大使"},
               "entities": {"airlines": ["STARLUX Airlines"]}, "publishedUtc": "2026-12-17T11:00Z",
               "sources": [{"url": RELEASE}]}
    pages(monkeypatch, {RELEASE: POST})
    photo = source.lookup_source_photo(article)
    assert photo["url"] == ASSET and photo["credit"] == "星宇航空"
    assert photo["kind"] == "source_image"  # Campaign artwork is not a press conference.
    assert photo["licenseUrl"] == "https://www.cna.com.tw/business/notice"
    assert rejection_reason(article, dict(photo, url=ASSET.replace("/postwrite/", "/WebPhotos/")))
    for html in (POST.replace("comp_nickname", "other"), POST.replace("陳傑憲", "王小明"),
                 POST.replace("postwrite", "WebPhotos"), POST.replace("航線大使", "航線大使（資料照）")):
        pages(monkeypatch, {RELEASE: html})
        assert source.lookup_source_photo(article) is None


def test_discover_uncited_release_checks_date_issuer_and_detail_and_never_embeds_card(monkeypatch):
    article = {"id": "event", "publishedUtc": "2026-12-17T11:00Z",
               "zh": {"title": "星宇航空邀陳傑憲任高雄航線大使"}, "sources": [],
               "entities": {"airlines": ["STARLUX Airlines"]}}
    card = """<a class="photo-item" href="/business/chinese/453275"><img src="/cover.jpg">
    <h2 class="photo-item-title">陳傑憲任星宇航空高雄航線大使
    <p class="photo-item-info">2026/12/17 12:11:10 星宇航空</p></h2></a>"""
    search = source._business_search(article)
    results = '<div id="found">' + card.replace("2026", "2024").replace("453275", "121") + card + "</div>"
    mock = pages(monkeypatch, {search: results, RELEASE: POST})
    photo = source.lookup_source_photo(article)
    assert photo["link"] == RELEASE and photo["url"] == ASSET
    assert [call.args[0] for call in mock.call_args_list] == [search, RELEASE]
    assert rejection_reason(dict(article, publishedUtc="2025-12-17T11:00Z"), photo)
    assert rejection_reason(article, dict(photo, credit="其他公司"))
    assert not article["sources"]


def test_cached_plane_does_not_hide_a_new_body_photo_or_trigger_repeat_requests(tmp_path, monkeypatch):
    article = story("KLM Airbus A350-900 service to Taipei")
    article["en"]["summary"] = "KLM held a press conference in Taipei."
    article.update(image=stock(), images=[stock()])
    path = tmp_path / "articles"
    path.mkdir()
    file = path / "article.json"
    file.write_text(json.dumps({"articles": [article]}), encoding="utf-8")
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"sources": {KLM: {
        "image": stock(), "parser_version": source.PARSER_VERSION,
        "next_retry_utc": "2001-01-01T00:00:00Z"}}}), encoding="utf-8")
    monkeypatch.setattr(images, "ARTICLES_DIR", path)
    monkeypatch.setattr(images, "CACHE_PATH", cache)
    get = pages(monkeypatch, {KLM: """<article>
      <img src="/jet.jpg" alt="KLM Airbus A350-900">
      <figure><img src="/event.jpg"><figcaption>KLM press conference in Taipei</figcaption></figure>
    </article>"""})
    images.main()
    saved = json.loads(file.read_text(encoding="utf-8"))["articles"][0]
    assert saved["image"]["url"] == "https://news.klm.com/event.jpg"
    assert saved["images"] == [saved["image"]]
    assert saved["publishedUtc"] == article["publishedUtc"]
    images.main()
    assert get.call_count == 1


def test_repair_roundup_at_zero_budget_does_not_touch_lock_or_other_slots(tmp_path, monkeypatch):
    event = {"url": KLM + "press.jpg", "link": KLM, "credit": "KLM", "provider": "KLM",
             "kind": "event_photo", "sourceCaption": "KLM press conference in Taipei",
             "subject": "KLM press conference in Taipei"}
    locked = dict(imageContext=story(), image=stock(), images=[stock()], editorialImageLocked=True)
    original = deepcopy(locked)
    article = dict(story(), articleFormat="roundup", roundupKind="industry", roundupItems=[
        dict(imageContext=story(), image=stock(), images=[stock(), event]),
        dict(imageContext=story("KLM wins Skytrax award"), image=stock(), images=[stock()]),
        locked])
    path = tmp_path / "articles"
    path.mkdir()
    file = path / "test.json"
    file.write_text(json.dumps({"articles": [article]}), encoding="utf-8")
    monkeypatch.setattr(images, "ARTICLES_DIR", path)
    monkeypatch.setattr(images, "CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(images, "MAX_LOOKUPS_PER_RUN", 0)
    images.main()
    saved = json.loads(file.read_text(encoding="utf-8"))["articles"][0]
    first, second, third = saved["roundupItems"]
    assert first["images"] == [event] and first["image"] == event
    assert not second["images"] and second["image"] is None and third == original
    assert saved["image"] == dict(event, roundupItemNumber=1)
    assert saved["publishedUtc"] == article["publishedUtc"]
    assert build.roundup_image_slots(saved)[0]["image"]["url"] == event["url"]
    assert image_key(ImageBatch([saved]).articles[0]["image"]) == image_key(event)
