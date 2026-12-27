"""Tests for pipeline/images.py (auto photo matching, offline).

No pytest required — run from the repo root:

    py tests\\test_images.py

All HTTP is mocked; no real Planespotters/Wikimedia call is ever made.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
from datetime import timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="avwire-images-"))
os.environ["AVWIRE_DATA_DIR"] = str(TMP)

sys.path.insert(0, str(REPO / "pipeline"))
import images  # noqa: E402
import build  # noqa: E402
from common import now_utc  # noqa: E402
from image_galleries import collect as collect_gallery  # noqa: E402

CHECKS = 0
FAILED = 0


def check(name, cond):
    global CHECKS, FAILED
    CHECKS += 1
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILED += 1


# ── HTTP mock ────────────────────────────────────────────────────────────────

class FakeResp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code = status
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class FakeHttp:
    def __init__(self):
        self.calls = []
        self.planespotters = FakeResp(200, {"photos": []})
        self.commons = FakeResp(200, {})
        self.commons_queries = {}
        self.source_pages = {}

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs.get("params")))
        if "planespotters" in url:
            return self.planespotters
        if url in self.source_pages:
            return self.source_pages[url]
        params = kwargs.get("params") or {}
        return self.commons_queries.get(params.get("gsrsearch") or params.get("srsearch"), self.commons)


fake = FakeHttp()
images.requests = types.SimpleNamespace(get=fake.get)

PS_HIT = FakeResp(200, {"photos": [{
    "thumbnail_large": {"src": "https://cdn.planespotters.net/x_large.jpg"},
    "link": "https://www.planespotters.net/photo/123",
    "photographer": "Jane Spotter",
}]})
COMMONS_HIT = FakeResp(200, {"query": {"pages": {
    "1": {"index": 2, "title": "File:Random building.jpg", "imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/no.jpg",
        "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                        "Artist": {"value": "X"}}}]},
    "2": {"index": 1, "title": "File:Delta Air Lines Airbus A350-941.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/delta-a350.jpg",
              "descriptionshorturl": "https://commons.wikimedia.org/w/1",
              "extmetadata": {
                  "LicenseShortName": {"value": "CC BY-SA 4.0"},
                  "Artist": {"value": "<a href='#'>Some Photographer</a>"},
              }}]},
    "3": {"index": 0, "title": "File:Delta A350 copyrighted.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/nonfree.jpg",
              "extmetadata": {
                  "LicenseShortName": {"value": "All rights reserved"},
                  "Artist": {"value": "Y"}}}]},
}}})


def make_article(art_id, body_en, published=None, image=None):
    published = published or now_utc()
    return {
        "id": art_id,
        "publishedUtc": published.astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%MZ"),
        "cat": "ops", "primarySource": "T", "image": image,
        "zh": {"title": "標題", "summary": "摘要", "body": ["內文"]},
        "en": {"title": body_en, "summary": body_en, "body": [body_en]},
        "sources": [{"name": "S", "url": "https://example.gov/x"}],
        "writer": "nvidia:test", "facts": [], "riskFlags": [],
        "eventStatus": "confirmed",
        "entities": {"organizations": [], "locations": [],
                     "event_dates": []},
    }


def write_batch(articles, fname="b.json"):
    p = TMP / "articles" / fname
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"articles": articles}, ensure_ascii=False),
                 encoding="utf-8")
    return p


def read_batch(p):
    return json.loads(p.read_text(encoding="utf-8"))["articles"]


def reset():
    shutil.rmtree(TMP / "articles", ignore_errors=True)
    try:
        (TMP / "images.json").unlink()
    except FileNotFoundError:
        pass
    fake.calls.clear()
    fake.source_pages.clear()
    fake.planespotters = FakeResp(200, {"photos": []})
    fake.commons = FakeResp(200, {})


# ── entity extraction guards ─────────────────────────────────────────────────

check("registration found in article text",
      images.find_registration(make_article(
          "a", "Delta A350 registration N512DN arrived")) == "N512DN")
congo_dc8 = make_article(
    "a", "Trans Air Cargo Service DC-8-73CF 9S-AJO runway excursion")
congo_dc8["entities"]["registration_numbers"] = ["9S-AJO", "OB-2231P"]
check("verified entity registration supports 9S prefix",
      images.find_registration(congo_dc8) == "9S-AJO")
check("plain N95 is never treated as a registration",
      images.find_registration(make_article(
          "a", "Airport staff wore N95 masks")) is None)
check("airline dictionary match (Delta Air Lines)",
      images.find_airline(make_article(
          "a", "A Delta Air Lines flight arrived")) == "Delta Air Lines")
starlux_story = make_article(
    "a", "STARLUX Airlines opens Prague route after China Airlines")
starlux_story["entities"]["airlines"] = [
    "Starlux Airlines", "China Airlines"]
check("primary airline entity outranks a comparison carrier",
      images.find_airline(starlux_story) == "STARLUX Airlines")
starlux_story["entities"]["airlines"] = []
check("earlier lead airline wins when entity ordering is unavailable",
      images.find_airline(starlux_story) == "STARLUX Airlines")
indigo_story = make_article(
    "a", "IndiGo appoints an executive formerly at British Airways")
indigo_story["entities"]["airlines"] = ["IndiGo", "British Airways"]
check("primary IndiGo entity outranks an executive's former airline",
      images.find_airline(indigo_story) == "IndiGo")
uni_story = make_article("a", "立榮申請停飛台北花蓮航線")
uni_story["entities"]["airlines"] = ["華信航空", "立榮航空"]
check("headline order corrects a comparison carrier listed first",
      images.find_airline(uni_story) == "UNI Air")
air_astana_story = make_article("a", "Air Astana extends Dubai suspension")
air_astana_story["entities"]["airlines"] = ["Air Astana", "Air Canada"]
check("unknown verified airline entity is kept instead of dictionary drift",
      images.find_airline(air_astana_story) == "Air Astana")
check("aircraft family match never over-claims a sub-variant",
      images.find_aircraft_type(make_article(
          "a", "The Airbus A350 landed")) == "Airbus A350")
check("ICAO type code A359 maps to its display name",
      images.find_aircraft_type(make_article(
          "a", "DAL flight, type A359, arrived")) == "Airbus A350-900")
check("Unicode case equivalences survive ASCII aircraft filtering",
      images._aircraft_types_in_text("A35K") == ["Airbus A350-1000"]
      and all(images._aircraft_types_in_text(name, ["IST"]) == ["IST"]
              for name in ("İST", "ıST", "IſT")))
check("non-ASCII model aliases keep regex case equivalences",
      images._aircraft_types_in_text("Σ 測試", ["ς", "測試"]) == ["ς", "測試"])
check("mixed case, boundaries, overlapping models and order are preserved",
      images._aircraft_types_in_text("XB738 B738Z b789 b738 b789", ["B738 B789"])
      == ["Boeing 787-9", "B738 B789", "Boeing 737-800"])
luna_story = make_article(
    "a-luna", "Rheinmetall LUNA NG drone receives military certification")
luna_story["en"]["body"].append(
    "Certification follows standards used for the Airbus A320.")
luna_story["entities"]["aircraft_models"] = ["LUNA NG", "Airbus A320"]
check("headline aircraft entity outranks a comparison type in the body",
      images.find_aircraft_type(luna_story) == "LUNA NG")
check("no visual entity -> resolve_image returns None without HTTP",
      (fake.calls.clear() is None
       and images.resolve_image(make_article(
           "a", "Global travel demand keeps rising")) is None
       and fake.calls == []))
check("island wording maps to the airport photo query with zh subject",
      images.find_airport(make_article("a", "澎湖離島航線加班"))
      == ("Magong Airport Penghu", ["Magong"], "澎湖馬公機場"))
check("agency stories fall back to an official-agency photo query",
      images.find_org(make_article("a", "FAA announces new drone rule"))
      == ("Federal Aviation Administration headquarters",
          ["Federal Aviation"], "美國聯邦航空總署（FAA）總部"))
check("substring 'faa' inside a word never triggers the org match",
      images.find_org(make_article("a", "shortfaall of capacity")) is None)
military_story = make_article("a", "MH-60S Seahawk hard-lands in California")
military_story["entities"]["aircraft_models"] = [
    "MH-60S Seahawk", "HH-60W Jolly Green II"]
check("verified military aircraft entity extends the type matcher",
      images.find_aircraft_type(military_story) == "MH-60S Seahawk")
airport_story = make_article("a", "Incheon airport installs queue barrier")
airport_story["entities"]["airports"] = ["Incheon International Airport"]
check("verified global airport entity becomes a strict lookup target",
      images.find_airport(airport_story)
      == ("Incheon International Airport", ["Incheon"],
          "Incheon International Airport"))

# ── tier 1: planespotters by registration ────────────────────────────────────

reset()
fake.planespotters = PS_HIT
p = write_batch([make_article("a-reg", "Delta A350 N512DN arrived")])
images.main()
art = read_batch(p)[0]
check("registration match embeds the same-airframe photo",
      art["image"]["url"] == "https://cdn.planespotters.net/x_large.jpg"
      and art["image"]["kind"] == "airframe_photo"
      and art["image"]["provider"] == "Planespotters.net")
check("photographer credit and backlink preserved",
      art["image"]["credit"] == "Jane Spotter"
      and art["image"]["link"] == "https://www.planespotters.net/photo/123")

# ── tier 2: commons with license + token filters ────────────────────────────

reset()
fake.commons = COMMONS_HIT
p = write_batch([make_article("a-com", "Delta Air Lines Airbus A350 news")])
images.main()
art = read_batch(p)[0]
check("commons picks the free-licensed, token-matching file",
      art["image"]["url"] == "https://upload.wikimedia.org/delta-a350.jpg"
      and art["image"]["license"] == "CC BY-SA 4.0"
      and art["image"]["kind"] == "file_photo")
check("artist HTML stripped in credit",
      art["image"]["credit"] == "Some Photographer")
check("non-free and token-mismatched files rejected",
      "nonfree" not in json.dumps(art["image"])
      and "Random building" not in json.dumps(art["image"]))

reset()
fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0,
          "title": "File:China Airlines Airbus A350-900.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-a350.jpg",
              "extmetadata": {
                  "LicenseShortName": {"value": "CC BY-SA 4.0"},
                  "Artist": {"value": "Wrong Carrier"}}}]},
    "2": {"index": 1,
          "title": "File:STARLUX Airlines Airbus A350-900.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/starlux-a350.jpg",
              "extmetadata": {
                  "LicenseShortName": {"value": "CC BY 4.0"},
                  "Artist": {"value": "Correct Carrier"}}}]},
}}})
strict_match = images.lookup_commons(
    "STARLUX Airlines Airbus A350-900",
    ["A350", "STARLUX Airlines"],
    require_all=True,
)
check("airline and aircraft must both match the Commons title",
      strict_match["url"]
      == "https://upload.wikimedia.org/starlux-a350.jpg")

fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0,
          "title": "File:China Airlines B-180 Boeing 737-209.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-1986.jpg",
              "extmetadata": {
                  "DateTimeOriginal": {"value": "1986"},
                  "LicenseShortName": {"value": "Public domain"},
                  "Artist": {"value": "Unknown"}}}]},
    "2": {"index": 1,
          "title": "File:China Airlines Boeing 737-800 2026.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-2026.jpg",
              "extmetadata": {
                  "DateTimeOriginal": {"value": "2026-02-15"},
                  "LicenseShortName": {"value": "CC BY 4.0"},
                  "Artist": {"value": "Recent Photographer"}}}]},
}}})
recent_generic = images.lookup_commons(
    "China Airlines aircraft", ["China Airlines"],
    min_year=2016, prefer_recent=True)
check("generic airline fallback rejects old fleet photos and picks newest",
      recent_generic["url"]
      == "https://upload.wikimedia.org/china-2026.jpg"
      and recent_generic["photoYear"] == 2026)

fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0,
          "title": "File:Premium Economy Class - China Airlines Airbus A350 2026.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-cabin-2026.jpg",
              "extmetadata": {
                  "DateTimeOriginal": {"value": "2026-01-01"},
                  "LicenseShortName": {"value": "CC BY 4.0"},
                  "Artist": {"value": "Cabin Photographer"}}}]},
    "2": {"index": 1,
          "title": "File:China Airlines Boeing 777-300ER exterior 2025.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-exterior-2025.jpg",
              "extmetadata": {
                  "DateTimeOriginal": {"value": "2025-01-01"},
                  "LicenseShortName": {"value": "CC BY 4.0"},
                  "Artist": {"value": "Exterior Photographer"}}}]},
}}})
generic_exterior = images.lookup_commons(
    "China Airlines aircraft exterior", ["China Airlines"],
    min_year=2016, prefer_recent=True,
    reject_title_re=images._BAD_AIRLINE_INTERIOR_RE)
check("generic airline fallback rejects a newer cabin file in favor of exterior aircraft",
      generic_exterior["url"]
      == "https://upload.wikimedia.org/china-exterior-2025.jpg")

spicejet = make_article("a-spicejet", "SpiceJet extends flight suspensions")
spicejet["entities"]["airlines"] = ["SpiceJet"]
photo_metadata = {
    "DateTimeOriginal": {"value": "2022-03-25"},
    "LicenseShortName": {"value": "CC BY-SA 2.0"},
    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/2.0"},
    "Artist": {"value": "Anna Zvereva"},
}
spicejet_title = 'filetype:bitmap intitle:"SpiceJet"'
fake.commons_queries = {
    "filetype:bitmap SpiceJet aircraft exterior": FakeResp(),
    spicejet_title: FakeResp(200, {"query": {"pages": {
        "1": {"title": "File:SpiceJet bus at Chennai International Airport.jpg",
              "imageinfo": [{"thumburl": "https://upload.wikimedia.org/bus.jpg",
                             "extmetadata": photo_metadata}]},
        "2": {"title": "File:SpiceJet Boeing 737-8 MAX without reuse evidence.jpg",
              "imageinfo": [{"thumburl": "https://upload.wikimedia.org/unverified.jpg",
                             "extmetadata": {**photo_metadata, "LicenseUrl": {}}}]},
        "3": {"title": "File:SpiceJet Boeing 737-8 MAX VT-MXK.jpg",
              "imageinfo": [{"thumburl": "https://upload.wikimedia.org/spicejet-737.jpg",
                             "descriptionurl": "https://commons.wikimedia.org/wiki/File:SpiceJet.jpg",
                             "extmetadata": photo_metadata}]},
    }}}),
}
fallback_photo = images.resolve_image(spicejet)
check("carrier title fallback recovers an attributed exterior aircraft, not a bus or unlicensed result",
      fallback_photo is not None
      and fallback_photo["url"] == "https://upload.wikimedia.org/spicejet-737.jpg"
      and fallback_photo["licenseUrl"] == "https://creativecommons.org/licenses/by-sa/2.0")
check("gallery uses the same title fallback for missing first images",
      collect_gallery(spicejet) == [fallback_photo])
fake.commons_queries['filetype:bitmap deepcat:"SpiceJet"'] = fake.commons_queries.pop(spicejet_title)
check("category-only recovery keeps the same aircraft, carrier and reuse rights gates",
      images.resolve_image(spicejet)["url"] == fallback_photo["url"])
check("gallery also searches the Commons category after a text miss",
      collect_gallery(spicejet)[0]["url"] == fallback_photo["url"])
check("category candidate cannot exceed the stock reuse limit",
      images.resolve_image(spicejet, usage={images.image_key(fallback_photo): images.MAX_STOCK_REUSE})
      is None)
check("category fallback will not use stock aircraft for an executive appointment",
      not list(images.commons_stock_candidates(
          make_article("a-executive", "SpiceJet names new chief executive"))))
check("category fallback does not treat a body-only comparison as the primary model",
      not list(images.commons_stock_candidates({
          **make_article("a-personnel", "SpiceJet union reaches tentative agreement"),
          "en": {"title": "SpiceJet union reaches tentative agreement",
                 "body": ["A comparison mentioned the Boeing 737."]},
      })))
logan = make_article("a-logan", "Logan Airport runway reopens")
logan["entities"]["airports"] = ["Logan Airport"]
logan_photo = "https://upload.wikimedia.org/logan-runway.jpg"
fake.commons_queries.update({
    "Logan Airport": FakeResp(200, {"query": {"search": [
        {"title": "Category:Logan International Airport"},
    ]}}),
    'filetype:bitmap deepcat:"Logan International Airport"': FakeResp(200, {"query": {"pages": {
        "1": {"title": "File:Logan International Airport runway.jpg",
              "imageinfo": [{"thumburl": logan_photo,
                             "descriptionurl": "https://commons.wikimedia.org/wiki/File:Logan.jpg",
                             "extmetadata": photo_metadata}]},
    }}}),
})
check("category search resolves the Commons name for a shortened airport name",
      (images.lookup_commons_category(logan) or {}).get("url") == logan_photo)
fake.commons_queries["Logan Airport"] = FakeResp(503)
check("category service failure leaves the unmatched airport without a photo",
      images.lookup_commons_category(logan) is None)
china = make_article("a-china-category", "China Airlines extends flight suspensions")
china["entities"]["airlines"] = ["China Airlines"]
china_alternate = "https://upload.wikimedia.org/china-777.jpg"
fake.commons_queries['filetype:bitmap deepcat:"China Airlines"'] = FakeResp(
    200, {"query": {"pages": {
        "1": {"title": "File:China Airlines Boeing 737-800.jpg", "index": 1,
              "imageinfo": [{"thumburl": "https://upload.wikimedia.org/china-737.jpg",
                             "descriptionurl": "https://commons.wikimedia.org/wiki/File:China_737.jpg",
                             "extmetadata": photo_metadata}]},
        "2": {"title": "File:China Airlines Boeing 777-300ER.jpg", "index": 2,
              "imageinfo": [{"thumburl": china_alternate,
                             "descriptionurl": "https://commons.wikimedia.org/wiki/File:China_777.jpg",
                             "extmetadata": photo_metadata}]},
    }}})
check("category stock accepts the second verified flagship model but not excluded aircraft",
      [p["url"] for p in images.commons_stock_candidates(china)] == [china_alternate])
fake.commons_queries = {}

fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0,
          "title": "File:China Airlines Premium Economy Class 2026.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/china-cabin-only.jpg",
              "extmetadata": {
                  "DateTimeOriginal": {"value": "2026-01-01"},
                  "LicenseShortName": {"value": "CC BY 4.0"},
                  "Artist": {"value": "Cabin Photographer"}}}]},
}}})
check("generic airline fallback returns no image when only cabin files match",
      images.lookup_commons(
          "China Airlines aircraft exterior", ["China Airlines"],
          min_year=2016, prefer_recent=True,
          reject_title_re=images._BAD_AIRLINE_INTERIOR_RE) is None)

generic_china_story = make_article(
    "a-generic-china", "China Airlines provides relief flight assistance")
generic_china_story["entities"]["airlines"] = ["China Airlines"]
old_generic_airline_image = {
    "url": "https://upload.wikimedia.org/China_Airlines_Airbus_A350-900.jpg",
    "link": "https://commons.wikimedia.org/w/old",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "China Airlines Airbus A350-900",
    "subject": "China Airlines Airbus A350-900",
}
fresh_generic_airline_image = dict(old_generic_airline_image,
                                   photoYear=now_utc().year)
check("cached generic airline photo without a recent capture year is stale",
      not images.existing_image_matches(
          generic_china_story, old_generic_airline_image)
      and images.existing_image_matches(
          generic_china_story, fresh_generic_airline_image))

modern_g400 = make_article(
    "a-modern-g400", "Gulfstream begins G400 cabin flight tests with PW812GA engines")
modern_g400["entities"]["aircraft_models"] = ["G400"]
old_g400_photo = {
    "url": "https://upload.wikimedia.org/2004_Gulfstream_G-IV_(G400).jpg",
    "link": "https://commons.wikimedia.org/wiki/File:2004_Gulfstream_G-IV_(G400).jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "G400", "subject": "Gulfstream G-IV (G400)",
    "description": "N413QS 2004 Gulfstream Aerospace G-IV (G400)",
    "photoYear": 2014,
}
check("new G400 story rejects the old G-IV-derived G400 photo",
      not images.existing_image_matches(modern_g400, old_g400_photo))
check("new G400 story rejects an old capture even without a G-IV label",
      not images.existing_image_matches(
          modern_g400, dict(old_g400_photo,
                           description="Gulfstream G400", photoYear=2014,
                           url="https://upload.wikimedia.org/g400.jpg",
                           link="https://commons.wikimedia.org/wiki/File:G400.jpg")))
check("new G400 story accepts a documented current-generation aircraft",
      images.existing_image_matches(
          modern_g400, dict(old_g400_photo,
                           description="Gulfstream G400 flight-test aircraft",
                           photoYear=2025,
                           url="https://upload.wikimedia.org/new-g400.jpg",
                           link="https://commons.wikimedia.org/wiki/File:New_G400.jpg")))
legacy_g400 = make_article("a-legacy-g400", "Gulfstream G-IV (G400) fleet history")
legacy_g400["entities"]["aircraft_models"] = ["G400"]
check("explicit G-IV history may use its actual old G400 photo",
      images.existing_image_matches(legacy_g400, old_g400_photo))

cabin_generic_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Premium_Economy_Class_-_China_Airlines.jpg")
check("cached generic airline cabin photo is stale",
      not images.existing_image_matches(
           generic_china_story, cabin_generic_image))

brussels_story = make_article("a-brussels", "Brussels Airlines opens Arctic routes")
brussels_story["entities"]["airlines"] = ["Brussels Airlines", "Lufthansa"]
lufthansa_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Lufthansa_aircraft.jpg",
    matched="Lufthansa aircraft",
    subject="Lufthansa",
)
check("cached comparison-carrier photo is stale",
      not images.existing_image_matches(brussels_story, lufthansa_image))

weather_story = make_article("a-weather", "Typhoon changes Taiwan airlines flights")
weather_story["entities"]["airlines"] = [
    "Tigerair Taiwan", "China Airlines", "STARLUX Airlines"]
tigerair_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Tigerair_Taiwan_A320.jpg",
    matched="Tigerair Taiwan aircraft",
    subject="Tigerair Taiwan",
)
check("background carrier does not illustrate a multi-airline weather story",
      not images.existing_image_matches(weather_story, tigerair_image))

facility_story = make_article("a-facility", "Incheon airport installs queue barrier")
facility_story["entities"]["airports"] = ["Incheon International Airport"]
a320_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Lufthansa_A320.jpg",
    matched="Airbus A320 aircraft",
    subject="Airbus A320",
)
check("aircraft photo is stale for an airport-facility story",
      not images.existing_image_matches(facility_story, a320_image))
airport_facility_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Incheon_airport_queue.jpg",
    matched="Incheon International Airport",
    subject="Incheon International Airport",
)
check("strict airport match remains compatible with an airport-facility story",
      images.existing_image_matches(facility_story, airport_facility_image))

drone_story = make_article("a-drone", "Amazon expands drone delivery service")
drone_image = {
    "url": "https://upload.wikimedia.org/Quadcopter_Drone_in_flight.jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "topic:drone", "subject": "drone file photo",
}
check("generic quadcopter cannot stand in for Amazon delivery hardware",
      not images.existing_image_matches(drone_story, drone_image))
unrelated_airliner_image = {
    "url": "https://upload.wikimedia.org/Lufthansa_Airbus_A320.jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "Airbus A320 aircraft", "subject": "Airbus A320",
}
check("comparison airliner photo is stale for a headline drone model",
      not images.existing_image_matches(luna_story, unrelated_airliner_image))

malaysia_story = make_article("a-malaysia", "Malaysia Airlines completes drug testing")
malaysia_story["entities"]["airlines"] = ["Malaysia Airlines"]
wreckage_image = dict(
    fresh_generic_airline_image,
    url="https://upload.wikimedia.org/Malaysia_Airlines_wreckage.png",
    matched="Malaysia Airlines aircraft",
    subject="Malaysia Airlines",
)
check("wreckage image is stale for a non-incident airline story",
      not images.existing_image_matches(malaysia_story, wreckage_image))

incident_story = make_article("a-incident", "Cirrus Vision Jet hard-lands on runway")
incident_story["entities"]["aircraft_models"] = ["Cirrus Vision Jet"]
incident_story["entities"]["airports"] = ["Driggs-Reed Memorial Airport"]
check("incident with a verified aircraft type does not fall back to a generic airport",
      images.resolve_image(incident_story) is None)

air_macau_story = make_article(
    "a-air-macau", "Air Macau Airbus A321neo B-MBU arrived")
wrong_airline_image = {
    "url": "https://upload.wikimedia.org/KLM_Airbus_A321neo.jpg",
    "link": "https://commons.wikimedia.org/w/klm",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "Airbus A321neo aircraft", "subject": "Airbus A321neo",
}
exact_airframe_image = {
    "url": "https://upload.wikimedia.org/Air_Macau_B-MBU.jpg",
    "link": "https://commons.wikimedia.org/w/bmbu",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "B-MBU", "subject": "Air Macau Airbus A321neo B-MBU",
    "description": "Air Macau Airbus A321neo B-MBU",
}
check("revised article rejects a generic photo from another airline",
      not images.existing_image_matches(
          air_macau_story, wrong_airline_image))
check("exact-registration Commons photo remains compatible",
      images.existing_image_matches(air_macau_story, exact_airframe_image))

# org fallback end-to-end, with the logo/map title filter
reset()
fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0, "title": "File:FAA logo.svg", "imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/logo.png",
        "extmetadata": {"LicenseShortName": {"value": "Public domain"},
                        "Artist": {"value": "FAA"}}}]},
    "2": {"index": 1,
          "title": "File:Federal Aviation Administration headquarters.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/faa-hq.jpg",
              "descriptionshorturl": "https://commons.wikimedia.org/w/9",
              "extmetadata": {
                  "DateTimeOriginal": {"value": str(now_utc().year)},
                  "LicenseShortName": {"value": "CC BY-SA 3.0"},
                  "Artist": {"value": "Photographer"}}}]},
}}})
p = write_batch([make_article("a-org", "FAA announces enforcement action")])
images.main()
art = read_batch(p)[0]
check("agency fallback attaches the building photo, never the logo",
      art["image"]["url"] == "https://upload.wikimedia.org/faa-hq.jpg"
      and "logo" not in art["image"]["url"])
check("photo carries its zh subject caption",
      art["image"]["subject"] == "美國聯邦航空總署（FAA）總部")

old_caa_file = {
    "url": "https://upload.wikimedia.org/caa-1948.jpg",
    "link": "https://commons.wikimedia.org/w/old-caa",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "交通部民用航空局", "subject": "交通部民用航空局",
    "photoYear": 1948,
}
caa_story = make_article("a-caa", "Taiwan CAA holds drone meeting")
caa_story["zh"]["body"] = ["交通部民用航空局召開無人機管理會議"]
check("cached generic agency photo that is too old is stale",
      not images.existing_image_matches(caa_story, old_caa_file))

reset()
caa_url = "https://www.caa.gov.tw/NewsPublish-Content.aspx?nid=2574"
caa_story["sources"] = [{"name": "CAA Taiwan", "url": caa_url}]
fake.source_pages[caa_url] = FakeResp(200, text='''
<a href="../FileAtt.ashx?lang=1&amp;id=41286"
 class="download-filebase"
 title="民航局舉辦遙控無人機管理業務工作會議1.jpg">photo</a>
''')
official = images.resolve_image(caa_story)
check("official CAA release attachment wins as the event photo",
      official["url"]
      == "https://www.caa.gov.tw/FileAtt.ashx?lang=1&id=41286"
      and official["kind"] == "event_photo"
      and official["link"] == caa_url)

# ── cache behaviour ──────────────────────────────────────────────────────────

reset()
fake.commons = FakeResp(200, {"query": {"pages": {
    "1": {"index": 0,
          "title": "File:Air Macau B-MBU Airbus A321neo.jpg",
          "imageinfo": [{
              "thumburl": "https://upload.wikimedia.org/Air_Macau_B-MBU.jpg",
              "descriptionshorturl": "https://commons.wikimedia.org/w/bmbu",
              "extmetadata": {
                  "LicenseShortName": {"value": "CC BY-SA 4.0"},
                  "Artist": {"value": "Air Macau Photographer"}}}]},
}}})
p = write_batch([make_article(
    "a-stale-airline", "Air Macau Airbus A321neo B-MBU arrived",
    image=dict(wrong_airline_image))])
(TMP / "images.json").write_text(json.dumps({"articles": {
    "a-stale-airline": {"status": "matched",
                        "image": wrong_airline_image}}}), encoding="utf-8")
images.main()
art = read_batch(p)[0]
cache = json.loads((TMP / "images.json").read_text(encoding="utf-8"))
check("stale airline photo and cached match are replaced together",
      art["image"]["url"]
      == "https://upload.wikimedia.org/Air_Macau_B-MBU.jpg"
      and "KLM" not in json.dumps(art["image"])
      and cache["articles"]["a-stale-airline"]["image"]["url"]
      == "https://upload.wikimedia.org/Air_Macau_B-MBU.jpg")

reset()
fake.commons = COMMONS_HIT
p = write_batch([make_article("a-cache", "Delta Air Lines Airbus A350")])
images.main()
n_first = len(fake.calls)
arts = read_batch(p)
for a in arts:  # simulate the next hourly run on a fresh article copy
    a["image"] = None
write_batch(arts)
fake.calls.clear()
images.main()
check("matched result is reused from cache with zero HTTP calls",
      n_first >= 1 and fake.calls == []
      and read_batch(p)[0]["image"]["kind"] == "file_photo")

reset()
p = write_batch([make_article("a-none", "Delta Air Lines Airbus A350")])
fake.commons = FakeResp(200, {})  # no results
images.main()
fake.calls.clear()
images.main()
check("negative result is not retried before the retry window",
      fake.calls == [] and read_batch(p)[0]["image"] is None)
negative_entry = json.loads(
    (TMP / "images.json").read_text(encoding="utf-8"))["articles"]["a-none"]
check("negative cache records provider rejection reasons",
      bool(negative_entry.get("rejection_reasons"))
      and any("no-result" in reason
              for reason in negative_entry["rejection_reasons"]))

due_articles = [make_article(str(i), "Delta Air Lines Airbus A350")
                for i in range(40)]
check("lookup budget scales with backlog and remains bounded",
      images._lookup_budget(due_articles, {}, now_utc()) == 14
      and images._lookup_budget(due_articles * 10, {}, now_utc())
      == images.MAX_LOOKUPS_PER_RUN)

# A negative cache entry must never become permanent. After the initial
# six-hour retries, a newly available image is still attached on a later
# daily retry while the article remains in the seven-day news window.
cache_path = TMP / "images.json"
cache = json.loads(cache_path.read_text(encoding="utf-8"))
cache["articles"]["a-none"]["attempts"] = images.FAST_RETRY_ATTEMPTS
cache["articles"]["a-none"]["next_retry_utc"] = (
    now_utc() - timedelta(minutes=1)).isoformat()
cache_path.write_text(json.dumps(cache), encoding="utf-8")
fake.commons = COMMONS_HIT
fake.calls.clear()
images.main()
check("image appearing after the old retry cap is attached automatically",
      bool(fake.calls)
      and read_batch(p)[0]["image"]["url"]
      == "https://upload.wikimedia.org/delta-a350.jpg")
check("negative image retries back off from six hours to daily",
      images._retry_after_hours(images.FAST_RETRY_ATTEMPTS) == 6
      and images._retry_after_hours(images.FAST_RETRY_ATTEMPTS + 1) == 24)

reset()
existing = {"url": "https://example.org/keep.jpg", "kind": "file_photo", "provider": "manual"}
p = write_batch([make_article("a-keep", "Delta Air Lines Airbus A350",
                              image=dict(existing))])
images.main()
check("explicit manual images are never overwritten or re-looked-up",
      read_batch(p)[0]["image"] == existing and fake.calls == [])

# ── network failure never breaks the pipeline ────────────────────────────────

reset()
write_batch([make_article("a-err", "Delta Air Lines Airbus A350")])


def _boom(url, **kw):
    raise OSError("network down")


images.requests = types.SimpleNamespace(get=_boom)
check("network failure -> exit 0, article simply keeps no image",
      images.main() == 0)
images.requests = types.SimpleNamespace(get=fake.get)

# ── build-side normalization & honest labels ─────────────────────────────────

img = build.normalize_image({"url": "https://upload.wikimedia.org/a.jpg",
                             "subject": "China Airlines Boeing 777-300ER",
                             "link": "https://commons.wikimedia.org/w/1",
                             "credit": "P", "license": "CC BY 4.0",
                             "provider": "Wikimedia Commons",
                             "kind": "file_photo"})
check("normalize_image keeps attribution fields",
      img["credit"] == "P" and img["license"] == "CC BY 4.0"
      and img["kind"] == "file_photo")
check("normalize_image rejects non-http urls",
      build.normalize_image({"url": "javascript:alert(1)"}) is None
      and build.normalize_image("data:text/html,x") is None)
check("uncaptioned legacy string uses brand fallback",
      build.normalize_image("https://x.example/y.jpg") is None)
check("unknown kind coerced to file_photo (never fake 'event photo')",
      build.normalize_image({"url": "https://x.example/y.jpg",
                             "subject": "Airbus A350 aircraft",
                             "kind": "unverified_event"})["kind"]
      == "file_photo")
check("verified official event-photo kind is preserved",
      build.normalize_image({"url": "https://www.caa.gov.tw/photo.jpg",
                             "subject": "民航局防災演練現場",
                             "kind": "event_photo"})["kind"]
      == "event_photo")
check("honest file-photo labels present in both languages",
      "資料照片（非事件現場照片）" in
      (REPO / "pipeline" / "build.py").read_text(encoding="utf-8")
      and "File photo (not from this event)" in
      (REPO / "pipeline" / "build.py").read_text(encoding="utf-8"))
check("images.py needs no API key and calls no paid endpoint",
      all(m not in (REPO / "pipeline" / "images.py")
          .read_text(encoding="utf-8")
          for m in ("API_KEY", "apikey", "newsapi", "bing", "serpapi",
                    "perplexity")))

published = json.loads(
    (REPO / "data" / "articles" / "2026-08-03T12.json")
    .read_text(encoding="utf-8"))["articles"]
by_id = {article["id"]: article for article in published}
starlux_published = by_id[
    "a-20260803-1232-starlux-airlines-launches-first-european"]
indigo_published = by_id[
    "a-20260803-1232-willie-walsh-begins-first-day-as-indigo"]
check("published STARLUX article uses official brand and matching aircraft",
      "星宇航空" in starlux_published["zh"]["title"]
      and "星達航空" not in json.dumps(starlux_published, ensure_ascii=False)
      and "Starlux_Airlines_Airbus_A350-900" in
      starlux_published["image"]["url"]
      and "China_Airlines" not in starlux_published["image"]["url"])
check("published IndiGo article uses owner-approved name and aircraft",
      "IndiGo（印度靛藍航空）" in indigo_published["zh"]["title"]
      and "印地高" not in json.dumps(indigo_published, ensure_ascii=False)
      and "IndiGo_VT-IJB_A320neo" in indigo_published["image"]["url"]
      and "British_Airways" not in indigo_published["image"]["url"])

regional_story = make_article(
    "a-regional-brand",
    "Air Canada Express CRJ900 collision at LaGuardia")
regional_story["entities"] = {
    "airlines": ["Air Canada Express", "Jazz Aviation"],
    "aircraft_models": ["CRJ900"],
}
regional_image = {
    "url": "https://upload.wikimedia.org/air-canada-crj900.jpg",
    "link": "https://commons.wikimedia.org/wiki/File:Air_Canada_CRJ900.jpg",
    "provider": "Wikimedia Commons",
    "kind": "file_photo",
    "matched": "Air Canada Express CRJ900",
    "subject": "Air Canada Express CRJ900",
    "photoYear": 2025,
}
check("parent airline brand remains valid for its regional operation",
      images.existing_image_matches(regional_story, regional_image))

south_bend = json.loads((REPO / "data" / "articles" /
                         "scheduled-american-airlines-south-bend-crj700-20261025.json")
                        .read_text(encoding="utf-8"))["articles"][0]
wrong_south_bend_image = {
    "url": "https://upload.wikimedia.org/american-airlines-a321neo.jpg",
    "link": "https://commons.wikimedia.org/wiki/File:American_A321neo.jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "American Airlines Airbus A321neo",
    "subject": "American Airlines Airbus A321neo",
    "description": "American Airlines Airbus A321neo N407AN departing Boston July 2026",
    "photoYear": 2026,
}
check("scheduled aircraft entity identifies the CRJ-700",
      images.find_aircraft_type(south_bend) == "Bombardier CRJ-700")
check("South Bend article uses a curated CRJ-700 rather than the wrong A321neo",
      isinstance(south_bend.get("image"), dict)
      and "CRJ-70" in south_bend["image"].get("subject", "")
      and "A321neo" not in south_bend["image"].get("url", "")
      and images.existing_image_matches(south_bend, south_bend["image"]))
check("cached A321neo photo cannot be reused for the CRJ-700 article",
      not images.existing_image_matches(south_bend, wrong_south_bend_image))
check("documented CRJ-700 photo remains eligible",
      images.existing_image_matches(
          south_bend, dict(wrong_south_bend_image,
                           url="https://upload.wikimedia.org/american-airlines-crj700.jpg",
                           matched="American Airlines CRJ-700",
                           subject="American Airlines CRJ-700",
                           description="American Airlines CRJ-700 at Chicago")))

e175_story = json.loads((REPO / "data" / "articles" /
                         "scheduled-embraer-e175-thrust-noise-20261024.json")
                        .read_text(encoding="utf-8"))["articles"][0]
wrong_e175_image = {
    "url": "https://upload.wikimedia.org/airbaltic-a220.jpg",
    "link": "https://commons.wikimedia.org/wiki/File:AirBaltic_A220.jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "Airbus A220 aircraft", "subject": "Airbus A220",
    "description": "Frankfurt Airport airBaltic Airbus A220-300 YL-ABL",
    "photoYear": 2023,
}
check("E175 headline rejects a comparison A220 photo",
      images.find_aircraft_type(e175_story) == "Embraer E175"
      and not images.existing_image_matches(e175_story, wrong_e175_image)
      and (not e175_story.get("image")
           or images.existing_image_matches(e175_story, e175_story["image"])))

africa_world = json.loads((REPO / "data" / "articles" /
                           "scheduled-africa-world-e190-west-africa-20261023.json")
                          .read_text(encoding="utf-8"))["articles"][0]
air_canada_e190 = {
    "url": "https://upload.wikimedia.org/air-canada-e190.jpg",
    "link": "https://commons.wikimedia.org/wiki/File:Air_Canada_E190.jpg",
    "provider": "Wikimedia Commons", "kind": "file_photo",
    "matched": "Embraer E190 aircraft", "subject": "Embraer E190",
    "description": "Air Canada Embraer E190 C-FLWE",
    "photoYear": 2020,
}
check("scheduled operator names its primary airline",
      images.find_airline(africa_world) == "Africa World Airlines")
check("Africa World article uses its own operator photo, not Air Canada E190",
      isinstance(africa_world.get("image"), dict)
      and "9GAFQ" in africa_world["image"].get("url", "")
      and "Air_Canada" not in africa_world["image"].get("url", "")
      and not images.existing_image_matches(africa_world, air_canada_e190))
check("Africa World E190 photo remains eligible",
      images.existing_image_matches(
          africa_world, dict(air_canada_e190,
                             url="https://upload.wikimedia.org/africa-world-e190.jpg",
                             link="https://commons.wikimedia.org/wiki/File:Africa_World_E190.jpg",
                             matched="Africa World Airlines Embraer E190",
                             subject="Africa World Airlines Embraer E190",
                             description="Africa World Airlines Embraer E190 in Accra")))

air_astana = json.loads((REPO / "data" / "articles" /
                         "scheduled-air-astana-787-9-flight-testing-20261025.json")
                        .read_text(encoding="utf-8"))["articles"][0]
check("exact Air Astana airframe photo survives operator matching",
      images.find_airline(air_astana) == "Air Astana"
      and images.existing_image_matches(air_astana, air_astana["image"]))
sf260_incident = json.loads((REPO / "data" / "articles" /
                             "2026-10-26T10.json")
                            .read_text(encoding="utf-8"))["articles"][0]
check("military operator is not treated as an airline",
      images.find_airline(sf260_incident) is None
      and images.existing_image_matches(sf260_incident,
                                        sf260_incident["image"]))

all_published_images = []
for article_path in (REPO / "data" / "articles").glob("*.json"):
    batch = json.loads(article_path.read_text(encoding="utf-8"))
    for article in batch.get("articles") or []:
        image = article.get("image") or ""
        all_published_images.append(
            str(image.get("url") or "") if isinstance(image, dict)
            else str(image))
check("retired B-180 accident airframe is absent from published images",
      not any("China_Airlines_B-180_Boeing_737-209" in url
              for url in all_published_images))

reset()
visible = make_article("a-visible-image", "Gulfstream G400 flight tests")
archived = dict(visible, id="a-archived-image", archived=True)
write_batch([visible, archived], "archive-check.json")
recent = list(images._recent_batches())
check("image refresh ignores archived articles",
      len(recent) == 1 and [a["id"] for a in recent[0][2]] == [visible["id"]])

print(f"\n{CHECKS} checks passed, {FAILED} failed"
      if not FAILED else f"\n{CHECKS - FAILED}/{CHECKS} passed, "
      f"{FAILED} FAILED")
if __name__ == "__main__":
    sys.exit(1 if FAILED else 0)
