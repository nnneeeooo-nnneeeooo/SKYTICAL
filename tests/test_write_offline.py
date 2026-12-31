"""Offline tests for pipeline/write.py (no API key, no network, no pytest).

Run from the repo root:  py tests\\test_write_offline.py   (or python3 on Linux)

The tests point the pipeline at a temporary data directory via AVWIRE_DATA_DIR
and monkeypatch write.draft_group with canned model output, so no Anthropic
API call is ever attempted.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from unittest.mock import patch
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "write"
TMP_BASE = Path(tempfile.mkdtemp(prefix="avwire-write-test-"))
DATA = TMP_BASE / "data"

# Must be set BEFORE importing common/write (common.DATA_DIR reads it at import).
os.environ["AVWIRE_DATA_DIR"] = str(DATA)
sys.path.insert(0, str(ROOT / "pipeline"))

import common  # noqa: E402
import companion  # noqa: E402
import providers  # noqa: E402
import write  # noqa: E402
from editorial_policy import PublicationRoute  # noqa: E402

# This suite is explicitly offline.  Production enrichment is tested in its
# own modules; prevent fixture domains from ever reaching requests here.
write.enrich_pending = lambda groups, **kwargs: None
companion.enrich_thin_groups = lambda groups: 0
write.recover_sources = lambda group, **kwargs: False
# Admission makes real catalog/inference calls; this suite supplies canned
# drafts. Its network and admission behavior is covered in test_free_provider_probe.
providers.GeminiProvider.requires_verification = False

NOW = common.now_utc()
OLD_STAMP = common.iso_minute(NOW - timedelta(days=30))
RECENT_STAMP = common.iso_minute(NOW - timedelta(days=3))
OLD_DATE = (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
RECENT_DATE = (NOW - timedelta(days=2)).strftime("%Y-%m-%d")

_EMPTY_ENTITIES = {key: [] for key in write.ENTITY_KEYS}

_ZH_TEST_BODY = [
    ("本段測試稿只用來驗證文章資料結構與發布流程，內容清楚交代事件主體、"
     "已知時間、發生地點、公開數據、來源說法與目前狀態，不加入未經來源"
     "支持的推測、因果、評論或背景資料。") * 2
    for _ in range(write.MIN_BODY_PARAGRAPHS)
]
_EN_TEST_BODY = [
    ("This test paragraph validates the article structure and publishing "
     "flow while covering the documented subject, timing, location, figures, "
     "attributed statement, and current status without adding speculation, "
     "causation, commentary, or background unsupported by the supplied source. "
     "Every sentence remains deliberately factual and traceable to the test "
     "material. ") * 2
    for _ in range(write.MIN_BODY_PARAGRAPHS)
]

DRAFT_SAFETY = {
    # Legacy model output is accepted for migration, then normalized to direct
    # publication only after deterministic evidence checks pass.
    "status": "manual_review",
    "decisionReason": "航空安全事件，調查進行中，須人工覆核",
    "facts": [
        {"factId": "F1",
         "claim": "NTSB 已對丹佛 737 衝出跑道事件展開調查",
         "sourceQuote": "The NTSB said it is investigating a runway excursion involving a United Airlines Boeing 737-8 at Denver International Airport during landing on July 25."},
        {"factId": "F2",
         "claim": "無人受傷",
         "sourceQuote": "No injuries were reported."},
    ],
    "headlineSupportedBy": ["F1"],
    "summarySupportedBy": ["F1", "F2"],
    "entities": {**_EMPTY_ENTITIES,
                 "organizations": ["NTSB"],
                 "airlines": ["United Airlines"],
                 "aircraft_models": ["Boeing 737-8"],
                 "airports": ["Denver International Airport"]},
    "eventStatus": "under_investigation",
    "riskFlags": ["accident_or_serious_incident", "investigation"],
    "requiresHumanReview": True,
    "cat": "safety",
    "zh": {
        "title": "聯合航空737丹佛衝出跑道",
        "summary": "聯合航空一架737-8於丹佛降落時衝出跑道，無人受傷，NTSB已展開調查。",
        "body": _ZH_TEST_BODY,
    },
    "en": {
        "title": "United 737 slides off Denver runway",
        "summary": "A United Airlines 737-8 slid off the runway while landing at Denver; no injuries were reported and the NTSB is investigating.",
        "body": _EN_TEST_BODY,
    },
    "flash": {
        "zh": "聯航737丹佛衝出跑道 無人受傷",
        "en": "United 737 slides off Denver runway; no injuries",
        "hot": True,
    },
    "incident": {
        "date": (NOW - timedelta(days=1)).strftime("%Y-%m-%d"),
        "sev": "ser",
        "aircraft": "B737-8",
        "operator": "United",
        "phase": {"zh": "降落", "en": "Landing"},
        "location": {"zh": "丹佛", "en": "Denver"},
        "desc": {"zh": "降落時衝出跑道", "en": "Runway excursion on landing"},
        "status": "open",
    },
}

DRAFT_BIZ = {
    "status": "publish",
    "decisionReason": "",
    "facts": [
        {"factId": "F1",
         "claim": "六月全球航空貨運需求年增 8.2%",
         "sourceQuote": "rose 8.2% in June 2026"},
        {"factId": "F2",
         "claim": "需求以貨運噸公里計算並與 2025 年六月比較",
         "sourceQuote": "measured in cargo tonne-kilometers, rose 8.2% in June 2026 compared with June 2025."},
    ],
    "headlineSupportedBy": ["F1"],
    "summarySupportedBy": ["F1", "F2"],
    "entities": {**_EMPTY_ENTITIES,
                 "organizations": ["International Air Transport Association"]},
    "eventStatus": "confirmed",
    "riskFlags": [],
    "requiresHumanReview": False,
    "cat": "biz",
    "zh": {
        "title": "IATA：六月全球航空貨運需求年增8.2%",
        "summary": "IATA公布六月全球航空貨運需求較去年同期成長8.2%。",
        "body": _ZH_TEST_BODY,
    },
    "en": {
        "title": "IATA: global air cargo demand up 8.2% in June",
        "summary": "IATA reported global air cargo demand rose 8.2% in June 2026 year on year.",
        "body": _EN_TEST_BODY,
    },
    "flash": {
        "zh": "IATA：六月航空貨運年增8.2%",
        "en": "IATA: June air cargo demand up 8.2%",
        "hot": False,
    },
    "incident": None,
}

# Fixtures must satisfy the current per-entity evidence contract. Keep the
# source quote intact while normalizing displayed Chinese as production does.
DRAFT_SAFETY["entityEvidence"] = [
    {"entityType": key, "value": value,
     "sourceQuote": DRAFT_SAFETY["facts"][0]["sourceQuote"],
     "sourceUrl": "https://www.ntsb.gov/news/press-releases/denver-737"}
    for key, values in DRAFT_SAFETY["entities"].items() for value in values
]
DRAFT_BIZ["entityEvidence"] = [{
    "entityType": "organizations", "value": "International Air Transport Association",
    "sourceQuote": "The International Air Transport Association reported",
    "sourceUrl": "https://www.iata.org/en/pressroom/2026-releases/2026-07-24-01/",
}]
DRAFT_SAFETY = write.normalize_reader_copy(DRAFT_SAFETY, write._S2T)
DRAFT_BIZ = write.normalize_reader_copy(DRAFT_BIZ, write._S2T)

_pass = 0
_fail = 0


def check(cond, label):
    global _pass, _fail
    if cond:
        _pass += 1
    else:
        _fail += 1
        print(f"FAIL: {label}")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def reset_data_dir():
    """Populate the temp data dir from the static fixtures."""
    if DATA.exists():
        shutil.rmtree(DATA)
    (DATA / "raw").mkdir(parents=True)
    (DATA / "articles").mkdir()
    shutil.copy(FIXTURES / "pending.json", DATA / "pending.json")
    shutil.copy(FIXTURES / "flashes.json", DATA / "flashes.json")
    shutil.copy(FIXTURES / "flightaware.json", DATA / "raw" / "flightaware.json")
    seen = (FIXTURES / "seen.json").read_text(encoding="utf-8")
    seen = seen.replace("__OLD__", OLD_STAMP).replace("__RECENT__", RECENT_STAMP)
    (DATA / "seen.json").write_text(seen, encoding="utf-8")
    incidents = (FIXTURES / "incidents.json").read_text(encoding="utf-8")
    incidents = incidents.replace("__OLD_DATE__", OLD_DATE)
    incidents = incidents.replace("__RECENT_DATE__", RECENT_DATE)
    (DATA / "incidents.json").write_text(incidents, encoding="utf-8")


def all_articles():
    rows = []
    for path in sorted((DATA / "articles").glob("*.json")):
        rows.extend(load(path).get("articles", []))
    return rows


def test_publish_flow():
    """Reliable business and safety drafts publish and pin immediately."""
    reset_data_dir()
    # Pre-seed the current hour's batch file to prove merging works.
    hour_path = DATA / "articles" / (NOW.strftime("%Y-%m-%dT%H") + ".json")
    dummy = {"articles": [{"id": "a-existing-dummy", "publishedUtc": OLD_STAMP,
                           "cat": "ops", "primarySource": "FAA", "image": None,
                           "zh": {}, "en": {}, "sources": [{"name": "x", "url": "y"}]}]}
    hour_path.write_text(json.dumps(dummy), encoding="utf-8")

    os.environ["GEMINI_API_KEY"] = "test-key-not-real"

    def fake_draft(client, group):
        if group["id"] == "g-20260726-0503-1":
            # A prompt-JSON model can smuggle extra top-level keys past the
            # schema; the validation pipeline must whitelist them away.
            dirty = json.loads(json.dumps(DRAFT_SAFETY))
            dirty["reasoning"] = "SECRET REASONING TRACE"
            return dirty
        if group["id"] == "g-20260726-0503-2":
            return DRAFT_BIZ
        return None  # refusal path: group stays pending + unseen

    original = write.draft_group
    write.draft_group = fake_draft
    try:
        write.main()
    finally:
        write.draft_group = original

    # --- both reliable drafts publish in the same run ----------------------
    articles = all_articles()
    check(len(articles) == 3,
          f"expected 3 articles (dummy + safety + biz), got {len(articles)}")
    check(any(a["id"] == "a-existing-dummy" for a in articles),
          "pre-existing article kept after merge")
    biz = next((a for a in articles if a.get("cat") == "biz"), None)
    check(biz is not None, "biz article published")
    check(re.fullmatch(r"a-\d{8}-\d{4}-[a-z0-9-]+", biz["id"]) is not None,
          f"article id format: {biz['id']}")
    check(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", biz["publishedUtc"]) is not None,
          f"publishedUtc format: {biz['publishedUtc']}")
    check(isinstance(biz["sources"], list) and len(biz["sources"]) >= 1
          and all("name" in s and "url" in s for s in biz["sources"]),
          "article credits its sources")
    check(isinstance(biz["zh"]["body"], list) and isinstance(biz["en"]["body"], list),
          "zh/en bodies are paragraph lists")
    check(biz["image"] is None, "biz article image is null")
    check(biz.get("writer", "").startswith("gemini:"),
          "writer provenance recorded")
    check(len(biz.get("facts", [])) == 2, "verified facts stored on article")
    check(biz.get("riskFlags") == [], "publish requires empty risk flags")
    check(biz.get("eventStatus") == "confirmed", "eventStatus stored")
    check(biz.get("entities", {}).get("organizations")
          == ["International Air Transport Association"], "entities stored")
    check(biz.get("sourcePublishedUtc") == "2026-07-24T09:00Z",
          f"source publish time recorded, got {biz.get('sourcePublishedUtc')}")
    safety = next((a for a in articles if a.get("cat") == "safety"), None)
    check(safety is not None, "reliable safety article auto-published")
    check(safety.get("riskFlags") == ["accident_or_serious_incident",
                                      "investigation"],
          "risk flags retained as audit metadata")
    check(safety.get("sourcePublishedUtc") == "2026-07-25T23:40Z",
          "safety source publication time retained")

    # --- newest direct publication is pinned in the homepage flash list ----
    flashes = load(DATA / "flashes.json")
    check(len(flashes) == common.MAX_FLASHES,
          f"flashes at cap {common.MAX_FLASHES}, got {len(flashes)}")
    check(flashes[0]["articleId"] == safety["id"]
          and flashes[0]["hot"] is True
          and flashes[0]["pinned"] is True,
          "safety flash is published and pinned")
    check(flashes[1]["articleId"] == biz["id"]
          and flashes[1]["pinned"] is True,
          "business flash is also pinned")

    # --- safety occurrence is added immediately ----------------------------
    incidents = load(DATA / "incidents.json")
    check(len(incidents) == 4 and incidents[0]["aircraft"] == "B737-8",
          "verified safety incident added immediately")

    # --- seen.json: every published group is consumed ----------------------
    seen = load(DATA / "seen.json")
    pending_fixture = load(FIXTURES / "pending.json")
    g1, g2, g3 = pending_fixture["groups"]
    for item in g1["items"] + g2["items"]:
        check(common.norm_url(item["url"]) in seen["urls"],
              f"published url recorded: {item['url']}")
    check(common.norm_url(g3["items"][0]["url"]) not in seen["urls"],
          "failed group url NOT recorded in seen.json")
    check(common.norm_url("https://recent.example.com/kept-story") in seen["urls"],
          "recent pre-existing seen url kept")
    check(common.norm_url("https://old.example.com/ancient-story") not in seen["urls"],
          "seen url older than 21 days pruned")
    title_keys = [row[0] for row in seen["titles"]]
    check("recent seen title" in title_keys, "recent seen title kept")
    check("old seen title" not in title_keys, "old seen title pruned")
    check(any("united jet slides off denver runway" in t for t in title_keys),
          "published titles recorded (normalized)")

    # --- pending.json: published removed, failed group kept ----------------
    pending = load(DATA / "pending.json")
    ids = [g["id"] for g in pending["groups"]]
    check(ids == ["g-20260726-0503-3"], f"only failed group left pending, got {ids}")
    check(pending["generatedUtc"] == pending_fixture["generatedUtc"],
          "pending generatedUtc preserved")

    # --- stats.json ----------------------------------------------------------
    stats = load(DATA / "stats.json")
    check(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", stats["updatedUtc"]) is not None,
          "stats updatedUtc format")
    check(stats["seriousThisWeek"] == 2,
          f"verified safety event counted immediately, got {stats['seriousThisWeek']}")
    check(stats["delaysWorldwide"] == 4201
          and stats["cancellationsWorldwide"] == 318,
          "FlightAware disruption counts merged")
    check(stats["flightAwareStatus"] == "ok", "FlightAware status recorded")
    check(not any(key in stats for key in ("flightsTracked", "delayRate", "notams")),
          "unsupported FlightAware metrics omitted")

    check(safety["id"].endswith("united-737-slides-off-denver-runway"),
          f"slug derived from en title: {safety['id']}")
    # 3 items in g-1, but two Reuters urls normalize to the same address.
    check(len(safety["sources"]) == 2,
          f"sources deduped by url, got {len(safety['sources'])}")
    check(safety["image"] is None and
          safety["sourceImageCandidates"][0]["url"] == "https://img.example.com/denver-737.jpg"
          and safety["sourceImageCandidates"][0]["sources"][0]["url"],
          "RSS image keeps source binding as a candidate, not an approved image")
    check(safety["primarySource"] == "NTSB", "primarySource carried from group")
    check(safety["sources"][0]["name"].startswith("NTSB — "),
          "source name = display name + shortened title")
    check(safety.get("riskFlags") == ["accident_or_serious_incident",
                                      "investigation"],
          "risk flags carried onto the auto-published article")
    check(len(safety.get("facts", [])) == 2, "verified facts carried over")
    check(safety.get("sourcePublishedUtc") == "2026-07-25T23:40Z",
          f"newest source publish time kept through auto-publication, "
          f"got {safety.get('sourcePublishedUtc')}")
    check(all(f["zh"] != "old flash 9" for f in flashes),
          "oldest flash dropped by the cap")
    check(incidents[0]["sev"] == "ser", "serious severity preserved")
    check(incidents[0]["articleId"] == safety["id"], "incident links to article")
    check(incidents[0]["sources"] == ["NTSB", "Reuters"],
          f"incident sources from group items, got {incidents[0]['sources']}")
    print("test_publish_flow: done")


def test_verified_routine_draft_is_queued_before_publication():
    """The writer consumes a verified routine group without a standalone page."""
    reset_data_dir()
    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    original = write.draft_group

    def fake_draft(client, group):
        if group["id"] == "g-20260726-0503-2":
            return DRAFT_BIZ
        return {"status": "reject", "decisionReason": "fixture skipped"}

    def route(group, article=None):
        if group["id"] == "g-20260726-0503-2":
            return PublicationRoute("industry_roundup", "routine_transaction")
        return PublicationRoute("standalone", "other")

    write.draft_group = fake_draft
    try:
        with patch.object(write, "publication_route", side_effect=route):
            write.main()
    finally:
        write.draft_group = original
    queue = load(DATA / "industry-roundup-queue.json")
    check(len(queue["items"]) == 1, "verified routine story held once")
    check(queue["items"][0]["article"]["cat"] == "biz",
          "queued story retains checked article fields")
    check(not all_articles(), "routine story has no standalone article")
    check(load(DATA / "stats.json")["newsWriter"]["roundupQueued"] == 1,
          "queue count recorded")
    print("test_verified_routine_draft_is_queued_before_publication: done")


def test_legacy_review_is_reverified_published_and_archived():
    """The retired queue is drained once without trusting its old decision."""
    reset_data_dir()
    group = load(FIXTURES / "pending.json")["groups"][0]
    stored_facts = write.verify_facts(DRAFT_SAFETY, group, "fixture")
    # review.json never retained fetched full text. Simulate a legacy row
    # whose compact source fields no longer contain the already-verified
    # quote, so migration must authenticate the stored fact provenance.
    for item in group["items"]:
        item["summary"] = "Aviation safety report with source-linked details."
    entry = {
        "id": "r-legacy-safety",
        "queuedUtc": common.iso_minute(NOW),
        "writer": "fixture:model",
        "group": group,
        "draft": json.loads(json.dumps(DRAFT_SAFETY)),
        "facts": stored_facts,
    }
    (DATA / "review.json").write_text(
        json.dumps([entry], ensure_ascii=False), encoding="utf-8")

    original = write.build_providers
    write.build_providers = lambda: []
    try:
        write.main()
    finally:
        write.build_providers = original

    articles = all_articles()
    check(len(articles) == 1 and articles[0]["cat"] == "safety",
          "legacy row publishes only after deterministic re-verification")
    check(common.load_json(DATA / "review.json", None) == [],
          "retired review queue is cleared")
    archive = common.load_json(DATA / "review-archive.json", [])
    check(len(archive) == 1
          and archive[0]["retirementResult"]
          == "published_after_reverification"
          and archive[0]["articleId"] == articles[0]["id"],
          "legacy row and its publication outcome are preserved for audit")
    flashes = common.load_json(DATA / "flashes.json", [])
    check(flashes[0]["articleId"] == articles[0]["id"]
          and flashes[0].get("pinned") is True,
          "migrated reliable story is pinned on the homepage")
    tampered = json.loads(json.dumps(entry))
    tampered["facts"][0]["sourceUrl"] = "https://attacker.invalid/fake"
    candidate, _, _, problem = write._legacy_review_candidate(tampered, NOW)
    check(candidate is None and problem == "no machine-verifiable sourceQuote",
          "edited stored fact cannot bypass source provenance verification")
    print("test_legacy_review_is_reverified_published_and_archived: done")


def test_group_cap_and_unique_ids():
    """Only the first 10 groups are drafted; duplicate slugs get unique ids."""
    reset_data_dir()
    for name in ("flashes.json", "incidents.json", "seen.json"):
        (DATA / name).unlink()
    groups = [
        {
            "id": f"g-cap-{i}",
            "primarySource": "FAA",
            "items": [{
                "title": f"FAA notice number {i}",
                "url": f"https://www.faa.gov/newsroom/notice-{i}",
                "publishedUtc": "2026-07-26T04:00Z",
                "summary": f"The FAA published notice number {i} with "
                           "operational details for certificate holders.",
                "image": None,
                "source": "FAA",
                "sourceKey": "faa",
            }],
        }
        for i in range(12)
    ]
    (DATA / "pending.json").write_text(
        json.dumps({"generatedUtc": "2026-07-26T05:03Z", "groups": groups}),
        encoding="utf-8")

    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    # Same en title every time; the quote must match THESE groups' titles.
    cap_draft = json.loads(json.dumps(DRAFT_BIZ))
    # The inherited IATA percentage has no support in these FAA notices.
    cap_draft["zh"]["title"] = cap_draft["zh"]["summary"] = "美國聯邦航空總署發布證照持有人營運通知"
    cap_draft["en"]["title"] = cap_draft["en"]["summary"] = "FAA publishes operational notices for certificate holders"
    cap_draft["flash"].update({lang: cap_draft[lang]["title"] for lang in ("zh", "en")})
    cap_draft["facts"] = [
        {"factId": "F1", "claim": "FAA 發布多則通知",
         "sourceQuote": "FAA notice number"},
        {"factId": "F2", "claim": "通知包含憑證持有人營運細節",
         "sourceQuote": "operational details for certificate holders"},
    ]
    cap_draft["summarySupportedBy"] = ["F1", "F2"]
    cap_draft["entities"] = dict(_EMPTY_ENTITIES)
    cap_draft["entityEvidence"] = []
    original = write.draft_group
    write.draft_group = lambda client, group: cap_draft
    try:
        write.main()
    finally:
        write.draft_group = original

    articles = all_articles()
    check(len(articles) == write.MAX_GROUPS_PER_RUN,
          f"cap: {write.MAX_GROUPS_PER_RUN} articles, got {len(articles)}")
    ids = [a["id"] for a in articles]
    check(len(set(ids)) == len(ids), "colliding slugs got unique article ids")
    pending = load(DATA / "pending.json")
    remaining = len(groups) - write.MAX_GROUPS_PER_RUN
    check(len(pending["groups"]) == remaining,
          f"{remaining} groups beyond the cap stay pending, got {len(pending['groups'])}")
    seen = load(DATA / "seen.json")
    check(len(seen["urls"]) == write.MAX_GROUPS_PER_RUN,
          f"seen has exactly the published urls, got {len(seen['urls'])}")
    flashes = load(DATA / "flashes.json")
    check(len(flashes) == write.MAX_GROUPS_PER_RUN, "flashes written from empty file")
    print("test_group_cap_and_unique_ids: done")


def test_no_api_key_end_to_end():
    """Without ANTHROPIC_API_KEY: exit 0, pending untouched, stats refreshed."""
    tmp2 = TMP_BASE / "nokey-data"
    (tmp2 / "raw").mkdir(parents=True)
    shutil.copy(FIXTURES / "pending.json", tmp2 / "pending.json")
    (tmp2 / "raw" / "flightaware.json").write_text(json.dumps({
        "source": "flightaware",
        "fetchedUtc": "2026-07-26T05:02Z",
        "ok": False,
        "error": "AEROAPI_KEY not set",
        "items": [],
    }), encoding="utf-8")
    pending_before = (tmp2 / "pending.json").read_bytes()

    env = dict(os.environ)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                "NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENCODE_API_KEY"):
        env.pop(key, None)
    env["AVWIRE_DATA_DIR"] = str(tmp2)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, str(ROOT / "pipeline" / "write.py")],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
    )
    check(result.returncode == 0, f"exit code 0 without key, got {result.returncode}: "
                                  f"{result.stderr.strip()}")
    check("no eligible model route" in result.stdout, "notice printed to stdout")
    check((tmp2 / "pending.json").read_bytes() == pending_before,
          "pending.json untouched without key")
    stats = load(tmp2 / "stats.json")
    check("updatedUtc" in stats, "stats.json refreshed without key")
    check(stats["seriousThisWeek"] == 0, "seriousThisWeek 0 with no incidents.json")
    check(stats["flightAwareStatus"] == "unconfigured",
          "missing FlightAware key recorded as unconfigured")
    check("delaysWorldwide" not in stats and "cancellationsWorldwide" not in stats,
          "no FlightAware values fabricated without key")
    check(not (tmp2 / "seen.json").exists(), "seen.json not created without key")
    print("test_no_api_key_end_to_end: done")


class FakeProvider:
    """Scripted provider: each draft() call pops the next scripted step.

    A step is an Exception instance (raised), a dict / None (returned).
    The final step repeats forever. `calls` counts every invocation.
    """

    def __init__(self, name, script):
        self.name = name
        self.label = f"{name}:fake"
        self.model = getattr(type(self), "model",
                             "fake:free" if name == "openrouter" else
                             "gemini-3.6-flash" if name == "gemini" else "fake")
        self.script = list(script)
        self.calls = 0

    def available(self):
        return True

    def draft(self, system_prompt, user_prompt, schema):
        self.calls += 1
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        return step


def test_extract_json_and_validate_draft():
    gap = write._evidence_binding_problem(
        {"facts": [{"factId": "F1"}, {"factId": "F2"}, {"factId": "F3"}]},
        [{"factId": "F1"}, {"factId": "F3"}])
    check(gap and "failed for F2" in gap and "sourceQuote" in gap
          and "headlineSupportedBy" in gap, "repair identifies the unverifiable quote, not just numbering")
    ej = providers.extract_json
    check(ej('{"a": 1}') == {"a": 1}, "plain JSON object parses")
    check(ej('```json\n{"a": 1}\n```') == {"a": 1}, "fenced JSON parses")
    check(ej('<think>reasoning...</think>{"a": 1}') == {"a": 1},
          "reasoning block stripped")
    check(ej('Here is the story:\n{"a": {"b": 2}}\nHope this helps!')
          == {"a": {"b": 2}}, "surrounding prose stripped")
    for bad in ("no json here", "[1, 2, 3]", ""):
        try:
            ej(bad)
            check(False, f"extract_json({bad!r}) should raise")
        except ValueError:
            check(True, "bad input raises ValueError")

    check(write.validate_draft(DRAFT_SAFETY) is None, "safety draft validates")
    check(write.validate_draft(DRAFT_BIZ) is None, "biz draft validates")
    opaque_headline = json.loads(json.dumps(DRAFT_BIZ))
    opaque_headline["zh"]["title"] = "Frontier Airlines男子持假登機證拒離機清艙"
    check("opaque compressed wording" in
          (write.validate_draft(opaque_headline) or ""),
          "opaque compressed Chinese headline is blocked before publication")
    semicolon_headline = json.loads(json.dumps(DRAFT_BIZ))
    semicolon_headline["zh"]["title"] = "IATA；六月全球航空貨運需求年增8.2%"
    check("zh.title contains a semicolon" in
          (write.validate_draft(semicolon_headline) or ""),
          "semicolon in a direct or legacy Chinese headline is blocked")
    semicolon_summary = json.loads(json.dumps(DRAFT_BIZ))
    semicolon_summary["zh"]["summary"] = (
        "IATA發布六月航空貨運需求年增8.2%；以貨運噸公里計算。")
    long_headline = json.loads(json.dumps(DRAFT_BIZ))
    long_headline["zh"]["title"] = (
        "IATA發布2026年6月全球航空貨運需求以貨運噸公里計較2025年同期增加8.2%")
    check(len(long_headline["zh"]["title"]) > 38
          and write.validate_draft(long_headline) is None,
          "clear Chinese headline may exceed the soft 38-character target")
    check(write.validate_draft(semicolon_summary) is None,
          "a supported summary may keep its Chinese semicolon")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["zh"]["title"] = "美航空公司反对中国国航增飞纽约华盛顿"
    check("Simplified Chinese" in (write.validate_draft(broken) or ""),
          "simplified Chinese title is rejected before publication")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["flash"]["zh"] = "中国国航增飞纽约航班"
    check("Simplified Chinese" in (write.validate_draft(broken) or ""),
          "simplified Chinese flash is rejected before publication")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["flash"]["zh"] = "ACI 公布機場创新奖"
    check("Simplified Chinese" in (write.validate_draft(broken) or ""),
          "valid Taiwan 公布 does not mask simplified glyphs in the same flash")
    check(not write.has_simplified_chinese("ACI 公布機場創新獎"),
          "Taiwan usage 公布 is accepted in published flash headlines")

    live_flashes = json.loads((ROOT / "data" / "flashes.json").read_text(
        encoding="utf-8"))
    simplified_flashes = [
        flash.get("articleId")
        for flash in live_flashes
        if isinstance(flash, dict)
        and isinstance(flash.get("zh"), str)
        and write.has_simplified_chinese(flash["zh"])
    ]
    check(not simplified_flashes,
          "published flash headlines use Traditional Chinese")
    check(write.zh_body_character_count(DRAFT_BIZ["zh"]["body"])
          >= write.ZH_BODY_MIN_CHARS, "zh test fixture clears body floor")
    check(write.en_body_word_count(DRAFT_BIZ["en"]["body"])
          >= write.EN_BODY_MIN_WORDS, "en test fixture clears body floor")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["zh"]["body"] = ["航" * 125, "空" * 125,
                            "新" * 125, "聞" * 124]
    check("zh=499 content characters" in (write.validate_draft(broken) or ""),
          "zh body below 500 content characters rejected")
    broken["zh"]["body"][-1] += "稿"
    check(write.validate_draft(broken) is None,
          "zh body at exactly 500 content characters accepted")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["en"]["body"] = [
        "word " * 63, "word " * 62, "word " * 62, "word " * 62]
    check("en=249 words" in (write.validate_draft(broken) or ""),
          "en body below 250 words rejected")
    broken["en"]["body"][-1] += "word"
    check(write.validate_draft(broken) is None,
          "en body at exactly 250 words accepted")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["zh"]["body"] = ["航" * 200, "空" * 200, "聞" * 200]
    check("paragraphs=3/4" in (write.validate_draft(broken) or ""),
          "body with fewer than four paragraphs rejected")
    check(write.zh_body_character_count(["航 空，新聞！"]) == 4,
          "zh counter excludes whitespace and punctuation")
    pending = load(FIXTURES / "pending.json")
    cargo_group = next(g for g in pending["groups"]
                       if g["id"] == "g-20260726-0503-2")
    semicolon_copy = json.loads(json.dumps(DRAFT_BIZ))
    semicolon_copy["zh"]["title"] = "IATA；六月全球航空貨運需求年增8.2%"
    semicolon_copy["zh"]["summary"] = semicolon_summary["zh"]["summary"]
    punctuation_provider = FakeProvider("gemini", [semicolon_copy])
    normalized, facts = write._validated_draft(
        punctuation_provider, cargo_group, tries=2)
    check(punctuation_provider.calls == 1 and facts
          and "；" not in normalized["zh"]["title"]
          and ";" not in normalized["zh"]["title"]
          and normalized["zh"]["summary"] == semicolon_summary["zh"]["summary"],
          "headline semicolon is normalized without extra call or summary edits")
    opaque_copy = json.loads(json.dumps(DRAFT_BIZ))
    opaque_copy["zh"]["title"] = "IATA航空貨運需求換志願者"
    repaired_title = json.loads(json.dumps(DRAFT_BIZ))
    repaired_title["zh"]["title"] = long_headline["zh"]["title"]
    repaired_title["zh"]["summary"] = semicolon_summary["zh"]["summary"]
    opaque_provider = FakeProvider("gemini", [opaque_copy, repaired_title])
    repaired, facts = write._validated_draft(
        opaque_provider, cargo_group, tries=2)
    check(opaque_provider.calls == 2 and facts
          and repaired["zh"]["title"] == long_headline["zh"]["title"]
          and len(repaired["zh"]["title"]) > 38
          and repaired["zh"]["summary"] == semicolon_summary["zh"]["summary"],
          "opaque headline gets one bounded repair and accepts a clear long title")
    missing_subject = json.loads(json.dumps(DRAFT_BIZ))
    missing_subject["zh"]["title"] = "六月全球貨運需求年增8.2%"
    missing_subject["en"]["title"] = "June global freight demand rises 8.2%"
    missing_subject_provider = FakeProvider("gemini", [missing_subject, DRAFT_BIZ])
    repaired, facts = write._validated_draft(missing_subject_provider, cargo_group, tries=2)
    check(missing_subject_provider.calls == 2 and facts
          and repaired["zh"]["title"] == DRAFT_BIZ["zh"]["title"],
          "verified copy with a non-aviation headline is repaired before publication")
    short = json.loads(json.dumps(DRAFT_BIZ))
    short["zh"]["body"] = ["短文。"] * write.MIN_BODY_PARAGRAPHS
    retrying_provider = FakeProvider("gemini", [short, DRAFT_BIZ])
    candidate, facts = write._validated_draft(
        retrying_provider, cargo_group, tries=2)
    check(retrying_provider.calls == 2,
          "short body automatically triggers the allowed retry")
    check(candidate["zh"] == DRAFT_BIZ["zh"]
          and write.validate_draft(candidate) is None and facts,
          "length-compliant retry survives validation and quote checks")
    check(write.validate_draft("nope") is not None, "non-dict rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    del broken["status"]
    check("status" in (write.validate_draft(broken) or ""),
          "missing status rejected")
    reject_draft = {"status": "reject",
                    "decisionReason": "not enough evidence"}
    check(write.validate_draft(reject_draft) is None,
          "reject draft valid without content fields")
    check(write.validate_draft(DRAFT_SAFETY) is None,
          "legacy manual_review draft remains parser-compatible")
    normalized = write.auto_publish_reliable_draft(DRAFT_SAFETY)
    check(normalized["status"] == "publish"
          and normalized["requiresHumanReview"] is False
          and normalized["decisionReason"] == "",
          "legacy review decision normalizes to direct publication")
    check("manual_review" not in
          write.DRAFT_SCHEMA["properties"]["status"]["enum"],
          "new model schema can no longer emit manual_review")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["facts"] = []
    check("facts" in (write.validate_draft(broken) or ""),
          "publish with empty facts rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["flash"]["hot"] = "false"
    check("hot" in (write.validate_draft(broken) or ""),
          "string flash.hot rejected (bool('false') is True)")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["riskFlags"] = ["none"]
    check("riskFlags" in (write.validate_draft(broken) or ""),
          "v2 forbids the 'none' flag (empty array instead)")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["headlineSupportedBy"] = ["F9"]
    check("headlineSupportedBy" in (write.validate_draft(broken) or ""),
          "supported-by must reference existing factId values")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["eventStatus"] = "finalized"
    check("eventStatus" in (write.validate_draft(broken) or ""),
          "unknown eventStatus rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["zh"]["body"][0] = (
        "本文採用官方公司名錄與登記資料補足身分資訊。")
    check("editorial-process narration" in
          (write.validate_draft(broken) or ""),
          "Chinese newsroom-process narration rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["en"]["body"][0] = (
        "This article uses official records to add missing context.")
    check("editorial-process narration" in
          (write.validate_draft(broken) or ""),
          "English newsroom-process narration rejected")

    ihm = common.item_has_material
    check(ihm({"title": "T", "summary": "A real sentence with plenty of "
                                        "actual evidence text."}),
          "real summary counts as material")
    check(not ihm({"title": "FAA issues new rule on flight time limits",
                   "summary": "FAA issues new rule on flight time limits"}),
          "summary that merely repeats the headline is NOT material")
    check(not ihm({"title": "T", "summary": ""}), "empty summary rejected")
    check(not ihm({"title": "T", "summary": "too short"}),
          "sub-threshold summary rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["cat"] = "sports"
    check("cat" in (write.validate_draft(broken) or ""), "bad cat rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    del broken["zh"]["title"]
    check("zh.title" in (write.validate_draft(broken) or ""),
          "missing zh title rejected")
    broken = json.loads(json.dumps(DRAFT_BIZ))
    broken["en"]["body"] = []
    check("en.body" in (write.validate_draft(broken) or ""),
          "empty body rejected")
    broken = json.loads(json.dumps(DRAFT_SAFETY))
    broken["incident"]["sev"] = "catastrophic"
    check("incident.sev" in (write.validate_draft(broken) or ""),
          "bad incident sev rejected")
    broken = json.loads(json.dumps(DRAFT_SAFETY))
    broken["incident"]["date"] = "26 July 2026"
    check("incident.date" in (write.validate_draft(broken) or ""),
          "non-ISO incident date rejected")
    print("test_extract_json_and_validate_draft: done")


def test_free_only_news_never_calls_paid_fallback():
    for free_available in (True, False):
        reset_data_dir()
        pending = load(DATA / "pending.json")
        group = pending["groups"][1]
        group["items"][0]["title"] = "Airbus completes H140 hot-and-high tests"
        pending["groups"] = [group]
        common.save_json(DATA / "pending.json", pending)
        free = FakeProvider("nvidia", [providers.ProviderError("HTTP 503")])
        final_paid = FakeProvider("openai", [DRAFT_BIZ])
        final_paid.model = "gpt-6-luna"
        subscription = FakeProvider("wechat", [DRAFT_BIZ])
        chain = ([free] if free_available else []) + [subscription, final_paid]
        with patch.object(write, "build_providers", return_value=chain):
            write.main()
        check(final_paid.calls == subscription.calls == 0,
              "free-only news cannot call paid/subscription fallback")
        check(free.calls == int(free_available), "only available free routes are attempted")
        check(not all_articles() and load(DATA / "pending.json")["groups"],
              "service failure retains free-only story without publication")
        rows = load(DATA / "news-retry.json")["stories"]
        check(len(rows) == 1 and next(iter(rows.values()))["serviceFailures"] == 1,
              "no free capacity and failed free calls both get persistent backoff")
        check(common.norm_url(group["items"][0]["url"])
              not in load(DATA / "seen.json")["urls"], "waiting source remains unseen")

    # Real eligibility stays enabled for this urgent-event end-to-end test.
    reset_data_dir()
    pending = load(DATA / "pending.json")
    pending["groups"] = [pending["groups"][0]]
    common.save_json(DATA / "pending.json", pending)
    free = FakeProvider("nvidia", [providers.ProviderError("HTTP 503")])
    final_paid = FakeProvider("openai", [DRAFT_SAFETY])
    final_paid.model = "gpt-6-luna"
    with patch.object(write, "build_providers", return_value=[free, final_paid]):
        write.main()
    check(free.calls == final_paid.calls == 1 and len(all_articles()) == 1,
          "urgent safety event can still publish through paid fallback")
    repetitive = json.loads(json.dumps(DRAFT_BIZ))
    repetitive["zh"]["body"][0] = "報導標題指出出售數量，摘要則描述這項機隊安排。"
    check(write.editorial_process_error(repetitive) is not None,
          "headline/summary narration cannot pad a short source into an article")


def test_provider_failover():
    """Primary dies on quota -> fallback writes; invalid draft falls through."""
    reset_data_dir()
    primary = FakeProvider("gemini", [providers.ProviderQuotaError("HTTP 429")])
    bad_draft = json.loads(json.dumps(DRAFT_BIZ))
    bad_draft["cat"] = "not-a-cat"  # fails validation -> next provider
    middle = FakeProvider("nvidia", [bad_draft])
    backup = FakeProvider("openrouter", [DRAFT_SAFETY, DRAFT_BIZ, None])

    original = write.build_providers
    write.build_providers = lambda: [primary, middle, backup]
    try:
        write.main()
    finally:
        write.build_providers = original

    articles = all_articles()
    check(len(articles) == 2,
          f"safety and biz both published via fallback, got {len(articles)}")
    check(all(article.get("writer") == "openrouter:fake"
              for article in articles),
          "each article records the provider that actually wrote it")
    check(common.load_json(DATA / "review.json", []) == [],
          "fallback publication does not create review entries")
    check(primary.calls == 1,
          f"dead primary is never called again, got {primary.calls} calls")
    check(middle.calls == 6 and backup.calls == 3,
          "first responsive fallback gets one bounded repair per group")
    pending = load(DATA / "pending.json")
    ids = [g["id"] for g in pending["groups"]]
    check(ids == ["g-20260726-0503-3"],
          f"refused group stays pending, got {ids}")
    runs = load(DATA / "usage.json").get("recentRuns") or []
    published_runs = [row for row in runs
                      if row.get("result") == "published"]
    refused_run = next(row for row in runs
                       if row.get("result") == "refused")
    check(len(published_runs) == 2
          and all(row["finalModel"] == "openrouter:fake"
                  and row["fallbackUsed"] is True
                  and row["finalStatus"] == "publish"
                  for row in published_runs),
          "both direct publications record fallback and final model")
    check(refused_run["attempts"][-1]["outcome"] == "refused",
          "refusal is recorded and stops provider shopping")
    quota_attempt = next(
        attempt for row in runs for attempt in row["attempts"]
        if attempt.get("failureClass") == "quota")
    check(quota_attempt["disabledForRun"] is True,
          "quota failure records whole-provider disablement")
    print("test_provider_failover: done")


def test_model_chain_and_routing_policy():
    """Model order, run-local platform circuits and primary retry policy."""
    # --- order tokens: same platform may appear with different models -----
    saved = {k: os.environ.get(k) for k in (
        "AVWIRE_PROVIDER_ORDER", "OPENAI_API_KEY", "NVIDIA_API_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY", "OPENCODE_API_KEY", "ANTHROPIC_API_KEY")}
    os.environ["AVWIRE_PROVIDER_ORDER"] = (
        "nvidia:nvidia/nemotron-3-ultra-550b-a55b, "
        "nvidia:nvidia/nemotron-3-super-120b-a12b, "
        "gemini:gemini-3-flash-preview, "
        "openrouter:google/gemma-4-31b-it:free, bogus, nvidia")
    os.environ["NVIDIA_API_KEY"] = "test-key-not-real"
    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    os.environ["OPENROUTER_API_KEY"] = "test-key-not-real"
    os.environ.pop("OPENCODE_API_KEY", None)
    os.environ.pop("OPENAI_API_KEY", None)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    try:
        labels = [p.label for p in providers.build_providers()]
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    check(labels == ["nvidia:nvidia/nemotron-3-ultra-550b-a55b",
                     "nvidia:nvidia/nemotron-3-super-120b-a12b",
                     "openrouter:google/gemma-4-31b-it:free"],
          f"order tokens honored in order, got {labels}")

    # --- platform auth death skips same-platform fallback models ----------
    reset_data_dir()
    ultra = FakeProvider("nvidia", [providers.ProviderAuthError("HTTP 401")])
    superp = FakeProvider("nvidia", [DRAFT_BIZ])
    gem = FakeProvider("gemini", [DRAFT_BIZ])

    original = write.build_providers
    write.build_providers = lambda: [ultra, superp, gem]
    try:
        write.main()
    finally:
        write.build_providers = original

    check(ultra.calls == 1 and superp.calls == 0,
          f"account failure skips same-platform models "
          f"(ultra {ultra.calls}, super {superp.calls})")
    articles = all_articles()
    check(len(articles) == 1 and articles[0]["writer"] == "gemini:fake",
          "cross-platform fallback wrote the publishable article")

    # --- repeated transport outages trip a run-local platform circuit -----
    reset_data_dir()
    gem_primary = FakeProvider(
        "gemini", [providers.ProviderError("HTTP 503")])
    gem_fallback = FakeProvider(
        "gemini", [providers.ProviderError("HTTP 503")])
    healthy = FakeProvider("openrouter", [DRAFT_SAFETY, DRAFT_BIZ, None])

    original = write.build_providers
    write.build_providers = lambda: [gem_primary, gem_fallback, healthy]
    try:
        write.main()
    finally:
        write.build_providers = original

    check(gem_primary.calls == 1 and gem_fallback.calls == 1,
          "two same-platform 503s stop repeated calls for later groups")
    articles = all_articles()
    check(len(articles) == 2
          and all(article["writer"] == "openrouter:fake"
                  for article in articles),
          "healthy cross-platform fallback handles remaining groups")
    runs = load(DATA / "usage.json").get("recentRuns") or []
    disabled_attempts = [
        attempt for row in runs for attempt in row.get("attempts", [])
        if attempt.get("label") == "gemini:fake"
        and attempt.get("disabledForRun")
    ]
    check(len(disabled_attempts) == 1,
          "circuit-breaking failure is marked disabled in the run ledger")
    health = load(DATA / "provider-health.json")
    check(health["platforms"]["gemini"]["failureClass"] == "transient",
          "transient platform circuit persists a cross-run cooldown")
    check(write._is_transient_platform_failure(
              providers.ProviderError("finishReason MAX_TOKENS")) is False,
          "model truncation does not trip the platform circuit")
    check(write._is_transient_platform_failure(
              providers.ProviderError("HTTP 400")) is False,
          "request-specific HTTP 400 does not trip the platform circuit")

    # --- primary model retries ONCE on a validation failure ----------------
    reset_data_dir()
    pending_fixture = load(FIXTURES / "pending.json")
    only_biz = {**pending_fixture, "groups": [pending_fixture["groups"][1]]}
    (DATA / "pending.json").write_text(
        json.dumps(only_biz, ensure_ascii=False), encoding="utf-8")
    bad = json.loads(json.dumps(DRAFT_BIZ))
    bad["cat"] = "not-a-cat"
    prim = FakeProvider("gemini", [bad, DRAFT_BIZ])

    original = write.build_providers
    write.build_providers = lambda: [prim]
    try:
        write.main()
    finally:
        write.build_providers = original

    check(prim.calls == 2, f"primary retried exactly once, got {prim.calls}")
    articles = all_articles()
    check(len(articles) == 1 and articles[0]["writer"] == "gemini:fake",
          "retry produced the published article")
    print("test_model_chain_and_routing_policy: done")


def test_provider_specific_time_budget():
    """Extended reasoning providers get bounded extra time; defaults persist."""
    class SlowReasoningProvider:
        name = "openai"
        max_attempt_seconds = 90
        group_budget_seconds = 180

    class PreferredProvider:
        name = "gemini"

    provider = SlowReasoningProvider()
    check(write._provider_attempt_allowance(provider) == 90,
          "provider-specific request timeout is honored")
    check(write._provider_group_budget(provider) == 180,
          "provider-specific group budget is honored")
    check(write._provider_attempt_allowance(object())
          == write.MAX_MODEL_ATTEMPT_SECONDS
          and write._provider_group_budget(object())
          == write.MAX_DRAFT_SECONDS_PER_GROUP,
          "providers without custom budgets keep existing defaults")
    chain_budget = write._provider_chain_budget(
        [PreferredProvider(), PreferredProvider(), provider])
    check(chain_budget >= 60 + 60 + 90 + 3 *
          write.PROVIDER_ROUTING_OVERHEAD_SECONDS,
          "group budget leaves room for preferred timeouts and FinalPaid")
    check(write._provider_chain_budget([PreferredProvider()])
          == write.MAX_DRAFT_SECONDS_PER_GROUP,
          "chains without OpenAI keep the existing group cap")
    deadline = write.time.monotonic() + 5
    remaining = write._provider_attempt_allowance(provider, deadline)
    check(0 < remaining <= 5,
          "provider request timeout remains clipped to the group deadline")
    print("test_provider_specific_time_budget: done")


# Provider timing/repair mechanics are exercised after cost eligibility.
@patch("write.eligible_providers", lambda group, chain: list(chain))
@patch("news_retry.news_policy", lambda group: write.news_policy({}))
def test_final_paid_is_used_after_preferred_service_failures():
    """The final provider receives the group after failures and timeout."""
    reset_data_dir()
    pending = load(FIXTURES / "pending.json")
    one_group = {**pending, "groups": [pending["groups"][1]]}
    (DATA / "pending.json").write_text(
        json.dumps(one_group, ensure_ascii=False), encoding="utf-8")

    first = FakeProvider(
        "gemini", [providers.ProviderError("HTTP 503")])
    second = FakeProvider(
        "nvidia", [write.ProviderCallTimeout("model wall-clock timeout")])
    final_paid = FakeProvider("openai", [DRAFT_BIZ])
    final_paid.max_attempt_seconds = 90
    final_paid.group_budget_seconds = 180

    original = write.build_providers
    write.build_providers = lambda: [first, second, final_paid]
    try:
        write.main()
    finally:
        write.build_providers = original

    articles = all_articles()
    check(first.calls == 1 and second.calls == 1 and final_paid.calls == 1,
          "every preferred route is tried once before the FinalPaid fallback")
    check(len(articles) == 1 and articles[0]["writer"] == "openai:fake",
          "GPT 6 fallback writes the article after earlier failures")
    print("test_final_paid_is_used_after_preferred_service_failures: done")


# Provider timing/repair mechanics are exercised after cost eligibility.
@patch("write.eligible_providers", lambda group, chain: list(chain))
@patch("news_retry.news_policy", lambda group: write.news_policy({}))
def test_final_paid_repairs_after_shared_fallback_repair_is_spent():
    """A responsive preferred fallback cannot consume FinalPaid's repair."""
    for valid_repair in (True, False):
        reset_data_dir()
        pending = load(DATA / "pending.json")
        group = pending["groups"][1]
        pending["groups"] = [group]
        common.save_json(DATA / "pending.json", pending)
        bad = json.loads(json.dumps(DRAFT_BIZ))
        bad["cat"] = "not-a-cat"
        short = json.loads(json.dumps(DRAFT_BIZ))
        short["zh"]["body"] = ["短訊", "短訊"]
        fabricated = json.loads(json.dumps(DRAFT_BIZ))
        fabricated["facts"][0]["sourceQuote"] = "This quote is fabricated."
        primary = FakeProvider("gemini", [providers.ProviderError("HTTP 503")])
        fallback = FakeProvider("wechat", [bad])

        class FinalPaid(FakeProvider):
            model = "gpt-6-luna"
            max_attempt_seconds = 90
            group_budget_seconds = 180

            def draft(self, system_prompt, user_prompt, schema):
                self.prompts.append(user_prompt)
                return super().draft(system_prompt, user_prompt, schema)

        final_paid = FinalPaid("openai", [short, DRAFT_BIZ if valid_repair else fabricated])
        final_paid.prompts = []
        original = write.build_providers
        write.build_providers = lambda: [primary, fallback, final_paid]
        try:
            write.main()
        finally:
            write.build_providers = original
        check(primary.calls == 1 and fallback.calls == 2 and final_paid.calls == 2,
              "FinalPaid independently repairs after preferred fallback uses both calls")
        check("body does not meet" in final_paid.prompts[1],
              "FinalPaid repair receives the actual failed body validation")
        if valid_repair:
            check(len(all_articles()) == 1
                  and all_articles()[0]["writer"] == "openai:fake",
                  "a valid FinalPaid repair publishes the formerly short draft")
        else:
            check(not all_articles() and load(DATA / "pending.json")["groups"],
                  "fabricated FinalPaid repair remains unpublished and retryable")
            check(common.norm_url(group["items"][0]["url"])
                  not in load(DATA / "seen.json")["urls"],
                  "failed FinalPaid repair does not consume the source")


