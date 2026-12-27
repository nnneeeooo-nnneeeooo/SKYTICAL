"""Offline build regression checks for the public Taiwan flight-radar page."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import build  # noqa: E402
from site_snapshot import ensure_site


def main() -> None:
    assert build.writer_model(
        "nvidia:nvidia/nemotron-3-super-120b-a12b"
    ) == "Nemotron 3 Super"
    assert build.writer_model(
        "gemini:gemini-3.6-flash"
    ) == "Gemini 3.6 Flash"
    assert build.writer_model(
        "anthropic:claude-opus-5"
    ) == "Claude Opus 5"
    assert build.writer_model(
        "openai:gpt-5.6-sol"
    ) == "GPT-5.6 Sol"
    assert build.writer_model(
        "openrouter:poolside/laguna-s-2.1:free"
    ) == "Poolside Laguna S 2.1"
    assert all(build.writer_model(model) for model in build.MODEL_ORDER)
    assert build.writer_model("unknown:model") is None

    ensure_site(build)

    zh = (ROOT / "site" / "radar" / "index.html").read_text(encoding="utf-8")
    en = (ROOT / "site" / "en" / "radar" / "index.html").read_text(
        encoding="utf-8")
    home = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "radar.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "site.css").read_text(encoding="utf-8")
    zh_articles = [
        path.read_text(encoding="utf-8")
        for path in (ROOT / "site" / "news").glob("*/index.html")
    ]
    en_articles = [
        path.read_text(encoding="utf-8")
        for path in (ROOT / "site" / "en" / "news").glob("*/index.html")
    ]

    for page in (zh, en):
        assert 'id="radar-map"' in page
        assert '/assets/radar.css?v=' in page
        assert page.index('/assets/radar-aircraft.js?v=') < page.index('/assets/radar.js?v=')
        assert 'id="radar-expand"' in page
        assert 'id="radar-reset"' in page
        assert 'data-api-url="https://skytical-radar-feed.workspace-672550.chatgpt.site/radar.json"' in page
        assert 'data-max-snapshot-age-ms="1800000"' in page
        assert "https://api.adsbdb.com/v0/callsign" in page
        assert 'data-default-callsign-mode="iata"' in page
        assert 'id="radar-callsign-icao"' in page
        assert 'id="radar-callsign-iata"' in page
        assert page.index('id="radar-callsign-iata"') < page.index(
            'id="radar-callsign-icao"')
        code_match = re.search(
            r'<script id="radar-airline-codes" type="application/json">'
            r'(.*?)</script>', page, re.DOTALL)
        assert code_match
        airline_codes = json.loads(code_match.group(1))
        assert {
            code: airline_codes[code]
            for code in ("CAL", "EVA", "SJX", "TTW", "MDA", "UIA", "DAC")
        } == {
            "CAL": "CI", "EVA": "BR", "SJX": "JX", "TTW": "IT",
            "MDA": "AE", "UIA": "B7", "DAC": "DA",
        }
        added_airline_codes = {
            "ABL": "BX",
            "AHK": "LD",
            "BOX": "3S",
            "CHH": "HU",
            "CXA": "MF",
            "CSZ": "ZH",
            "CYZ": "CF",
            "DKH": "HO",
            "ESR": "ZE",
            "FDA": "JH",
            "FZA": "FU",
            "JJP": "GK",
            "MXD": "OD",
            "NCA": "KZ",
            "SPQ": "9G",
            "TLM": "SL",
            "TVJ": "VZ",
            "TZP": "ZG",
            "UEA": "EU",
            "XAX": "D7",
        }
        assert {
            code: airline_codes[code] for code in added_airline_codes
        } == added_airline_codes
        callsign_examples = {
            "BOX590": "3S590",
            "CHH6033": "HU6033",
            "DKH136U": "HO136U",
            "FZA6742": "FU6742",
            "NCA203": "KZ203",
            "TLM395D": "SL395D",
            "TZP51": "ZG51",
            "XAX379": "D7379",
        }
        assert {
            raw: f"{airline_codes[raw[:3]]}{raw[3:]}"
            for raw in callsign_examples
        } == callsign_examples
        icao_name_match = re.search(
            r'<script id="radar-airlines" type="application/json">'
            r'(.*?)</script>', page, re.DOTALL)
        iata_name_match = re.search(
            r'<script id="radar-airline-iata-names" '
            r'type="application/json">(.*?)</script>', page, re.DOTALL)
        alias_match = re.search(
            r'<script id="radar-airline-iata-aliases" '
            r'type="application/json">(.*?)</script>', page, re.DOTALL)
        assert icao_name_match and iata_name_match and alias_match
        icao_names = json.loads(icao_name_match.group(1))
        iata_names = json.loads(iata_name_match.group(1))
        iata_aliases = json.loads(alias_match.group(1))
        assert iata_aliases["9S"] == "9C"
        assert "ASV" not in airline_codes
        assert "ASV" not in iata_names
        assert icao_names["ASV"] == "Astravia-Bissau Air Transports Ltd."
        expected_names = {
            "ABL": ("BX", "釜山航空", "Air Busan"),
            "AHK": ("LD", "香港華民航空", "Air Hong Kong"),
            "BOX": ("3S", "AeroLogic", "AeroLogic"),
            "CHH": ("HU", "海南航空", "Hainan Airlines"),
            "CXA": ("MF", "廈門航空", "Xiamen Airlines"),
            "CSZ": ("ZH", "深圳航空", "Shenzhen Airlines"),
            "CYZ": ("CF", "中國郵政航空", "China Postal Airlines"),
            "DKH": ("HO", "吉祥航空", "Juneyao Airlines"),
            "ESR": ("ZE", "易斯達航空", "Eastar Jet"),
            "FDA": ("JH", "富士夢幻航空", "Fuji Dream Airlines"),
            "FZA": ("FU", "福州航空", "Fuzhou Airlines"),
            "JJP": ("GK", "捷星日本航空", "Jetstar Japan"),
            "MXD": ("OD", "馬來西亞峇迪航空", "Batik Air Malaysia"),
            "NCA": ("KZ", "日本貨物航空", "Nippon Cargo Airlines"),
            "SPQ": ("9G", "太陽富國航空", "Sun PhuQuoc Airways"),
            "TLM": ("SL", "泰國獅子航空", "Thai Lion Air"),
            "TVJ": ("VZ", "泰國越捷航空", "Thai Vietjet Air"),
            "TZP": ("ZG", "ZIPAIR Tokyo", "ZIPAIR Tokyo"),
            "UEA": ("EU", "成都航空", "Chengdu Airlines"),
            "XAX": ("D7", "AirAsia X", "AirAsia X"),
        }
        for icao_code, (iata_code, zh_name, en_name) in expected_names.items():
            expected_name = zh_name if page == zh else en_name
            assert icao_names[icao_code] == expected_name
            assert iata_names[iata_code] == expected_name
        assert (
            'id="radar-callsign-icao" class="seg-btn" type="button"\n'
            '                data-callsign-mode="icao" aria-pressed="false"'
        ) in page
        assert (
            'id="radar-callsign-iata" class="seg-btn active" type="button"\n'
            '                data-callsign-mode="iata" aria-pressed="true"'
        ) in page
        assert "ADSBdb" in page
        assert "ADSB.lol" in page
        assert "NEAR-LIVE ADS-B" in page
        assert "https://tile.openstreetmap.org" not in page  # lives in JS
        assert "leaflet@1.9.4" in page
        assert "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" in page
        assert "API_KEY" not in page
    assert "代碼顯示" in zh
    assert "航班呼號" not in zh
    assert "Code format" in en
    assert "Callsign format" not in en
    assert "台灣民航雷達" in zh
    assert "Taiwan civil flight radar" in en
    assert 'href="/radar/"' in home

    assert "flags & (1 | 4 | 8)" in js
    assert '["7500", "7600", "7700"]' in js
    assert "seenPos > 30" in js
    assert "refreshMs" in js and "300000" in js
    assert "maxSnapshotAgeMs" in js and "stale snapshot" in js
    assert 'apiUrl.searchParams.set("_"' in js
    assert "source_total" in js and "payload.filtered" in js
    assert "callsign_iata" in js
    assert 'const airlineIataCodes = parseJson("radar-airline-codes", {})' in js
    assert (
        'const airlineIataNames = parseJson("radar-airline-iata-names", {})'
        in js
    )
    assert (
        'const airlineIataAliases = parseJson("radar-airline-iata-aliases", {})'
        in js
    )
    assert "function canonicalizeIataPrefix(value)" in js
    assert "function canonicalizeIataCallsign(value)" in js
    assert "canonicalizeIataCallsign(row.route.callsignIata)" in js
    assert "function displayAirline(row)" in js
    assert "const iataCandidates = [" in js
    assert "const aliasIata = canonicalizeIataPrefix(rawIata)" in js
    assert "aliasIata, rawIata" in js
    assert "for (const iataPrefix of iataCandidates)" in js
    assert "const airlineName = airlineIataNames[iataPrefix]" in js
    assert "if (airlineName) return airlineName" in js
    assert "displayAirline(row)" in js
    assert "function renderCallsign(target, callsign)" in js
    assert "!/[A-Z]/.test(match[1])" in js
    assert 'carrier.className = "radar-callsign-carrier"' in js
    assert 'flight.className = "radar-callsign-flight"' in js
    assert 'target.append(carrier, flight)' in js
    assert "gap: .12em" in css
    assert ".radar-list-item .radar-callsign-flight" in css
    assert ".radar-popup-row .text-muted { color: #625b57; }" in css
    assert "row.callsign.startsWith(row.operator)" in js
    assert "row.callsign.slice(row.operator.length)" in js
    assert "function normalizeIataCallsign(value, callsignIcao)" in js
    assert "!/[A-Z]/.test(iataMatch[1])" in js
    assert "iataMatch[2] !== icaoMatch[1]" in js
    assert 'root.dataset.defaultCallsignMode === "icao" ? "icao" : "iata"' in js
    assert '["icao", "iata"].includes(savedCallsignMode)' in js
    assert "flightroute.origin" in js
    assert "flightroute.destination" in js
    assert "routeConcurrency = 4" in js
    assert 'routeCacheKey = "avwire-radar-routes-v2"' in js
    assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in js
    assert "textContent" in js

    workflows = [
        ROOT / ".github" / "workflows" / "hourly.yml",
        ROOT / ".github" / "workflows" / "briefing.yml",
        ROOT / ".github" / "workflows" / "manual-article-deploy.yml",
        ROOT / ".github" / "workflows" / "radar-snapshot.yml",
    ]
    workflow_sources = {
        workflow.name: workflow.read_text(encoding="utf-8")
        for workflow in workflows
    }
    for source in workflow_sources.values():
        assert "python pipeline/radar_snapshot.py" in source
        assert source.index("python pipeline/radar_snapshot.py") < source.index(
            "actions/upload-pages-artifact@v5")
        # Only the final deploy job may occupy the shared Pages queue.
        assert source.count("group: skytical-pages-publish") == 1
        assert "cancel-in-progress: false" in source

    manual_workflow = workflow_sources["manual-article-deploy.yml"]
    assert "group: skytical-manual-article-build" in manual_workflow
    assert manual_workflow.index("  build:") < manual_workflow.index("  deploy:")
    assert manual_workflow.index("actions/upload-pages-artifact@v5") < (
        manual_workflow.index("actions/deploy-pages@v5")
    )

    radar_workflow = workflow_sources["radar-snapshot.yml"]
    assert "group: radar-snapshot-pr-${{ github.event.pull_request.number }}" in (
        radar_workflow
    )
    assert "gh run download" not in radar_workflow
    assert "upload-file site/assets/radar.json" in radar_workflow
    assert "group: skytical-radar-build" in radar_workflow
    assert "python pipeline/radar_snapshot.py --optional" in radar_workflow
    assert "should_deploy=false" in radar_workflow
    assert "keeping the last deployed radar snapshot" in radar_workflow
    assert "if: needs.build.outputs.should_deploy == 'true'" in radar_workflow

    assert any(
        "本文由SKYTICAL整理，內容以原始來源為準• "
        "Nemotron 3 Super" in page
        for page in zh_articles
    )
    assert any(
        "本文由SKYTICAL整理，內容以原始來源為準• "
        "Nemotron 3 Ultra" in page
        for page in zh_articles
    )
    assert any(
        "This article was compiled by SKYTICAL; the original sources "
        "prevail • Nemotron 3 Super" in page
        for page in en_articles
    )
    assert not any("為準。• " in page for page in zh_articles)
    assert all("AI撰稿模型" not in page for page in zh_articles)
    assert all("Drafted by" not in page for page in en_articles)
    assert all("model-mark" not in page for page in zh_articles + en_articles)
    print("test_radar: OK")


if __name__ == "__main__":
    main()