# Provider timing/repair mechanics are exercised after cost eligibility.
@patch("write.eligible_providers", lambda group, chain: list(chain))
@patch("news_retry.news_policy", lambda group: write.news_policy({}))
def test_preferred_timeout_preserves_final_paid_and_run_budget():
    """A clipped run deadline still leaves two full FinalPaid calls, then stops."""
    reset_data_dir()
    pending = load(DATA / "pending.json")
    pending["groups"] = [pending["groups"][1], pending["groups"][0]]
    common.save_json(DATA / "pending.json", pending)
    clock, allowances, order = [0.0], [], []
    bad = json.loads(json.dumps(DRAFT_BIZ))
    bad["cat"] = "not-a-cat"

    class TimedProvider(FakeProvider):
        def draft(self, *args):
            order.append(self.name)
            clock[0] += allowances[-1]
            return super().draft(*args)

    first = TimedProvider("gemini", [providers.ProviderError("ReadTimeout")])
    skipped = TimedProvider("wechat", [DRAFT_BIZ])
    final_paid = TimedProvider("openai", [bad, DRAFT_BIZ])
    final_paid.model = "gpt-6-luna"
    final_paid.max_attempt_seconds = 90
    final_paid.group_budget_seconds = 180

    @contextmanager
    def fake_timeout(seconds):
        allowances.append(seconds)
        yield

    original = (write.build_providers, write.time.monotonic,
                write.draft_timeout, write.MAX_DRAFT_SECONDS_PER_RUN)
    write.build_providers = lambda: [first, skipped, final_paid]
    write.time.monotonic = lambda: clock[0]
    write.draft_timeout = fake_timeout
    write.MAX_DRAFT_SECONDS_PER_RUN = 220
    try:
        write.main()
    finally:
        (write.build_providers, write.time.monotonic,
         write.draft_timeout, write.MAX_DRAFT_SECONDS_PER_RUN) = original
    check(order == ["gemini", "openai", "openai"],
          "preferred routes yield to final FinalPaid when its reserved time is reached")
    check(allowances == [30, 90, 90] and clock[0] == 210,
          "preferred request is capped and FinalPaid gets two full calls within run cap")
    check(len(all_articles()) == 1
          and len(load(DATA / "pending.json")["groups"]) == 1,
          "completed article is saved; next story waits for a full fallback budget")


def test_unlimited_luna_continues_after_the_free_run_deadline():
    reset_data_dir()
    pending = load(DATA / "pending.json")
    pending["groups"] = [pending["groups"][1], pending["groups"][0]]
    common.save_json(DATA / "pending.json", pending)
    free = FakeProvider("gemini", [DRAFT_SAFETY])
    luna = FakeProvider("openai", [DRAFT_SAFETY])
    luna.model = "gpt-6-luna"
    luna.unlimited_processing_time = True
    with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "false"}), \
            patch.object(write, "MAX_DRAFT_SECONDS_PER_RUN", -1), \
            patch.object(write, "build_providers", return_value=[free, luna]):
        write.main()
    check(free.calls == 0 and luna.calls == 1 and len(all_articles()) == 1
          and len(load(DATA / "pending.json")["groups"]) == 1,
          "Luna can publish after the free run deadline while finite providers stop")


def test_editorial_gate():
    """Model reject skips the group; fabricated quotes are dropped/blocking."""
    reset_data_dir()
    reject_draft = {"status": "reject",
                    "decisionReason": "outside aviation scope; not aviation news"}
    fabricated = json.loads(json.dumps(DRAFT_BIZ))
    fabricated["facts"] = [{"factId": "F1", "claim": "完全捏造的主張",
                            "sourceQuote": "this text appears nowhere"}]
    fabricated["summarySupportedBy"] = ["F1"]
    partial = json.loads(json.dumps(DRAFT_BIZ))
    # The inherited IATA percentage has no support in these FAA notices.
    partial["zh"]["title"] = partial["zh"]["summary"] = "美國聯邦航空總署說明鬧事乘客執法行動"
    partial["en"]["title"] = partial["en"]["summary"] = "FAA issues statement on unruly passenger enforcement"
    partial["flash"].update({lang: partial[lang]["title"] for lang in ("zh", "en")})
    partial["facts"] = [
        {"factId": "F1", "claim": "FAA 發布鬧事乘客執法聲明",
         "sourceQuote": "FAA statement on unruly passenger enforcement"},
        {"factId": "F2", "claim": "FAA 就鬧事乘客採取執法行動",
         "sourceQuote": "enforcement actions against unruly passengers"},
        {"factId": "F3", "claim": "捏造的引文會被丟棄",
         "sourceQuote": "quote fabricated by the model"},
    ]
    partial["headlineSupportedBy"] = ["F1"]
    partial["summarySupportedBy"] = ["F1", "F2"]
    partial["entities"] = dict(_EMPTY_ENTITIES)
    partial["entityEvidence"] = []
    # g1 -> editorial reject; g2 -> all quotes fabricated; g3 -> one good.
    solo = FakeProvider("gemini", [reject_draft, fabricated, partial])

    original = write.build_providers
    write.build_providers = lambda: [solo]
    try:
        write.main()
    finally:
        write.build_providers = original

    articles = all_articles()
    check(len(articles) == 1,
          f"only the quote-backed group publishes, got {len(articles)}")
    # 4 calls: g1 reject, g2 fabricated + one primary retry, g3 publish.
    check(solo.calls == 4, f"expected 4 calls incl. retry, got {solo.calls}")
    facts = articles[0].get("facts", [])
    check(len(facts) == 2
          and any("unruly passengers" in fact["sourceQuote"]
                  for fact in facts),
          f"fabricated fact dropped, verified facts kept: {facts}")
    runs = load(DATA / "usage.json").get("recentRuns") or []
    rejected_run = next(row for row in runs
                        if row.get("result") == "rejected")
    check(rejected_run["attempts"][0]["outcome"] == "success",
          "editorial reject is not counted as a provider API failure")
    pending = load(DATA / "pending.json")
    ids = [g["id"] for g in pending["groups"]]
    check(ids == ["g-20260726-0503-2"],
          f"only the unverifiable group stays pending, got {ids}")
    seen = load(DATA / "seen.json")
    pending_fixture = load(FIXTURES / "pending.json")
    check(common.norm_url(pending_fixture["groups"][0]["items"][0]["url"])
          in seen["urls"],
          "editorial reject consumes the group (no hourly re-burn)")
    check(common.norm_url(pending_fixture["groups"][1]["items"][0]["url"])
          not in seen["urls"],
          "provider-quality failure NOT consumed (retries next hour)")
    print("test_editorial_gate: done")


def test_completeness_precheck():
    """Title-only groups wait for evidence without spending a drafting call."""
    reset_data_dir()
    pending_fixture = load(FIXTURES / "pending.json")
    thin = {
        "id": "g-thin-1",
        "primarySource": "ICAO",
        "items": [{
            "title": "ICAO statement on something with no body text at all",
            "url": "https://www.icao.int/newsroom/thin-item",
            "publishedUtc": "2026-07-26T04:00Z",
            "summary": "",
            "image": None,
            "source": "ICAO",
            "sourceKey": "icao",
        }],
    }
    mixed = {**pending_fixture, "groups": [thin, pending_fixture["groups"][1]]}
    (DATA / "pending.json").write_text(
        json.dumps(mixed, ensure_ascii=False), encoding="utf-8")
    solo = FakeProvider("gemini", [DRAFT_BIZ])

    original = write.build_providers
    write.build_providers = lambda: [solo]
    try:
        write.main()
    finally:
        write.build_providers = original

    check(solo.calls == 1,
          f"no API call spent on the title-only group, got {solo.calls}")
    articles = all_articles()
    check(len(articles) == 1, "the group with a real summary still publishes")
    seen = load(DATA / "seen.json")
    check(common.norm_url("https://www.icao.int/newsroom/thin-item")
          not in seen["urls"], "thin group stays unseen for evidence recovery")
    pending = load(DATA / "pending.json")
    check([g["id"] for g in pending["groups"]] == [thin["id"]], "thin group retained")
    print("test_completeness_precheck: done")


def test_source_insufficient_rejection_and_model_credit():
    reset_data_dir()
    group = load(FIXTURES / "pending.json")["groups"][1]
    (DATA / "pending.json").write_text(json.dumps({"groups": [group]}), encoding="utf-8")
    provider = FakeProvider("gemini", [{"status": "reject", "decisionReason": "insufficient verified source facts"}])
    with patch.object(write, "build_providers", return_value=[provider]), \
            patch.object(write, "recover_sources") as paid_search:
        write.main()
        paid_search.assert_not_called()
        check(provider.calls == 1, "first ordinary source receives a drafting attempt")
        with patch.object(write, "now_utc", return_value=NOW + timedelta(hours=7)), \
                patch.object(write.archive_context, "load_archive_articles") as archive:
            write.main()
        archive.assert_not_called()
        check(provider.calls == 1, "unchanged insufficient evidence consumes no repeat draft")
        paid_search.assert_not_called()
    check(len(load(DATA / "pending.json")["groups"]) == 1, "source rejection stays pending")
    check(common.norm_url(group["items"][0]["url"]) not in load(DATA / "seen.json").get("urls", {}),
          "source rejection never marks seen")
    row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
    check(row["failureClass"] == "source_insufficient" and row["status"] == "waiting",
          "source rejection has persistent nonterminal backoff")
    group["items"][0]["fulltext"] = group["items"][0]["summary"]
    group["items"][0]["sourceRecoveryModel"] = "gpt-6-luna"
    article = write.build_article(DRAFT_BIZ, group, NOW, set(), "gemini:gemini-3.6-flash", [])
    check(article["writerModels"] == ["Google Gemini 3.6 Flash", "GPT 6 Luna"],
          "published article credits both writer and actual Terra source recovery")


def test_major_title_only_is_retained_for_material_retry():
    """A major title stays unseen when its official page cannot enrich it."""
    reset_data_dir()
    pending = load(DATA / "pending.json")
    major_url = "https://boeing.mediaroom.com/2026-09-16-major-order"
    pending["groups"] = [{
        "id": "g-major-thin",
        "primarySource": "Boeing",
        "editorialPriority": "major",
        "items": [{
            "title": "Boeing, Korean Air Announce Record 103-Airplane Order",
            "url": major_url,
            "publishedUtc": "2026-09-16T02:00Z",
            "summary": "",
            "image": None,
            "source": "Boeing",
            "sourceKey": "boeing",
        }],
    }]
    (DATA / "pending.json").write_text(
        json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    solo = FakeProvider("gemini", [DRAFT_BIZ])

    original = write.build_providers
    write.build_providers = lambda: [solo]
    try:
        write.main()
    finally:
        write.build_providers = original

    check(solo.calls == 0,
          "major title-only item waits for evidence without an API call")
    retained = load(DATA / "pending.json")["groups"]
    check([group["id"] for group in retained] == ["g-major-thin"],
          "major title-only item remains pending")
    check(common.norm_url(major_url) not in load(DATA / "seen.json")["urls"],
          "major title-only item remains unseen for retry")
    print("test_major_title_only_is_retained_for_material_retry: done")


def test_all_providers_auth_dead():
    """Every provider failing auth -> SystemExit(1), nothing published."""
    reset_data_dir()
    pending_before = (DATA / "pending.json").read_bytes()
    a = FakeProvider("gemini", [providers.ProviderAuthError("HTTP 401")])
    b = FakeProvider("nvidia", [providers.ProviderAuthError("HTTP 403")])

    original = write.build_providers
    write.build_providers = lambda: [a, b]
    exited = None
    try:
        write.main()
    except SystemExit as exc:
        exited = exc.code
    finally:
        write.build_providers = original

    check(exited == 1, f"SystemExit(1) when all providers fail auth, got {exited}")
    health = load(DATA / "provider-health.json")
    check(set(health["platforms"]) == {"gemini", "nvidia"}
          and all(row["failureClass"] == "auth"
                  for row in health["platforms"].values()),
          "auth-dead platforms persist a cross-run cooldown")
    check(not list((DATA / "articles").glob("*.json")),
          "no articles when every provider is auth-dead")
    check((DATA / "pending.json").read_bytes() == pending_before,
          "pending.json untouched when nothing published")
    runs = load(DATA / "usage.json").get("recentRuns") or []
    pending_runs = [row for row in runs
                    if row.get("result") in ("retry_pending", "no_provider")]
    check(bool(pending_runs)
          and any(attempt.get("failureClass") == "auth"
                  for row in pending_runs for attempt in row["attempts"]),
          "all-model auth failure is recorded as pending retry")
    stats = load(DATA / "stats.json")
    check("updatedUtc" in stats, "stats refreshed even on auth failure")
    print("test_all_providers_auth_dead: done")



def test_budget_saves_completed_articles_and_retains_unattempted_groups():
    reset_data_dir()
    clock = [0.0]

    class BudgetProvider(FakeProvider):
        def draft(self, system_prompt, user_prompt, schema):
            result = super().draft(system_prompt, user_prompt, schema)
            clock[0] = write.MAX_DRAFT_SECONDS_PER_RUN + 1
            return result

    solo = BudgetProvider("gemini", [DRAFT_SAFETY])
    original_build = write.build_providers
    original_clock = write.time.monotonic
    write.build_providers = lambda: [solo]
    write.time.monotonic = lambda: clock[0]
    try:
        write.main()
    finally:
        write.build_providers = original_build
        write.time.monotonic = original_clock

    check(solo.calls == 1, "budget stops additional model calls")
    check(len(all_articles()) == 1, "completed draft is flushed when budget expires")
    remaining = load(DATA / "pending.json")["groups"]
    check(len(remaining) == 2, "unattempted groups remain pending after deadline")
    seen = load(DATA / "seen.json")["urls"]
    fixture = load(FIXTURES / "pending.json")
    check(common.norm_url(fixture["groups"][0]["items"][0]["url"]) in seen,
          "completed group alone is marked seen")
    check(common.norm_url(fixture["groups"][1]["items"][0]["url"]) not in seen,
          "unattempted group stays unseen for next run")
    print("test_budget_saves_completed_articles_and_retains_unattempted_groups: done")

def test_flexible_publication_keeps_evidence_gates():
    reset_data_dir()
    group = load(FIXTURES / "pending.json")["groups"][1]
    for zh_chars, en_words in ((323, 155), (193, 88), (165, 96), (433, 208)):
        draft = json.loads(json.dumps(DRAFT_BIZ))
        draft["zh"]["body"] = ["航" * (zh_chars // 2), "空" * (zh_chars - zh_chars // 2)]
        draft["en"]["body"] = ["word " * (en_words // 2), "word " * (en_words - en_words // 2)]
        draft["en"].pop("summary", None)
        provider = FakeProvider("gemini", [draft])
        candidate, facts = write._validated_draft(provider, group, tries=1)
        check(candidate["status"] == "publish_brief" and bool(facts),
              f"production length case {zh_chars}/{en_words} passes as a verified brief")
        check(provider.calls == 1, "format recovery avoids a model retry")
    renamed = json.loads(json.dumps(DRAFT_BIZ))
    mapping = {f["factId"]: f"F{i + 5}" for i, f in enumerate(renamed["facts"])}
    for fact in renamed["facts"]:
        fact["factId"] = mapping[fact["factId"]]
    for field in ("headlineSupportedBy", "summarySupportedBy"):
        renamed[field] = [mapping[ref] for ref in renamed[field]]
    candidate, facts = write._validated_draft(FakeProvider("gemini", [renamed]), group, tries=1)
    check(candidate["status"] == "publish" and bool(facts),
          "numbering-only defects pass the full source verification path")
    renamed["facts"][0]["sourceQuote"] = "This quotation does not exist in SOURCE."
    try:
        write._validated_draft(FakeProvider("gemini", [renamed]), group, tries=1)
        check(False, "renumbering must not rescue an unverified fact")
    except write.DraftInvalid:
        check(True, "numbering repair cannot hide a dropped source fact")
    draft["headlineSupportedBy"] = ["F99"]
    try:
        write._validated_draft(FakeProvider("gemini", [draft]), group, tries=1)
        check(False, "unsupported headline must fail")
    except write.DraftInvalid:
        check(True, "flexible lengths still reject unsupported headline references")
    draft["zh"]["body"] = ["短文", "短文"]
    check(write.draft_article_format(draft) is None, "empty news cannot pass a soft target")


def test_story_budget_allows_later_groups():
    reset_data_dir()
    clock = [0.0]

    class SlowFirstProvider(FakeProvider):
        def draft(self, *args):
            if not self.calls:
                self.calls += 1
                clock[0] += write.MAX_DRAFT_SECONDS_PER_GROUP + 1
                raise providers.ProviderError("ReadTimeout")
            return super().draft(*args)

    solo = SlowFirstProvider("gemini", [DRAFT_BIZ, None])
    original_build, original_clock = write.build_providers, write.time.monotonic
    write.build_providers = lambda: [solo]
    write.time.monotonic = lambda: clock[0]
    try:
        write.main()
    finally:
        write.build_providers, write.time.monotonic = original_build, original_clock
    check(len(all_articles()) == 1, "a timed-out first story does not block later publication")
    remaining = load(DATA / "pending.json")["groups"]
    first = load(FIXTURES / "pending.json")["groups"][0]
    check(any(g["id"] == first["id"] for g in remaining), "timed-out story remains retryable")
    check(common.norm_url(first["items"][0]["url"]) not in load(DATA / "seen.json")["urls"],
          "timed-out story is not marked consumed")


def test_persistent_story_retry_budget():
    reset_data_dir()
    pending = load(DATA / "pending.json")
    group = pending["groups"][0]
    pending["groups"] = [group]
    common.save_json(DATA / "pending.json", pending)
    solo = FakeProvider("gemini", [None])
    original_build, original_now = write.build_providers, write.now_utc
    clock = [NOW]
    write.build_providers = lambda: [solo]
    write.now_utc = lambda: clock[0]
    try:
        for hours in (2, 6, 24):
            write.main()
            attempted = solo.calls
            write.main()
            check(solo.calls == attempted, "cooling story spends zero model calls")
            clock[0] += timedelta(hours=hours)
        write.main()
        check(solo.calls == 4, "initial failure plus three retries exhausts the budget")
        check(not load(DATA / "pending.json")["groups"],
              "exhausted story leaves pending and remains in failure register")
        check(next(iter(load(DATA / "news-retry.json")["stories"].values()))["status"]
              == "exhausted", "exhaustion persists across runs")
        pending["groups"] = [group | {"id": "rediscovered"}]
        common.save_json(DATA / "pending.json", pending)
        write.main()
        check(solo.calls == 4, "rediscovery with a new group ID cannot bypass the cap")
        group["items"].append(group["items"][0] | {"url": "https://official.example.com/new-source"})
        common.save_json(DATA / "pending.json", pending)
        write.main()
        check(solo.calls == 5, "a new source reopens the story")
    finally:
        write.build_providers, write.now_utc = original_build, original_now


def test_model_format_failure_uses_content_budget():
    for error, content in (("bad JSON even after format repair", True),
                           ("response truncated (length)", True),
                           ("ReadTimeout", False)):
        reset_data_dir()
        pending = load(DATA / "pending.json")
        pending["groups"] = pending["groups"][:1]
        common.save_json(DATA / "pending.json", pending)
        solo = FakeProvider("gemini", [providers.ProviderError(error)])
        original_build = write.build_providers
        write.build_providers = lambda: [solo]
        try:
            write.main()
        finally:
            write.build_providers = original_build
        row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
        check(row["contentFailures"] == int(content) and
              row["serviceFailures"] == int(not content),
              f"{error} spends the correct retry budget")


def test_hourly_preserves_editorial_copy_without_model_calls():
    reset_data_dir()
    pending = load(DATA / "pending.json")
    group = pending["groups"][0]
    group["updateCandidate"] = True
    editorial = {
        "id": "a-manual-expanded-story", "publishedUtc": common.iso_minute(NOW),
        "writer": "manual:GPT 6.1 Sol", "editorialLocked": True,
        "zh": {"title": "人工擴寫航空新聞", "body": ["保留完整中文稿"]},
        "en": {"title": "Edited aviation report", "body": ["Full English copy"]},
        "sources": [{"name": item["source"], "url": item["url"]}
                    for item in group["items"]],
    }
    common.save_json(DATA / "articles" / "manual.json", {"articles": [editorial]})
    provider = FakeProvider("gemini", [providers.ProviderError("must not call")])
    original_build = write.build_providers
    write.build_providers = lambda: [provider]
    try:
        for run in range(2):
            group["id"] = f"g-editorial-update-{run}"
            common.save_json(DATA / "pending.json", {**pending, "groups": [group]})
            write.main()
            check(all_articles() == [editorial],
                  f"hourly cycle {run} keeps full manual copy without duplicate")
            check(not load(DATA / "pending.json")["groups"],
                  f"hourly cycle {run} consumes the protected update")
        check(provider.calls == 0, "editorial updates spend no model calls")
    finally:
        write.build_providers = original_build


def test_scheduled_source_is_not_drafted_again():
    reset_data_dir()
    pending = load(DATA / "pending.json")
    group = pending["groups"][1]
    group["updateCandidate"] = False
    common.save_json(DATA / "pending.json", {**pending, "groups": [group]})
    source = group["items"][0]
    article = {
        "id": "a-scheduled-iata-cargo", "writer": "scheduled:test",
        "publishedUtc": common.iso_minute(NOW),
        "sourcePublishedUtc": source["publishedUtc"],
        "zh": {"title": "IATA公布航空貨運需求"},
        "en": {"title": source["title"]},
        "sources": [{"name": "IATA", "url": source["url"]}],
    }
    common.save_json(DATA / "articles" / "scheduled.json",
                     {"articles": [article]})
    record = write._match_existing_article(
        group, write._load_existing_articles())
    check(record is not None and
          write._already_published_without_new_coverage(group, record),
          "same source and publication time identify an existing article")
    newer = json.loads(json.dumps(group))
    newer["items"][0]["publishedUtc"] = common.iso_minute(NOW)
    check(not write._already_published_without_new_coverage(newer, record),
          "a newer source timestamp remains eligible for revision")
    added_source = json.loads(json.dumps(group))
    added_source["items"].append({
        **source, "url": "https://example.org/independent-cargo-report"})
    check(not write._already_published_without_new_coverage(added_source, record),
          "new independent coverage remains eligible for revision")
    check(write._match_existing_article(added_source, [record]) is None,
          "an unflagged group with new coverage cannot rewrite another event")
    different_event = json.loads(json.dumps(group))
    different_event["items"][0]["title"] = "IATA elects a new board chair"
    check(write._match_existing_article(different_event, [record]) is None,
          "a reused URL alone cannot merge a different event")
    changed_claim = json.loads(json.dumps(group))
    changed_claim["items"][0]["title"] = source["title"].replace("up", "may rise")
    check(write._match_existing_article(changed_claim, [record]) is None,
          "a changed source headline stays eligible for editorial review")
    missing_time = json.loads(json.dumps(group))
    missing_time["items"][0].pop("publishedUtc")
    check(not write._already_published_without_new_coverage(missing_time, record),
          "an undated source cannot be consumed as an unchanged duplicate")

    provider = FakeProvider("gemini", [providers.ProviderError("must not call")])
    with patch.object(write, "build_providers", return_value=[provider]):
        write.main()
    check(provider.calls == 0 and all_articles() == [article],
          "unchanged scheduled source spends no model call or article rewrite")
    check(not load(DATA / "pending.json")["groups"],
          "already published source leaves the pending queue")
    check(common.norm_url(source["url"]) in load(DATA / "seen.json")["urls"],
          "scheduled source enters discovery dedupe after reconciliation")
    newer["id"] = "g-scheduled-later-timestamp"
    common.save_json(DATA / "pending.json", {**pending, "groups": [newer]})
    with patch.object(write, "build_providers", return_value=[provider]):
        write.main()
    check(provider.calls == 0 and all_articles() == [article],
          "a later source timestamp cannot replace scheduled copy")
    check(not load(DATA / "pending.json")["groups"],
          "protected scheduled update leaves the pending queue")
    print("test_scheduled_source_is_not_drafted_again: done")


def test_reworded_scheduled_source_is_not_republished():
    reset_data_dir()
    pending = load(DATA / "pending.json")
    group = pending["groups"][1]
    group["updateCandidate"] = False
    group["primarySource"] = "AeroTime"
    source = group["items"][0]
    source.update({
        "title": "Gulfstream adds first fully outfitted G400 to flight-test program",
        "url": "https://www.aerotime.aero/articles/gulfstream-g400-cabin-flight-testing-nbaa-2026",
        "source": "AeroTime", "sourceKey": "aerotime",
        "publishedUtc": RECENT_STAMP,
        "summary": "Gulfstream started flight tests of the first G400 with a complete cabin.",
    })
    common.save_json(DATA / "pending.json", {**pending, "groups": [group]})
    article = {
        "id": "a-gulfstream-g400-cabin-flight-test-20261025",
        "writer": "scheduled:Meta Muse",
        "scheduledNews": {"eventKey": "gulfstream-g400-cabin-flight-test-20261025"},
        "sourcePublishedUtc": RECENT_STAMP,
        "en": {"title": "Gulfstream flies first fully outfitted G400 as certification program advances"},
        "zh": {"title": "灣流G400首架完整客艙試飛機升空、邁向取證"},
        "sources": [{"name": "AeroTime", "url": source["url"]}],
    }
    path = DATA / "articles" / "scheduled.json"
    common.save_json(path, {"articles": [article]})
    record = write._match_existing_article(group, write._load_existing_articles())
    check(record is not None and
          write._already_published_without_new_coverage(group, record),
          "edited scheduled headline still matches its unchanged source")
    different_event = json.loads(json.dumps(group))
    different_event["items"][0]["title"] = "IATA elects a new board chair"
    check(write._match_existing_article(different_event, [record]) is None,
          "unrelated headline cannot match a scheduled story by URL alone")
    provider = FakeProvider("gemini", [providers.ProviderError("must not call")])
    with (patch.object(write, "build_providers", return_value=[provider]),
          patch.object(write, "_article_titles", wraps=write._article_titles) as titles):
        write.main()
    check(titles.call_count == 1,
          "only revision matching builds titles, not the roundup refresh")
    check(provider.calls == 0 and all_articles() == [article] and
          not load(DATA / "pending.json")["groups"],
          "reworded scheduled source is consumed without a duplicate article")
    article["archived"] = True
    common.save_json(path, {"articles": [article]})
    check(not write._load_existing_articles(),
          "archived duplicate cannot become a revision target")
    print("test_reworded_scheduled_source_is_not_republished: done")


def _luna_safety_fixture():
    reset_data_dir()
    pending = load(FIXTURES / "pending.json")
    group = pending["groups"][0]
    common.save_json(DATA / "pending.json", {**pending, "groups": [group]})
    luna = FakeProvider("openai", [DRAFT_SAFETY])
    luna.model = "gpt-6-luna"
    luna.max_attempt_seconds = 90
    return group, luna


def test_priority_rechecks_sources_before_repeating_a_draft():
    group, _ = _luna_safety_fixture()
    provider = FakeProvider("gemini", [
        {"status": "reject", "decisionReason": "insufficient verified source facts"},
        DRAFT_SAFETY,
    ])
    with patch.object(write, "build_providers", return_value=[provider]), \
            patch.object(write, "recover_sources") as recover:
        write.main()
        row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
        with patch.object(write, "now_utc", return_value=NOW + timedelta(hours=7)):
            write.main()
        assert provider.calls == 1 and recover.called
        retry = next(iter(load(DATA / "news-retry.json")["stories"].values()))
        assert row["recheckDraftUtc"] == retry["recheckDraftUtc"]
        assert load(DATA / "pending.json")["groups"][0]["id"] == group["id"]

        def refreshed(story):
            story["items"][0]["fulltext"] = story["items"][0]["summary"]
            return True

        recover.side_effect = refreshed
        with patch.object(write, "now_utc", return_value=NOW + timedelta(hours=14)):
            write.main()
        assert provider.calls == 2 and len(all_articles()) == 1


def test_luna_important_early_audit():
    group, luna = _luna_safety_fixture()
    first = FakeProvider("gemini", [providers.ProviderError("HTTP 503")])
    second = FakeProvider("nvidia", [providers.ProviderError("must not call")])
    luna._responses_call = lambda *args, **kwargs: json.dumps({"status": "pass", "issues": []})
    with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=[first, second, luna]):
        write.main()
    check(first.calls == 1 and second.calls == 0 and luna.calls == 1,
          "important source fails over directly from primary to Luna")
    check(len(all_articles()) == 1 and not load(DATA / "pending.json")["groups"],
          "important source publishes after source-bound bilingual audit")


def test_important_free_first_story_tries_all_free_routes_before_luna():
    _, terra = _luna_safety_fixture()
    quota = FakeProvider("gemini", [providers.ProviderQuotaError("HTTP 429")])
    quota.label = "gemini:gemini-3.6-flash"
    sibling = FakeProvider("gemini", [providers.ProviderError("HTTP 503")])
    sibling.label, sibling.model = "gemini:gemini-4-hydrogen", "gemini-4-hydrogen"
    cloudflare = FakeProvider("cloudflare", [providers.ProviderError("HTTP 503")])
    unrelated = FakeProvider("wechat", [providers.ProviderError("must not call")])
    terra._responses_call = lambda *args, **kwargs: json.dumps({"status": "pass", "issues": []})
    chain = [terra, quota, sibling, cloudflare, unrelated]
    with patch.dict(os.environ, {"AVWIRE_FREE_FIRST": "true", "AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=chain):
        write.main()
    check([p.calls for p in chain] == [1, 1, 1, 1, 0],
          "important stories try every eligible free route before Luna")
    check(len(all_articles()) == 1 and not load(DATA / "pending.json")["groups"],
          "Terra's fallback draft still passes the normal publication gates")


def test_stalled_free_writer_recovery():
    _luna_safety_fixture()
    common.save_json(DATA / "stats.json", {"newsWriter": {"status": "stalled"}})
    bad = json.loads(json.dumps(DRAFT_SAFETY))
    bad["en"]["body"] = ["Too short.", "Still short."]
    first = FakeProvider("gemini", [providers.ProviderError("HTTP 503")])
    other = FakeProvider("groq", [bad, DRAFT_SAFETY])
    with patch.dict(os.environ, {"AVWIRE_FREE_FIRST": "true", "AVWIRE_LUNA_EDITORIAL": "false"}), \
            patch.object(write, "build_providers", return_value=[first, other]):
        write.main()
    check(first.calls == 1 and other.calls == 2 and len(all_articles()) == 1,
          "stall recovery repairs a short draft once on the remaining free route")

    reset_data_dir()
    first = FakeProvider("gemini", [providers.ProviderError("HTTP 503")])
    paid = FakeProvider("openai", [providers.ProviderBudgetError("local spend cap")])
    paid.model = "gpt-6-luna"
    with patch.dict(os.environ, {"AVWIRE_FREE_FIRST": "true"}), \
            patch.object(write, "build_providers", return_value=[first, paid]):
        write.main()
    check(len(load(DATA / "pending.json")["groups"]) > 1
          and len(load(DATA / "news-retry.json")["stories"]) == 1,
          "losing the last route does not spend retries for untouched groups")
    check(not all_articles() and load(DATA / "stats.json")["newsWriter"]["status"] == "stalled",
          "unavailable routes keep stories pending instead of reporting recovery")


def test_luna_audit_unavailable_keeps_source_unseen():
    group, luna = _luna_safety_fixture()
    first = FakeProvider("gemini", [DRAFT_SAFETY])
    def failed_audit(*args, **kwargs):
        raise providers.ProviderBudgetError("local spend cap")
    luna._responses_call = failed_audit
    with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=[first, luna]):
        write.main()
    check(not all_articles() and len(load(DATA / "pending.json")["groups"]) == 1,
          "unavailable audit holds the draft for retry")
    seen = load(DATA / "seen.json")["urls"]
    check(all(common.norm_url(i["url"]) not in seen for i in group["items"]),
          "held source remains unseen and can retry after budget recovers")


def test_luna_audit_repairs_once_and_revalidates():
    for corrected in (False, True, None):
        group, luna = _luna_safety_fixture()
        if corrected is not None:
            revised = json.loads(json.dumps(DRAFT_SAFETY))
            revised["en"]["title"] = "United Airlines 737-8 slides off runway in Denver"
            luna.script = [revised]
        first = FakeProvider("gemini", [DRAFT_SAFETY])
        issue = {"path": "en.title", "draftQuote": DRAFT_SAFETY["en"]["title"],
                 "sourceIndex": 0, "sourceQuote": DRAFT_SAFETY["facts"][0]["sourceQuote"],
                 "explanation": "Check the exact event description against the quoted source."}
        flagged = {"status": "issues", "issues": [issue]}
        answers = iter([flagged, {"status": "pass", "issues": []} if corrected else flagged])
        audit_calls = []
        def audit_call(*args, **kwargs):
            audit_calls.append(1)
            return json.dumps(next(answers))
        luna._responses_call = audit_call
        with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "true"}), \
                patch.object(write, "build_providers", return_value=[first, luna]):
            write.main()
        if corrected is None:
            check(luna.calls == 1 and len(audit_calls) == 1,
                  "an unchanged repair cannot purchase another verdict")
            row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
            check(row["editorialHold"]["check"] == "unchanged_revision", "unchanged repair held")
        else:
            check(luna.calls == 1 and len(audit_calls) == 2,
                  "audit permits only one targeted repair and one re-audit")
        check(len(all_articles()) == int(bool(corrected)),
              "only a repaired draft passing deterministic gates and re-audit publishes")


def test_invalid_draft_reaches_editor_but_refusal_does_not():
    bad = dict(DRAFT_SAFETY, cat="invalid-category")
    for outputs, expected in (([bad], True), ([bad, None], False)):
        _luna_safety_fixture()
        writer = FakeProvider("gemini", outputs)
        writer.validation_attempts = 2
        with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "true", "AVWIRE_FREE_FIRST": "true"}), \
                patch.object(write, "build_providers", return_value=[writer]):
            write.main()
        row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
        assert ("editorialHold" in row) is expected
        assert row["contentFailures"] == 1
        assert not all_articles()


def test_ordinary_paid_draft_requires_an_available_reviewer():
    reset_data_dir()
    pending = load(FIXTURES / "pending.json")
    group = pending["groups"][1]
    common.save_json(DATA / "pending.json", {**pending, "groups": [group]})
    luna = FakeProvider("openai", [DRAFT_BIZ])
    luna.model = "gpt-6-luna"
    with patch.dict(os.environ, {"AVWIRE_FREE_FIRST": "true", "AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=[luna]), \
            patch.object(write.luna_editorial, "important", return_value=False):
        write.main()
    assert luna.calls == 0 and not all_articles()
    assert load(DATA / "stats.json")["newsWriter"]["status"] == "stalled"
    row = next(iter(load(DATA / "news-retry.json")["stories"].values()))
    assert row["editorialHold"]["reason"] == "unavailable"
    assert row["contentFailures"] == 0 and row["items"]
    assert load(DATA / "pending.json")["groups"][0]["id"] == group["id"]


def test_one_held_story_does_not_block_next_publication():
    reset_data_dir()
    pending = load(FIXTURES / "pending.json")
    common.save_json(DATA / "pending.json", {**pending, "groups": pending["groups"][:2]})
    writer = FakeProvider("gemini", [DRAFT_SAFETY, DRAFT_BIZ])
    def review(group, *args):
        status = "unavailable" if group["id"] == pending["groups"][0]["id"] else "pass"
        return {"status": status, "issues": []}, writer
    with patch.dict(os.environ, {"AVWIRE_FREE_FIRST": "true", "AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=[writer]), \
            patch.object(write, "_editorial_audit", side_effect=review):
        write.main()
    assert [row["cat"] for row in all_articles()] == ["biz"]
    assert [g["id"] for g in load(DATA / "pending.json")["groups"]] == [pending["groups"][0]["id"]]


def test_luna_invalid_repair_spends_content_retry_budget():
    group, luna = _luna_safety_fixture()
    bad = json.loads(json.dumps(DRAFT_SAFETY))
    bad["cat"] = "invalid-category"
    luna.script = [bad]
    first = FakeProvider("gemini", [DRAFT_SAFETY])
    issue = {"path": "en.title", "draftQuote": DRAFT_SAFETY["en"]["title"],
             "sourceIndex": 0, "sourceQuote": DRAFT_SAFETY["facts"][0]["sourceQuote"],
             "explanation": "Source description differs."}
    luna._responses_call = lambda *args, **kwargs: json.dumps({"status": "issues", "issues": [issue]})
    with patch.dict(os.environ, {"AVWIRE_LUNA_EDITORIAL": "true"}), \
            patch.object(write, "build_providers", return_value=[first, luna]):
        write.main()
    rows = list(load(DATA / "news-retry.json")["stories"].values())
    check(not all_articles() and rows[0]["contentFailures"] == 1,
          "invalid editorial repair consumes bounded content retries, not endless service retries")


def main():
    tests = [test_free_only_news_never_calls_paid_fallback,
             test_scheduled_source_is_not_drafted_again,
             test_reworded_scheduled_source_is_not_republished,
             test_hourly_preserves_editorial_copy_without_model_calls,
             test_flexible_publication_keeps_evidence_gates,
             test_persistent_story_retry_budget,
             test_model_format_failure_uses_content_budget,
             test_story_budget_allows_later_groups,
             test_budget_saves_completed_articles_and_retains_unattempted_groups,
             test_publish_flow,
             test_verified_routine_draft_is_queued_before_publication,
             test_legacy_review_is_reverified_published_and_archived,
             test_group_cap_and_unique_ids,
             test_extract_json_and_validate_draft, test_provider_failover,
             test_model_chain_and_routing_policy,
             test_provider_specific_time_budget,
             test_final_paid_is_used_after_preferred_service_failures,
             test_final_paid_repairs_after_shared_fallback_repair_is_spent,
             test_preferred_timeout_preserves_final_paid_and_run_budget,
             test_unlimited_luna_continues_after_the_free_run_deadline,
             test_editorial_gate,
             test_completeness_precheck,
             test_source_insufficient_rejection_and_model_credit,
             test_major_title_only_is_retained_for_material_retry,
             test_all_providers_auth_dead,
             test_no_api_key_end_to_end,
             test_priority_rechecks_sources_before_repeating_a_draft,
             test_luna_important_early_audit,
             test_important_free_first_story_tries_all_free_routes_before_luna,
             test_stalled_free_writer_recovery,
             test_luna_audit_unavailable_keeps_source_unseen,
             test_luna_audit_repairs_once_and_revalidates,
             test_invalid_draft_reaches_editor_but_refusal_does_not,
             test_ordinary_paid_draft_requires_an_available_reviewer,
             test_one_held_story_does_not_block_next_publication,
             test_luna_invalid_repair_spends_content_retry_budget]
    crashed = False
    for test in tests:
        try:
            test()
        except Exception:
            crashed = True
            print(f"ERROR in {test.__name__}:")
            traceback.print_exc()
    shutil.rmtree(TMP_BASE, ignore_errors=True)
    print(f"{_pass} checks passed, {_fail} failed")
    if _fail or crashed:
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
