"""build.py — render the SKYTICAL static site from data/ JSON (see CONTRACTS.md).

Reads (all optional, degrades gracefully): data/articles/*.json, flashes.json,
incidents.json, sources.json, stats.json. Writes the site/ tree per
CONTRACTS.md: zh at /, en under /en/, one page per article ever published,
incidents / sources / methodology / changelog pages, copied assets, 404.html
and .nojekyll.
Isolated bad inputs degrade gracefully and are skipped with a one-line log.
A bounded render-failure budget prevents a systemic schema/template regression
from publishing a substantially incomplete site.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    ARTICLES_DIR,
    BASE_PATH,
    DATA_DIR,
    HOME_FEED_LIMIT,
    NEWS_PAGE_SIZE,
    MAX_FLASHES,
    RAW_DIR,
    SITE_DIR,
    SITE_ORIGIN,
    SOURCES,
    STATIC_DIR,
    TEMPLATES_DIR,
    is_google_news_url,
    load_json,
    norm_url,
    now_utc,
    parse_iso,
    is_transport_headline,
    is_major_operational_event,
    story_category,
)
from model_config import (
    DEFAULT_PROVIDER_ORDER,
    MODEL_DISPLAY_NAMES,
    MODEL_ORDER,
)
from image_captions import clean_description
from search_prompts import is_search_question
from article_schema import briefing_article_digest, normalize_article_record
from article_embeddings import rank_coverage, related_articles
from admin_page import render_admin_page, editorial_article
from text_spacing import compact_html, compact_text
from update_notice import notice_data
from public_article import (
    incident_rows, public_article_id, public_news_path, public_asset_url, public_site_url,
)

_caption_cache = load_json(DATA_DIR / "image-captions.json", {})
IMAGE_CAPTIONS = (_caption_cache.get("images", {})
                  if isinstance(_caption_cache, dict) else {})
if not isinstance(IMAGE_CAPTIONS, dict):
    IMAGE_CAPTIONS = {}

PROJECT_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = PROJECT_DIR / "public"
CONFIG_DIR = PROJECT_DIR / "config"

# Render failures are tolerated only while they remain genuinely isolated.
# Exceeding either bound is treated as systemic and blocks artifact upload.
MAX_TOLERATED_RENDER_FAILURES = 5
MAX_TOLERATED_RENDER_FAILURE_RATIO = 0.01


def render_failures_are_catastrophic(failed: int, expected: int) -> bool:
    """Return True when partial rendering is too broad to publish safely."""
    failed = max(0, int(failed or 0))
    expected = max(0, int(expected or 0))
    if failed == 0:
        return False
    if failed > MAX_TOLERATED_RENDER_FAILURES:
        return True
    return expected > 0 and failed / expected > MAX_TOLERATED_RENDER_FAILURE_RATIO


def static_asset_version() -> str:
    digest = hashlib.sha256()
    for name in (
        "site.css",
        "modernist.css",
        "mobile.css",
        "compact-mobile.css",
        "mobile.js",
        "tablet.css",
        "tablet.js",
        "pixel.css",
        "fusion-pixel-tw-v2026-10-16.woff2",
        "app.js",
        "analytics.js",
        "logo-flight.js",
        "text-spacing.js",
        "update-notice.css",
        "header.css",
        "reader-layout.css",
        "reader-layout.js",
        "neo-life-expanded.jpg",
        "update-notice.js",
        "neo-life.jpg",
        "search.js",
        "highlight.js",
        "skytical-logo.svg",
        "skytical-logo-8bit-dark.svg",
        "skytical-mark-8bit.svg",
        "skytical-mark.svg",
        "skytical-team-mark.svg",
        "skytical-social.png",
        "briefing.css",
        "briefing.js",
        "team.css",
        "team-logo.js",
        "team-neo.jpg",
        "radar.css",
        "radar.js",
        "radar-aircraft.js",
        "radar-photos.js",
    ):
        digest.update((STATIC_DIR / name).read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = static_asset_version()

def ga4_measurement_id() -> str:
    """Accept only a public GA4 web stream ID; an empty value disables tagging."""
    if os.environ.get("SKYTICAL_DEPLOYMENT") != "production":
        return ""
    measurement_id = os.environ.get("SKYTICAL_GA4_MEASUREMENT_ID", "").strip()
    if re.fullmatch(r"G-[A-Z0-9]{6,16}", measurement_id):
        return measurement_id
    return ""


# Asia/Taipei via zoneinfo where tz data exists (Linux CI); the zone has had a
# fixed +08:00 offset with no DST since 1980, so a static fallback is exact.
try:
    from zoneinfo import ZoneInfo

    TPE = ZoneInfo("Asia/Taipei")
except Exception:  # pragma: no cover - Windows without the tzdata package
    TPE = timezone(timedelta(hours=8), "UTC+8")

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")

# ── i18n — ported verbatim from the design file (L, CATS, SEV, ST, KIND), ────
# plus the handful of production-only keys at the end of each block.
L = {
    "zh": {
        "homeLabel": "返回 SKYTICAL 首頁", "live": "LIVE 快訊", "updateBadge": "每小時自動更新",
        "flash": "即時快訊", "sourceStatus": "來源狀態",
        "latest": "最新新聞", "topStory": "頭條", "priorityLabel": "頭條",
        "focusLabel": "臺灣焦點",
        "mainSource": "主要來源",
        "briefLabel": "短訊", "roundupLabel": "事件彙整",
        "announcementLabel": "公告短訊", "ruleNote": "依官方公告由程式整理，內容附原始來源。",
        "summaryLabel": "重點摘要",
        "readMore": "閱讀全文 →", "back": "← 返回首頁",
        "heroImg": "[ 頭條照片 — 由來源圖庫自動帶入，灰階顯示 ]",
        "today": "即時營運概況", "statRadar": "即時航班雷達", "statRadarValue": "LIVE",
        "statDelay": "今日全球延誤", "statCancelled": "今日全球取消",
        "statUnavailable": "暫時無法取得", "statUnconfigured": "來源未設定",
        "statsNoteOk": "延誤與取消數據來自 FlightAware AeroAPI，每小時更新。",
        "statsNoteUnconfigured": "FlightAware AeroAPI 尚未設定；今日全球延誤與取消暫不顯示。即時航班雷達與本站事件統計照常提供。",
        "statsNoteUnavailable": "FlightAware 即時營運資料暫時無法取得；即時航班雷達與本站事件統計照常提供。",
        "statSerious": "本週嚴重事件",
        "otp": "準點率排行 · 7月", "fleet": "機隊與訂單追蹤", "fleetDeliv": "2026 上半年交付",
        "fleetBacklog": "積壓訂單", "fleetOrders": "本月新訂單",
        "delays": "今日延誤熱點機場", "autoCompiled": "SKYTICAL整理",
        "refreshNote": "本文隨來源每小時更新", "sourcesBox": "資料來源",
        "genNote": "本文由SKYTICAL整理，內容以原始來源為準",
        "genNotePunct": "。",
        "photoKind": {"airframe_photo": "同機資料照片",
                      "file_photo": "資料照片（非事件現場照片）",
                      "event_photo": "事件現場照片"},
        "photoSource": "照片來源",
        "incKicker": "Incident Database", "incTitle": "事故資料庫",
        "incSub": "自動彙整全球民航與軍用航空事故及事件，資料來自各國調查機關與專業追報來源，每小時更新。",
        "incCountLabel": "筆紀錄",
        "incWeeklySerious": "本週嚴重事件",
        "incReadEvent": "閱讀事件",
        "incNote": "* 分級於適用時參考 ICAO Annex 13；軍用及其他國家航空器依公開資料分類。",
        "thDate": "日期", "thSev": "等級", "thType": "機型", "thOp": "營運人",
        "thPhase": "飛行階段", "thLoc": "地點", "thDesc": "摘要", "thStatus": "狀態", "thSrc": "來源",
        "srcKicker": "Data Sources", "srcTitle": "資料來源",
        "srcSub": "本頁列出新聞媒體、政府主管機關、國際公共機構與航空資料服務。每小時自動抓取一次。",
        "srcNote": "* 本頁為部分來源清單；航空公司、製造商與產業組織的公開資料仍供新聞查證與彙整使用。各篇文章標註實際引用來源，原文著作權屬原單位。",
        "thName": "來源", "thKind": "類型", "thCover": "涵蓋範圍", "thFmt": "格式",
        "thFreq": "頻率", "thLast": "最近抓取", "thState": "狀態",
        "aboutKicker": "About SKYTICAL", "aboutTitle": "關於 SKYTICAL",
        "changeKicker": "Site Changelog", "changeTitle": "網站更新紀錄",
        "changeSub": "依 SKYTICAL 專案提交紀錄整理，涵蓋網站建立至最近一次功能變更。",
        "changeNotice": "點選提交代碼，可查看本站保存的日期、變更摘要與統計副本。自動資料更新不列入。",
        "changeCount": "筆網站變更", "changeStart": "紀錄起點",
        "changeLatest": "更新至",
        "changeCommit": "提交",
        "commitRecordTitle": "提交摘要副本",
        "commitRecordBack": "← 返回網站更新紀錄",
        "commitRecordDate": "變更日期",
        "commitRecordAuthor": "作者",
        "commitRecordCommitter": "提交者",
        "commitRecordFiles": "變更檔案",
        "commitRecordDiff": "完整差異",
        "commitRecordDownload": "下載 JSON 摘要副本",
        "commitRecordNoFiles": "此提交沒有列出的檔案。",
        "commitRecordNoDiff": "此提交沒有可顯示的文字差異。",
        "changeKinds": {
            "feature": "功能", "fix": "修正", "system": "系統",
            "editorial": "編輯", "design": "介面",
        },
        "footerAbout": "SKYTICAL 是以可追溯來源為基礎的自動化航空新聞彙整服務；每篇報導附原始來源，原始報導與更正公告優先。",
        "footerSources": "資料來源",
        "footerChangelog": "網站更新紀錄",
        "nav": ["最新", "全部新聞", "快報", "航班雷達", "事故資料庫", "來源", "關於 SKYTICAL", "SKYTICAL團隊"],
        "cats": ["全部", "事故", "法規", "商業", "營運", "軍事", "專欄報導", "筆者專欄"],
        "searchKicker": "News Search", "searchTitle": "搜尋新聞",
        "newsKicker": "News Index", "newsTitle": "全部新聞",
        "newsSub": "依發布時間排列的本站航空新聞索引。",
        "paginationLabel": "新聞分頁", "previousPage": "上一頁",
        "nextPage": "下一頁", "pageLabel": "第 {page} / {pages} 頁",
        "headerSearchHintQueries": {
            "輸入「JX」查看星宇航空的新聞。": "JX",
            "輸入「CAL」用 ICAO 代碼查華航新聞。": "CAL",
            "輸入「AA1494」查這個航班的新聞。": "AA1494",
            "輸入「A350」找這款機型的新聞。": "A350",
            "輸入「TPE」找桃園機場的新聞。": "TPE",
            "輸入「GPT 6.1 Sol」查這個模型撰寫的新聞。": "GPT 6.1 Sol",
        },
        "searchSub": "搜尋標題、摘要、全文、來源、日期、航班、機型、機場代碼、航空公司 IATA／ICAO 代碼與撰稿模型（例如 GPT 6.1 Terra、GPT 6.1 Sol）；航空公司正式名稱與常用簡稱可互相查找。",
        "searchHelpGroups": [
            {"label": "新聞內容", "terms": ["標題", "摘要", "全文", "來源", "日期"]},
            {"label": "航空資料", "terms": ["航班", "機型", "機場代碼", "航空公司 IATA／ICAO 代碼"]},
            {"label": "撰稿模型（例如）", "terms": ["GPT 6.1 Terra", "GPT 6.1 Sol"]},
        ],
        "searchHelpNote": "航空公司正式名稱與常用簡稱可互相查找。",
        "searchHelpSeparator": "、",
        "searchButton": "搜尋", "searchClear": "清除",
        "searchLoading": "正在載入新聞索引…",
        "searchPrompt": "輸入關鍵字開始搜尋全部新聞。",
        "searchCount": "找到 {count} 則新聞",
        "searchNoResults": "找不到符合「{query}」的新聞，請改用航空公司簡稱、機型、航班或機場代碼。",
        "searchAirlineCodeCount": "航空公司代碼：{code}（{type}）· {airline}；找到 {count} 則新聞",
        "searchAirlineCodeNoResults": "已辨識航空公司代碼：{code}（{type}）· {airline}，但目前沒有對應新聞。",
        "searchError": "新聞索引暫時無法載入，請稍後重新整理頁面。",
        "radarKicker": "Taiwan Flight Radar",
        "radarTitle": "台灣民航雷達",
        "radarSub": "公開 ADS-B 近即時觀測圖，顯示台灣周邊民航機的 ICAO／IATA 航班代碼、航線、機型、高度、速度與航向。",
        "radarSearch": "搜尋 ICAO／IATA 航班代碼、航線、航空公司或機型",
        "radarCallsignFormat": "代碼顯示",
        "radarAirborne": "僅顯示飛行中",
        "radarRefresh": "立即更新",
        "radarLoading": "正在取得最新 ADS-B 觀測資料…",
        "radarMapLabel": "台灣周邊民航近即時觀測地圖",
        "radarList": "目前航機",
        "radarNotice": "本頁不是航管雷達，資料可能延遲、缺漏或錯誤，不得用於導航、飛航操作或緊急判斷。ICAO／IATA 航班代碼不一定等同旅客票面班號；已知的歷史別名會在 IATA 顯示模式正規化為現行代碼。",
        "radarPrivacy": "為保障安全與隱私，來源標記為軍事、PIA、LADD、緊急狀態及位置過期的資料不會顯示。",
        "radarSource": "航機位置：ADSB.lol 開放資料（ODbL）；航班代碼與航線：ADSBdb；地圖：OpenStreetMap。",
        # daily briefings
        "brKicker": "Daily Briefing", "brIndexTitle": "快報",
        "brIndexSub": "每日晨間、午後與晚間三次航空快報（臺灣時間07:15／15:15／23:15），彙整完整24小時的飛安、臺灣航空與國際航空產業動態。",
        "brLatest": "最新快報", "brWindow": "資料範圍", "brCutoff": "資料截止",
        "brGenerated": "系統整理完成", "brTo": "至",
        "brEmpty": "截至本期資料截止時間，尚未收錄符合門檻的航空動態。",
        "brPartial": "本期部分資料尚未完整取得，以下彙整目前已確認的航空動態。",
        "brChecked": "📡 本期查核來源", "brWarnings": "資料覆蓋提示",
        "brReferences": "📡 來源參考",
        "brUpdate": "更新", "brItems": "則",
        "brNoItems": "本期已收錄新聞中，沒有符合此分類的新增航空動態。",
        "brModeDet": "已查證新聞匯總", "brModeLlm": "模型輔助匯總",
        "brModeGrounded": "AI 搜尋輔助匯總",
        "brCivil": "民航部分", "brMilitary": "軍航部分",
        "brBeta": "BETA", "brAiTag": "AI 搜尋",
        "brBetaNote": "Beta 功能：本快報部分條目由具搜尋能力的模型輔助彙整"
                      "（標示「AI 搜尋」者），引用連結僅取自檢索實際回傳的來源；"
                      "功能持續最佳化中，內容以各條目之原始來源為準。",
        "brSecs": ["🚨 飛安事件與緊急狀況", "🇹🇼 臺灣航空動態", "🌐 國際航空產業動態"],
        "brSevs": {"fatal": "致命", "serious": "嚴重",
                   "significant": "重要", "routine": "一般"},
        "sevs": ["本週嚴重事件", "全部", "事故", "嚴重事件", "事件"],
        "themeOpts": ["亮", "暗"],
        # production-only keys (not in the design dictionary)
        "siteName": "SKYTICAL",
        "siteDesc": "SKYTICAL 提供臺灣與全球航空新聞、即時航空快訊、航班與機場營運、飛安及航空產業動態，所有報導均附可追溯資料來源。",
        "articleByline": "SKYTICAL 編輯系統",
        "articleBylineLabel": "發布者",
        "publishedLabel": "SKYTICAL 發布", "lateIngestLabel": "補收錄",
        "modifiedLabel": "更新",
        "sourceTimeLabel": "來源時間", "newsTimeLabel": "新聞時間",
        "metaColon": "：",
        "topicKicker": "Aviation Topics",
        "topicCount": "則相關新聞",
        "topicNavLabel": "航空新聞主題",
        "articleTopics": "延伸閱讀主題",
        "relatedArticles": "相關報導",
        "rssSubscribe": "訂閱 RSS",
        "taiwanFocusTitle": "臺灣航空焦點",
        "taiwanFocusMore": "更多臺灣新聞 →",
        "taiwanFocusEmpty": "近 7 天暫無臺灣航空新聞，查看歷來報導。",
        "exploreTopics": "探索主題",
        "policyLink": "編輯、更正與聯絡",
        "awaiting": "等待首次管線執行",
        "lastBuild": "最後建置",
        "aggNote": "純聚合模式：顯示來源原文標題，點擊前往原始報導",
    },
    "en": {
        "homeLabel": "Back to the SKYTICAL home page", "live": "LIVE WIRE", "updateBadge": "Auto-updates hourly",
        "flash": "Live flash", "sourceStatus": "Source status",
        "latest": "Latest news", "topStory": "Top story", "priorityLabel": "TOP",
        "focusLabel": "Taiwan focus",
        "mainSource": "Primary source",
        "briefLabel": "Brief", "roundupLabel": "Event roundup",
        "announcementLabel": "Official notice", "ruleNote": "Compiled from an official announcement using rule-based templates, with the original source linked.",
        "summaryLabel": "Quick Summary",
        "readMore": "Read more →", "back": "← Back to front page",
        "heroImg": "[ Lead photo — pulled from source library, grayscale ]",
        "today": "Live operations", "statRadar": "Live flight radar", "statRadarValue": "LIVE",
        "statDelay": "Worldwide delays today", "statCancelled": "Worldwide cancellations today",
        "statUnavailable": "Temporarily unavailable", "statUnconfigured": "Source not configured",
        "statsNoteOk": "Delay and cancellation counts are provided by FlightAware AeroAPI and update hourly.",
        "statsNoteUnconfigured": "FlightAware AeroAPI is not configured, so today's worldwide delay and cancellation totals are not displayed. Live flight radar and SKYTICAL incident statistics remain available.",
        "statsNoteUnavailable": "FlightAware live operations data is temporarily unavailable. Live flight radar and SKYTICAL incident statistics remain available.",
        "statSerious": "Serious events this week",
        "otp": "On-time ranking · Jul", "fleet": "Fleet & orders", "fleetDeliv": "H1 2026 deliveries",
        "fleetBacklog": "Backlog", "fleetOrders": "New orders this month",
        "delays": "Delay hotspots today", "autoCompiled": "Compiled by SKYTICAL",
        "refreshNote": "Refreshes hourly with sources", "sourcesBox": "Sources",
        "genNote": "This article was compiled by SKYTICAL; the original sources prevail",
        "genNotePunct": ".",
        "photoKind": {"airframe_photo": "File photo of this airframe",
                      "file_photo": "File photo (not from this event)",
                      "event_photo": "Photo from this event"},
        "photoSource": "Photo source",
        "incKicker": "Incident Database", "incTitle": "Incident database",
        "incSub": "Automatically aggregated civil and military aviation accidents and incidents, from state investigators and specialist trackers. Updated hourly.",
        "incCountLabel": "records",
        "incWeeklySerious": "Serious events this week",
        "incReadEvent": "Read event",
        "incNote": "* ICAO Annex 13 classifications apply where relevant; military and other state-aircraft events follow public-source classification.",
        "thDate": "Date", "thSev": "Class", "thType": "Aircraft", "thOp": "Operator",
        "thPhase": "Phase", "thLoc": "Location", "thDesc": "Summary", "thStatus": "Status", "thSrc": "Sources",
        "srcKicker": "Data Sources", "srcTitle": "Sources",
        "srcSub": "This page lists news media, government authorities, international public bodies and aviation data services. Fetched hourly.",
        "srcNote": "* This is a selected source directory. Public material from airlines, manufacturers and industry associations remains available for verification and news aggregation. Each article credits the sources it uses; copyright stays with the originators.",
        "thName": "Source", "thKind": "Kind", "thCover": "Coverage", "thFmt": "Format",
        "thFreq": "Interval", "thLast": "Last fetch", "thState": "Status",
        "aboutKicker": "About SKYTICAL", "aboutTitle": "About SKYTICAL",
        "changeKicker": "Site Changelog", "changeTitle": "Site changelog",
        "changeSub": "Compiled from the SKYTICAL project history, covering the site from its creation through the latest feature change.",
        "changeNotice": "Select a commit ID to view its saved date, change summary and statistics. Automated data updates are omitted.",
        "changeCount": "site changes", "changeStart": "History starts",
        "changeLatest": "Updated through",
        "changeCommit": "commit",
        "commitRecordTitle": "Commit summary copy",
        "commitRecordBack": "← Back to the site changelog",
        "commitRecordDate": "Change date",
        "commitRecordAuthor": "Author",
        "commitRecordCommitter": "Committer",
        "commitRecordFiles": "Changed files",
        "commitRecordDiff": "Full diff",
        "commitRecordDownload": "Download JSON summary copy",
        "commitRecordNoFiles": "No files are listed for this commit.",
        "commitRecordNoDiff": "No text diff is available for this commit.",
        "changeKinds": {
            "feature": "Feature", "fix": "Fix", "system": "System",
            "editorial": "Editorial", "design": "Design",
        },
        "footerAbout": "SKYTICAL is an automated aviation-news compilation service built on traceable sources. Every story links to its sources; original reports and corrections prevail.",
        "footerSources": "Data Sources",
        "footerChangelog": "Site changelog",
        "nav": ["Latest", "All news", "Briefings", "Flight Radar", "Incident DB", "Sources",
                 "About SKYTICAL", "SKYTICAL Team"],
        "cats": ["All", "Safety", "Regulation", "Business", "Operations",
                 "Military", "Feature", "Author Columns"],
        "searchKicker": "News Search", "searchTitle": "Search news",
        "newsKicker": "News Index", "newsTitle": "All news",
        "newsSub": "An archive of SKYTICAL aviation news, ordered by publication time.",
        "paginationLabel": "News pagination", "previousPage": "Previous",
        "nextPage": "Next", "pageLabel": "Page {page} of {pages}",
        "headerSearchHintQueries": {
            "Enter “JX” to find STARLUX Airlines news.": "JX",
            "Enter “CAL” to find China Airlines news by ICAO code.": "CAL",
            "Enter “AA1494” to find news about this flight.": "AA1494",
            "Enter “A350” to find news about this aircraft type.": "A350",
            "Enter “TPE” to find news about Taoyuan Airport.": "TPE",
            "Enter “GPT 6.1 Sol” to find articles written by that model.": "GPT 6.1 Sol",
        },
        "searchSub": "Search titles, summaries, full text, sources, dates, flights, aircraft types, airport codes, airline IATA/ICAO codes and writing models (e.g. GPT 6.1 Terra, GPT 6.1 Sol). Official airline names and common short names are interchangeable.",
        "searchHelpGroups": [
            {"label": "News content", "terms": ["Titles", "summaries", "full text", "sources", "dates"]},
            {"label": "Aviation data", "terms": ["Flights", "aircraft types", "airport codes", "airline IATA/ICAO codes"]},
            {"label": "Writing models (examples)", "terms": ["GPT 6.1 Terra", "GPT 6.1 Sol"]},
        ],
        "searchHelpNote": "Official airline names and common short names are interchangeable.",
        "searchHelpSeparator": ", ",
        "searchButton": "Search", "searchClear": "Clear",
        "searchLoading": "Loading the news index…",
        "searchPrompt": "Enter keywords to search every published story.",
        "searchCount": "{count} articles found",
        "searchNoResults": "No stories match “{query}”. Try an airline short name, aircraft type, flight or airport code.",
        "searchAirlineCodeCount": "Airline code: {code} ({type}) · {airline}; {count} articles found",
        "searchAirlineCodeNoResults": "Airline code recognised: {code} ({type}) · {airline}, but no matching stories are currently available.",
        "searchError": "The news index is temporarily unavailable. Please reload this page later.",
        "radarKicker": "Taiwan Flight Radar",
        "radarTitle": "Taiwan civil flight radar",
        "radarSub": "A near-live public ADS-B view of civil aircraft around Taiwan, with ICAO/IATA flight codes, routes, type, altitude, speed and heading.",
        "radarSearch": "Search ICAO/IATA flight code, route, airline or aircraft type",
        "radarCallsignFormat": "Code format",
        "radarAirborne": "Airborne only",
        "radarRefresh": "Refresh now",
        "radarLoading": "Loading the latest ADS-B observations…",
        "radarMapLabel": "Near-live civil-aircraft observations around Taiwan",
        "radarList": "Aircraft now",
        "radarNotice": "This is not air traffic control radar. Data may be delayed, incomplete or wrong and must not be used for navigation, flight operations or emergencies. ICAO/IATA flight codes may differ from a passenger flight number; known historical aliases are canonicalized to the current code in IATA view.",
        "radarPrivacy": "For safety and privacy, source-tagged military, PIA, LADD, emergency-state and stale-position records are not shown.",
        "radarSource": "Aircraft positions: ADSB.lol open data (ODbL); flight codes and routes: ADSBdb; map: OpenStreetMap.",
        # daily briefings
        "brKicker": "Daily Briefing", "brIndexTitle": "Briefings",
        "brIndexSub": "A complete 24-hour aviation briefing each morning, afternoon and evening (07:15 / 15:15 / 23:15 Taipei time), covering safety, Taiwan aviation and international aviation industry news.",
        "brLatest": "Latest briefing", "brWindow": "Data window",
        "brCutoff": "Data cutoff", "brGenerated": "Compiled", "brTo": "to",
        "brEmpty": "No aviation developments meeting the inclusion threshold have been collected as of this edition's cutoff.",
        "brPartial": "Some information is not yet complete. This edition summarizes the aviation developments currently confirmed.",
        "brChecked": "📡 Sources checked", "brWarnings": "Coverage notes",
        "brReferences": "📡 References",
        "brUpdate": "UPDATE", "brItems": "items",
        "brNoItems": "No new aviation developments in this category appear in the articles collected for this edition.",
        "brModeDet": "Verified-news roundup",
        "brModeLlm": "Model-assisted roundup",
        "brModeGrounded": "AI-search-assisted roundup",
        "brCivil": "Civil aviation", "brMilitary": "Military aviation",
        "brBeta": "BETA", "brAiTag": "AI search",
        "brBetaNote": "Beta: some briefing entries (tagged \"AI search\") "
                      "are compiled with a search-capable model; cited "
                      "links come only from actually retrieved results. "
                      "The feature is still being optimized - the original "
                      "sources prevail.",
        "brSecs": ["🚨 Safety events & emergencies",
                   "🇹🇼 Taiwan aviation (civil + military)",
                   "🌐 International aviation industry news"],
        "brSevs": {"fatal": "Fatal", "serious": "Serious",
                   "significant": "Significant", "routine": "Routine"},
        "sevs": ["This week", "All", "Accident", "Serious", "Incident"],
        "themeOpts": ["Light", "Dark"],
        # production-only keys (not in the design dictionary)
        "siteName": "SKYTICAL",
        "siteDesc": "SKYTICAL covers Taiwan and global aviation news, breaking updates, airline and airport operations, safety and the aviation industry, with traceable sources.",
        "articleByline": "SKYTICAL Editorial System",
        "articleBylineLabel": "Published by",
        "publishedLabel": "SKYTICAL published", "lateIngestLabel": "Backfilled",
        "modifiedLabel": "Updated",
        "sourceTimeLabel": "Source time", "newsTimeLabel": "News timeline",
        "metaColon": ": ",
        "topicKicker": "Aviation Topics",
        "topicCount": "related stories",
        "topicNavLabel": "Aviation news topics",
        "articleTopics": "Explore related topics",
        "relatedArticles": "Related coverage",
        "rssSubscribe": "Subscribe via RSS",
        "taiwanFocusTitle": "Taiwan aviation focus",
        "taiwanFocusMore": "More Taiwan news →",
        "taiwanFocusEmpty": "No Taiwan aviation stories in the past 7 days. Browse the archive.",
        "exploreTopics": "Explore topics",
        "policyLink": "Editorial, corrections and contact",
        "awaiting": "Awaiting first pipeline run",
        "lastBuild": "Last build",
        "aggNote": "Aggregation mode: original source headlines, linking to the original stories",
    },
}

CATS = {
    "safety": {"zh": "事故", "en": "Safety"},
    "reg": {"zh": "法規", "en": "Regulation"},
    "biz": {"zh": "商業", "en": "Business"},
    "ops": {"zh": "營運", "en": "Operations"},
    "mil": {"zh": "軍事", "en": "Military"},
    "feature": {"zh": "專欄報導", "en": "Feature"},
    "column": {"zh": "筆者專欄", "en": "Author Column"},
}

# Permanent, crawlable topic hubs.  These turn the home-page filters into
# durable landing pages for common Taiwan aviation-news search intents.
TOPICS = {
    "taiwan-aviation": {
        "cats": None,
        "terms": (
            "台灣", "臺灣", "桃園", "松山", "高雄", "臺中", "台中",
            "中華航空", "華航", "長榮航空", "星宇航空", "台灣虎航",
            "Taiwan", "Taoyuan", "Taipei", "Songshan", "Kaohsiung",
            "China Airlines", "EVA Air", "STARLUX", "Tigerair Taiwan",
            "TPE", "TSA", "KHH", "RMQ",
        ),
        "zh": {
            "label": "臺灣航空",
            "title": "臺灣航空新聞",
            "description": "彙整臺灣航空新聞、國籍航空公司、桃園與松山等機場、航班異動、飛安及民航政策的最新報導。",
            "intro": "追蹤華航、長榮、星宇、台灣虎航，以及桃園、松山、高雄等臺灣機場的重要消息與航班影響。",
        },
        "en": {
            "label": "Taiwan Aviation",
            "title": "Taiwan Aviation News",
            "description": "Latest Taiwan aviation news covering local airlines, airports, flight disruptions, safety and civil aviation policy.",
            "intro": "Coverage of Taiwan airlines and airports, including China Airlines, EVA Air, STARLUX, Tigerair Taiwan, Taoyuan, Songshan and Kaohsiung.",
        },
    },
    "flight-safety": {
        "cats": ("safety",), "terms": (),
        "zh": {"label": "飛安事件", "title": "飛安與航空事故新聞",
               "description": "全球飛安新聞、航空事故、嚴重事件、返航與緊急狀況的最新可追溯報導。",
               "intro": "整理事故調查機關、民航主管機關與可信來源發布的飛安事件及後續調查進度。"},
        "en": {"label": "Flight Safety", "title": "Flight Safety and Accident News",
               "description": "Traceable reporting on aviation safety, accidents, serious incidents, diversions and emergencies worldwide.",
               "intro": "Updates from accident investigators, civil aviation authorities and other traceable aviation sources."},
    },
    "airline-industry": {
        "cats": ("biz",), "terms": (),
        "zh": {"label": "航空產業", "title": "航空公司與航空產業新聞",
               "description": "航空公司、飛機製造商、機隊、航線、訂單與航空產業市場的最新新聞。",
               "intro": "掌握航空公司營運策略、機隊與訂單、製造商交付及全球航空市場變化。"},
        "en": {"label": "Airline Industry", "title": "Airline and Aviation Industry News",
               "description": "Latest news on airlines, aircraft manufacturers, fleets, routes, orders and the global aviation market.",
               "intro": "Airline strategy, fleet and order developments, aircraft deliveries and aviation-market updates."},
    },
    "flight-airport-operations": {
        "cats": ("ops",), "terms": (),
        "zh": {"label": "航班與機場", "title": "航班與機場營運新聞",
               "description": "航班延誤、取消、改道、機場營運、新航線與航空公司班表異動的最新新聞。",
               "intro": "追蹤航班異動、機場作業、新航線、班表及天候對航空運輸的影響。"},
        "en": {"label": "Flights and Airports", "title": "Flight and Airport Operations News",
               "description": "Latest news on flight delays, cancellations, diversions, airport operations, new routes and schedule changes.",
               "intro": "Flight disruptions, airport operations, route launches, schedule changes and weather impacts."},
    },
    "aviation-regulation": {
        "cats": ("reg",), "terms": (),
        "zh": {"label": "航空法規", "title": "航空法規與民航政策新聞",
               "description": "臺灣與國際航空法規、民航政策、適航指令、認證及主管機關公告的最新消息。",
               "intro": "彙整民航主管機關、國際組織與航空安全機構的重要規範及政策變化。"},
        "en": {"label": "Regulation", "title": "Aviation Regulation and Policy News",
               "description": "Latest aviation regulation, civil aviation policy, airworthiness, certification and authority updates.",
               "intro": "Regulatory and policy developments from civil aviation authorities, international bodies and safety agencies."},
    },
    "military-aviation": {
        "cats": ("mil",), "terms": (),
        "zh": {"label": "軍事航空", "title": "軍事航空新聞",
               "description": "臺灣與全球軍事航空、軍機動態、國防航空計畫及相關空域消息。",
               "intro": "聚焦與航空及空域直接相關的軍機、國防航空計畫與官方通報。"},
        "en": {"label": "Military Aviation", "title": "Military Aviation News",
               "description": "Taiwan and global military aviation, aircraft activity, defence aviation programs and airspace updates.",
               "intro": "Officially sourced coverage of military aircraft, defence aviation programs and relevant airspace activity."},
    },
}

EDITORIAL_POLICY = {
    "zh": {
        "kicker": "Transparency",
        "title": "編輯、更正與聯絡政策",
        "description": "SKYTICAL 的新聞來源、AI 自動化、編輯責任、更正流程與聯絡管道。",
        "intro": "SKYTICAL 是航空新聞與公開資料彙整服務。本頁說明內容如何產生、如何標註來源，以及讀者如何提出更正。",
        "sections": [
            {"title": "發布者與編輯責任", "body": [
                "本站以 SKYTICAL 名義發布內容。文章可能由自動化與 AI 輔助系統整理，並在文末揭露使用方式；模型本身不被列為新聞來源。",
                "各篇文章均保留可開啟的原始資料來源。涉及航班操作、法規、事故調查或緊急狀況時，應以主管機關、航空公司、機場或調查單位的最新公告為準。",
            ]},
            {"title": "來源與更新", "body": [
                "優先採用民航主管機關、事故調查機構、國際航空組織、航空公司與機場等可追溯來源；其他媒體內容用於補充時，同樣保留出處。",
                "文章顯示首次發布時間；內容實質更新時會保留修改時間。網站不會只為製造新鮮感而任意更改發布日期。",
            ]},
            {"title": "更正政策", "body": [
                "若標題、時間、航班、機型、地點、引述或其他事實有誤，SKYTICAL 會依可驗證來源修正、補充或撤回內容。重要變更應反映於文章內容與最後修改時間。",
                "提出更正時，請附上文章網址、需要修正的段落、建議內容及可驗證來源。",
            ]},
            {"title": "聯絡方式", "body": [
                "如需聯絡 SKYTICAL 或提出內容更正，請寄信至 kass09221477@gmail.com。請勿在信件中提供訂位紀錄、證件、付款資料或其他敏感內容。",
            ]},
        ],
        "contactLabel": "提出內容更正或聯絡 SKYTICAL",
    },
    "en": {
        "kicker": "Transparency",
        "title": "Editorial, Corrections and Contact Policy",
        "description": "How SKYTICAL handles sources, AI-assisted automation, editorial responsibility, corrections and reader contact.",
        "intro": "SKYTICAL is an aviation-news and public-data compilation service. This page explains how stories are produced, sourced and corrected.",
        "sections": [
            {"title": "Publisher and editorial responsibility", "body": [
                "Content is published under the SKYTICAL name. Stories may be prepared with automation and AI assistance, disclosed at the end of each article; a model is never treated as a news source.",
                "Every article retains links to its underlying sources. For flight operations, regulation, accident investigation or emergencies, the latest notice from the responsible authority, airline, airport or investigator prevails.",
            ]},
            {"title": "Sources and updates", "body": [
                "SKYTICAL prioritizes traceable civil aviation authorities, accident investigators, international aviation bodies, airlines and airports. Supplemental reporting also retains attribution.",
                "Articles show their original publication time and carry a modified time after substantive updates. Dates are not changed merely to make old material appear new.",
            ]},
            {"title": "Corrections", "body": [
                "When a headline, time, flight, aircraft type, location, quotation or other fact is wrong, SKYTICAL may correct, expand or withdraw the material using verifiable sources. Material changes should be reflected in the story and its modified time.",
                "A correction request should include the article URL, the passage at issue, the proposed correction and a verifiable source.",
            ]},
            {"title": "Contact", "body": [
                "To contact SKYTICAL or request a correction, email kass09221477@gmail.com. Do not include booking records, identity documents, payment details or other sensitive material in your email.",
            ]},
        ],
        "contactLabel": "Request a correction or contact SKYTICAL",
    },
}
SEV = {
    "acc": {"zh": "事故", "en": "Accident", "cls": "tag-accent"},
    "ser": {"zh": "嚴重事件", "en": "Serious", "cls": "tag-outline"},
    "inc": {"zh": "事件", "en": "Incident", "cls": "tag-neutral"},
}
ST = {
    "open": {"zh": "調查中", "en": "Open"},
    "closed": {"zh": "已結案", "en": "Closed"},
    "prelim": {"zh": "初報公布", "en": "Prelim out"},
}
KIND = {
    "official": {"zh": "官方機構", "en": "Official"},
    "industry": {"zh": "產業組織", "en": "Industry body"},
    "media": {"zh": "新聞媒體", "en": "News media"},
    "data": {"zh": "數據平台", "en": "Data platform"},
}
TAGCLS = {
    "safety": "tag-accent",
    "reg": "tag-neutral",
    "biz": "tag-neutral",
    "ops": "tag-neutral",
    "mil": "tag-accent-2",
    "feature": "tag-accent-2",
    "column": "tag-accent-2",
}


# ── methodology page (user-authored copy, 2026-07-27) ────────────────────────
# Block types rendered by templates/about.html: p / sub / step / list / pre.

def _p(x):
    return {"t": "p", "x": x}


def _sub(x):
    return {"t": "sub", "x": x}


def _step(n, x):
    return {"t": "step", "n": n, "x": x}


def _list(*items):
    return {"t": "list", "items": list(items)}


def _pre(x):
    return {"t": "pre", "x": x}


_REPO_TREE_ZH = """SKYTICAL/
├─ .github/workflows/       # 排程與自動化工作流程
├─ pipeline/
│  ├─ fetch.py              # RSS、API 與來源擷取
│  ├─ dedupe.py             # 去重與事件合併
│  ├─ providers.py          # 多模型備援與呼叫
│  ├─ write.py              # 模型整理、引文與資料驗證
│  └─ build.py              # 網站資料產生與發布
├─ data/                    # 處理狀態與公開資料
└─ site/                    # GitHub Pages 網站"""

_REPO_TREE_EN = """SKYTICAL/
├─ .github/workflows/       # schedules & automation
├─ pipeline/
│  ├─ fetch.py              # RSS / API source fetching
│  ├─ dedupe.py             # dedup & event merging
│  ├─ providers.py          # multi-model failover & calls
│  ├─ write.py              # model compilation, quote & data checks
│  └─ build.py              # site generation & publishing
├─ data/                    # pipeline state & public data
└─ site/                    # GitHub Pages site"""

ABOUT = {
    "zh": {
        "heading": "內容產製與驗證",
        "intro": [
            "SKYTICAL 是一個以可信來源、快速更新與完整溯源為核心的航空資訊平台。",
            "系統持續追蹤航空主管機關、國際組織、航空公司及可信新聞機構所發布的公開資訊，"
            "透過自動化資料管線整理事件，再由 Anthropic Claude、OpenAI GPT、Google Gemini "
            "等主流語言模型"
            "協助產生繁體中文報導。",
            "部分公告短訊依官方公告中的明確資料，由程式整理為中英內容，並標示內容類型與整理方式。",
            "模型不是新聞來源，也不會自行憑空補充資訊。每篇內容都必須建立在系統實際取得的"
            "來源資料上，並於文末保留原始出處，方便讀者直接查證。",
        ],
        "sections": [
            {"heading": "我們的核心原則", "blocks": [
                _sub("來源先於模型"),
                _p("SKYTICAL 的報導從可信來源開始，而不是從語言模型開始。"),
                _p("系統先取得官方公告、新聞稿、RSS、公開 API 或可信媒體報導，之後才將已取得的"
                   "資料交由模型整理。模型只能使用提供給它的來源內容，不得自行加入外部知識或"
                   "未經支持的推論。"),
                _sub("每項重要資訊皆可追溯"),
                _p("報導中的核心事實必須對應到原始資料。系統會保存來源網址、發布時間及支持"
                   "相關敘述的原文內容。"),
                _p("每篇報導文末均附有「資料來源」，讀者可直接開啟原始公告或報導進行核對。"),
                _sub("自動化不等於無限制生成"),
                _p("內容必須通過格式、來源、日期、引文及風險檢查，才能進入發布流程。"),
                _p("資料不足、來源衝突或無法驗證的內容將被拒絕發布；事故、飛安、法律及其他"
                   "高風險議題則必須通過相同且更嚴格的來源與證據檢查，通過後直接發布並保留"
                   "風險標記，不會為了維持更新數量而勉強產生報導。"),
            ]},
            {"heading": "自動化資料管線", "blocks": [
                _step("01", "來源監測"),
                _p("GitHub Actions 依排程啟動資料管線，檢查 FAA、ICAO、IATA、航空公司、"
                   "事故調查機構及其他可信來源的 RSS、公開 API 與官方網頁。"),
                _step("02", "資料清理"),
                _p("系統移除網站導覽、廣告、重複文字及無效頁面，並檢查發布時間、正文完整性與"
                   "來源有效性。"),
                _p("只有具備足夠內容且能夠追溯來源的資料，才會進入後續處理。"),
                _step("03", "去重與事件整合"),
                _p("系統透過網址正規化與標題文字相似度，避免同一篇內容被重複處理。"),
                _p("若多個來源報導同一事件，系統會先辨識共同資訊與差異，再建立單一新聞事件。"),
                _step("04", "多模型整理"),
                _p("合格資料會交由多模型備援系統處理，主要採用 Anthropic Claude、"
                   "OpenAI GPT 與 Google Gemini 等主流模型系列。"),
                _p("模型負責："),
                _list("提取來源中的核心事實",
                      "整理事件時間與發展狀態",
                      "將外語資訊轉為繁體中文",
                      "產生標題與新聞摘要",
                      "為重要敘述標記支持來源"),
                _p("若主要模型發生技術問題，系統才會切換至備援模型。模型給出的保守判定不會被"
                   "視為失敗，也不會為了取得更積極的答案而反覆詢問其他模型。"),
                _step("05", "程式化驗證"),
                _p("模型回傳的內容必須通過程式檢查，包括："),
                _list("JSON 與資料結構驗證",
                      "日期與時間一致性",
                      "原文引文逐字比對",
                      "敘述與支持來源的對應關係",
                      "重複事件檢查",
                      "風險標記與發布資格判斷"),
                _p("只有符合發布條件的內容才會進入網站。"),
                _step("06", "發布與溯源"),
                _p("通過驗證的報導會發布至 GitHub Pages，並保留："),
                _list("原始來源名稱",
                      "原始文章或公告連結",
                      "來源發布時間",
                      "本站整理時間",
                      "自動化產製標示"),
                _p("原始來源永遠優先於 SKYTICAL 的整理內容。"),
            ]},
            {"heading": "模型如何參與報導", "blocks": [
                _p("SKYTICAL 使用語言模型作為資訊整理與文字生成工具，而不是將模型視為事實來源。"),
                _p("模型只能根據系統提供的來源資料工作，不得自行搜尋網路，也不得使用未出現在"
                   "來源中的背景知識補足內容。"),
                _p("例如，來源只寫明某架飛機抵達某座機場，模型不得自行推測其屬於："),
                _list("包機任務", "備降", "調機", "維修飛行", "貨運任務", "外交活動",
                      "特殊旅客運輸"),
                _p("除非來源資料明確支持該項描述。"),
                _p("報導中使用的「證實」、「已核准」、「已交付」、「已投入營運」等字詞，"
                   "也必須與原始來源所表達的確定程度一致。"),
                _p("Beta 例外：每日三次的「快報」頁部分條目由具搜尋能力的模型"
                   "輔助彙整，此為唯一允許模型檢索的功能，並有硬性限制——"
                   "引用連結僅能來自檢索實際回傳的來源、社群與影音平台不列入、"
                   "論壇來源必須搭配其他來源。相關條目在頁面上標示「AI 搜尋」，"
                   "快報標題亦標示 BETA；一般新聞文章完全不適用此例外。"),
            ]},
            {"heading": "使用的模型與供應商", "blocks": [
                _p("SKYTICAL 採用多模型架構，以降低單一模型或單一供應商故障造成的影響。"),
                _p("對外公開的主要模型系列與供應商包括："),
                _list("Claude（Anthropic）",
                      "GPT（OpenAI）",
                      "Gemini（Google）"),
                _p("不同模型均受到相同規則約束，也必須通過相同的引文與資料驗證。更換模型不會"
                   "降低發布標準。"),
                _p("實際模型版本、技術路由與備援順序可能依可用性、品質測試與服務條件調整。"
                   "本方法論頁面僅列出大眾熟悉的主要模型家族；無論內部如何切換，來源驗證規則"
                   "與發布標準都保持一致。"),
            ]},
            {"heading": "來源選擇", "blocks": [
                _p("SKYTICAL 優先採用第一手或具有明確編輯責任的來源，例如："),
                _list("民航主管機關",
                      "航空事故調查機構",
                      "國際航空組織",
                      "機場與航空公司正式公告",
                      "飛機製造商及發動機製造商",
                      "可信新聞機構",
                      "具明確授權條件的公開資料服務"),
                _p("社群媒體貼文、轉載內容或無法確認原始出處的資訊，不會單獨作為自動發布的"
                   "重要事實依據。"),
            ]},
            {"heading": "更新頻率", "blocks": [
                _p("主要新聞資料管線原則上每小時執行一次。"),
                _p("實際發布時間可能受到以下因素影響："),
                _list("原始來源更新時間",
                      "網站或 API 暫時無法存取",
                      "資料完整性檢查",
                      "多來源去重",
                      "模型服務可用性",
                      "高風險內容覆核"),
                _p("因此，排程啟動時間不等於每小時一定會產生新文章。沒有足夠且可驗證的新資料時，"
                   "系統不會為了填補版面而生成內容。"),
            ]},
            {"heading": "透明度與開放原始碼", "blocks": [
                _p("SKYTICAL 的核心程式碼公開於 GitHub，讀者可以檢視資料擷取、去重、模型呼叫、"
                   "驗證及發布流程。"),
                _pre(_REPO_TREE_ZH),
                _p("實際目錄可能隨系統持續開發而調整，GitHub Repository 中的版本為準。"),
                _p("為保護服務安全，API 金鑰、管理員憑證及其他機密資訊不會公開於原始碼或"
                   "網站前端。"),
            ]},
            {"heading": "更正與限制", "blocks": [
                _p("自動化系統能提高更新速度與處理範圍，但無法保證完全沒有錯誤。"),
                _p("可能影響結果的因素包括："),
                _list("原始來源本身發生更正",
                      "RSS 或公開 API 資料不完整",
                      "發布時間或時區標示不一致",
                      "語言模型對內容理解有誤",
                      "多來源對同一事件的描述不同",
                      "即時資料受到覆蓋率或更新延遲影響"),
                _p("發現問題時，SKYTICAL 可更新、撤回或標記相關內容。具有權威效力的資訊，"
                   "仍應以主管機關、航空公司、機場或其他原始發布單位為準。"),
            ]},
        ],
        "disc_title": "免責聲明",
        "disclaimer": "本站提供的是航空資訊整理服務，不構成飛安操作、法律、法規遵循或投資建議。",
    },
    "en": {
        "heading": "Content production & verification",
        "intro": [
            "SKYTICAL is an aviation information platform built around trusted sources, "
            "fast updates and full traceability.",
            "The system continuously tracks public information released by civil aviation "
            "authorities, international organizations, airlines and trusted news outlets, "
            "organizes events through an automated data pipeline, and then uses "
            "widely recognized language-model families such as Anthropic Claude, "
            "OpenAI GPT and Google Gemini "
            "to help produce the Traditional Chinese and English reports.",
            "Some official notices are compiled into Chinese and English using rule-based templates, with their content type and compilation method identified on the page.",
            "The models are not a news source and never invent information. Every article "
            "must be built on source material the system actually obtained, with the "
            "original references kept at the end so readers can verify directly.",
        ],
        "sections": [
            {"heading": "Our core principles", "blocks": [
                _sub("Sources before models"),
                _p("SKYTICAL reporting starts from trusted sources, not from a language model."),
                _p("The system first obtains official announcements, press releases, RSS "
                   "feeds, open APIs or trusted media reports, and only then hands the "
                   "collected material to a model. The model may use only the source "
                   "content given to it — no outside knowledge, no unsupported inference."),
                _sub("Every key fact is traceable"),
                _p("Core facts in a story must map back to the original material. The "
                   "system keeps the source URL, the publication time, and the original "
                   "wording that supports the key statements."),
                _p("Every article ends with a Sources box, so readers can open the "
                   "original announcement or report and check for themselves."),
                _sub("Automation is not unlimited generation"),
                _p("Content must pass format, source, date, quotation and risk checks "
                   "before it can enter the publishing flow."),
                _p("Content that is insufficient, conflicting or unverifiable is "
                   "rejected. Accident, flight-safety, legal and other high-risk stories "
                   "must pass the same, stricter source and evidence checks; passing "
                   "stories publish directly with their risk flags retained. The system "
                   "never forces out a story just to keep the update count up."),
            ]},
            {"heading": "Automated data pipeline", "blocks": [
                _step("01", "Source monitoring"),
                _p("GitHub Actions starts the pipeline on schedule, checking RSS feeds, "
                   "open APIs and official pages of the FAA, ICAO, IATA, airlines, "
                   "accident investigators and other trusted sources."),
                _step("02", "Cleaning"),
                _p("The system strips navigation, ads, duplicated text and dead pages, "
                   "and checks publication time, body completeness and source validity."),
                _p("Only material with enough substance and a traceable source moves on."),
                _step("03", "Dedup & event merging"),
                _p("URL normalization and title-text similarity keep the same piece from "
                   "being processed twice."),
                _p("When several sources cover one event, the system identifies what they "
                   "share and where they differ, then builds a single news event."),
                _step("04", "Multi-model compilation"),
                _p("Qualified material goes to a multi-model failover system built around "
                   "widely recognized model families including Anthropic Claude, "
                   "OpenAI GPT and Google Gemini."),
                _p("The models are responsible for:"),
                _list("Extracting the core facts from the sources",
                      "Organizing event timelines and development status",
                      "Rendering source information into Traditional Chinese and English",
                      "Producing the headline and summary",
                      "Tagging the supporting source for each key statement"),
                _p("The system switches to a backup model only when the primary has a "
                   "technical problem. A conservative call from a model is not treated as "
                   "a failure, and the system never re-asks other models to get a more "
                   "aggressive answer."),
                _step("05", "Programmatic validation"),
                _p("Everything a model returns must pass code-level checks, including:"),
                _list("JSON and data-structure validation",
                      "Date and time consistency",
                      "Verbatim quote matching against the source",
                      "Statement-to-source mapping",
                      "Duplicate-event checks",
                      "Risk flags and publish-eligibility rules"),
                _p("Only content that meets the publishing bar reaches the site."),
                _step("06", "Publishing & traceability"),
                _p("Validated stories are published to GitHub Pages, keeping:"),
                _list("The original source names",
                      "Links to the original articles or announcements",
                      "The source publication time",
                      "The time this site compiled the story",
                      "An automated-production label"),
                _p("The original sources always prevail over SKYTICAL's compilation."),
            ]},
            {"heading": "How models take part", "blocks": [
                _p("SKYTICAL uses language models as tools for organizing information and "
                   "generating text — never as a source of facts."),
                _p("Models work only from the source material the system provides. They "
                   "may not search the web, and may not fill gaps with background "
                   "knowledge that does not appear in the sources."),
                _p("For example, if a source only says an aircraft arrived at an airport, "
                   "the model may not speculate that the flight was:"),
                _list("A charter mission", "A diversion", "A repositioning flight",
                      "A maintenance flight", "A cargo mission", "A diplomatic movement",
                      "Special passenger transport"),
                _p("unless the sources explicitly support that description."),
                _p("Words like “confirmed”, “approved”, “delivered” or “entered service” "
                   "must match the level of certainty expressed by the original source."),
                _p("Beta exception: some entries on the thrice-daily "
                   "briefing pages are compiled with a search-capable "
                   "model - the only place model retrieval is allowed, "
                   "under hard limits: cited links must come from actually "
                   "retrieved results, social/video platforms are excluded, "
                   "and forum sources need a companion source. Such entries "
                   "are tagged \"AI search\" and the briefing carries a "
                   "BETA mark; regular articles are never covered by this "
                   "exception."),
            ]},
            {"heading": "Models and providers", "blocks": [
                _p("SKYTICAL runs a multi-model architecture to limit the impact of any "
                   "single model or vendor failing."),
                _p("The main model families and providers disclosed publicly are:"),
                _list("Claude (Anthropic)",
                      "GPT (OpenAI)",
                      "Gemini (Google)"),
                _p("Every model is bound by the same rules and must pass the same "
                   "quotation and data checks. Switching models never lowers the "
                   "publishing bar."),
                _p("Exact model versions, technical routing and fallback order may change "
                   "with availability, quality testing and service terms. The Methodology "
                   "lists only the major model families familiar to general readers; the "
                   "source-verification rules and publishing bar stay the same regardless "
                   "of internal routing."),
            ]},
            {"heading": "Source selection", "blocks": [
                _p("SKYTICAL prefers first-hand sources, or sources with clear editorial "
                   "accountability, such as:"),
                _list("Civil aviation authorities",
                      "Accident investigation agencies",
                      "International aviation organizations",
                      "Official airport and airline announcements",
                      "Airframe and engine manufacturers",
                      "Trusted news organizations",
                      "Open data services with clear licensing terms"),
                _p("Social media posts, reposts, or material whose original source cannot "
                   "be confirmed are never the sole basis for a key fact in an "
                   "automatically published story."),
            ]},
            {"heading": "Update cadence", "blocks": [
                _p("As a rule, the main news pipeline runs once every hour."),
                _p("Actual publication timing can be affected by:"),
                _list("When the original sources update",
                      "Temporary site or API outages",
                      "Data completeness checks",
                      "Cross-source deduplication",
                      "Model service availability",
                      "Human review of high-risk content"),
                _p("A scheduled run therefore does not guarantee a new article every "
                   "hour. When there is no sufficient, verifiable new material, the "
                   "system does not generate content to fill space."),
            ]},
            {"heading": "Transparency & open source", "blocks": [
                _p("SKYTICAL's core code is public on GitHub; readers can inspect the "
                   "fetching, deduplication, model calls, validation and publishing "
                   "flow."),
                _pre(_REPO_TREE_EN),
                _p("The actual layout may evolve as the system develops; the GitHub "
                   "repository is authoritative."),
                _p("To protect the service, API keys, administrative credentials and "
                   "other secrets are never published in the source code or the site "
                   "frontend."),
            ]},
            {"heading": "Corrections & limitations", "blocks": [
                _p("Automation increases speed and coverage, but cannot guarantee zero "
                   "errors."),
                _p("Factors that can affect the output include:"),
                _list("The original source issuing a correction",
                      "Incomplete RSS or open-API data",
                      "Inconsistent publication-time or timezone labeling",
                      "A language model misreading the content",
                      "Sources describing the same event differently",
                      "Coverage or update-latency limits in live data"),
                _p("When a problem is found, SKYTICAL may update, retract or flag the "
                   "content. For anything authoritative, defer to the regulator, "
                   "airline, airport or other original publisher."),
            ]},
        ],
        "disc_title": "Disclaimer",
        "disclaimer": "SKYTICAL is an aviation information compilation service. Nothing on "
                      "this site is flight-operations, legal, regulatory-compliance or "
                      "investment advice.",
    },
}

# (the design's 「　▪　」 ticker separator now lives in base.html/.ticker-sep)

# Footer source-tag order, exactly as in the design footer.
FOOTER_ORDER = ["faa", "icao", "iata", "ntsb", "easa", "eurocontrol",
                "reuters", "avherald", "flightaware", "caataiwan"]
FOOTER_SOURCES = [{"name": SOURCES[k]["name"], "url": SOURCES[k]["url"]}
                  for k in FOOTER_ORDER if k in SOURCES]

FAVICON = f"{BASE_PATH}/assets/skytical-mark.svg?v={ASSET_VERSION}"

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
NEWS_NS = "http://www.google.com/schemas/sitemap-news/0.9"
ATOM_NS = "http://www.w3.org/2005/Atom"
DCTERMS_NS = "http://purl.org/dc/terms/"
ET.register_namespace("", SITEMAP_NS)
ET.register_namespace("news", NEWS_NS)
ET.register_namespace("atom", ATOM_NS)
ET.register_namespace("dcterms", DCTERMS_NS)


# ── small helpers ────────────────────────────────────────────────────────────

def _bi(value, lang: str, fallback: str = "") -> str:
    """Resolve a bilingual field ({zh,en} dict or plain string)."""
    if isinstance(value, dict):
        other = "en" if lang == "zh" else "zh"
        v = value.get(lang) or value.get(other)
        return str(v) if v else fallback
    if value is None or value == "":
        return fallback
    return str(value)


def fmt_int(v) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return "—"
    return f"{int(v):,}" if float(v).is_integer() else f"{v:,}"


def fmt_pct(v) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return "—"
    return f"{v:g}%"


def clock_12(dt) -> str:
    """User-facing clock time without seconds or a leading zero."""
    return dt.strftime("%I:%M %p").lstrip("0")


def timestamp_12(value, empty: str) -> str:
    """Format a stored UTC timestamp for display without leaking seconds."""
    if not value:
        return empty
    try:
        stamp = parse_iso(str(value)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return empty
    return f"{stamp:%Y-%m-%d} {clock_12(stamp)}"


def ago(last_utc, now) -> str:
    """Relative 'ago' string vs build time: '12 min' / '3 hr' / '2 d' / '—'."""
    if not last_utc:
        return "—"
    try:
        dt = parse_iso(str(last_utc))
    except (ValueError, TypeError):
        return "—"
    mins = max(0, int((now - dt).total_seconds() // 60))
    if mins < 60:
        return f"{mins} min"
    if mins < 48 * 60:
        return f"{mins // 60} hr"
    return f"{mins // (24 * 60)} d"


def _safe_web_url(url: str) -> bool:
    """Only http(s) URLs may reach href/src attributes (feeds are untrusted)."""
    try:
        parsed = urlsplit(url)
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and parsed.port != 0 and "\\" not in url
                and not re.search(r"[\x00-\x20\x7f]", url))
    except ValueError:
        return False


def _public_direct_url(url: str) -> bool:
    """Only safe, direct original URLs may be shown as public sources."""
    value = str(url or "").strip()
    return bool(value) and _safe_web_url(value) and not is_google_news_url(value)


def _unlicensed_embed(image):
    if not isinstance(image, dict) or str(image.get("license") or "").strip():
        return False
    # Curation confirms relevance, not permission.
    if image.get("matched") in {
        "editorial:original-article-image", "editorial:source-article-media",
        "editorial:reviewed-commons", "editorial:manual-verified-commons",
    }:
        return True
    if image.get("matched") not in {"source:caption", "source:aerotime"}:
        return False
    publishers = {"simpleflying.com", "aerotime.aero", "aerospaceglobalnews.com"}
    provider = str(image.get("provider") or "").strip().casefold().removeprefix("www.")
    if provider in publishers | {"simple flying", "aerotime", "aerospace global news"}:
        return True
    try:
        host = (urlsplit(str(image.get("link") or "")).hostname or "").removeprefix("www.")
    except ValueError:
        return True
    return host in publishers


def normalize_image(raw_img, titles=()):
    """Article image -> {url, link, credit, license, provider, kind} or None.

    Accepts the images.py match dict or a plain URL string (legacy) with an
    exact-URL cached description. Uncaptioned photos use the brand fallback.
    Only http(s) URLs survive; a credited external embed keeps its
    attribution and backlink so CC/photographer terms are honored.
    """
    if isinstance(raw_img, str):
        raw_img = {"url": raw_img}
    if isinstance(raw_img, dict):
        url = str(raw_img.get("url") or "")
        if not url or not _safe_web_url(url):
            return None
        # Do not trigger a second image search. Suppress unlicensed publisher
        # embeds at rendering, including gallery and roundup candidates.
        if _unlicensed_embed(raw_img):
            return None
        cached = IMAGE_CAPTIONS.get(url) or {}
        if not isinstance(cached, dict):
            cached = {}
        subject = (clean_description(raw_img.get("subject"))
                   or clean_description(raw_img.get("description"))
                   or clean_description(cached.get("subject")))
        if not subject or subject.casefold() in {
                str(title).strip().casefold() for title in titles if title}:
            return None
        link = str(raw_img.get("link") or cached.get("link") or "")
        license_url = str(raw_img.get("licenseUrl") or "")
        kind = raw_img.get("kind") or "file_photo"
        # An exact publisher caption establishes the subject, not whether the
        # asset is a photograph. Keep stock accounting in the selection layer;
        # use conservative presentation labels for publisher artwork here.
        if kind == "file_photo" and (raw_img.get("sourceCaption") or cached.get("subject")):
            kind = "source_image"
            if re.search(r"illustration|render(?:ing)?|composite|concept|openai|chatgpt|示意|合成|概念",
                         " ".join((url, subject, str(raw_img.get("sourceCaption") or ""))), re.I):
                kind = "illustration"
        return {
            "url": url,
            "link": link if link and _safe_web_url(link) else None,
            "credit": str(raw_img.get("credit") or "") or None,
            "license": str(raw_img.get("license") or "") or None,
            "licenseUrl": license_url if license_url and _safe_web_url(license_url) else None,
            "provider": str(raw_img.get("provider") or cached.get("provider") or "") or None,
            "subject": subject,
            "subjectEn": clean_description(raw_img.get("subjectEn")),
            "roundupItemNumber": (raw_img.get("roundupItemNumber")
                                  if type(raw_img.get("roundupItemNumber")) is int else None),
            "selectionModel": (raw_img.get("selectionModel")
                               if raw_img.get("selectionModel") in {"gpt-6.1-terra", "gpt-6-luna"}
                               else None),
            "kind": (kind
                     if kind in ("source_image", "illustration", "airframe_photo",
                                                "file_photo",
                                                "event_photo")
                     else "file_photo"),
        }
    return None


def rel_path(lang: str, sub: str) -> str:
    sub = public_news_path(sub)
    return ("en/" + sub) if lang == "en" else sub


def page_url(lang: str, sub: str) -> str:
    """URL for a page; sub is '' or 'incidents/' or 'news/<id>/' …"""
    sub = public_news_path(sub)
    return f"{BASE_PATH}/{'en/' if lang == 'en' else ''}{sub}"


def absolute_page_url(lang: str, sub: str) -> str:
    return SITE_ORIGIN + page_url(lang, sub)


def iso_timestamp(dt) -> str:
    """Stable W3C timestamp for structured data and XML sitemaps."""
    return (dt.astimezone(timezone.utc).isoformat(timespec="seconds")
            .replace("+00:00", "Z"))


# ── data loading / preparation ───────────────────────────────────────────────

# Article-footer model credit: writer id -> short public model name.
PUBLIC_DEEPSEEK_MODEL = "DeepSeek V4.1 Flash"
PUBLIC_CODEX_CHATGPT_MODEL = "GPT 6.2 Sol"
_CODEX_CHATGPT_CREDIT = re.compile(r"(?:codex(?:\s*•\s*gpt-6)?|chatgpt)", re.I)


def _public_writer_model_name(value):
    clean = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(value))
    clean = re.sub(r"\s+", " ", clean).strip()
    normalized = re.sub(r"[^a-z0-9]+", "", clean.casefold())
    if _CODEX_CHATGPT_CREDIT.fullmatch(clean) or normalized in {"gpt62sol", "openaigpt62sol"}:
        return PUBLIC_CODEX_CHATGPT_MODEL
    if normalized in {"gpt6", "openaigpt6"}:
        return "GPT 6"
    if normalized in {"gpt6luna", "openaigpt6luna"}:
        return "GPT 6 Luna"
    if normalized in {"gpt61terra", "openaigpt61terra"}:
        return "GPT 6.1 Terra"
    if "deepseek" in normalized:
        return PUBLIC_DEEPSEEK_MODEL
    return clean[:80]


_WRITER_MODELS = (
    ("gpt-6-luna", "GPT 6 Luna"),
    ("gpt-6.2-sol", PUBLIC_CODEX_CHATGPT_MODEL),
    ("gpt-6.1-terra", "GPT 6.1 Terra"),
    ("gpt-6.1-sol", "GPT 6.1 Sol"),
    ("gpt-6-sol", "GPT 6 Sol"),
    ("gpt-6", "GPT 6"),
    ("gpt-5.6-sol", "GPT-5.6 Sol"),
    ("nemotron-3-ultra", "Nemotron 3 Ultra"),
    ("nemotron-3-super", "Nemotron 3 Super"),
    ("nemotron", "Nemotron"),
    ("deepseek", PUBLIC_DEEPSEEK_MODEL),
    ("gemini-3.6-flash", "Gemini 3.6 Flash"),
    ("gemini-3.5-flash", "Gemini 3.5 Flash"),
    ("gemini", "Gemini"),
    ("qwen3.5", "Qwen 3.5"),
    ("qwen", "Qwen"),
    ("glm-5.2", "GLM-5.2"),
    ("glm", "GLM"),
    ("mistral-medium-3.5", "Mistral Medium 3.5"),
    ("mistral", "Mistral"),
    ("claude-opus-5", "Claude Opus 5"),
    ("claude", "Claude"),
)


def writer_model(writer, writer_models=None):
    """Public model credit, including up to five owner-supplied labels."""
    if isinstance(writer_models, list):
        labels = []
        for value in writer_models[:5]:
            clean = _public_writer_model_name(value)
            if clean and clean not in labels:
                labels.append(clean)
        if labels:
            return "、".join(labels)
    if not isinstance(writer, str):
        return None
    if _CODEX_CHATGPT_CREDIT.fullmatch(writer.strip()):
        return PUBLIC_CODEX_CHATGPT_MODEL
    if ":" not in writer:
        return None
    provider, model_value = writer.split(":", 1)
    if provider == "manual":
        return _public_writer_model_name(model_value) or None
    model_id = model_value.lower()
    if _CODEX_CHATGPT_CREDIT.fullmatch(model_value.strip()):
        return PUBLIC_CODEX_CHATGPT_MODEL
    for needle, model in _WRITER_MODELS:
        if needle in model_id:
            return model
    configured_name = MODEL_DISPLAY_NAMES.get(writer)
    if configured_name:
        return configured_name.removeprefix("OpenRouter · ")
    return None


def prep_article(raw, *, originals=None):
    return _prep_normalized_article(normalize_article_record(raw), originals=originals)


def _prep_normalized_article(raw, *, originals=None):
    if raw is None:
        return None
    if raw.get("archived") is True:
        return None
    art_id = raw.get("id")
    if not isinstance(art_id, str) or not _ID_RE.match(art_id.strip()):
        return None
    art_id = art_id.strip()
    try:
        publication_dt = parse_iso(str(raw.get("publishedUtc"))).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None
    dt = publication_dt
    modified_dt = publication_dt
    if raw.get("updatedUtc"):
        try:
            modified_dt = max(publication_dt,
                              parse_iso(str(raw["updatedUtc"])))
        except (ValueError, TypeError):
            pass
    if raw.get("sortUtc"):
        try:
            candidate = parse_iso(str(raw["sortUtc"])).astimezone(timezone.utc)
            if candidate <= publication_dt:
                dt = candidate
        except (ValueError, TypeError):
            # Optional manual-placement metadata must not hide a valid article.
            dt = publication_dt
    zh = raw.get("zh") if isinstance(raw.get("zh"), dict) else {}
    en = raw.get("en") if isinstance(raw.get("en"), dict) else {}
    if not (zh.get("title") or en.get("title")):
        return None

    def side(own, other):
        body = own.get("body")
        if not isinstance(body, (list, str)) or not body:
            body = other.get("body")
        if isinstance(body, str):
            body = [body]
        if not isinstance(body, list):
            body = []
        return {
            "title": str(own.get("title") or other.get("title") or ""),
            "summary": str(own.get("summary") or other.get("summary") or ""),
            "body": [str(p) for p in body if str(p).strip()],
            "editorial_notes": own.get("editorialNotes", []) if isinstance(
                own.get("editorialNotes"), list) else [],
        }

    sources = []
    for s in raw.get("sources") or []:
        if isinstance(s, dict) and s.get("url"):
            url = public_site_url(str(s["url"]), SITE_ORIGIN, BASE_PATH)
            if (not _safe_web_url(url) or is_google_news_url(url)):
                # Google News is a discovery aggregator, not an original
                # source URL that should be exposed or credited publicly.
                continue
            try:
                host = urlsplit(url).netloc
            except ValueError:
                host = ""
            sources.append({"n": f"{len(sources) + 1}.",
                            "name": str(s.get("name") or host or url),
                            "url": url, "host": host})
    if not sources:
        # Hard site rule: every published article must credit >=1 source.
        return None

    cat = "column" if raw.get("cat") == "column" else story_category(raw.get("cat"), raw)
    raw_languages = raw.get("availableLanguages")
    available_languages = [
        lang for lang in ("zh", "en")
        if isinstance(raw_languages, list) and lang in raw_languages
    ]
    if not available_languages:
        available_languages = ["zh", "en"]
    entities = raw.get("entities") if isinstance(raw.get("entities"), dict) else {}
    raw_airlines = entities.get("airlines")
    airline_entities = []
    for value in raw_airlines[:20] if isinstance(raw_airlines, list) else []:
        clean = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(value))
        clean = re.sub(r"\s+", " ", clean).strip()[:80]
        if clean and normalize_search_text(clean) not in {
                normalize_search_text(existing) for existing in airline_entities}:
            airline_entities.append(clean)
    from image_selection import prepare_image, rejection_reason
    roundup_slots = roundup_image_slots(raw, originals=originals)
    gallery = article_image_gallery(raw, [raw.get("image"), *(raw.get("images") or [])])
    if gallery and not roundup_slots:
        image = gallery[0]
    else:
        # The gallery has already checked the cover. Only fall back to
        # the legacy single-image path if no gallery photo survived.
        if roundup_slots:
            image = next(({**slot["image"], "roundupItemNumber": slot.get("item_number", index + 1)}
                          for index, slot in enumerate(roundup_slots) if slot["image"]), None)
        else:
            selected_image = prepare_image(raw, raw.get("image"), IMAGE_CAPTIONS)
            if selected_image and rejection_reason(raw, selected_image, IMAGE_CAPTIONS):
                selected_image = None
            image = normalize_image(selected_image, titles=[
                (raw.get(lang) or {}).get("title") for lang in ("zh", "en")])
        if image:
            image["url"] = public_asset_url(image["url"], SITE_ORIGIN, BASE_PATH)
            if image.get("link"):
                image["link"] = public_site_url(image["link"], SITE_ORIGIN, BASE_PATH)
            if image.get("provider") == "SKYTICAL manual upload":
                image["provider"] = "SKYTICAL"
    # The visible timeline uses the editorial sort stamp. Article metadata
    # retains the actual first site publication and subsequent content update.
    display_dt = dt
    source_dt = None
    if raw.get("sourcePublishedUtc"):
        try:
            source_dt = parse_iso(str(raw["sourcePublishedUtc"])).astimezone(timezone.utc)
        except (ValueError, TypeError):
            pass
    tpe = display_dt.astimezone(TPE)
    publication_tpe = publication_dt.astimezone(TPE)
    modified_tpe = modified_dt.astimezone(TPE)
    late_ingest = bool(
        source_dt and publication_dt - source_dt >= timedelta(hours=24)
    )
    today_tpe = now_utc().astimezone(TPE).date()
    # Date-only source stamps (FAA/CAA give no clock time -> 00:00Z) must
    # not render as a precise-looking "08:00" TPE: show the date instead.
    source_meta_ts = None
    source_date_only = False
    if source_dt:
        source_tpe = source_dt.astimezone(TPE)
        source_date_only = raw.get("sourceDateOnly",
                                   source_dt.hour == source_dt.minute == source_dt.second == 0)
        source_meta_ts = (source_tpe.strftime("%Y-%m-%d")
                          if source_date_only else
                          f"{source_tpe:%Y-%m-%d} {clock_12(source_tpe)} UTC+8")
    news_date_only = raw.get("sortDateOnly", source_date_only and display_dt == source_dt)
    time_label = (clock_12(tpe) if tpe.date() == today_tpe and not news_date_only
                  else tpe.strftime("%m/%d"))
    meta_ts = (tpe.strftime("%Y-%m-%d") if news_date_only
               else f"{tpe:%Y-%m-%d} {clock_12(tpe)} UTC+8")
    return {
        "id": art_id,
        "dt": dt,
        "news_dt": display_dt,
        "news_iso": tpe.strftime("%Y-%m-%d") if news_date_only else iso_timestamp(display_dt),
        "news_date_only": news_date_only,
        "show_news_time": display_dt != publication_dt and display_dt != source_dt,
        "published_dt": publication_dt,
        "modified_dt": modified_dt,
        "published_iso": iso_timestamp(publication_dt),
        "modified_iso": iso_timestamp(modified_dt),
        "published_meta_ts": (
            f"{publication_tpe:%Y-%m-%d} {clock_12(publication_tpe)} UTC+8"),
        "modified_meta_ts": (
            f"{modified_tpe:%Y-%m-%d} {clock_12(modified_tpe)} UTC+8"),
        "late_ingest": late_ingest,
        "cat": cat,
        "author": str(raw.get("author") or "").strip() if cat == "column" else "",
        "tag_class": TAGCLS.get(cat, "tag-neutral"),
        "image": image,
        "images": gallery,
        "roundup_images": roundup_slots,
        "source": str(raw.get("primarySource") or (sources[0]["name"] if sources else "—")),
        "time": time_label,
        "meta_ts": meta_ts,
        "source_meta_ts": source_meta_ts,
        "zh": side(zh, en),
        "en": side(en, zh),
        "sources": sources,
        "airline_entities": airline_entities,
        "writer_model": writer_model(
            raw.get("writer"), raw.get("writerModels")) or roundup_writer_credit(raw),
        "available_languages": available_languages,
        "briefing_copy_digest": briefing_article_digest(raw),
        "editorial_override": raw.get("_editorial_override") is True,
        "incident_details": raw.get("incidentDetails"),
        "article_format": (
            raw.get("articleFormat")
            if raw.get("articleFormat") in ("brief", "roundup", "announcement")
            else "full"),
        "roundup_kind": raw.get("roundupKind"),
        "roundup_item_ids": [item.get("articleId") for item in raw.get("roundupItems", [])
                             if isinstance(item, dict) and item.get("articleId")],
    }


def collect_articles():
    arts = []
    redirects = {}
    archived_count = 0
    if ARTICLES_DIR.is_dir():
        from roundup_images import index_originals
        # Legacy roundups can reference later files. Index the unedited rows
        # in glob order, then publish in the usual sorted order with overrides.
        batches = {path: load_json(path, None) for path in ARTICLES_DIR.glob("*.json")}
        originals = index_originals(batches.values())
        for path in sorted(batches):
            data = batches.pop(path)
            rows = data.get("articles") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                print(f"build: {path.name}: no articles[] — skipped")
                continue
            for raw in rows:
                resolved = editorial_article(raw, DATA_DIR)
                if (isinstance(resolved, dict) and resolved.get("archived") is True
                        and resolved.get("redirectToArticleId")):
                    old = resolved.get("id")
                    if not isinstance(old, str) or not re.fullmatch(r"a-[a-zA-Z0-9_-]+", old):
                        raise ValueError("invalid archived article ID")
                    redirects[public_article_id(old)] = resolved["redirectToArticleId"]
                normalized = normalize_article_record(resolved)
                if normalized is not None:
                    normalized["_editorial_override"] = resolved is not raw
                art = _prep_normalized_article(normalized, originals=originals)
                if art is None:
                    if isinstance(normalized, dict) and normalized.get("archived") is True:
                        archived_count += 1
                    else:
                        print(f"build: {path.name}: bad article entry skipped")
                elif not is_transport_headline(normalized):
                    print(f"build: {path.name}: {art['id']}: non-transport headline skipped")
                else:
                    arts.append(art)
    if archived_count:
        print(f"build: archived articles skipped: {archived_count}")
    by_id = {}
    for a in arts:
        prev = by_id.get(a["id"])
        if prev is None or (a["modified_dt"], a["published_dt"]) > (
                prev["modified_dt"], prev["published_dt"]):
            by_id[a["id"]] = a
    public_ids = {}
    for internal_id in by_id:
        public_id = public_article_id(internal_id)
        if public_id in public_ids:
            raise ValueError(f"public article URL collision: {public_id}")
        public_ids[public_id] = internal_id
    for old, target in redirects.items():
        if old in public_ids or old in by_id or not isinstance(target, str) or target not in by_id:
            print(f"build: skipping unavailable archived article redirect: {old}")
            continue
        by_id[target].setdefault("redirect_from", []).append(old)
    return sorted(by_id.values(),
                  key=lambda a: (a["news_dt"], a["id"]), reverse=True)


@lru_cache(maxsize=1)
def daily_search_prompt_rows() -> tuple[tuple[str, str, str], ...]:
    """Return validated (article ID, zh, en) daily search suggestions."""
    payload = load_json(DATA_DIR / "search-prompts.json", {})
    prompts = payload.get("prompts") if isinstance(payload, dict) else None
    source_ids = (payload.get("sourceArticleIds")
                  if isinstance(payload, dict) else None)
    zh_prompts = prompts.get("zh") if isinstance(prompts, dict) else None
    en_prompts = prompts.get("en") if isinstance(prompts, dict) else None
    if not all(isinstance(values, list)
               for values in (source_ids, zh_prompts, en_prompts)):
        return ()
    if not 1 <= len(source_ids) <= 8 \
            or not len(source_ids) == len(zh_prompts) == len(en_prompts):
        return ()

    rows = []
    for article_id, zh_value, en_value in zip(source_ids, zh_prompts, en_prompts):
        article_id = re.sub(r"\s+", " ", str(article_id or "")).strip()
        zh = re.sub(r"\s+", " ", str(zh_value or "")).strip()
        en = re.sub(r"\s+", " ", str(en_value or "")).strip()
        if not article_id or any(
                not text or len(text) > 96 or re.search(r"[\x00-\x1f<>]", text)
                for text in (zh, en)):
            return ()
        rows.append((article_id, zh, en))
    if len({row[0] for row in rows}) != len(rows) \
            or len({row[1] for row in rows}) != len(rows) \
            or len({row[2] for row in rows}) != len(rows):
        return ()
    return tuple(rows)


@lru_cache(maxsize=1)
def search_prompt_alias_rows() -> tuple[tuple[str, str, str], ...]:
    """Return bounded historical prompt aliases plus the current daily set."""
    payload = load_json(DATA_DIR / "search-prompt-aliases.json", {})
    items = payload.get("items") if isinstance(payload, dict) else None
    rows = []
    if isinstance(payload, dict) and payload.get("version") == 1 \
            and isinstance(items, list) and len(items) <= 4096:
        for item in items:
            if not isinstance(item, dict):
                continue
            date_tpe = str(item.get("dateTpe") or "").strip()
            article_id = re.sub(
                r"\s+", " ", str(item.get("articleId") or "")).strip()
            zh = re.sub(r"\s+", " ", str(item.get("zh") or "")).strip()
            en = re.sub(r"\s+", " ", str(item.get("en") or "")).strip()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_tpe) \
                    or not article_id or len(article_id) > 256 or any(
                    not text or len(text) > 96
                    or re.search(r"[\x00-\x1f<>]", text)
                    for text in (zh, en)):
                continue
            rows.append((article_id, zh, en))

    rows.extend(daily_search_prompt_rows())
    unique = {}
    for row in rows:
        unique.setdefault(row, row)
    return tuple(unique.values())


@lru_cache(maxsize=2)
def header_search_placeholders(lang: str) -> tuple[str, ...]:
    """Offer daily questions and examples of the search box's query formats."""
    prompt_index = 1 if lang == "zh" else 2
    questions = (
        row[prompt_index] for row in daily_search_prompt_rows()
        if is_search_question(row[1], "zh") and is_search_question(row[2], "en")
    )
    return (*questions, *L[lang]["headerSearchHintQueries"])


def header_search_headline_hints(articles, lang: str) -> dict[str, str]:
    """Pair a readable headline example with its exact indexed title."""
    hints = {}
    reserved = {compact_text(prompt) for prompt in header_search_placeholders(lang)}
    limit = 26 if lang == "zh" else 58
    breaks = r"[：；。]|\s+(?=[\u3400-\u9fff])" if lang == "zh" else r": | [–—] "
    for article in articles:
        if lang not in article["available_languages"] or article["article_format"] == "roundup":
            continue
        title = article[lang]["title"]
        example = re.sub(r"\s+", " ", title).strip().rstrip("。")
        if len(example) > limit:
            end = max((match.start() for match in re.finditer(breaks, example)
                       if match.start() <= limit), default=0)
            example = example[:end].rstrip()
        if not 8 <= len(example) <= limit:
            continue
        hint = compact_text(example)
        if hint in reserved:
            continue
        hints.setdefault(hint, title)
        if len(hints) == 12:
            break
    return hints


def notification_summary(value: str, lang: str, title: str = "") -> str:
    """Use a sentence-safe, concise excerpt of the editorial summary."""
    from summary_guard import concise_preview
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    # Do not replace a long summary with its headline, or cut names, numbers
    # and factual clauses to fit a character/word budget.
    def comparable(value):
        return re.sub(r"\s+", "", str(value or "")).rstrip("。.!！?？").casefold()
    if not text or comparable(text) == comparable(title):
        return ""
    preview = concise_preview(text, lang)
    return preview if comparable(preview) != comparable(title) else ""


_ENGLISH_LABELS = load_json(
    Path(__file__).resolve().parent.parent / "config" / "english_labels.json", {})


def localized_label(value, lang: str):
    if lang != "en" or not isinstance(value, str):
        return value
    if value in _ENGLISH_LABELS:
        return _ENGLISH_LABELS[value]
    match = re.fullmatch(r"註冊號\s+([A-Z0-9-]+)", value)
    return f"Registration {match[1]}" if match else value


def article_image_gallery(raw, candidates):
    from image_galleries import verified
    result = []
    # A disallowed event photo must not displace a usable licensed file photo.
    eligible = [candidate for candidate in candidates if not _unlicensed_embed(candidate)]
    for candidate in verified(raw, eligible, IMAGE_CAPTIONS):
        photo = normalize_image(candidate, titles=[
            (raw.get(lang) or {}).get("title") for lang in ("zh", "en")])
        if photo:
            photo["url"] = public_asset_url(photo["url"], SITE_ORIGIN, BASE_PATH)
            if photo.get("link"):
                photo["link"] = public_site_url(photo["link"], SITE_ORIGIN, BASE_PATH)
            if photo.get("provider") == "SKYTICAL manual upload":
                photo["provider"] = "SKYTICAL"
            result.append(photo)
    return result


def roundup_image_slots(raw, *, originals=None):
    from roundup_images import is_industry, item_images
    from image_selection import prepare_image, rejection_reason
    if not is_industry(raw):
        return []
    result = []
    for index, slot in enumerate(item_images(raw, originals=originals)):
        ctx = slot["context"]
        photo = prepare_image(ctx, slot["image"], IMAGE_CAPTIONS)
        if photo and rejection_reason(ctx, photo, IMAGE_CAPTIONS):
            photo = None
        photo = normalize_image(photo)
        if photo:
            photo["url"] = public_asset_url(photo["url"], SITE_ORIGIN, BASE_PATH)
            if photo.get("link"):
                photo["link"] = public_site_url(photo["link"], SITE_ORIGIN, BASE_PATH)
        gallery = article_image_gallery(ctx, [slot["image"], *(slot["item"].get("images") or [])])
        for picture in gallery or [photo]:
            result.append({"image": picture, "item_number": index + 1,
                           "zh": (ctx.get("zh") or {}).get("title", ""),
                           "en": (ctx.get("en") or {}).get("title", "")})
    return result


def localized_image(image, lang: str):
    if not isinstance(image, dict):
        return None
    if lang != "en":
        return image
    return {**image, **{key: (image.get("subjectEn") if key == "subject" and image.get("subjectEn")
                             else localized_label(image.get(key), lang))
                       for key in ("subject", "credit", "provider")}}


def roundup_writer_credit(raw):
    """Credit the actual original writers, using the existing public-name mapper."""
    if raw.get("roundupKind") != "industry":
        return None
    labels = []
    for record in raw.get("roundupWriters") or []:
        if not isinstance(record, dict):
            continue
        credit = writer_model(record.get("writer"), record.get("writerModels"))
        for label in (credit or "").split("、"):
            if label and label not in labels:
                labels.append(label)
    return "、".join(labels) or None


def roundup_body_sections(body):
    """Turn stored numbered items into semantic headings without parsing HTML."""
    sections = []
    for paragraph in body:
        text = re.sub(r"\s*[（(](?:來源[：:]|Source:)[^()（）\n]{1,240}[）)]\s*$",
                      "", str(paragraph)).strip()
        match = re.match(r"^\d+\.\s*([^\n]+)\n(.+)$", text, re.S)
        sections.append({"heading": match.group(1).strip() if match else None,
                         "item_number": int(re.match(r"^\d+", text)[0]) if match else None,
                         "paragraphs": [p.strip() for p in re.split(r"\n\s*\n", match.group(2) if match else text)
                                        if p.strip()]})
    return sections


def image_model_label(photo):
    return {"gpt-6.1-terra": "Image Powered By GPT 6.1 BETA",
            "gpt-6-luna": "Image Powered By GPT 6 Luna BETA"}.get(
                (photo or {}).get("selectionModel"), "")


def commons_srcset(url):
    """Use Commons raster thumbnails only for standard, unmodified file paths."""
    match = re.fullmatch(
        r"https://upload\.wikimedia\.org/wikipedia/commons/(?:thumb/)?"
        r"([0-9a-f]/[0-9a-f]{2}/)([^/?#,\s]+\.(?:jpe?g|png))(?:/\d+px-\2)?", url, re.I)
    if not match:
        return ""
    folder, name = match.groups()
    prefix = f"https://upload.wikimedia.org/wikipedia/commons/thumb/{folder}{name}/"
    return ", ".join(f"{prefix}{width}px-{name} {width}w" for width in (500, 960, 1280))


def art_view(a, lang: str):
    v = dict(a[lang])
    v["display_summary"] = notification_summary(
        v.get("summary"), lang, v.get("title"))
    v["body_sections"] = (roundup_body_sections(v.get("body") or [])
                          if a.get("roundup_kind") == "industry" else [])
    v["roundup_kind"] = a.get("roundup_kind")
    v["roundup_slides"] = []
    numbered_items = {s["item_number"] for s in v["body_sections"] if s["heading"]}
    for index, slot in enumerate(a.get("roundup_images") or []):
        number = slot.get("item_number", index + 1)
        photo = localized_image(slot["image"], lang)
        caption = _hero_image_caption(photo, lang)
        if photo:
            kinds = {
                "file_photo": ("資料照片，非本次事件現場", "File photo; not the current event"),
                "airframe_photo": ("資料照片，非本次事件現場", "File photo; not the current event"),
                "source_image": ("來源配圖，非本次事件現場照片", "Source image; not the current event"),
                "illustration": ("示意／合成圖，非實景照片", "Illustration / composite; not a documentary photo"),
            }
            if photo.get("kind") in kinds:
                caption += " · " + kinds[photo["kind"]][0 if lang == "zh" else 1]
        if photo and photo.get("selectionModel") in {"gpt-6.1-terra", "gpt-6-luna"}:
            caption += " · " + image_model_label(photo)
        if photo:
            caption += (" · 僅對應本則短訊，非整期事件現場" if lang == "zh"
                        else " · Illustrates this item only, not all events")
        v["roundup_slides"].append({
            "title": slot.get(lang) or slot.get("zh") or slot.get("en") or "",
            "url": f"#roundup-item-{number}" if number in numbered_items else "#article-body",
            "image": photo,
            "image_alt": photo["subject"] if photo else "SKYTICAL",
            "image_caption": caption,
            "kicker": (f"第 {index + 1}／{len(a['roundup_images'])} 則短訊" if lang == "zh"
                       else f"Brief {index + 1} of {len(a['roundup_images'])}"),
        })
    v["image_slides"] = []
    if not v["roundup_slides"] and len(a.get("images") or []) > 1:
        for index, image in enumerate(a["images"]):
            photo = localized_image(image, lang)
            caption = _hero_image_caption(photo, lang)
            kind_labels = {
                "file_photo": ("資料照片，非本次事件現場", "File photo; not the current event"),
                "airframe_photo": ("資料照片，非本次事件現場", "File photo; not the current event"),
                "source_image": ("來源配圖，非本次事件現場照片", "Source image; not a photo of the current event"),
                "illustration": ("示意／合成圖，非實景照片", "Illustration / composite; not a documentary photo"),
            }
            if photo.get("kind") in {"file_photo", "airframe_photo", "source_image"}:
                caption += (" · 資料／來源配圖，非本次事件現場" if lang == "zh"
                            else " · File/source image; not the current event")
            elif photo.get("kind") == "illustration":
                caption += (" · 示意／合成圖，非實景照片" if lang == "zh"
                            else " · Illustration / composite; not a documentary photo")
            if photo.get("selectionModel") in {"gpt-6.1-terra", "gpt-6-luna"}:
                caption += " · " + image_model_label(photo)
            v["image_slides"].append({
                "title": photo["subject"], "url": "#article-body", "image": photo,
                "image_alt": photo["subject"], "image_caption": caption,
                "kind_label": kind_labels.get(photo.get("kind"), ("", ""))[0 if lang == "zh" else 1],
                "model_label": image_model_label(photo),
            })
    v.update(
        id=a["id"], cat=a["cat"], tag_class=a["tag_class"], author=a.get("author", ""),
        image=localized_image(a["image"], lang),
        cat_label=_bi(CATS.get(a["cat"]), lang, a["cat"]),
        source=localized_label(a["source"], lang), time=a["time"], meta_ts=a["meta_ts"],
        source_meta_ts=a["source_meta_ts"],
        sources=[{**source, "name": localized_label(source["name"], lang)}
                 for source in a["sources"]],
        url=page_url(lang, f"news/{a['id']}/"),
        writer_model=a["writer_model"],
        article_format=a["article_format"],
        news_iso=a["news_iso"],
        show_news_time=a["show_news_time"],
        published_iso=a["published_iso"],
        modified_iso=a["modified_iso"],
        published_meta_ts=a["published_meta_ts"],
        modified_meta_ts=a["modified_meta_ts"],
        late_ingest=a["late_ingest"],
        external=False,
    )
    return v



HERO_ROTATION_SECONDS = 2.5
_HERO_PIN_MAX_AGE = timedelta(hours=16)
_HERO_FOCUS_FRESH_AGE = timedelta(hours=24)
_HERO_FOCUS_FALLBACK_AGE = timedelta(days=7)
_HERO_FOCUS_LIMIT = 5
_HERO_CAROUSEL_LIMIT = 8
_HERO_EDITORIAL_PIN_MAX_AGE = timedelta(hours=48)
_HERO_EDITORIAL_PIN_LIMIT = 1
_HERO_WEATHER_RE = re.compile(
    r"(?:颱風|台風|熱帶(?:性)?(?:低氣壓|風暴)|豪大雨|豪雨|暴雨|大雨|"
    r"強降雨|雷雨|強風|暴風|寒流|寒害|大雪|降雪|冰雹|濃霧|大霧|"
    r"低能見度|沙塵暴|洪水|淹水|地震|海嘯|氣象|"
    r"typhoon|tropical storm|tropical depression|hurricane|heavy rain|"
    r"rainstorm|thunderstorm|strong winds?|gale|fog|low visibility|"
    r"snow|hail|flood|earthquake|tsunami|weather)",
    re.IGNORECASE,
)
_HERO_NATIONAL_AIRLINE_RE = re.compile(
    r"(?:國籍航空|臺灣航空|台灣航空|華航|中華航空|長榮航空|星宇航空|"
    r"台灣虎航|臺灣虎航|立榮航空|華信航空|Taiwan(?:ese)? carriers?|"
    r"China Airlines|EVA Air|STARLUX|Tigerair Taiwan|UNI Air|"
    r"Mandarin Airlines)",
    re.IGNORECASE,
)
_HERO_FLIGHT_CHANGE_RE = re.compile(
    r"(?:航班|班機|航線|飛航|取消|停飛|延後|延誤|調整|異動|加班機|"
    r"疏運|改期|轉降|停駛|flight|flights|air service|schedule|"
    r"cancel|suspend|delay|divert|rerout|extra flight|relief flight)",
    re.IGNORECASE,
)
_HERO_TAIWAN_CARRIER_RE = re.compile(
    r"(?:國籍航空|臺灣航空|台灣航空|華航|中華航空|長榮航空|星宇航空|"
    r"台灣虎航|臺灣虎航|立榮航空|華信航空|China Airlines|EVA Air|"
    r"STARLUX|Tigerair Taiwan|UNI Air|Mandarin Airlines)",
    re.IGNORECASE,
)
_HERO_TAIWAN_PLACE_RE = re.compile(
    r"(?:臺灣|台灣|臺北|台北|桃園|松山|高雄|臺中|台中|花蓮|澎湖|金門|"
    r"馬祖|交通部民用航空局|國家運輸安全調查委員會|運安會|"
    r"Taiwan CAA|TTSB|Taiwan|Taipei|Taoyuan|Songshan|"
    # TSA is deliberately omitted: it commonly means the US Transportation
    # Security Administration, not Taipei Songshan Airport.
    r"Kaohsiung|Taichung|\b(?:TPE|KHH|RMQ)\b)",
    re.IGNORECASE,
)
_HERO_CATHAY_RE = re.compile(
    r"(?:國泰航空|香港快運|Cathay Pacific|HK Express)", re.IGNORECASE)
_HERO_MATERIAL_RE = re.compile(
    r"(?:航班|班機|航線|機場|空域|旅客|營運|機隊|飛安|事故|事件|"
    r"取消|停飛|延誤|轉降|新航點|訂單|交付|flight|route|airport|"
    r"airspace|passenger|operation|fleet|safety|incident|cancel|delay|"
    r"divert|destination|order|delivery)",
    re.IGNORECASE,
)
_HERO_LOW_VALUE_RE = re.compile(
    r"(?:餐點|菜單|貴賓室|彩繪|塗裝|代言|名人|公益|捐贈|里程活動|哩程活動|"
    r"meal|menu|lounge|livery|celebrity|charity|donat|mileage promotion)",
    re.IGNORECASE,
)
_HERO_ACTIVE_MOVEMENT_RE = re.compile(
    r"(?:飛抵|抵達|降落|到場|執飛|起飛|飛往|arrival|arrive|land(?:ed|ing)?|"
    r"operate(?:d|s|ing)?\s+(?:flight|service)|depart(?:ed|ure)?|bound for)",
    re.IGNORECASE,
)
_HERO_TIME_SENSITIVE_RE = re.compile(
    r"(?:颱風|台風|豪雨|暴雨|強風|濃霧|地震|海嘯|航班異動|取消|停飛|"
    r"延誤|機場關閉|typhoon|storm|heavy rain|strong wind|fog|earthquake|"
    r"tsunami|cancel|suspend|delay|airport closure)",
    re.IGNORECASE,
)


def news_time(article):
    return article.get("news_dt", article.get("published_dt"))


def is_weather_airline_flight_story(article, now=None) -> bool:
    """Return True for fresh weather-driven national-airline changes.

    Only headline-level fields participate, so a secondary weather mention in
    a long article body cannot unexpectedly take over the homepage hero.
    """
    if not isinstance(article, dict):
        return False
    published = news_time(article)
    if published is None:
        return False
    now = now or now_utc()
    try:
        age = now - published
    except TypeError:
        return False
    if age < timedelta(0) or age > _HERO_PIN_MAX_AGE:
        return False

    values = [article.get("source"), article.get("primarySource")]
    for lang in ("zh", "en"):
        side = article.get(lang)
        if isinstance(side, dict):
            values.extend(side.get(key) for key in ("title", "summary"))
    text = " ".join(str(value or "") for value in values)
    return bool(
        _HERO_WEATHER_RE.search(text)
        and _HERO_NATIONAL_AIRLINE_RE.search(text)
        and _HERO_FLIGHT_CHANGE_RE.search(text)
    )


def _hero_focus_text(article) -> str:
    values = [article.get("source"), article.get("primarySource")]
    for lang in ("zh", "en"):
        side = article.get(lang)
        if isinstance(side, dict):
            values.extend(side.get(key) for key in ("title", "summary"))
    return " ".join(str(value or "") for value in values)


def taiwan_focus_score(article, now=None) -> int:
    """Score a recent story for the Taiwan-reader homepage carousel.

    Only headline, summary and source fields participate.  This keeps a
    passing body mention from promoting an otherwise unrelated story.
    """
    if not isinstance(article, dict) or news_time(article) is None:
        return 0
    now = now or now_utc()
    try:
        age = now - news_time(article)
    except TypeError:
        return 0
    if age < timedelta(0) or age > _HERO_FOCUS_FALLBACK_AGE:
        return 0

    text = _hero_focus_text(article)
    score = 0
    if _HERO_TAIWAN_CARRIER_RE.search(text):
        score = 100
    elif _HERO_TAIWAN_PLACE_RE.search(text):
        score = 95
    elif _HERO_CATHAY_RE.search(text) and _HERO_MATERIAL_RE.search(text):
        score = 70
    if not score:
        return 0
    if _HERO_MATERIAL_RE.search(text):
        score += 10
    if is_weather_airline_flight_story(article, now):
        score += 20
    if _HERO_LOW_VALUE_RE.search(text):
        # Promotional/livery stories are normally de-emphasized, but a fresh
        # aircraft movement that is actually arriving in or operating to
        # Taiwan is still useful real-time homepage material.
        if (_HERO_TAIWAN_PLACE_RE.search(text)
                and _HERO_MATERIAL_RE.search(text)
                and _HERO_ACTIVE_MOVEMENT_RE.search(text)):
            score -= 30
        else:
            score -= 50
    return score if score >= 60 else 0


def taiwan_sidebar_articles(articles, now=None):
    """Latest five direct Taiwan stories from the past week, without fallbacks.

    Reuse headline-level Taiwan signals; avoid body-only mentions and the
    carousel's broader Cathay fallback in this explicitly local news rail.
    """
    now = now or now_utc()
    recent = []
    for article in articles:
        published = news_time(article)
        if (published is None
                or not timedelta(0) <= now - published <= timedelta(days=7)):
            continue
        text = _hero_focus_text(article)
        if (_HERO_TAIWAN_CARRIER_RE.search(text)
                or _HERO_TAIWAN_PLACE_RE.search(text)):
            recent.append(article)
    recent.sort(key=news_time, reverse=True)
    return recent[:5]


def taiwan_focus_articles(articles, now=None, limit=_HERO_FOCUS_LIMIT):
    """Return fresh Taiwan-focus stories, or one safe recent fallback."""
    now = now or now_utc()
    scored = []
    for article in articles:
        score = taiwan_focus_score(article, now)
        if not score:
            continue
        age = now - news_time(article)
        scored.append((score, news_time(article), age, article))
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    fresh = [row[3] for row in scored if row[2] <= _HERO_FOCUS_FRESH_AGE]
    if fresh:
        selected = fresh[:limit]
        # With only one fresh match, add one still-current background story so
        # the carousel remains useful without filling it with stale alerts.
        if len(selected) == 1 and limit > 1:
            older = [
                row[3] for row in scored
                if row[2] > _HERO_FOCUS_FRESH_AGE
                and not _HERO_TIME_SENSITIVE_RE.search(
                    _hero_focus_text(row[3]))
            ]
            selected.extend(older[:1])
        return selected
    fallback = [
        row[3] for row in scored
        if not _HERO_TIME_SENSITIVE_RE.search(_hero_focus_text(row[3]))
    ]
    return fallback[:1]


def major_operational_articles(articles, now=None):
    """Published system-wide events stay pinned for 48h, never by edit time."""
    now = now or now_utc()
    selected = []
    for article in articles:
        published = news_time(article)
        if published is None or not is_major_operational_event(article):
            continue
        try:
            current = timedelta(0) <= now - published <= _HERO_EDITORIAL_PIN_MAX_AGE
        except TypeError:
            continue
        if current:
            selected.append(article)
    return sorted(selected, key=news_time, reverse=True)


def headline_carousel_articles(articles, now=None, limit=_HERO_CAROUSEL_LIMIT,
                              pinned_ids=None):
    """Honor a column pin, then prioritize major disruptions and regional news."""
    if limit <= 0:
        return []
    now = now or now_utc()
    if pinned_ids is None:
        pinned_ids = load_json(CONFIG_DIR / "headline_pins.json", [])
    if not isinstance(pinned_ids, list):
        pinned_ids = []
    by_id = {article["id"]: article for article in articles}
    major = major_operational_articles(articles, now)
    major_ids = {article["id"] for article in major}
    pins = []
    for article_id in pinned_ids:
        if (not isinstance(article_id, str) or article_id not in by_id
                or article_id in major_ids):
            continue
        article = by_id[article_id]
        published = (article.get("published_dt") if article.get("cat") == "column"
                     else news_time(article))
        if published is None:
            continue
        try:
            age = now - published
        except TypeError:
            continue
        if not timedelta(0) <= age <= _HERO_EDITORIAL_PIN_MAX_AGE:
            continue
        if article not in pins:
            pins.append(article)
        if len(pins) >= _HERO_EDITORIAL_PIN_LIMIT:
            break
    if pins and pins[0].get("cat") == "column":
        selected = (pins + major)[:limit]
    else:
        selected = (major + pins)[:limit]
    selected_ids = {article["id"] for article in selected}
    if len(selected) >= limit:
        return selected
    focus = taiwan_focus_articles(articles, now, limit=1)
    for article in focus:
        if article["id"] not in selected_ids:
            selected.append(article)
            selected_ids.add(article["id"])
        if len(selected) >= limit:
            return selected

    # Give the newest short-news edition one visible slot after Taiwan news.
    # Older editions must not fill all the remaining global-news positions.
    roundups = [article for article in articles
                if article.get("roundup_kind") == "industry"
                and article.get("article_format") == "roundup"
                and article.get("published_dt") is not None
                and timedelta(0) <= now - article["published_dt"] <= timedelta(hours=48)]
    roundups.sort(key=lambda article: article["published_dt"], reverse=True)
    if (roundups and roundups[0]["id"] not in selected_ids
            and not any(a.get("roundup_kind") == "industry" for a in selected)):
        selected.append(roundups[0])
        selected_ids.add(roundups[0]["id"])
        if len(selected) >= limit:
            return selected

    def is_taiwan_related(article):
        text = _hero_focus_text(article)
        return bool(
            _HERO_TAIWAN_CARRIER_RE.search(text)
            or _HERO_TAIWAN_PLACE_RE.search(text)
            or _HERO_CATHAY_RE.search(text)
        )

    # The article list is already newest-first.  Fill the remaining positions
    # with global stories before considering more Taiwan-related stories.
    covered_ids = {article_id for a in articles if a.get("roundup_kind") == "industry"
                   for article_id in a.get("roundup_item_ids", [])}
    for prefer_global in (True, False):
        for article in articles:
            if article["id"] in selected_ids or article["id"] in covered_ids:
                continue
            if article.get("roundup_kind") == "industry":
                continue
            if prefer_global == is_taiwan_related(article):
                continue
            selected.append(article)
            selected_ids.add(article["id"])
            if len(selected) >= limit:
                return selected
    return selected


def _hero_image_caption(image, lang: str) -> str:
    if not isinstance(image, dict):
        return (
            "暫無可驗證的事件或資料照片，先顯示 SKYTICAL 預設圖片。"
            if lang == "zh"
            else "No verified event or file photo is available yet; "
                 "showing the SKYTICAL default image."
        )
    image = localized_image(image, lang)
    parts = []
    if image.get("roundupItemNumber"):
        number = image["roundupItemNumber"]
        parts.append(f"本期第 {number} 則配圖" if lang == "zh" else f"Image for brief {number}")
    if image.get("subject"):
        parts.append(str(image["subject"]))
    if image.get("credit"):
        parts.append(f"© {image['credit']}")
    if image.get("license"):
        parts.append(str(image["license"]))
    if image.get("provider"):
        parts.append(str(image["provider"]))
    return " · ".join(parts)


def hero_rotation_view(view, lang: str) -> dict:
    """Return the small JSON-safe payload used by the focus carousel."""
    image = view.get("image") if isinstance(view.get("image"), dict) else None
    category = str(view.get("cat_label") or "")
    date = str(view.get("hero_date") or "")
    headline_label = (
        f"{category}-{L[lang]['topStory']}．{date}" if lang == "zh" else
        f"{category} — {L[lang]['topStory']} · {date}"
    )
    return {
        "id": view.get("id"),
        "url": view.get("url"),
        "external": bool(view.get("external")),
        "title": view.get("title") or "",
        "summary": view.get("display_summary") or "",
        "kicker": headline_label,
        "image": image,
        "image_alt": (
            str(image.get("subject") or "SKYTICAL")
            if image else "SKYTICAL"
        ),
        "image_caption": _hero_image_caption(image, lang),
    }


def normalize_search_text(value) -> str:
    """Normalize human-entered/search-index text without losing CJK words."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).strip()


def topic_articles(articles, slug: str):
    """Return articles belonging to a durable editorial topic hub."""
    topic = TOPICS[slug]
    cats = topic.get("cats")
    if cats:
        return [article for article in articles if article["cat"] in cats]

    terms = topic.get("terms") or ()
    matched = []
    for article in articles:
        text = " ".join([
            article["zh"]["title"], article["zh"]["summary"],
            *article["zh"]["body"], article["en"]["title"],
            article["en"]["summary"], *article["en"]["body"],
        ]).casefold()
        for term in terms:
            needle = term.casefold()
            if re.fullmatch(r"[a-z0-9 ]+", needle):
                if re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])",
                             text):
                    matched.append(article)
                    break
            elif needle in text:
                matched.append(article)
                break
    return matched


def load_search_alias_groups() -> list[tuple[str, ...]]:
    """Load bounded, duplicate-free alias groups used to expand the index."""
    path = Path(__file__).resolve().parent.parent / "config" / "search_aliases.json"
    raw = load_json(path, {})
    groups = []
    for row in (raw.get("groups") if isinstance(raw, dict) else []) or []:
        aliases = row.get("aliases") if isinstance(row, dict) else None
        if not isinstance(aliases, list):
            continue
        clean = []
        seen = set()
        for value in aliases[:20]:
            alias = re.sub(r"\s+", " ", str(value)).strip()[:80]
            norm = normalize_search_text(alias)
            if alias and norm and norm not in seen:
                clean.append(alias)
                seen.add(norm)
        if len(clean) >= 2:
            groups.append(tuple(clean))
    return groups[:200]


@lru_cache(maxsize=1)
def load_airline_search_catalog() -> dict:
    """Load verified airline identities for structured IATA/ICAO search.

    Codes are never treated as full-text aliases.  They resolve to one
    canonical ICAO key, while article membership is inferred only from
    source-grounded airline entities or complete reviewed airline names.
    Duplicate codes and ambiguous names fail closed.
    """
    raw = load_json(CONFIG_DIR / "airline_icao_codes.json", {})
    rows = raw.get("airlines") if isinstance(raw, dict) else None
    identities = {}
    alias_groups = load_search_alias_groups()
    for row in rows[:500] if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("active") is not True:
            continue
        icao = str(row.get("icao_code") or "").strip().upper()
        iata = str(row.get("iata_code") or "").strip().upper()
        zh = re.sub(r"\s+", " ", str(
            row.get("airline_name_zh_tw") or "")).strip()[:80]
        en = re.sub(r"\s+", " ", str(
            row.get("airline_name_en") or "")).strip()[:80]
        if not re.fullmatch(r"[A-Z]{3}", icao) \
                or (iata and not re.fullmatch(r"[A-Z0-9]{2}", iata)) \
                or not zh or not en or icao in identities:
            continue

        aliases = [zh, en]
        configured = row.get("search_aliases")
        if isinstance(configured, list):
            aliases.extend(str(value) for value in configured[:20])
        official = {normalize_search_text(zh), normalize_search_text(en)}
        for group in alias_groups:
            if official & {normalize_search_text(value) for value in group}:
                aliases.extend(group)

        clean_aliases, seen = [], set()
        for value in aliases:
            alias = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(value))
            alias = re.sub(r"\s+", " ", alias).strip()[:80]
            normalized = normalize_search_text(alias)
            # Never infer article membership from a short Latin token such as
            # "IT" or "ANA".  Codes are resolved separately, and structured
            # article entities may still match an exact short brand safely.
            unsafe_short_latin = re.fullmatch(r"[a-z0-9]{1,3}", normalized)
            if alias and normalized and not unsafe_short_latin \
                    and normalized not in seen:
                seen.add(normalized)
                clean_aliases.append(alias)
        identities[icao] = {
            "iata": iata,
            "icao": icao,
            "zh": zh,
            "en": en,
            "aliases": tuple(clean_aliases),
        }

    def unique_map(field: str) -> dict[str, str]:
        owners = {}
        for key, identity in identities.items():
            owners.setdefault(identity[field], []).append(key)
        return {
            code: keys[0] for code, keys in owners.items()
            if code and len(keys) == 1
        }

    alias_owners = {}
    for key, identity in identities.items():
        for alias in identity["aliases"]:
            alias_owners.setdefault(normalize_search_text(alias), []).append(key)
    alias_to_key = {
        alias: keys[0] for alias, keys in alias_owners.items()
        if alias and len(set(keys)) == 1
    }
    return {
        "identities": identities,
        "iata": unique_map("iata"),
        "icao": unique_map("icao"),
        "alias_to_key": alias_to_key,
    }


def _search_text_has_alias(normalized_text: str, alias: str) -> bool:
    needle = normalize_search_text(alias)
    if not needle:
        return False
    if re.fullmatch(r"[a-z0-9]+", needle):
        return re.search(
            rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])",
            normalized_text,
        ) is not None
    return needle in normalized_text


def expand_search_aliases(text: str, groups=None) -> list[str]:
    """Return every alias from groups represented by at least one term."""
    normalized = normalize_search_text(text)
    matched = []
    for group in groups if groups is not None else load_search_alias_groups():
        if any(_search_text_has_alias(normalized, alias) for alias in group):
            matched.extend(group)
    return matched


def article_airline_keys(article: dict, catalog=None) -> list[str]:
    """Return verified airline identity keys represented by one article."""
    catalog = catalog or load_airline_search_catalog()
    identities = catalog.get("identities", {})
    alias_to_key = catalog.get("alias_to_key", {})
    matched = set()
    entity_values = article.get("airline_entities") or []
    for value in entity_values:
        key = alias_to_key.get(normalize_search_text(value))
        if key:
            matched.add(key)

    # Trust a present structured entity list over translated headline wording.
    # Titles are only the conservative fallback for older rows with no airline
    # entity data.  A passing reference in the body is never enough.
    if entity_values:
        return sorted(matched)
    raw_text = " ".join([
        article["zh"]["title"], article["en"]["title"],
    ])
    normalized_text = normalize_search_text(raw_text)
    for key, identity in identities.items():
        if any(_search_text_has_alias(normalized_text, alias)
               for alias in identity["aliases"]):
            matched.add(key)
    return sorted(matched)


def search_index_item(article, alias_groups, prompt_aliases=(),
                      airline_catalog=None) -> dict:
    """Build one bilingual, full-text record for the static client index.

    Titles, summaries and display metadata are already stored as structured
    fields below.  Keep only body/source text plus matched aliases in the
    opaque search field; the browser adds the structured fields while scoring.
    This removes a large amount of duplicated text from the public index.
    """
    searchable = []
    raw_searchable = [
        article["id"], article["cat"], article["source"], article["meta_ts"],
        _bi(CATS.get(article["cat"]), "zh", article["cat"]),
        _bi(CATS.get(article["cat"]), "en", article["cat"]),
    ]
    for lang in ("zh", "en"):
        raw_searchable.extend([
            article[lang]["title"], article[lang]["summary"],
            *article[lang]["body"],
        ])
    for source in article["sources"]:
        raw_searchable.extend([source["name"], source["host"]])
        searchable.extend([source["name"], source["host"]])
    for lang in ("zh", "en"):
        searchable.extend(article[lang]["body"])
    searchable.extend(str(value) for value in prompt_aliases if value)
    raw_search = " ".join(str(value) for value in raw_searchable if value)
    searchable.extend(expand_search_aliases(raw_search, alias_groups))
    urls = {
        lang: page_url(lang, f"news/{article['id']}/")
        for lang in article["available_languages"]
    }
    return {
        "id": public_article_id(article["id"]),
        "title": {lang: article[lang]["title"] for lang in ("zh", "en")},
        "summary": {
            lang: article[lang]["summary"] for lang in ("zh", "en")
        },
        "category": {
            lang: _bi(CATS.get(article["cat"]), lang, article["cat"])
            for lang in ("zh", "en")
        },
        "source": article["source"],
        "date": article["meta_ts"],
        "published": article["news_dt"].isoformat(),
        "articleFormat": article["article_format"],
        "availableLanguages": article["available_languages"],
        "airlines": article_airline_keys(article, airline_catalog),
        "models": [label for label in (article.get("writer_model") or "").split("、")
                   if label],
        "url": urls,
        "search": normalize_search_text(" ".join(
            str(value) for value in searchable if value)),
    }


def article_redirects(articles):
    """Reuse only the archive targets that collect_articles validated."""
    return {old: article["id"] for article in articles
            for old in article.get("redirect_from", ())}


def write_search_index(path, payload):
    """Invalidate the browser cache on searchable changes, even within one minute."""
    content = dict(payload)
    generated = content.pop("generatedUtc")
    encoded = json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # The build timestamp is metadata only. Write it without serializing the
    # full bilingual text twice or copying the bytes for the hash.
    with path.open("wb") as stream:
        stream.write(memoryview(encoded)[:-1])
        stream.write(b',"generatedUtc":' + json.dumps(generated).encode("utf-8") + b'}')
    return hashlib.sha256(encoded).hexdigest()[:20]


def search_index_payload(articles, generated_utc, redirects=None) -> dict:
    if redirects is None:
        redirects = article_redirects(articles)
    alias_groups = load_search_alias_groups()
    airline_catalog = load_airline_search_catalog()
    article_ids = {article["id"] for article in articles}
    prompt_aliases = {}
    for article_id, zh_prompt, en_prompt in search_prompt_alias_rows():
        article_id = redirects.get(public_article_id(article_id), article_id)
        if article_id not in article_ids:
            continue
        prompt_aliases.setdefault(article_id, []).extend((zh_prompt, en_prompt))
    return {
        "version": 2,
        "generatedUtc": generated_utc.isoformat(),
        "count": len(articles),
        "airlineCodes": {
            "iata": airline_catalog["iata"],
            "icao": airline_catalog["icao"],
            "labels": {
                key: {
                    "iata": identity["iata"],
                    "icao": identity["icao"],
                    "zh": identity["zh"],
                    "en": identity["en"],
                }
                for key, identity in airline_catalog["identities"].items()
            },
        },
        "items": [search_index_item(
            article, alias_groups, prompt_aliases.get(article["id"], ()),
            airline_catalog)
                  for article in articles],
    }


def search_aliases_payload() -> dict:
    """Publish the sanitized alias map used by article highlighting."""
    return {
        "version": 1,
        "groups": [list(group) for group in load_search_alias_groups()],
    }


def collect_agg_items(now):
    """Aggregation fallback: when no LLM-written articles exist yet, surface
    the newest raw source headlines directly (free, no-API mode)."""
    items, seen = [], set()
    cutoff = now - timedelta(hours=48)
    for key, reg in SOURCES.items():
        raw = load_json(RAW_DIR / f"{key}.json", None)
        if not isinstance(raw, dict) or not raw.get("ok"):
            continue
        for it in raw.get("items") or []:
            if not isinstance(it, dict):
                continue
            title = str(it.get("title") or "").strip()
            url = str(it.get("url") or "").strip()
            if not title or not url.startswith(("http://", "https://")):
                continue
            try:
                dt = parse_iso(str(it.get("publishedUtc")))
            except (ValueError, TypeError):
                continue
            if dt < cutoff or dt > now + timedelta(hours=2):
                continue
            k = norm_url(url)
            if k in seen:
                continue
            seen.add(k)
            image = normalize_image(it.get("image"))
            items.append({
                "dt": dt, "title": title, "url": url,
                "summary": str(it.get("summary") or "").strip(),
                "image": image,
                "source": reg["name"], "kind": reg["kind"],
                # first-seen stamps must never be shown as publish times
                "date_inferred": bool(it.get("dateInferred")),
            })
    items.sort(key=lambda i: i["dt"], reverse=True)
    return items[: HOME_FEED_LIMIT + 1]  # +1: first item becomes the hero


def _honest_time_label(dt, inferred: bool) -> str:
    """HH:MM only for today's real timestamps; m/d for older ones; a dash
    when the source never provided a publish time (inferred stamp)."""
    if inferred:
        return "—"
    tpe = dt.astimezone(TPE)
    if tpe.date() == now_utc().astimezone(TPE).date():
        return clock_12(tpe)
    return tpe.strftime("%m/%d")


def agg_view(items, lang: str):
    out = []
    for it in items:
        summary = it["summary"]
        if len(summary) > 200:
            summary = summary[:200].rstrip() + "…"
        out.append({
            "cat": "agg", "tag_class": "tag-neutral",
            "cat_label": _bi(KIND.get(it["kind"]), lang, it["kind"]),
            "title": it["title"], "summary": summary,
            "source": it["source"],
            "time": _honest_time_label(it["dt"], it.get("date_inferred", False)),
            "url": it["url"], "external": True, "image": it["image"],
        })
    return out


def agg_flashes(views):
    out = []
    for v in views[:MAX_FLASHES]:
        text = v["title"]
        if len(text) > 68:
            text = text[:68].rstrip() + "…"
        out.append({"time": v["time"], "hot": False, "pinned": False,
                    "priority": False,
                    "text": text,
                    "url": v["url"], "external": True})
    return out


def prep_flashes(raw, known_ids, article_times=None, *, editorial_articles=None,
                 redirects=None, article_lookup=None):
    out = []
    article_times = article_times or {}
    editorial_articles = editorial_articles or {}
    if not isinstance(raw, list):
        if raw is not None:
            print("build: flashes.json malformed — ignored")
        return out
    redirected = {}
    for f in raw:
        if not isinstance(f, dict):
            continue
        if f.get("archived") is True:
            continue
        try:
            dt = parse_iso(str(f.get("timeUtc")))
        except (ValueError, TypeError):
            continue
        zh = str(f.get("zh") or f.get("en") or "").strip()
        en = str(f.get("en") or f.get("zh") or "").strip()
        if not zh:
            continue
        aid = f.get("articleId")
        target = (redirects or {}).get(public_article_id(aid)) if isinstance(aid, str) else None
        if target and target in known_ids and target in (article_lookup or {}):
            # Use the live article's clock and copy, never replay a merged
            # alert as breaking news. A direct flash always takes priority.
            current = article_lookup[target]
            redirected.setdefault(target, {
                "articleId": target, "time": current["time"], "dt": current["news_dt"],
                "hot": False, "pinned": False, "available_languages": current["available_languages"],
                "zh": current["zh"]["title"], "en": current["en"]["title"],
            })
            continue
        if isinstance(aid, str) and aid not in known_ids:
            # A hidden/archived article must not leave an orphan ticker item.
            continue
        # Explicit editorial corrections own the LIVE copy for linked articles.
        # Leave hand-written flashes and missing translations alone.
        article = editorial_articles.get(aid) if isinstance(aid, str) else None
        if article:
            languages = article["available_languages"]
            if "zh" in languages:
                zh = article["zh"]["title"] or zh
            if "en" in languages:
                en = article["en"]["title"] or en
        dt, date_only = article_times.get(aid, (dt, False)) if isinstance(aid, str) else (dt, False)
        out.append({
            "time": (dt.astimezone(TPE).strftime("%m/%d") if date_only
                     else _honest_time_label(dt, False)),
            "dt": dt,
            "hot": bool(f.get("hot")),
            "pinned": bool(f.get("pinned")),
            "zh": zh, "en": en,
            "articleId": aid if isinstance(aid, str) and aid in known_ids else None,
            "available_languages": [
                lang for lang in ("zh", "en")
                if not isinstance(f.get("availableLanguages"), list)
                or lang in f["availableLanguages"]
            ],
        })
    if redirected:
        direct = {flash["articleId"] for flash in out}
        out.extend(f for aid, f in redirected.items() if aid not in direct)
    return sorted(out, key=lambda flash: flash["dt"], reverse=True)[:MAX_FLASHES]


def flash_view(flashes, lang: str, priority_ids=None):
    priority_ids = set(priority_ids or ())
    return [{
        "time": f["time"], "hot": f["hot"], "pinned": f["pinned"],
        "priority": f.get("articleId") in priority_ids,
        "text": f[lang],
        "url": page_url(lang, f"news/{f['articleId']}/") if f["articleId"] else None,
        "external": False,
    } for f in flashes if lang in f["available_languages"]]


def major_operational_flashes(flashes, articles, now=None):
    """Synthesize LIVE entries even for recovery/manual publication paths.

    Use only visible published articles and their existing language fields.
    Replace an event's old flash rather than duplicating it, before the cap.
    """
    major = major_operational_articles(articles, now)
    major_ids = {article["id"] for article in major}
    generated = [{
        "time": article["time"], "hot": True, "pinned": True,
        "articleId": article["id"],
        "zh": article["zh"]["title"], "en": article["en"]["title"],
        "available_languages": article["available_languages"],
    } for article in major]
    return (generated + [f for f in flashes
                         if f.get("articleId") not in major_ids])[:MAX_FLASHES]


def prep_incidents(raw, redirects=None, article_lookup=None):
    if not isinstance(raw, list):
        if raw is not None:
            print("build: incidents.json malformed — ignored")
        return []
    lookup = article_lookup or {}
    singles = {key for key, article in lookup.items()
               if article.get("article_format") != "roundup" and not article.get("roundup_kind")}
    return list(incident_rows(raw, redirects or {}, singles))


def _is_weekly_serious_incident(incident, cutoff) -> bool:
    if incident.get("sev") not in ("acc", "ser"):
        return False
    try:
        return parse_iso(str(incident.get("date"))) >= cutoff
    except (TypeError, ValueError):
        return False


def inc_view(incidents, lang: str, weekly_cutoff, published_ids, article_lookup=None):
    rows = []
    for i in incidents:
        date = str(i.get("date") or "")
        disp = date[5:] if re.match(r"\d{4}-\d{2}-\d{2}\Z", date) else date
        sev = i.get("sev") if isinstance(i.get("sev"), str) else ""
        srcs = i.get("sources")
        src = " · ".join(str(s) for s in srcs) if isinstance(srcs, list) else str(srcs or "")
        article_id = str(i.get("articleId") or "")
        article_url = None
        if article_id in published_ids and _ID_RE.fullmatch(article_id):
            article_url = page_url(lang, f"news/{article_id}/")
        article = (article_lookup or {}).get(article_id) or {}
        desc = _bi(i.get("desc"), lang, "")
        # A corrected single-event story owns the public account and its
        # attribution. Never substitute an entire digest for a component.
        if (article.get("editorial_override") and article.get("article_format") != "roundup"
                and not article.get("roundup_kind") and lang in article["available_languages"]):
            details = article.get("incident_details")
            if isinstance(details, dict) and details.get("date") == date:
                # Only editorial display fields. Never replace identity,
                # severity, links or the occurrence date from a free-form map.
                patch = {key: details[key] for key in ("aircraft", "operator", "phase", "location")
                         if isinstance(details.get(key), (str, dict)) and _bi(details[key], lang)}
                if isinstance(details.get("status"), str) and details["status"] in ST:
                    patch["status"] = details["status"]
                i = {**i, **patch}
            corrected = article[lang].get("summary") or article[lang].get("title")
            if corrected:
                desc = corrected
                src = " · ".join(dict.fromkeys(s["name"] for s in article["sources"]))
        image = localized_image(article.get("image"), lang) or {}
        rows.append({
            "d": disp,
            "sev_key": sev,
            "weekly_serious": _is_weekly_serious_incident(i, weekly_cutoff),
            "sev_label": _bi(SEV.get(sev), lang, sev),
            "sev_class": SEV.get(sev, {}).get("cls", "tag-neutral"),
            "ac": _bi(i.get("aircraft"), lang, "—"),
            "op": _bi(i.get("operator"), lang, "—"),
            "ph": _bi(i.get("phase"), lang, "—"),
            "loc": _bi(i.get("location"), lang, "—"),
            "desc": desc,
            "url": article_url,
            "st": _bi(ST.get(i.get("status")), lang, str(i.get("status") or "")),
            "src": src,
            "image": image,
        })
    return rows


def merged_sources(raw):
    """Overlay persisted status onto sources intended for public display."""
    by_key = {}
    if isinstance(raw, list):
        for s in raw:
            if isinstance(s, dict) and s.get("key"):
                by_key[s["key"]] = s
    out = []
    for key, reg in SOURCES.items():
        s = by_key.get(key, {})
        # Manufacturer feeds marked private still supply candidate stories
        # to write.py.  They are deliberately absent from the homepage and
        # public Sources page; Airbus and Boeing opt in via public=true.
        if not bool(s.get("public", reg.get("public", True))):
            continue
        url = str(s.get("url") or reg["url"] or "").strip()
        if not _public_direct_url(url):
            # Discovery aggregators may remain pipeline inputs, but never
            # appear in the reader-facing source inventory.
            continue
        out.append({
            "key": key,
            "name": str(s.get("name") or reg["name"]),
            "kind": str(s.get("kind") or reg["kind"]),
            "fmt": str(s.get("fmt") or reg["fmt"]),
            "url": url,
            "cover": s.get("cover") or reg["cover"],
            "lastFetchUtc": s.get("lastFetchUtc"),
            "ok": bool(s.get("ok", False)),
            "emptyWarning": bool(s.get("emptyWarning", False)),
            "emptyRuns": s.get("emptyRuns", 0),
        })
    return out


def public_display_sources(sources):
    # Share the homepage/directory policy without changing fetch eligibility.
    # The legacy "official" kind also includes airlines and manufacturers,
    # so only explicitly reviewed public bodies may appear under that kind.
    public_bodies = {"faa", "bfu", "ntsb", "icao", "easa",
                     "eurocontrol", "caataiwan", "mndnews"}
    return [s for s in sources
            if s["kind"] in {"media", "data"}
            or (s["kind"] == "official" and s["key"] in public_bodies)]


def source_status_view(sources, now, lang="zh"):
    return [{"name": localized_label(s["name"], lang), "ok": s["ok"],
             "ago": ago(s["lastFetchUtc"], now)}
            for s in public_display_sources(sources)]


def sources_rows_view(sources, lang: str, now):
    return [{
        "name": localized_label(s["name"], lang),
        "url": s["url"], "fmt": s["fmt"], "ok": s["ok"],
        "kind": _bi(KIND.get(s["kind"]), lang, s["kind"]),
        "cover": _bi(s["cover"], lang),
        "last": ago(s["lastFetchUtc"], now),
        "emptyWarning": s.get("emptyWarning", False),
        "emptyNote": (f"連續 {s.get('emptyRuns', 0)} 次未取得新聞"
                      if lang == "zh" else
                      f"No usable news in {s.get('emptyRuns', 0)} consecutive fetches"),
    } for s in public_display_sources(sources)]


# ── daily briefings ──────────────────────────────────────────────────────────

BRIEFING_SECTIONS = ("aviation_incidents", "taiwan_aviation", "international_aviation")
_BRIEF_EDITIONS = load_json(
    Path(__file__).resolve().parent.parent / "config"
    / "briefing_editions.json", {})
_EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_BRIEF_SEV_CLS = {"fatal": "tag-accent", "serious": "tag-accent",
                  "significant": "tag-outline", "routine": "tag-neutral"}


def _tpe_dt(iso):
    try:
        return parse_iso(str(iso)).astimezone(TPE)
    except (ValueError, TypeError):
        return None


def _fmt_tpe_date(dt, lang: str) -> str:
    if lang == "zh":
        return f"{dt.year} 年 {dt.month} 月 {dt.day} 日"
    return f"{_EN_MONTHS[dt.month - 1]} {dt.day}, {dt.year}"


def _fmt_tpe(iso, lang: str, time_only=False) -> str:
    dt = _tpe_dt(iso)
    if dt is None:
        return "—"
    if time_only:
        return clock_12(dt)
    return f"{_fmt_tpe_date(dt, lang)} {clock_12(dt)}"


def latest_briefing(rows):
    """Newest usable briefing by cutoff_time (never generated_at).

    failed rows are ignored, so a failed run leaves the previous
    successful edition in place.
    """
    best = None
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if r.get("status") not in ("published", "partial"):
            continue
        cut = _tpe_dt(r.get("cutoff_time"))
        if cut is None:
            continue
        if cut > now_utc().astimezone(TPE):
            continue
        if best is None or cut > best[0]:
            best = (cut, r)
    return best[1] if best else None


def collect_briefings():
    """Readable, already-closed briefings, newest cutoff first.

    The cutoff guard also keeps a stale future-dated data file from becoming
    public while a delayed scheduled run is being corrected.
    """
    index = load_json(DATA_DIR / "briefings" / "index.json", {})
    briefs = []
    for row in index.get("briefings") or []:
        if not isinstance(row, dict):
            continue
        if row.get("status") not in ("published", "partial"):
            continue
        bid = str(row.get("briefing_id") or "")
        if not bid or not _ID_RE.match(bid):
            continue
        data = load_json(DATA_DIR / "briefings" / f"{bid}.json", None)
        cutoff = _tpe_dt((data or {}).get("cutoff_time"))
        if (isinstance(data, dict)
                and data.get("status") in ("published", "partial")
                and cutoff is not None
                and cutoff <= now_utc().astimezone(TPE)):
            briefs.append(data)
    briefs.sort(key=lambda b: str(b.get("cutoff_time") or ""), reverse=True)
    return briefs


def _brief_title(b, lang: str) -> str:
    cfg = _BRIEF_EDITIONS.get(b.get("edition")) or {}
    key = "title_zh_tw" if lang == "zh" else "title_en"
    return str(cfg.get(key) or b.get("edition_label") or "SKYTICAL Briefing")


def _brief_label(b, lang: str) -> str:
    cfg = _BRIEF_EDITIONS.get(b.get("edition")) or {}
    key = "label_zh_tw" if lang == "zh" else "label_en"
    return str(cfg.get(key) or b.get("edition_label") or "")


def brief_item_view(item, lang: str, published_ids, article_lookup=None):
    from briefing_writer import clean_copy, fallback_keyword, fallback_summary
    zh_head = str(item.get("headline") or "").strip()
    zh_sum = str(item.get("summary") or "").strip()
    head = zh_head if lang == "zh" else (
        str(item.get("headline_en") or "").strip() or zh_head)
    summary = zh_sum if lang == "zh" else (
        str(item.get("summary_en") or "").strip() or zh_sum)
    art_id = item.get("article_id")
    url = (page_url(lang, f"news/{art_id}/")
           if art_id in published_ids else None)
    article = (article_lookup or {}).get(art_id) or {}
    image = localized_image(article.get("image"), lang) or {}
    # Image metadata is resolved from the current prepared article on every
    # build; historical digest JSON never freezes a missing or stale image.
    fallback_image = f"{BASE_PATH}/assets/skytical-social.png?v={ASSET_VERSION}"
    digest = article.get("briefing_copy_digest")
    # Reject unversioned or stale model copy even when its saved keyword exists.
    # Editorial overrides always own the visible copy, including cached editions.
    use_article = bool(digest and (
        article.get("editorial_override")
        or item.get("article_copy_digest") != digest
        or not item.get("writer_evidence")))
    keyword = ""
    if use_article:
        head = str((article.get(lang) or {}).get("title") or "")
        summary = fallback_summary(article, lang)
    else:
        keyword = clean_copy(item.get("keyword_zh" if lang == "zh" else "keyword_en"))
        if article and not item.get("keyword_zh"):
            summary = fallback_summary(article, lang, summary)
    if not keyword or len(keyword) > 36:
        keyword = fallback_keyword(head, lang)
    severity = str(item.get("severity") or "routine")
    marks = ""
    if severity == "fatal":
        marks += "⚠️🔴"
    elif severity in ("serious", "significant"):
        marks += "⚠️"
    if item.get("taiwan_priority"):
        marks += "🇹🇼"
    if item.get("military"):
        marks += "⚔️"
    return {
        "marks": marks,
        "grounded": item.get("origin") == "grounded",
        "copy_refreshed": use_article,
        "headline": clean_copy(head), "summary": clean_copy(summary),
        "keyword": keyword,
        "image_url": image.get("url") or fallback_image,
        "image_alt": image.get("subject") or "SKYTICAL",
        "image_credit": image.get("credit") or "",
        "image_credit_url": image.get("link") or "",
        "image_license": image.get("license") or "",
        "photo_kind": image.get("kind") or "",
        "time": _fmt_tpe(item.get("source_published_at"), lang,
                         time_only=True),
        "severity": str(item.get("severity") or "routine"),
        "sev_cls": _BRIEF_SEV_CLS.get(item.get("severity"), "tag-neutral"),
        "update": item.get("item_type") == "update",
        "url": url,
        "sources": [
            {"name": str(s.get("name") or ""),
             "url": str(s.get("url") or "").strip()}
            for s in (article.get("sources") if use_article else item.get("sources")) or []
            if isinstance(s, dict) and _public_direct_url(s.get("url"))
        ],
    }


def _render_include_articles() -> bool:
    """Render-time twin of briefing._include_articles(): hourly and briefing
    workflows race on Pages deploys (last deploy wins), so both must use the
    same default.  Set BRIEFING_INCLUDE_ARTICLES=false for search-only mode."""
    return (os.environ.get("BRIEFING_INCLUDE_ARTICLES", "").strip().lower()
            not in ("0", "false", "no"))


def brief_view(b, lang: str, t, published_ids, article_lookup=None, redirects=None):
    sections = []
    raw_sections = b.get("sections") or {}
    coverage_notes = b.get("coverage_notes") or {}
    include_articles = _render_include_articles()
    dropped = 0

    def note_view(scope):
        note = coverage_notes.get(scope) or {}
        return {
            "text": str(note.get("zh" if lang == "zh" else "en") or ""),
            "sources": [
                {"name": str(source.get("name") or ""),
                 "url": str(source.get("url") or "").strip()}
                for source in note.get("sources") or []
                if isinstance(source, dict)
                and _public_direct_url(source.get("url"))
            ],
        }

    direct = {it.get("article_id") for name in BRIEFING_SECTIONS for it in raw_sections.get(name) or []
              if isinstance(it, dict) and isinstance(it.get("article_id"), str)
              and (include_articles or it.get("origin") == "grounded")}
    covered = set()
    for i, name in enumerate(BRIEFING_SECTIONS):
        raw = []
        for it in raw_sections.get(name) or []:
            if not isinstance(it, dict) or not isinstance(it.get("article_id"), str):
                continue
            original = it["article_id"]
            target = (redirects or {}).get(public_article_id(original), original)
            if target not in published_ids:
                dropped += 1
                continue
            if target != original:
                current = (article_lookup or {}).get(target)
                if (target in direct or target in covered or not current
                        or lang not in current["available_languages"]):
                    dropped += 1
                    continue
                it = dict(it, article_id=target, writer_evidence=None,
                          source_published_at=None if current["news_date_only"] else current["news_iso"],
                          severity="unknown", military=current["cat"] == "mil")
                if include_articles or it.get("origin") == "grounded":
                    covered.add(target)
            raw.append(it)
        if not include_articles:
            kept = [it for it in raw if it.get("origin") == "grounded"]
            dropped += len(raw) - len(kept)
            raw = kept
        items = [brief_item_view(it, lang, published_ids, article_lookup) for it in raw]
        sections.append({"label": t["brSecs"][i], "items": items,
                         "subsections": [], "note": note_view(name)})
    for section in sections:
        headlines = [item["headline"] for item in section["items"][:2]]
        if headlines:
            count = len(section["items"])
            section["lead"] = (
                f"本期收錄 {count} 則動態，包含{'、'.join(headlines)}。"
                if lang == "zh" else
                f"This edition includes {count} item(s), including "
                f"{' and '.join(headlines)}.")
        else:
            section["lead"] = ""
    references = []
    referenced_urls = set()
    for section in sections:
        for item in section["items"]:
            for source in item["sources"]:
                if source["url"] not in referenced_urls:
                    references.append(source)
                    referenced_urls.add(source["url"])
        notes = ([sub["note"] for sub in section["subsections"]]
                 if section["subsections"] else [section["note"]])
        for note in notes:
            for source in note["sources"]:
                if source["url"] not in referenced_urls:
                    references.append(source)
                    referenced_urls.add(source["url"])
    gen_model = b.get("generation_model") or {}
    date_dt = _tpe_dt(b.get("cutoff_time"))
    # an intro written over the merged item set is stale once items are cut
    intro = str(b.get("intro_zh" if lang == "zh" else "intro_en")
                or "").strip()
    if dropped or any(item["copy_refreshed"] for section in sections for item in section["items"]):
        intro = ""
    return {
        "id": b.get("briefing_id"),
        "edition": b.get("edition"),
        "title": _brief_title(b, lang),
        "label": _brief_label(b, lang),
        "date_label": _fmt_tpe_date(date_dt, lang) if date_dt else "—",
        "date_iso": str(b.get("date") or ""),
        "window_start": _fmt_tpe(b.get("window_start"), lang),
        "window_end": _fmt_tpe(b.get("window_end"), lang),
        "cutoff": _fmt_tpe(b.get("cutoff_time"), lang),
        "generated": _fmt_tpe(b.get("generated_at"), lang, time_only=True),
        "partial": b.get("status") == "partial",
        "total": sum(len(s["items"]) for s in sections),
        "sections": sections,
        "references": references,
        "intro": intro,
        "mode_label": (
            t["brModeLlm"] if b.get("generation_mode") == "llm_assisted"
            else t["brModeGrounded"]
            if b.get("generation_mode") == "grounded_assisted"
            else t["brModeDet"]),
        "model_label": (f"{gen_model.get('provider')}:{gen_model.get('model')}"
                        if gen_model else ""),
        "checked": [c for c in b.get("checked_sources") or []
                    if isinstance(c, dict)],
        "warnings": [str(w) for w in b.get("warnings") or []],
        "url": page_url(lang, f"briefings/{b.get('briefing_id')}/"),
        "cutoff_iso": str(b.get("cutoff_time") or ""),
    }


def briefing_navigation(current, views, lang: str) -> dict:
    """Adjacent calendar dates and real, already-closed edition routes."""
    editions = ("morning", "afternoon", "evening")
    labels = ("早晨", "中午", "傍晚") if lang == "zh" else ("Morning", "Afternoon", "Evening")
    now = now_utc().astimezone(TPE)
    available = {}
    for view in views:
        cutoff = _tpe_dt(view.get("cutoff_iso"))
        if cutoff is None or cutoff > now or view.get("edition") not in editions:
            continue
        available.setdefault(view["date_iso"], {})[view["edition"]] = view
    selected_date = str(current.get("date_iso") or "")
    selected_edition = current.get("edition")
    day = datetime.fromisoformat(selected_date).date()

    def adjacent_url(offset):
        rows = available.get((day + timedelta(days=offset)).isoformat(), {})
        selected = rows.get(selected_edition)
        if not selected and rows:
            selected = max(rows.values(), key=lambda view: view["cutoff_iso"])
        return selected.get("url") if selected else None

    rows = available.get(selected_date, {})
    return {
        "date": selected_date, "edition": selected_edition,
        "previous_url": adjacent_url(-1), "next_url": adjacent_url(1),
        "periods": [{"edition": edition, "label": labels[index],
                     "available": edition in rows,
                     "url": rows.get(edition, {}).get("url"),
                     "selected": edition == selected_edition}
                    for index, edition in enumerate(editions)],
    }


def stats_views(stats, lang: str):
    if not isinstance(stats, dict):
        stats = {}
    status = str(stats.get("flightAwareStatus") or "").lower()
    if status not in {"ok", "unconfigured", "unavailable"}:
        status = ("ok" if any(isinstance(stats.get(key), (int, float))
                              and not isinstance(stats.get(key), bool)
                              for key in ("delaysWorldwide",
                                          "cancellationsWorldwide"))
                  else "unavailable")
    source_missing = (L[lang]["statUnconfigured"]
                      if status == "unconfigured"
                      else L[lang]["statUnavailable"])
    unavailable = L[lang]["statUnavailable"]

    def metric(formatter, key, missing=unavailable):
        value = formatter(stats.get(key))
        return value if value != "—" else missing

    def available(key):
        return isinstance(stats.get(key), (int, float)) \
            and not isinstance(stats.get(key), bool)

    tiles = {
        "radar": L[lang]["statRadarValue"],
        "radar_available": True,
        "delay": metric(fmt_int, "delaysWorldwide", source_missing),
        "delay_available": available("delaysWorldwide"),
        "serious": metric(fmt_int, "seriousThisWeek"),
        "serious_available": available("seriousThisWeek"),
        "cancellations": metric(fmt_int, "cancellationsWorldwide",
                                source_missing),
        "cancellations_available": available("cancellationsWorldwide"),
    }
    if status == "unconfigured":
        note = L[lang]["statsNoteUnconfigured"]
    elif status != "ok" or not (tiles["delay_available"]
                                and tiles["cancellations_available"]):
        note = L[lang]["statsNoteUnavailable"]
    else:
        note = L[lang]["statsNoteOk"]
    otp = []
    raw_otp = stats.get("otp")
    if isinstance(raw_otp, list):
        for r in raw_otp:
            if not isinstance(r, dict):
                continue
            try:
                pct = float(r.get("pct"))
            except (TypeError, ValueError):
                continue
            label = r.get(lang) or r.get("airline") or r.get("name") or ""
            otp.append({
                "rank": len(otp) + 1,
                "airline": str(label),
                "code": str(r.get("code") or ""),
                "pct": f"{pct:g}",
                # bar width formula ported from the design
                "barw": f"{max(0, min(100, round((pct - 78) / 15 * 100)))}%",
            })
    fleet = None
    fr = stats.get("fleet")
    if isinstance(fr, dict):
        a, b = fr.get("airbus"), fr.get("boeing")
        if (isinstance(a, (int, float)) and not isinstance(a, bool)
                and isinstance(b, (int, float)) and not isinstance(b, bool)):
            mx = max(a, b) or 1
            ba, bb = fmt_int(fr.get("backlogAirbus")), fmt_int(fr.get("backlogBoeing"))
            fleet = {
                "bars": [
                    {"maker": "Airbus", "n": fmt_int(a),
                     "w": f"{round(a / mx * 100)}%", "color": "var(--color-accent)"},
                    {"maker": "Boeing", "n": fmt_int(b),
                     "w": f"{round(b / mx * 100)}%",
                     "color": "color-mix(in srgb,var(--color-text) 45%,transparent)"},
                ],
                "backlog": f"A {ba} · B {bb}" if "—" not in (ba, bb) else "—",
                "orders": fmt_int(fr.get("newOrders")),
            }
    delays = []
    raw_delays = stats.get("delays")
    if isinstance(raw_delays, list):
        for d in raw_delays:
            if not isinstance(d, dict) or not d.get("code"):
                continue
            try:
                pct = float(d.get("pct"))
            except (TypeError, ValueError):
                continue
            delays.append({"code": str(d["code"]),
                           "name": str(d.get(lang) or d.get("name") or ""),
                           "pct": f"{pct:g}"})
    return {"tiles": tiles, "otp": otp, "fleet": fleet, "delays": delays,
            "note": note}


# ── private usage dashboard (URL token from AVWIRE_USAGE_TOKEN secret) ──────

_USAGE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,128}\Z")
_RECENT_RUN_KEEP_DAYS = 30
_RUN_TEXT_RE = re.compile(r"[\x00-\x1f\x7f]+")

_RUN_RESULT_ZH = {
    "probe_verified": "免費路線驗證通過",
    "probe_rejected": "免費路線未通過發稿檢查",
    "probe_failed": "免費路線呼叫失敗",
    "published": "已發布",
    "manual_review": "已封存的人工審核紀錄",
    "rejected": "已拒絕",
    "refused": "已拒絕",
    "retry_pending": "待下次重試",
    "no_provider": "沒有可用 Provider",
    "skipped_no_material": "素材不足，未呼叫模型",
    "skipped_prompt_injection": "偵測到提示詞注入，未呼叫模型",
}
_ATTEMPT_OUTCOME_ZH = {
    "success": "成功", "failed": "失敗", "refused": "已拒絕",
}
_FAILURE_ZH = {
    "auth": "驗證失敗",
    "quota": "配額耗盡",
    "rate_limit": "速率限制",
    "timeout": "逾時",
    "connection": "連線失敗",
    "http_error": "HTTP 錯誤",
    "invalid_request": "請求參數不相容",
    "model_unavailable": "模型路線不可用",
    "refusal": "模型拒絕",
    "truncated": "回應遭截斷",
    "invalid_json": "JSON 格式錯誤",
    "invalid_schema": "資料格式驗證失敗",
    "validation_failed": "內容驗證失敗",
    "fact_verification_failed": "事實驗證失敗",
    "evidence_binding_failed": "證據綁定失敗",
    "fabrication_check_failed": "杜撰檢查失敗",
    "glossary_check_failed": "詞彙檢查失敗",
    "prompt_injection": "提示詞注入",
    "no_material": "素材不足",
    "no_provider": "沒有可用 Provider",
    "unexpected": "未預期錯誤",
}
_STAGE_ZH = {
    "companionRetrieval": "Companion retrieval",
    "fulltextEnrichment": "Fulltext enrichment",
    "plaEnrichment": "本地脈絡補強",
    "archiveRetrieval": "Archive Context retrieval",
    "promptAssembly": "Prompt 組裝",
    "drafting": "模型撰稿",
    "validation": "Draft schema validation",
    "factVerification": "事實驗證",
    "evidenceBinding": "證據綁定",
    "glossaryCheck": "詞彙檢查",
    "fabricationCheck": "杜撰檢查",
    "articleBuild": "文章建置",
    "total": "全工作總耗時",
}


def _usage_price_for(label: str, prices: dict):
    for needle, p in (prices.get("models") or {}).items():
        if isinstance(p, dict) and needle in label:
            return p
    return None


def _configured_model_priority() -> dict:
    configured = (os.environ.get("AVWIRE_PROVIDER_ORDER")
                  or DEFAULT_PROVIDER_ORDER)
    return {
        token.strip(): index
        for index, token in enumerate(configured.split(","))
        if token.strip()
    }


def usage_rows(ledger: dict, prices: dict):
    """Per-model rows + totals with theoretical USD value at list prices."""
    rows = []
    totals = {"calls": 0, "in": 0, "out": 0, "usd": 0.0,
              "unknown": 0, "all_priced": True}
    priority = _configured_model_priority()
    models = (ledger.get("models") or {}).items()
    for label, m in sorted(
            models,
            key=lambda item: (priority.get(item[0], len(priority)), item[0])):
        if not isinstance(m, dict):
            continue
        calls = int(m.get("calls") or 0)
        tokens_in = int(m.get("inputTokens") or 0)
        tokens_out = int(m.get("outputTokens") or 0)
        unknown = int(m.get("unknownCalls") or 0)
        price = _usage_price_for(label, prices)
        usd, kind = None, ""
        if (price and isinstance(price.get("in"), (int, float))
                and isinstance(price.get("out"), (int, float))):
            usd = (tokens_in / 1e6 * price["in"]
                   + tokens_out / 1e6 * price["out"])
            kind = str(price.get("kind") or "")
        elif tokens_in or tokens_out:
            totals["all_priced"] = False
        rows.append({"label": label, "calls": calls, "in": tokens_in,
                     "out": tokens_out, "unknown": unknown,
                     "usd": usd, "kind": kind})
        totals["calls"] += calls
        totals["in"] += tokens_in
        totals["out"] += tokens_out
        totals["unknown"] += unknown
        totals["usd"] += usd or 0.0
    return rows, totals


def _run_text(value, limit=160) -> str:
    if not isinstance(value, (str, int)):
        return ""
    text = _RUN_TEXT_RE.sub(" ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"https?://\S+", "[網址已隱藏]", text,
                  flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)\bauthorization\b\s*[:=]?\s*(?:bearer\s+)?\S+",
        "Authorization [已隱藏]",
        text,
    )
    text = re.sub(
        r"(?i)\b(api[-_ ]?key|token|bearer)\b"
        r"\s*[:=]?\s*\S*",
        r"\1 [已隱藏]",
        text,
    )
    return text[:max(1, min(int(limit or 160), 300))]


def _nonnegative_number(value, maximum=86_400_000):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return min(number, maximum)


def _nonnegative_int(value, maximum=1_000_000) -> int:
    number = _nonnegative_number(value, maximum)
    return int(number) if number is not None else 0


def _duration_text(value) -> str:
    ms = _nonnegative_number(value)
    if ms is None:
        return "未量測"
    if ms < 1000:
        return f"{int(round(ms))} 毫秒"
    return f"{ms / 1000:.1f} 秒"


def _model_name(label: str) -> str:
    text = _run_text(label, 160)
    if text.startswith("manual:"):
        return text.split(":", 1)[1] or "未提供模型"
    model = text.split(":", 1)[-1].split("/")[-1]
    return model.replace("-", " ").title() if model else "未知模型"


def recent_run_view(ledger: dict, now=None) -> dict:
    """Validate untrusted recentRuns and build all dashboard statistics."""
    now = now or now_utc()
    cutoff = (now - timedelta(days=_RECENT_RUN_KEEP_DAYS)).replace(
        second=0, microsecond=0)
    runs = []
    raw_rows = ledger.get("recentRuns") if isinstance(ledger, dict) else []
    for raw in raw_rows if isinstance(raw_rows, list) else []:
        if not isinstance(raw, dict):
            continue
        stamp_value = raw.get("startedUtc") or raw.get("finishedUtc")
        if not isinstance(stamp_value, str):
            continue
        try:
            stamp = parse_iso(stamp_value)
        except (TypeError, ValueError):
            continue
        if stamp < cutoff:
            continue
        result = _run_text(raw.get("result"), 40)
        if result not in _RUN_RESULT_ZH:
            continue
        attempts = []
        raw_attempts = raw.get("attempts")
        for pos, item in enumerate(
                raw_attempts if isinstance(raw_attempts, list) else [], 1):
            if not isinstance(item, dict):
                continue
            label = _run_text(item.get("label"), 160)
            outcome = _run_text(item.get("outcome"), 24)
            if not label or outcome not in _ATTEMPT_OUTCOME_ZH:
                continue
            failure = _run_text(item.get("failureClass"), 48)
            duration = _nonnegative_number(item.get("durationMs"))
            attempt = {
                "sequence": pos,
                "label": label,
                "model_name": _model_name(label),
                "outcome": outcome,
                "outcome_zh": _ATTEMPT_OUTCOME_ZH[outcome],
                "failure_class": failure,
                "failure_zh": _FAILURE_ZH.get(failure, "未預期錯誤")
                    if failure else "",
                "failure_stage": _run_text(
                    item.get("failureStage"), 48),
                "message": _run_text(item.get("failureMessage"), 180),
                "duration_ms": duration,
                "duration": _duration_text(duration),
                "http_calls": _nonnegative_int(item.get("httpCalls"), 100),
                "repair_calls":
                    _nonnegative_int(item.get("repairCalls"), 100),
                "http_duration": _duration_text(
                    _nonnegative_number(item.get("httpDurationMs"))),
                "repair_duration": _duration_text(
                    _nonnegative_number(item.get("repairDurationMs"))),
                "http_duration_measured":
                    _nonnegative_number(item.get("httpDurationMs")) is not None,
                "repair_duration_measured":
                    _nonnegative_number(
                        item.get("repairDurationMs")) is not None,
                "retry_planned": item.get("retryPlanned") is True,
                "disabled": item.get("disabledForRun") is True,
                "started_utc": _run_text(item.get("startedUtc"), 40),
            }
            attempts.append(attempt)
        for index, attempt in enumerate(attempts):
            attempt["next_model"] = (
                attempts[index + 1]["model_name"]
                if index + 1 < len(attempts) else "")
        durations_raw = raw.get("durationsMs")
        durations_raw = durations_raw if isinstance(durations_raw, dict) else {}
        stages = []
        clean_durations = {}
        for key, label in _STAGE_ZH.items():
            value = _nonnegative_number(durations_raw.get(key))
            clean_durations[key] = value
            stages.append({
                "key": key, "label": label,
                "value": value, "duration": _duration_text(value),
            })
        fallback = len({a["label"] for a in attempts}) > 1
        final_model = _run_text(raw.get("finalModel"), 160)
        resource_raw = raw.get("resourceUsage")
        resource_raw = resource_raw if isinstance(resource_raw, dict) else {}
        resource_models = []
        for item in resource_raw.get("models") or []:
            if not isinstance(item, dict):
                continue
            label = _run_text(item.get("label"), 160)
            if not label:
                continue
            resource_models.append({
                "label": label,
                "model_name": _model_name(label),
                "input_tokens": _nonnegative_int(
                    item.get("inputTokens"), 100_000_000),
                "output_tokens": _nonnegative_int(
                    item.get("outputTokens"), 100_000_000),
                "estimated": item.get("estimated") is True,
            })
            if len(resource_models) >= 50:
                break
        tpe = stamp.astimezone(TPE)
        run = {
            "stamp": stamp,
            "time_tpe": f"{tpe:%Y-%m-%d} {clock_12(tpe)} TPE",
            "time_utc": f"{stamp:%Y-%m-%d} {clock_12(stamp)} UTC",
            "workflow": _run_text(raw.get("workflow"), 32) or "unknown",
            "task_type": _run_text(raw.get("taskType"), 32) or "unknown",
            "group_id": _run_text(raw.get("groupId"), 160),
            "event_id": _run_text(raw.get("eventId"), 160),
            "source_count": _nonnegative_int(raw.get("sourceCount"), 10_000),
            "primary_source": _run_text(raw.get("primarySource"), 160),
            "result": result,
            "result_zh": _RUN_RESULT_ZH[result],
            "article_id": _run_text(raw.get("articleId"), 180),
            "final_status": _run_text(raw.get("finalStatus"), 48),
            "final_model": final_model,
            "final_model_name": _model_name(final_model)
                if final_model else "未呼叫模型",
            "fallback": fallback,
            "attempt_count": len(attempts),
            "http_calls": sum(a["http_calls"] for a in attempts),
            "repair_calls": sum(a["repair_calls"] for a in attempts),
            "durations": clean_durations,
            "stages": stages,
            "total_duration": _duration_text(clean_durations["total"]),
            "drafting_duration":
                _duration_text(clean_durations["drafting"]),
            "attempts": attempts,
            "resource_models": resource_models,
        }
        runs.append(run)
    runs.sort(key=lambda row: row["stamp"], reverse=True)
    opened = False
    for run in runs:
        notable = run["fallback"] or run["result"] in {
            "retry_pending", "no_provider", "refused"}
        run["open"] = notable and not opened
        opened = opened or run["open"]

    model_map = {}
    for run in runs:
        first_label = run["attempts"][0]["label"] if run["attempts"] else ""
        for attempt in run["attempts"]:
            row = model_map.setdefault(attempt["label"], {
                "label": attempt["label"],
                "model_name": attempt["model_name"],
                "attempts": 0, "success": 0, "failed": 0,
                "fallback": 0, "duration_total": 0.0,
                "duration_count": 0,
            })
            row["attempts"] += 1
            row["success"] += attempt["outcome"] == "success"
            row["failed"] += attempt["outcome"] == "failed"
            row["fallback"] += attempt["label"] != first_label
            if attempt["duration_ms"] is not None:
                row["duration_total"] += attempt["duration_ms"]
                row["duration_count"] += 1
    model_rows = []
    for row in model_map.values():
        row["success_rate"] = (
            row["success"] / row["attempts"] * 100 if row["attempts"] else 0)
        average = (row["duration_total"] / row["duration_count"]
                   if row["duration_count"] else None)
        row["average_duration"] = _duration_text(average)
        model_rows.append(row)
    priority = _configured_model_priority()
    model_rows.sort(
        key=lambda row: (
            priority.get(row["label"], len(priority)), row["label"]))

    totals = [run["durations"]["total"] for run in runs
              if run["durations"]["total"] is not None]
    drafting = [run["durations"]["drafting"] for run in runs
                if run["durations"]["drafting"] is not None]
    attempt_rows = [attempt for run in runs for attempt in run["attempts"]]
    failed_results = {"retry_pending", "no_provider", "refused"}
    summary = {
        "jobs": len(runs),
        "success": sum(run["result"] == "published" for run in runs),
        "failed": sum(run["result"] in failed_results for run in runs),
        "fallback": sum(run["fallback"] for run in runs),
        "fallback_rate": (
            sum(run["fallback"] for run in runs) / len(runs) * 100
            if runs else 0),
        "attempts": len(attempt_rows),
        "attempt_failures":
            sum(a["outcome"] == "failed" for a in attempt_rows),
        "average_total": _duration_text(
            sum(totals) / len(totals) if totals else None),
        "average_drafting": _duration_text(
            sum(drafting) / len(drafting) if drafting else None),
        "repairs": sum(a["repair_calls"] for a in attempt_rows),
        "timeouts": sum(a["failure_class"] == "timeout"
                        for a in attempt_rows),
    }
    return {"runs": runs, "models": model_rows, "summary": summary}


def _manual_usage_price(label: str, prices: dict):
    """Find a list-price row for provider IDs or owner-entered model names."""
    normalized = re.sub(r"[^a-z0-9]+", "", label.lower())
    if normalized.startswith("manual"):
        normalized = normalized[len("manual"):]
    candidates = []
    for key, value in (prices.get("models") or {}).items():
        if isinstance(value, dict):
            candidates.append((str(key), value))
    for value in prices.get("gptFamilyReference") or []:
        if isinstance(value, dict):
            candidates.append((str(value.get("model") or ""), value))
    for candidate, value in candidates:
        needle = re.sub(r"[^a-z0-9]+", "", candidate.lower())
        if needle and (needle in normalized or normalized in needle):
            if (isinstance(value.get("in"), (int, float))
                    and isinstance(value.get("out"), (int, float))):
                return {
                    "in": float(value["in"]),
                    "out": float(value["out"]),
                    "kind": str(value.get("kind") or "reference"),
                }
    return None


def private_manual_usage_view(recent: dict, prices: dict) -> dict:
    """Thirty-day, per-job resource accounting for the private workbench."""
    rows = []
    totals = {
        "jobs": 0, "published": 0, "in": 0, "out": 0,
        "tokens": 0, "usd": 0.0, "unpriced": 0,
    }
    for run in recent.get("runs") or []:
        if run["workflow"] not in {"manual", "manual_workbench"}:
            continue
        priced = True
        usd = 0.0
        input_tokens = 0
        output_tokens = 0
        model_names = []
        estimated = False
        for model in run["resource_models"]:
            input_tokens += model["input_tokens"]
            output_tokens += model["output_tokens"]
            estimated = estimated or model["estimated"]
            if model["model_name"] not in model_names:
                model_names.append(model["model_name"])
            price = _manual_usage_price(model["label"], prices)
            if price:
                usd += (
                    model["input_tokens"] / 1_000_000 * price["in"]
                    + model["output_tokens"] / 1_000_000 * price["out"]
                )
            elif model["input_tokens"] or model["output_tokens"]:
                priced = False
        row = {
            "time_tpe": run["time_tpe"],
            "mode": (
                "完全手動撰稿"
                if run["workflow"] == "manual_workbench" else "AI 補稿"),
            "article_id": run["article_id"],
            "group_id": run["group_id"],
            "result": run["result_zh"],
            "models": model_names or [run["final_model_name"]],
            "in": input_tokens,
            "out": output_tokens,
            "tokens": input_tokens + output_tokens,
            "estimated": estimated,
            "usd": usd if priced else None,
            "actual_usd": 0.0,
        }
        rows.append(row)
        totals["jobs"] += 1
        totals["published"] += bool(run["article_id"])
        totals["in"] += input_tokens
        totals["out"] += output_tokens
        totals["tokens"] += input_tokens + output_tokens
        totals["usd"] += usd
        totals["unpriced"] += not priced
    return {"rows": rows, "totals": totals}


def non_api_reference_rows(prices: dict):
    """Validated non-API list-price rows; never included in usage totals."""
    rows = []
    for raw in prices.get("nonApiReference") or []:
        if not isinstance(raw, dict):
            continue
        model = str(raw.get("model") or "").strip()
        purpose = str(raw.get("purpose") or "").strip()
        price_in = raw.get("in")
        cached_in = raw.get("cachedIn")
        price_out = raw.get("out")
        if (not model or not purpose
                or not isinstance(price_in, (int, float))
                or not isinstance(cached_in, (int, float))
                or not isinstance(price_out, (int, float))):
            continue
        rows.append({
            "model": model,
            "purpose": purpose,
            "in": float(price_in),
            "cached_in": float(cached_in),
            "out": float(price_out),
            "access": str(raw.get("access") or "").strip(),
            "note": str(raw.get("note") or "").strip(),
            "source": str(raw.get("source") or "").strip(),
        })
    return rows


def gpt_family_reference_rows(prices: dict):
    """Validated official GPT-family rates; never included in usage totals."""
    rows = []
    seen = set()
    for raw in prices.get("gptFamilyReference") or []:
        if not isinstance(raw, dict):
            continue
        model = str(raw.get("model") or "").strip()
        price_in = raw.get("in")
        cached_in = raw.get("cachedIn")
        price_out = raw.get("out")
        source = str(raw.get("source") or "").strip()
        parsed = urlsplit(source)
        if (not model or model in seen
                or not isinstance(price_in, (int, float))
                or (cached_in is not None
                    and not isinstance(cached_in, (int, float)))
                or not isinstance(price_out, (int, float))
                or parsed.scheme != "https"
                or parsed.hostname != "developers.openai.com"
                or not parsed.path.startswith("/api/docs/models/")):
            continue
        seen.add(model)
        rows.append({
            "model": model,
            "in": float(price_in),
            "cached_in": (float(cached_in)
                          if isinstance(cached_in, (int, float)) else None),
            "out": float(price_out),
            "source": source,
        })
    return rows


def codex_usage_rows(snapshot: dict, prices: dict):
    """Validate and price a checked-in Codex task usage snapshot.

    This dataset is separate from the site's API ledger. Cached input is a
    subset of input, and reasoning output is a subset of output, so neither is
    added a second time when calculating total tokens.
    """
    # A dated snapshot may carry its own current rates, independently of the
    # historical reference catalogue used elsewhere on the dashboard.
    reference_prices = (
        {"gptFamilyReference": snapshot["priceReference"]}
        if isinstance(snapshot, dict) and "priceReference" in snapshot
        else prices
    )
    references = {
        row["model"]: row for row in gpt_family_reference_rows(reference_prices)
    }
    rows = []
    totals = {
        "in": 0, "cached_in": 0, "uncached_in": 0, "out": 0,
        "reasoning": 0, "tokens": 0, "usd": 0.0,
        "measured_tokens": 0, "estimated_tokens": 0,
        "measured_usd": 0.0, "estimated_usd": 0.0,
    }
    raw_entries = snapshot.get("entries") if isinstance(snapshot, dict) else []
    for raw in raw_entries or []:
        if not isinstance(raw, dict):
            continue
        model = str(raw.get("model") or "").strip()
        reference = references.get(model)
        values = (
            raw.get("inputTokens"),
            raw.get("cachedInputTokens"),
            raw.get("outputTokens"),
            raw.get("reasoningOutputTokens"),
        )
        if (not reference
                or any(isinstance(value, bool) or not isinstance(value, int)
                       or value < 0 for value in values)):
            continue
        input_tokens, cached_tokens, output_tokens, reasoning_tokens = values
        if cached_tokens > input_tokens or reasoning_tokens > output_tokens:
            continue
        uncached_tokens = input_tokens - cached_tokens
        cached_rate = (reference["cached_in"]
                       if reference["cached_in"] is not None
                       else reference["in"])
        usd = (
            uncached_tokens / 1_000_000 * reference["in"]
            + cached_tokens / 1_000_000 * cached_rate
            + output_tokens / 1_000_000 * reference["out"]
        )
        row = {
            "model": model,
            "in": input_tokens,
            "cached_in": cached_tokens,
            "uncached_in": uncached_tokens,
            "out": output_tokens,
            "reasoning": reasoning_tokens,
            "tokens": input_tokens + output_tokens,
            "usd": usd,
            "source": reference["source"],
            "estimated": raw.get("estimated") is True,
        }
        rows.append(row)
        for key in ("in", "cached_in", "uncached_in", "out",
                    "reasoning", "tokens"):
            totals[key] += row[key]
        totals["usd"] += usd
        kind = "estimated" if row["estimated"] else "measured"
        totals[f"{kind}_tokens"] += row["tokens"]
        totals[f"{kind}_usd"] += usd
    actual = (snapshot.get("actualAdditionalApiSpendUsd")
              if isinstance(snapshot, dict) else 0)
    totals["actual_usd"] = (
        float(actual)
        if isinstance(actual, (int, float)) and not isinstance(actual, bool)
        and actual >= 0 else 0.0
    )
    return rows, totals


_CHANGELOG_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_CHANGELOG_COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
_CHANGELOG_KINDS = {"feature", "fix", "system", "editorial", "design"}



def changelog_view(raw, lang: str, labels: dict) -> dict:
    """Validate checked-in changelog data and prepare date-grouped rows.

    Site-local record URLs are derived from validated full commit SHAs instead
    of accepting arbitrary href values from the data file.
    """
    if not isinstance(raw, dict):
        raw = {}
    rows = []
    seen_commits = set()
    for order, item in enumerate(raw.get("entries") or []):
        if not isinstance(item, dict):
            continue
        date = str(item.get("date") or "")
        kind = str(item.get("kind") or "")
        title = str(item.get(lang) or "").strip()
        commit = item.get("commit")
        if (not _CHANGELOG_DATE_RE.fullmatch(date)
                or kind not in _CHANGELOG_KINDS or not title):
            continue
        if commit is not None:
            commit = str(commit).lower()
            if (not _CHANGELOG_COMMIT_RE.fullmatch(commit)
                    or commit in seen_commits):
                continue
            seen_commits.add(commit)
        rows.append({
            "date": date,
            "kind": kind,
            "kind_label": str(labels.get(kind) or kind),
            "title": title,
            "commit": commit,
            "short_commit": commit[:7] if commit else "",
            "url": (page_url(lang, f"changelog/commits/{commit}/")
                    if commit else ""),
            "order": order,
        })
    rows.sort(key=lambda row: (row["date"], -row["order"]), reverse=True)
    groups = []
    for row in rows:
        if not groups or groups[-1]["date"] != row["date"]:
            groups.append({"date": row["date"], "entries": []})
        groups[-1]["entries"].append(row)
    history_start = str(raw.get("historyStart") or "")
    updated_through = str(raw.get("updatedThrough") or "")
    if not _CHANGELOG_DATE_RE.fullmatch(history_start):
        history_start = groups[-1]["date"] if groups else "—"
    if not _CHANGELOG_DATE_RE.fullmatch(updated_through):
        updated_through = groups[0]["date"] if groups else "—"
    return {
        "groups": groups,
        "count": len(rows),
        "history_start": history_start,
        "updated_through": updated_through,
    }



def commit_records_view(raw, expected_shas) -> dict:
    """Accept only public summaries; reject legacy snapshots and extra fields."""
    if not isinstance(raw, dict) or set(raw) != {"schemaVersion", "commits"} \
            or raw.get("schemaVersion") != 2:
        raise ValueError("commit record archive must contain public summaries")
    commits = raw.get("commits")
    if not isinstance(commits, dict) or set(commits) != set(expected_shas):
        raise ValueError("commit record summaries do not match the changelog")

    records = {}
    for sha in expected_shas:
        item = commits[sha]
        if (not _CHANGELOG_COMMIT_RE.fullmatch(sha)
                or not isinstance(item, dict)
                or set(item) != {"sha", "date", "summary", "stats", "redacted"}
                or item.get("sha") != sha
                or item.get("redacted") is not True
                or not isinstance(item.get("date"), str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["date"])):
            raise ValueError(f"commit record summary is invalid: {sha}")
        try:
            datetime.strptime(item["date"], "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"commit record date is invalid: {sha}") from exc
        summary = item.get("summary")
        stats = item.get("stats")
        if (not isinstance(summary, dict) or set(summary) != {"zh", "en"}
                or any(not isinstance(value, str) or not value.strip()
                       or re.search(
                           r"(?i)AVWIRE_|usage\.json|(?:manual|copilot)-jobs|"
                           r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|T\d{2}:\d{2}",
                           value)
                       for value in summary.values())
                or not isinstance(stats, dict)
                or set(stats) != {"files", "additions", "deletions"}
                or any(type(value) is not int or value < 0
                       for value in stats.values())):
            raise ValueError(f"commit record summary data is invalid: {sha}")
        records[sha] = {
            "sha": sha, "date": item["date"],
            "summary": dict(summary), "stats": dict(stats), "redacted": True,
        }
    return records


def copilot_usage_view(ledger: dict) -> dict:
    """Compact 30-day SKYTICAL Copilot view for the existing dashboard."""
    raw = ledger.get("copilotEvents") if isinstance(ledger, dict) else []
    rows = []
    totals = {
        "requests": 0, "blocked": 0, "rateLimited": 0, "llmCalls": 0,
        "inputTokens": 0, "outputTokens": 0, "tokens": 0,
        "costUsd": 0.0, "errors": 0, "externalSearches": 0,
    }
    for event in raw if isinstance(raw, list) else []:
        if not isinstance(event, dict):
            continue
        name = str(event.get("event") or "")
        status = str(event.get("status") or "")
        if name == "copilot_request":
            totals["requests"] += 1
        if status == "blocked" or name in {
                "off_topic", "unclear", "injection_detected"}:
            totals["blocked"] += 1
        if name == "rate_limited":
            totals["rateLimited"] += 1
        if name == "main_llm_request":
            totals["llmCalls"] += 1
            totals["inputTokens"] += int(event.get("inputTokens") or 0)
            totals["outputTokens"] += int(event.get("outputTokens") or 0)
            totals["costUsd"] += float(event.get("estimatedCostUsd") or 0)
        if event.get("externalSearchUsed") is True:
            totals["externalSearches"] += 1
        if status in {"failed", "error", "no_provider"}:
            totals["errors"] += 1
        rows.append({
            "time": timestamp_12(event.get("createdAt"), "—"),
            "event": name or "unknown",
            "status": status or "unknown",
            "model": str(event.get("model") or "—")[:160],
            "tokens": int(event.get("totalTokens") or 0),
            "cost": float(event.get("estimatedCostUsd") or 0),
            "latency": int(event.get("latencyMs") or 0),
            "sources": int(event.get("sourceCount") or 0),
            "mode": ("站內＋外部" if event.get("externalSearchUsed")
                     else "站內" if event.get("ragUsed") else "未檢索"),
        })
        if len(rows) >= 100:
            break
    totals["tokens"] = totals["inputTokens"] + totals["outputTokens"]
    totals["costUsd"] = round(totals["costUsd"], 8)
    return {"rows": rows, "totals": totals}


def render_usage_dashboard(env, build) -> int:
    """Private dashboard at /u/<token>/ - only when the secret is set."""
    token = os.environ.get("AVWIRE_USAGE_TOKEN", "").strip()
    if not token:
        return 0
    if not _USAGE_TOKEN_RE.fullmatch(token):
        print("build: AVWIRE_USAGE_TOKEN ignored "
              "(want 16-128 chars of A-Za-z0-9_-)")
        return 0
    ledger = load_json(DATA_DIR / "usage.json", {})
    prices = load_json(Path(__file__).resolve().parent.parent
                       / "config" / "model_prices.json", {})
    codex_snapshot = load_json(Path(__file__).resolve().parent.parent
                               / "config" / "codex_usage.json", {})
    rows, totals = usage_rows(ledger, prices)
    recent = recent_run_view(ledger)
    private_manual = private_manual_usage_view(recent, prices)
    copilot = copilot_usage_view(ledger)
    codex_rows, codex_totals = codex_usage_rows(codex_snapshot, prices)
    try:
        rate = float(prices.get("usdToTwd") or 31.5)
    except (TypeError, ValueError):
        rate = 31.5
    daily = [{"day": d, **v}
             for d, v in sorted((ledger.get("daily") or {}).items(),
                                reverse=True)[:14]
             if isinstance(v, dict)]
    ctx = {
        "base": BASE_PATH, "favicon": FAVICON, "build": build,
        "usage_asset_version": hashlib.sha256(
            (STATIC_DIR / "usage.css").read_bytes()).hexdigest()[:10],
        "rows": rows, "totals": totals, "daily": daily,
        "recent_runs": recent["runs"],
        "recent_models": recent["models"],
        "recent_summary": recent["summary"],
        "private_manual_rows": private_manual["rows"],
        "private_manual_totals": private_manual["totals"],
        "private_manual_twd": private_manual["totals"]["usd"] * rate,
        "copilot_rows": copilot["rows"],
        "copilot_totals": copilot["totals"],
        "codex_rows": codex_rows, "codex_totals": codex_totals,
        "codex_twd": codex_totals["usd"] * rate,
        "codex_scope": str(codex_snapshot.get("scope") or "").strip(),
        "codex_coverage": codex_snapshot.get("coverage") or {},
        "codex_pricing_as_of": codex_snapshot.get("pricingAsOf") or "",
        "codex_updated": timestamp_12(
            codex_snapshot.get("updatedUtc"), "尚無紀錄"),
        "codex_tracking_since":
            timestamp_12(
                codex_snapshot.get("trackingSinceUtc"), "尚未開始"),
        "non_api_rows": non_api_reference_rows(prices),
        "gpt_family_rows": gpt_family_reference_rows(prices),
        "twd": totals["usd"] * rate, "rate": rate,
        "updated": timestamp_12(
            ledger.get("updatedUtc"), "尚無紀錄"),
        "tracking_since": timestamp_12(
            ledger.get("trackingSinceUtc"), "尚未開始"),
    }
    render(env, "usage.html", f"u/{token}/index.html", ctx)
    return 1


def render_manual_workbench(env, build) -> int:
    """Private drafting page at /m/<token>/; omitted when unset/invalid."""
    token = os.environ.get("AVWIRE_MANUAL_TOKEN", "").strip()
    if not token:
        return 0
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}\Z", token):
        print("build: AVWIRE_MANUAL_TOKEN ignored "
              "(want 32-128 chars of A-Za-z0-9_-)")
        return 0
    models = [{
        "id": token_id,
        "name": MODEL_DISPLAY_NAMES.get(token_id, token_id),
    } for token_id in MODEL_ORDER]
    # The previous manual editor remains available at /draft/ as a fallback.
    render(env, "manual.html", f"m/{token}/draft/index.html", {
        "base": BASE_PATH,
        "favicon": FAVICON,
        "build": build,
        "models": models,
        "copilot_enabled": os.environ.get(
            "SKYTICAL_COPILOT_ENABLED", "false").strip().lower()
            in {"1", "true", "yes", "on"},
    })
    # Only link to a validated Google deployment. Missing configuration disables login.
    traffic_app_url = os.environ.get("SKYTICAL_TRAFFIC_APP_URL", "").strip()
    if not re.fullmatch(r"https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec", traffic_app_url):
        traffic_app_url = ""
    traffic_ctx = {
        "base": BASE_PATH,
        "favicon": FAVICON,
        "traffic_asset_version": hashlib.sha256(
            (STATIC_DIR / "traffic-dashboard.css").read_bytes()
            + (STATIC_DIR / "traffic-dashboard.js").read_bytes()
        ).hexdigest()[:10],
        "traffic_app_url": traffic_app_url,
        "traffic_server_mode": False,
    }
    render(env, "traffic-dashboard.html", f"m/{token}/index.html", traffic_ctx)
    # This asset contains UI only. All report RPCs require the Google web app's
    # owner-only session; it includes neither the property ID nor any tokens.
    render(env, "traffic-dashboard.html", "assets/traffic-dashboard-app.html", {
        **traffic_ctx, "base": SITE_ORIGIN + BASE_PATH,
        "favicon": SITE_ORIGIN + FAVICON if FAVICON.startswith("/") else FAVICON,
        "traffic_app_url": "", "traffic_server_mode": True,
    })
    return 2


# ── rendering ────────────────────────────────────────────────────────────────

def base_ctx(lang, page, sub, *, title, description, ticker, build,
             hreflang=True, alternate_languages=None):
    t = dict(L[lang])
    alternate_languages = set(alternate_languages or ("zh", "en"))
    headline_hints = build.get("header_search_headlines", {}).get(lang, {})
    prompts = [*headline_hints, *header_search_placeholders(lang)]
    t["headerSearchHintQueries"] = {**headline_hints, **t["headerSearchHintQueries"]}
    t["headerSearchHeadlines"] = {
        hint: compact_text(" ".join(title.split())) for hint, title in headline_hints.items()
    }
    t["headerSearchPlaceholders"] = prompts
    t["headerSearchPlaceholder"] = prompts[0]
    nav_defs = [("home", ""), ("news", "news/"), ("briefings", "briefings/"),
                ("radar", "radar/"),
                ("incidents", "incidents/"),
                ("sources", "sources/"), ("about", "about/"),
                ("team", "team/")]
    return {
        "lang": lang, "t": t, "base": BASE_PATH, "favicon": FAVICON,
        "asset_version": ASSET_VERSION,
        "update_notice": notice_data()[lang],
        "ga4_measurement_id": ga4_measurement_id(),
        "html_lang": "zh-Hant-TW" if lang == "zh" else "en",
        "title": title, "description": description,
        "zh_url": page_url("zh", sub), "en_url": page_url("en", sub),
        "zh_abs_url": SITE_ORIGIN + page_url("zh", sub),
        "en_abs_url": SITE_ORIGIN + page_url("en", sub),
        "has_zh_alternate": "zh" in alternate_languages,
        "has_en_alternate": "en" in alternate_languages,
        "x_default_abs_url": SITE_ORIGIN + page_url(
            "zh" if "zh" in alternate_languages else "en", sub),
        "self_abs_url": SITE_ORIGIN + page_url(lang, sub),
        "social_image_abs_url": (
            f"{SITE_ORIGIN}{BASE_PATH}/assets/skytical-social.png?v={ASSET_VERSION}"
        ),
        "social_image_alt": "SKYTICAL — SKYLINE TO AVIATION NEWS",
        "social_image_width": 1200,
        "social_image_height": 630,
        "social_image_type": "image/png",
        "og_type": "website",
        "structured_data": None,
        "robots_meta": "index,follow,max-image-preview:large",
        "hreflang": hreflang,
        "home_url": page_url(lang, ""),
        "news_url": page_url(lang, "news/"),
        "feed_url": page_url(lang, "feed.xml"),
        "search_url": page_url(lang, "search/"),
        "search_aliases_url": (
            f"{BASE_PATH}/search-aliases.json"
            if BASE_PATH else "/search-aliases.json"
        ),
        "radar_url": page_url(lang, "radar/"),
        "incidents_week_url": page_url(lang, "incidents/") + "?filter=week",
        "about_url": page_url(lang, "about/"),
        "policy_url": page_url(lang, "editorial-policy/"),
        "changelog_url": page_url(lang, "changelog/"),
        "topic_links": [
            {"label": topic[lang]["label"],
             "url": page_url(lang, f"topics/{slug}/")}
            for slug, topic in TOPICS.items()
        ],
        "nav": [{"label": t["nav"][i], "url": page_url(lang, s), "active": page == p}
                for i, (p, s) in enumerate(nav_defs)],
        "ticker_items": ticker or [], "build": build,
        "footer_sources": FOOTER_SOURCES,
    }


def team_paragraph_parts(paragraph: str, artist_links: dict) -> list[dict]:
    """Split artist names from prose while leaving Jinja autoescaping intact."""
    if not artist_links:
        return [{"text": paragraph, "url": None}]
    names = sorted(artist_links, key=len, reverse=True)
    pattern = "(" + "|".join(re.escape(name) for name in names) + ")"
    return [{"text": part, "url": artist_links.get(part)}
            for part in re.split(pattern, paragraph) if part]


# Repeated article chrome is identical within one build. Only split at
# block boundaries where the spacing parser already flushes inline runs.
_compact_shared = lru_cache(maxsize=8)(compact_html)


def compact_article_html(source):
    header = source.find('<div class="header-search-row">')
    utility = source.find('<div class="utility-bar">')
    end = source.rfind('</article>')
    if not 0 < header < utility < end:
        return compact_html(source)
    return "".join((compact_html(source[:header]),
                    _compact_shared(source[header:utility]),
                    compact_html(source[utility:end]),
                    _compact_shared(source[end:])))


def render(env, template, out_rel, ctx):
    source = env.get_template(template).render(**ctx)
    html = compact_article_html(source) if template == "article.html" else compact_html(source)
    out = SITE_DIR / out_rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8", newline="\n")


def website_structured_data(lang: str) -> dict:
    """Homepage entities used by Google for the site name and publisher."""
    home = absolute_page_url(lang, "")
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": f"{SITE_ORIGIN}{BASE_PATH}/#organization",
                "name": "SKYTICAL",
                "url": absolute_page_url("zh", ""),
                "publishingPrinciples": absolute_page_url(lang, "editorial-policy/"),
                "logo": {
                    "@type": "ImageObject",
                    "url": (
                        f"{SITE_ORIGIN}{BASE_PATH}/assets/skytical-mark.svg"
                        f"?v={ASSET_VERSION}"
                    ),
                },
            },
            {
                "@type": "WebSite",
                "@id": f"{home}#website",
                "url": home,
                "name": "SKYTICAL",
                "alternateName": "SKYLINE TO AVIATION NEWS",
                "description": L[lang]["siteDesc"],
                "inLanguage": "zh-Hant-TW" if lang == "zh" else "en",
                "publisher": {
                    "@id": f"{SITE_ORIGIN}{BASE_PATH}/#organization",
                },
            },
        ],
    }


def breadcrumb_entity(lang: str, crumbs) -> dict:
    """Schema.org breadcrumb hierarchy for a rendered public page."""
    current_url = absolute_page_url(lang, crumbs[-1][1])
    return {
        "@type": "BreadcrumbList",
        "@id": f"{current_url}#breadcrumb",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": position,
                "name": label,
                "item": absolute_page_url(lang, sub),
            }
            for position, (label, sub) in enumerate(crumbs, start=1)
        ],
    }


def breadcrumb_structured_data(lang: str, crumbs) -> dict:
    """Standalone JSON-LD document for non-home public pages."""
    return {
        "@context": "https://schema.org",
        **breadcrumb_entity(lang, crumbs),
    }


def briefing_metadata(lang: str, view: dict) -> dict:
    """Describe the actual edition, not unrendered briefing notes or raw sources."""
    name = f"{view['date_iso']} {view['title']}"
    items = [item for section in view["sections"] for item in section["items"]]
    if not items:
        return {"title": name, "description": L[lang]["brEmpty"],
                "hreflang": False, "robots_meta": "noindex,follow"}

    url = SITE_ORIGIN + view["url"]
    crumbs = breadcrumb_entity(lang, [
        (L[lang]["siteName"], ""),
        (L[lang]["brIndexTitle"], "briefings/"),
        (name, f"briefings/{view['id']}/"),
    ])
    description = f"{name} · {items[0]['headline']}"
    if view["partial"]:
        description += " · " + L[lang]["brPartial"]
    page = {
        "@type": "CollectionPage", "@id": url, "url": url,
        "name": name, "description": description,
        "inLanguage": "zh-Hant-TW" if lang == "zh" else "en",
        "breadcrumb": {"@id": crumbs["@id"]},
        "mainEntity": {
            "@type": "ItemList", "numberOfItems": len(items),
            "itemListElement": [
                {"@type": "ListItem", "position": i, "name": item["headline"],
                 "url": SITE_ORIGIN + item["url"]}
                for i, item in enumerate(items, 1)
            ],
        },
    }
    return {"title": name, "description": description, "structured_data": {
        "@context": "https://schema.org", "@graph": [page, crumbs]}}


def article_structured_data(lang: str, article: dict, topics=()) -> dict:
    """Google-supported NewsArticle fields, grounded in rendered content."""
    article_url = absolute_page_url(lang, f"news/{article['id']}/")
    publisher_id = f"{SITE_ORIGIN}{BASE_PATH}/#organization"
    article_entity = {
        "@type": "NewsArticle",
        "@id": f"{article_url}#article",
        "mainEntityOfPage": {
            "@type": "WebPage",
            "@id": article_url,
        },
        "url": article_url,
        "isPartOf": {"@id": absolute_page_url(lang, "") + "#website"},
        "publishingPrinciples": absolute_page_url(lang, "editorial-policy/"),
        "headline": article["title"],
        "description": article["summary"] or L[lang]["siteDesc"],
        "datePublished": article["published_iso"],
        "dateModified": article["modified_iso"],
        "inLanguage": "zh-Hant-TW" if lang == "zh" else "en",
        "isAccessibleForFree": True,
        "articleSection": article["cat_label"],
        "author": {
            "@type": "Person" if article.get("author") else "Organization",
            "name": article.get("author") or "SKYTICAL",
            "url": absolute_page_url(lang, "team/" if article.get("author") else "about/"),
        },
        "publisher": {
            "@type": "Organization",
            "@id": publisher_id,
            "name": "SKYTICAL",
            "url": absolute_page_url("zh", ""),
            "logo": {
                "@type": "ImageObject",
                "url": (
                    f"{SITE_ORIGIN}{BASE_PATH}/assets/skytical-mark.svg"
                    f"?v={ASSET_VERSION}"
                ),
            },
        },
    }
    # Only use the filtered, localized links shown in the source box.
    citations = {}
    for source in article["sources"]:
        citations.setdefault(source["url"], {
            "@type": "CreativeWork", "url": source["url"], "name": source["name"],
        })
    article_entity["citation"] = list(citations.values())
    if topics:
        article_entity["about"] = [
            {"@type": "Thing", "name": topic["label"], "url": SITE_ORIGIN + topic["url"]}
            for topic in topics
        ]
    parts = [
        {"@type": "WebPageElement", "name": section["heading"],
         "url": f"{article_url}#roundup-item-{section['item_number']}"}
        for section in article["body_sections"] if section["heading"]
    ]
    if parts:
        article_entity["hasPart"] = parts
    if article.get("image"):
        article_entity["image"] = list(dict.fromkeys(
            p["url"] for p in [article["image"], *(article.get("images") or [])] if p))
    breadcrumbs = breadcrumb_entity(lang, [
        (L[lang]["siteName"], ""),
        (L[lang]["newsTitle"], "news/"),
        (article["title"], f"news/{article['id']}/"),
    ])
    return {
        "@context": "https://schema.org",
        "@graph": [article_entity, breadcrumbs],
    }


def _write_xml(path: Path, root: ET.Element) -> None:
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(path, encoding="utf-8", xml_declaration=True,
               short_empty_elements=True)


def _write_rss_feed(lang: str, localized, slug: str = "") -> None:
    """Publish a localized feed by first publication, including late arrivals."""
    feed_path = f"topics/{slug}/feed.xml" if slug else "feed.xml"
    page_path = f"topics/{slug}/" if slug else "news/"
    topic = TOPICS[slug][lang] if slug else None
    entries = sorted(localized, key=lambda a: a["published_dt"], reverse=True)[:50]
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel")
    title = ("SKYTICAL 航空新聞" if lang == "zh"
             else "SKYTICAL Aviation News")
    description = L[lang]["newsSub"]
    if topic:
        title = f"SKYTICAL {topic['title']}"
        description = topic["description"]
    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = absolute_page_url(lang, page_path)
    ET.SubElement(channel, ET.QName(ATOM_NS, "link"), {
        "rel": "self", "type": "application/rss+xml",
        "href": absolute_page_url(lang, feed_path),
    })
    ET.SubElement(channel, "description").text = description
    ET.SubElement(channel, "language").text = "zh-tw" if lang == "zh" else "en"
    if entries:
        latest = max(article["modified_dt"] for article in entries)
        ET.SubElement(channel, "lastBuildDate").text = format_datetime(
            latest.astimezone(timezone.utc), usegmt=True)
    ET.SubElement(channel, "generator").text = "SKYTICAL static pipeline"

    for article in entries:
        item = ET.SubElement(channel, "item")
        url = absolute_page_url(lang, f"news/{article['id']}/")
        ET.SubElement(item, "title").text = article[lang]["title"]
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid", {"isPermaLink": "true"}).text = url
        summary = article[lang]["summary"] or article[lang]["title"]
        ET.SubElement(item, "description").text = (
            f"{summary} ({article['source']})")
        ET.SubElement(item, "category").text = _bi(
            CATS.get(article["cat"]), lang, article["cat"])
        ET.SubElement(item, "pubDate").text = format_datetime(
            article["published_dt"].astimezone(timezone.utc), usegmt=True)
        ET.SubElement(item, ET.QName(DCTERMS_NS, "modified")).text = article["modified_iso"]
        # RSS source/@url is for an upstream XML feed, not a cited article or PDF.
        for source_url in dict.fromkeys(s["url"] for s in article["sources"]):
            ET.SubElement(item, ET.QName(DCTERMS_NS, "references")).text = source_url
    path = SITE_DIR / rel_path(lang, feed_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_xml(path, root)


def _write_llms_index() -> None:
    """Small optional Markdown directory; RSS and sitemaps carry changing URLs."""
    lines = [
        "# SKYTICAL",
        "",
        "> Aviation news in Traditional Chinese and English, covering Taiwan and global aviation.",
        "",
        "Reports link to their sources. Publication and update times refer to the SKYTICAL "
        "report, not necessarily the event. Briefing cutoffs use Taipei time (UTC+8).",
    ]
    for lang, heading in (("zh", "繁體中文"), ("en", "English")):
        lines.extend(["", f"## {heading}", ""])
        t = L[lang]
        for label, path in [(t["newsTitle"], "news/"), ("RSS", "feed.xml"),
                            (t["brIndexTitle"], "briefings/"), (t["incTitle"], "incidents/"),
                            (t["srcTitle"], "sources/"), (t["policyLink"], "editorial-policy/"),
                            (t["nav"][6], "about/"), (t["nav"][7], "team/")]:
            lines.append(f"- [{label}]({absolute_page_url(lang, path)})")
        for slug, topic in TOPICS.items():
            url = absolute_page_url(lang, f"topics/{slug}/")
            lines.append(f"- [{topic[lang]['title']}]({url}): [RSS]({url}feed.xml)")
    lines.extend(["", "## Optional", "",
                  f"- [Recent news sitemap]({absolute_page_url('zh', 'news-sitemap.xml')})",
                  f"- [Full sitemap]({absolute_page_url('zh', 'sitemap.xml')})"])
    (SITE_DIR / "llms.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def write_search_discovery_files(articles, briefings, now,
                                 commit_records=None, empty_briefings=()) -> None:
    """Write sitemaps, RSS feeds and a crawler policy for the public site."""
    urlset = ET.Element(ET.QName(SITEMAP_NS, "urlset"))
    seen = set()

    def add_url(lang: str, sub: str, modified=None) -> None:
        loc = absolute_page_url(lang, sub)
        if loc in seen:
            return
        seen.add(loc)
        node = ET.SubElement(urlset, ET.QName(SITEMAP_NS, "url"))
        ET.SubElement(node, ET.QName(SITEMAP_NS, "loc")).text = loc
        if modified is not None:
            ET.SubElement(node, ET.QName(SITEMAP_NS, "lastmod")).text = (
                iso_timestamp(modified))

    briefing_modified = [
        _tpe_dt(briefing.get("generated_at") or briefing.get("cutoff_time"))
        for briefing in briefings
    ]
    latest_briefing_modified = (
        max(briefing_modified) if briefing_modified else None)
    static_sections = ("radar/", "incidents/", "sources/", "about/", "team/",
                       "editorial-policy/", "changelog/")
    for lang in ("zh", "en"):
        localized = [
            article for article in articles
            if lang in article["available_languages"]
        ]
        latest_modified = (
            max(article["modified_dt"] for article in localized)
            if localized else None
        )
        add_url(lang, "", latest_modified)
        add_url(lang, "news/", latest_modified)
        _write_rss_feed(lang, localized)
        add_url(lang, "briefings/", latest_briefing_modified)
        for sub in static_sections:
            add_url(lang, sub)
        for sha in (commit_records or {}):
            add_url(lang, f"changelog/commits/{sha}/")
        for slug in TOPICS:
            topic_rows = topic_articles(localized, slug)
            _write_rss_feed(lang, topic_rows, slug)
            topic_modified = (
                max(article["modified_dt"] for article in topic_rows)
                if topic_rows else None
            )
            add_url(lang, f"topics/{slug}/", topic_modified)
        page_count = max(1, math.ceil(len(localized) / NEWS_PAGE_SIZE))
        for page_number in range(2, page_count + 1):
            start = (page_number - 1) * NEWS_PAGE_SIZE
            page_rows = localized[start:start + NEWS_PAGE_SIZE]
            page_modified = max(
                article["modified_dt"] for article in page_rows)
            add_url(lang, f"news/page/{page_number}/", page_modified)
    for briefing in briefings:
        modified = _tpe_dt(briefing.get("generated_at")
                           or briefing.get("cutoff_time"))
        for lang in ("zh", "en"):
            if (lang, briefing.get("briefing_id")) in empty_briefings:
                continue
            add_url(lang, f"briefings/{briefing.get('briefing_id')}/",
                    modified)
    for article in articles:
        for lang in article["available_languages"]:
            add_url(lang, f"news/{article['id']}/", article["modified_dt"])
    _write_xml(SITE_DIR / "sitemap.xml", urlset)

    news_urlset = ET.Element(ET.QName(SITEMAP_NS, "urlset"))
    cutoff = now - timedelta(days=2)
    for article in articles:
        if article["published_dt"] < cutoff:
            continue
        for lang in article["available_languages"]:
            url_node = ET.SubElement(news_urlset, ET.QName(SITEMAP_NS, "url"))
            ET.SubElement(url_node, ET.QName(SITEMAP_NS, "loc")).text = (
                absolute_page_url(lang, f"news/{article['id']}/"))
            news = ET.SubElement(url_node, ET.QName(NEWS_NS, "news"))
            publication = ET.SubElement(
                news, ET.QName(NEWS_NS, "publication"))
            ET.SubElement(publication, ET.QName(NEWS_NS, "name")).text = (
                "SKYTICAL")
            ET.SubElement(publication, ET.QName(NEWS_NS, "language")).text = (
                "zh-tw" if lang == "zh" else "en")
            ET.SubElement(news, ET.QName(
                NEWS_NS, "publication_date")).text = article["published_iso"]
            ET.SubElement(news, ET.QName(
                NEWS_NS, "title")).text = article[lang]["title"]
    _write_xml(SITE_DIR / "news-sitemap.xml", news_urlset)
    _write_llms_index()

    sitemap_url = f"{SITE_ORIGIN}{BASE_PATH}/sitemap.xml"
    news_sitemap_url = f"{SITE_ORIGIN}{BASE_PATH}/news-sitemap.xml"
    (SITE_DIR / "robots.txt").write_text(
        f"User-agent: *\nDisallow: {BASE_PATH}/admin/\nAllow: /\n\n"
        f"Sitemap: {sitemap_url}\nSitemap: {news_sitemap_url}\n",
        encoding="utf-8", newline="\n")


def main() -> int:
    t0 = time.time()
    now = now_utc()

    articles = collect_articles()
    related_ids = related_articles(
        articles, refresh=os.environ.get("SKYTICAL_REFRESH_ARTICLE_EMBEDDINGS") == "true")
    related_ids = rank_coverage(articles, related_ids)
    article_lookup = {article["id"]: article for article in articles}
    published_ids = set(article_lookup)
    redirects = article_redirects(articles)
    flashes = prep_flashes(
        load_json(DATA_DIR / "flashes.json", None),
        published_ids,
        {
            a["id"]: (a["news_dt"], a["news_date_only"])
            for a in articles if a["news_dt"] != a["published_dt"]
        },
        editorial_articles={a["id"]: a for a in articles if a.get("editorial_override")},
        redirects=redirects, article_lookup=article_lookup,
    )
    flashes = major_operational_flashes(flashes, articles, now)
    incident_data = load_json(DATA_DIR / "incidents.json", None)
    incidents = prep_incidents(incident_data, redirects, article_lookup)
    sources = merged_sources(load_json(DATA_DIR / "sources.json", []))
    stats_raw = load_json(DATA_DIR / "stats.json", {})
    if not isinstance(stats_raw, dict):
        stats_raw = {}
    try:
        weekly_cutoff = parse_iso(str(stats_raw.get("updatedUtc"))) - timedelta(days=7)
    except (TypeError, ValueError):
        weekly_cutoff = now - timedelta(days=7)
    # Overrides can land after the hourly statistics were written.
    if isinstance(incident_data, list):
        stats_raw["seriousThisWeek"] = sum(
            _is_weekly_serious_incident(row, weekly_cutoff) for row in incidents)
    else:
        stats_raw.pop("seriousThisWeek", None)
    if stats_raw.get("flightAwareStatus") not in {
            "ok", "unconfigured", "unavailable"}:
        flightaware_raw = load_json(RAW_DIR / "flightaware.json", {})
        if isinstance(flightaware_raw, dict) \
                and flightaware_raw.get("ok") is True:
            fa_stats = flightaware_raw.get("stats")
            if isinstance(fa_stats, dict):
                for key in ("delaysWorldwide", "cancellationsWorldwide"):
                    value = fa_stats.get(key)
                    if isinstance(value, (int, float)) \
                            and not isinstance(value, bool):
                        stats_raw[key] = value
            stats_raw["flightAwareStatus"] = (
                "ok" if all(key in stats_raw for key in (
                    "delaysWorldwide", "cancellationsWorldwide"))
                else "unavailable")
        elif isinstance(flightaware_raw, dict) and str(
                flightaware_raw.get("error") or "") == "AEROAPI_KEY not set":
            stats_raw["flightAwareStatus"] = "unconfigured"
        else:
            stats_raw["flightAwareStatus"] = "unavailable"
    briefings = collect_briefings()
    brief_rows = [r for r in (load_json(
        DATA_DIR / "briefings" / "index.json", {}).get("briefings") or [])
        if isinstance(r, dict)]
    latest_row = latest_briefing(brief_rows)
    expected_guarded_pages = (
        sum(len(article["available_languages"]) for article in articles)
        + (2 * len(briefings))
    )
    changelog_raw = load_json(
        Path(__file__).resolve().parent.parent
        / "config" / "changelog.json", {})
    commit_records_raw = load_json(
        Path(__file__).resolve().parent.parent
        / "config" / "commit-records.json", {})
    changelog_shas = [
        str(item.get("commit"))
        for item in changelog_raw.get("entries", [])
        if isinstance(item, dict)
        and isinstance(item.get("commit"), str)
        and _CHANGELOG_COMMIT_RE.fullmatch(item["commit"])
    ] if isinstance(changelog_raw, dict) else []
    commit_records = commit_records_view(
        commit_records_raw, changelog_shas)

    # clean output tree
    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR, ignore_errors=True)
    (SITE_DIR / "assets").mkdir(parents=True, exist_ok=True)
    if STATIC_DIR.is_dir():
        for f in STATIC_DIR.iterdir():
            if f.is_file():
                shutil.copy2(f, SITE_DIR / "assets" / f.name)
                if f.name.startswith("a-"):
                    public_name = public_article_id(f.name)
                    if public_name != f.name:
                        existing = STATIC_DIR / public_name
                        if existing.exists() and existing.read_bytes() != f.read_bytes():
                            raise ValueError(f"public image URL collision: {public_name}")
                        shutil.copy2(f, SITE_DIR / "assets" / public_name)
    if PUBLIC_DIR.is_dir():
        for f in PUBLIC_DIR.iterdir():
            if f.is_file():
                shutil.copy2(f, SITE_DIR / f.name)
    record_dir = SITE_DIR / "commit-records"
    record_dir.mkdir(parents=True, exist_ok=True)
    for sha, record in commit_records.items():
        (record_dir / f"{sha}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")
    latest = max((a["published_dt"] for a in articles), default=None)
    writer = stats_raw.get("newsWriter")
    writer = writer if isinstance(writer, dict) else {}
    (SITE_DIR / "news-status.json").write_text(json.dumps({
        "latestPublicationUtc": latest.isoformat() if latest else None,
        "writerCheckedUtc": writer.get("updatedUtc"),
        "writerStatus": writer.get("status"),
    }, separators=(",", ":")), encoding="utf-8")
    index_version = write_search_index(SITE_DIR / "search-index.json",
                                       search_index_payload(articles, now, redirects))
    (SITE_DIR / "search-aliases.json").write_text(
        json.dumps(search_aliases_payload(), ensure_ascii=False,
                   separators=(",", ":")),
        encoding="utf-8", newline="\n")

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )

    tpe_now = now.astimezone(TPE)
    build = {
        "date": tpe_now.strftime("%Y-%m-%d %a").upper(),
        "utc_hm": clock_12(now),
        "tpe_hm": clock_12(tpe_now),
        "stamp": f"{now:%Y-%m-%d} {clock_12(now)}",
        "search_version": index_version,
        "header_search_headlines": {
            lang: header_search_headline_hints(articles, lang) for lang in ("zh", "en")
        },
    }
    cat_keys = ["all", "safety", "reg", "biz", "ops", "mil", "feature", "column"]
    sev_keys = ["week", "all", "acc", "ser", "inc"]
    pages = 0
    failed = 0

    # Free no-API fallback: with no articles published yet, surface raw
    # source headlines instead of an empty page.
    agg_items = [] if articles else collect_agg_items(now)

    empty_briefings = set()
    for lang in ("zh", "en"):
        t = L[lang]
        agg = False
        lang_articles = [
            a for a in articles if lang in a["available_languages"]]
        views = [art_view(a, lang) for a in lang_articles]
        focus_articles = taiwan_focus_articles(lang_articles, now, limit=1)
        focus_ids = {article["id"] for article in focus_articles}
        headline_articles = headline_carousel_articles(lang_articles, now)
        headline_views = []
        for article in headline_articles:
            view = art_view(article, lang)
            view["focus"] = article["id"] in focus_ids
            view["hero_date"] = article["news_dt"].astimezone(TPE).strftime("%m/%d")
            headline_views.append(view)
        major_ids = {article["id"] for article in
                     major_operational_articles(lang_articles, now)}
        priority_ids = focus_ids | major_ids
        hero_candidates = [hero_rotation_view(view, lang)
                           for view in headline_views]
        if views:
            fl = flash_view(flashes, lang, priority_ids)
            hero = headline_views[0] if headline_views else views[0]
            # Latest news must include headline stories in source-date order,
            # even when the same article is also visible in the carousel.
            feed = views[:HOME_FEED_LIMIT]
        elif agg_items:
            agg = True
            av = agg_view(agg_items, lang)
            fl = agg_flashes(av)
            hero = av[0]
            hero_candidates = []
            feed = av[1:1 + HOME_FEED_LIMIT]
        else:
            fl = flash_view(flashes, lang, priority_ids)
            hero = None
            hero_candidates = []
            feed = []
        # ticker items stay structured so the marquee can link each flash
        # to its story (owner request: clickable, no underline)
        ticker = [{"time": f.get("time"), "text": f.get("text"),
                   "url": f.get("url"), "hot": bool(f.get("hot")),
                   "pinned": bool(f.get("pinned")),
                   "priority": bool(f.get("priority")),
                   "external": bool(f.get("external"))} for f in fl]
        sv = stats_views(stats_raw, lang)

        bviews = [brief_view(b, lang, t, published_ids, article_lookup, redirects) for b in briefings]
        latest_brief = None
        if latest_row:
            latest_brief = next(
                (bv for bv in bviews
                 if bv["id"] == latest_row.get("briefing_id")), None)

        home_title = ("SKYTICAL 航空新聞｜臺灣與全球即時航空快訊"
                      if lang == "zh"
                      else "SKYTICAL Aviation News | Taiwan and Global Updates")
        ctx = base_ctx(lang, "home", "", title=home_title,
                       description=t["siteDesc"], ticker=ticker, build=build)
        ctx["structured_data"] = website_structured_data(lang)
        ctx.update(hero=hero, hero_candidates=hero_candidates,
                   hero_rotation_seconds=HERO_ROTATION_SECONDS,
                   hero_major_pinned=bool(hero and hero.get("id") in major_ids),
                   feed=feed, flashes=fl, agg=agg,
                   taiwan_focus=[art_view(article, lang) for article in
                                 taiwan_sidebar_articles(lang_articles, now)],
                   taiwan_topic_url=page_url(lang, "topics/taiwan-aviation/"),
                   source_status=source_status_view(sources, now, lang),
                   stats=sv["tiles"], otp=sv["otp"], fleet=sv["fleet"],
                   delays=sv["delays"], stats_note=sv["note"],
                   cat_seg=list(zip(cat_keys, t["cats"])),
                   latest_brief=latest_brief)
        render(env, "home.html", rel_path(lang, "index.html"), ctx)
        pages += 1

        page_count = max(1, math.ceil(len(views) / NEWS_PAGE_SIZE))
        # Expose the whole timeline from /news/ without a long chain of Next links.
        archive = []
        for offset in range(0, len(views), NEWS_PAGE_SIZE):
            number = len(archive) + 1
            rows = lang_articles[offset:offset + NEWS_PAGE_SIZE]
            first = rows[0]["news_dt"].astimezone(TPE).date()
            last = rows[-1]["news_dt"].astimezone(TPE).date()
            archive.append({
                "number": number,
                "url": page_url(lang, "news/" if number == 1 else f"news/page/{number}/"),
                "dates": str(first) if first == last else f"{last} – {first}",
            })
        for page_number in range(1, page_count + 1):
            start = (page_number - 1) * NEWS_PAGE_SIZE
            end = start + NEWS_PAGE_SIZE
            sub = ("news/" if page_number == 1
                   else f"news/page/{page_number}/")
            previous_sub = ("news/" if page_number == 2
                            else f"news/page/{page_number - 1}/")
            next_sub = f"news/page/{page_number + 1}/"
            news_ctx = base_ctx(
                lang, "news", sub,
                title=(f"{t['newsTitle']}｜{t['siteName']}"
                       if page_number == 1 else
                       f"{t['newsTitle']} · {t['pageLabel'].format(page=page_number, pages=page_count)}｜{t['siteName']}"),
                description=(t["newsSub"] if page_number == 1 else
                             f"{archive[page_number - 1]['dates']} · {t['newsSub']}"),
                ticker=ticker, build=build)
            news_ctx.update(
                articles=views[start:end], count=len(views),
                archive=archive,
                page_number=page_number, page_count=page_count,
                previous_url=(page_url(lang, previous_sub)
                              if page_number > 1 else None),
                next_url=(page_url(lang, next_sub)
                          if page_number < page_count else None),
                previous_abs_url=(absolute_page_url(lang, previous_sub)
                                  if page_number > 1 else None),
                next_abs_url=(absolute_page_url(lang, next_sub)
                              if page_number < page_count else None),
            )
            news_crumbs = [
                (t["siteName"], ""),
                (t["newsTitle"], "news/"),
            ]
            if page_number > 1:
                news_crumbs.append((
                    t["pageLabel"].format(
                        page=page_number, pages=page_count),
                    sub,
                ))
            news_ctx["structured_data"] = breadcrumb_structured_data(
                lang, news_crumbs)
            out_rel = ("news/index.html" if page_number == 1
                       else f"news/page/{page_number}/index.html")
            render(env, "news_index.html", rel_path(lang, out_rel), news_ctx)
            pages += 1

        article_topics = {}
        for slug, topic in TOPICS.items():
            topic_rows = topic_articles(lang_articles, slug)
            topic_views = [art_view(article, lang) for article in topic_rows]
            copy = topic[lang]
            topic_path = f"topics/{slug}/"
            topic_link = {"slug": slug, "url": page_url(lang, topic_path),
                          "label": copy["title"]}
            for row in topic_rows:
                article_topics.setdefault(row["id"], []).append(topic_link)
            ctx = base_ctx(
                lang, "topics", topic_path,
                title=f"{copy['title']}｜{t['siteName']}",
                description=copy["description"], ticker=ticker, build=build)
            ctx["structured_data"] = breadcrumb_structured_data(lang, [
                (t["siteName"], ""),
                (copy["title"], f"topics/{slug}/"),
            ])
            ctx.update(topic=copy, articles=topic_views, count=len(topic_views),
                       topic_feed_url=page_url(lang, f"{topic_path}feed.xml"))
            render(env, "topic.html",
                   rel_path(lang, f"topics/{slug}/index.html"), ctx)
            pages += 1

        ctx = base_ctx(
            lang, "search", "search/",
            title=f"{t['siteName']} — {t['searchTitle']}",
            description=t["searchSub"], ticker=ticker, build=build, hreflang=False)
        ctx["robots_meta"] = "noindex,follow"
        ctx["search_index_url"] = (
            f"{BASE_PATH}/search-index.json?v={ASSET_VERSION}")
        render(env, "search.html", rel_path(lang, "search/index.html"), ctx)
        pages += 1

        for bv in bviews:
            try:
                meta = briefing_metadata(lang, bv)
                ctx = base_ctx(lang, "briefings", f"briefings/{bv['id']}/",
                               title=meta["title"], description=meta["description"],
                               ticker=ticker, build=build)
                ctx.update(meta)
                if not bv["total"]:
                    empty_briefings.add((lang, bv["id"]))
                ctx["b"] = bv
                ctx["briefing_navigation"] = briefing_navigation(bv, bviews, lang)
                ctx["fallback_image_url"] = f"{BASE_PATH}/assets/skytical-social.png?v={ASSET_VERSION}"
                render(env, "briefing.html",
                       rel_path(lang, f"briefings/{bv['id']}/index.html"), ctx)
                pages += 1
            except Exception as exc:  # one bad briefing must not kill the build
                failed += 1
                print(f"build: briefing {bv['id']} ({lang}) failed: {exc}")

        months = {}
        for bv in bviews:  # newest cutoff first; keep gaps in the publication calendar
            day = bv["date_iso"]
            months.setdefault(day[:7], {}).setdefault(day, []).append(bv)
        ctx = base_ctx(lang, "briefings", "briefings/",
                       title=f"{t['brIndexTitle']}｜{t['siteName']}",
                       description=t["brIndexSub"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["brIndexTitle"], "briefings/"),
        ])
        ctx["months"] = months
        ctx["b"] = latest_brief or (bviews[0] if bviews else None)
        ctx["briefing_navigation"] = briefing_navigation(ctx["b"], bviews, lang) if ctx["b"] else None
        ctx["fallback_image_url"] = f"{BASE_PATH}/assets/skytical-social.png?v={ASSET_VERSION}"
        render(env, "briefings.html",
               rel_path(lang, "briefings/index.html"), ctx)
        pages += 1

        airline_cfg = load_json(
            Path(__file__).resolve().parent.parent
            / "config" / "airline_icao_codes.json", {})
        airline_names = {
            str(row.get("icao_code") or "").upper():
                (row.get("airline_name_zh_tw") if lang == "zh"
                 else row.get("airline_name_en"))
            for row in (airline_cfg.get("airlines") or [])
            if isinstance(row, dict) and row.get("active", True)
               and row.get("icao_code")
        }
        airline_iata_codes = {
            str(row.get("icao_code") or "").upper():
                str(row.get("iata_code") or "").upper()
            for row in (airline_cfg.get("airlines") or [])
            if isinstance(row, dict) and row.get("active", True)
               and row.get("icao_code") and row.get("iata_code")
        }
        airline_iata_names = {
            str(row.get("iata_code") or "").upper():
                (row.get("airline_name_zh_tw") if lang == "zh"
                 else row.get("airline_name_en"))
            for row in (airline_cfg.get("airlines") or [])
            if isinstance(row, dict) and row.get("active", True)
               and row.get("iata_code")
        }
        airline_iata_aliases = {
            str(alias).strip().upper(): str(row.get("iata_code") or "").upper()
            for row in (airline_cfg.get("airlines") or [])
            if isinstance(row, dict) and row.get("active", True)
               and row.get("iata_code")
            for alias in (row.get("legacy_iata_codes") or [])
            if str(alias).strip()
        }
        type_cfg = load_json(
            Path(__file__).resolve().parent.parent
            / "config" / "aircraft_types.json", {})
        aircraft_types = type_cfg.get("types") or {}
        airport_cfg = load_json(
            Path(__file__).resolve().parent.parent
            / "config" / "tw_civil_airports.json", {})
        radar_airports = [
            {
                "icao": row.get("icao"), "iata": row.get("iata"),
                "name": (row.get("name_zh") if lang == "zh"
                         else row.get("name_en")),
                "lat": row.get("lat"), "lon": row.get("lon"),
            }
            for row in (airport_cfg.get("airports") or [])
            if isinstance(row, dict) and row.get("enabled", True)
               and isinstance(row.get("lat"), (int, float))
               and isinstance(row.get("lon"), (int, float))
        ]
        ctx = base_ctx(
            lang, "radar", "radar/",
            title=f"{t['radarTitle']}｜{t['siteName']}",
            description=t["radarSub"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["radarTitle"], "radar/"),
        ])
        ctx.update(
            airline_names=airline_names,
            airline_iata_codes=airline_iata_codes,
            airline_iata_names=airline_iata_names,
            airline_iata_aliases=airline_iata_aliases,
            aircraft_types=aircraft_types,
            radar_airports=radar_airports,
        )
        render(env, "radar.html", rel_path(lang, "radar/index.html"), ctx)
        pages += 1

        for a, v in zip(lang_articles, views):
            try:
                ctx = base_ctx(lang, "news", f"news/{a['id']}/",
                               title=f"{v['title']}｜{t['siteName']}",
                               description=v["summary"] or t["siteDesc"],
                               ticker=ticker, build=build,
                               alternate_languages=a["available_languages"])
                ctx["og_type"] = "article"
                if v.get("image"):
                    ctx["social_image_abs_url"] = v["image"]["url"]
                    ctx["social_image_alt"] = (
                        v["image"].get("subject") or v["title"])
                    ctx["social_image_width"] = None
                    ctx["social_image_height"] = None
                    ctx["social_image_type"] = None
                ctx["article_topics"] = article_topics.get(a["id"], [])
                ctx["structured_data"] = article_structured_data(lang, v, ctx["article_topics"])
                if v.get("image"):
                    v["image_srcset"] = commons_srcset(v["image"]["url"])
                ctx["a"] = v
                ctx["related_articles"] = [
                    {"title": article_lookup[article_id][lang]["title"],
                     "url": page_url(lang, f"news/{article_id}/")}
                    for article_id in related_ids.get(a["id"], ())
                    if lang in article_lookup[article_id]["available_languages"]
                    and article_lookup[article_id][lang]["title"] != v["title"]
                ][:3]
                render(env, "article.html",
                       rel_path(lang, f"news/{a['id']}/index.html"), ctx)
                legacy_ids = list(a.get("redirect_from", []))
                if public_article_id(a["id"]) != a["id"]:
                    legacy_ids.append(a["id"])
                for legacy_id in legacy_ids:
                    target = page_url(lang, f"news/{a['id']}/")
                    # Bypass rel_path: the legacy path is a redirect only.
                    legacy_path = (("en/" if lang == "en" else "")
                                   + f"news/{legacy_id}/index.html")
                    render(env, "article-redirect.html", legacy_path, {
                        "html_lang": "zh-Hant-TW" if lang == "zh" else "en",
                        "target": target,
                        "target_abs": SITE_ORIGIN + target,
                    })
                pages += 1
            except Exception as exc:  # degrade: one bad article must not kill the build
                failed += 1
                print(f"build: article {a['id']} ({lang}) failed: {exc}")

        rows = inc_view(incidents, lang, weekly_cutoff, published_ids, article_lookup)
        ctx = base_ctx(lang, "incidents", "incidents/",
                       title=f"{t['incTitle']}｜{t['siteName']}",
                       description=t["incSub"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["incTitle"], "incidents/"),
        ])
        ctx.update(rows=rows, count=len(rows),
                   sev_seg=list(zip(sev_keys, t["sevs"])))
        render(env, "incidents.html", rel_path(lang, "incidents/index.html"), ctx)
        pages += 1

        ctx = base_ctx(lang, "sources", "sources/",
                       title=f"{t['srcTitle']}｜{t['siteName']}",
                       description=t["srcSub"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["srcTitle"], "sources/"),
        ])
        ctx.update(rows=sources_rows_view(sources, lang, now))
        render(env, "sources.html", rel_path(lang, "sources/index.html"), ctx)
        pages += 1

        ctx = base_ctx(lang, "about", "about/",
                       title=f"{t['aboutTitle']}｜{t['siteName']}",
                       description=ABOUT[lang]["intro"][0], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["aboutTitle"], "about/"),
        ])
        ctx.update(about=ABOUT[lang])
        render(env, "about.html", rel_path(lang, "about/index.html"), ctx)
        pages += 1

        team_data = load_json(CONFIG_DIR / "team.json", {})
        team = team_data[lang]
        ctx = base_ctx(lang, "team", "team/",
                       title=f"{team['title']}｜{t['siteName']}",
                       description=team["description"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""), (team["title"], "team/"),
        ])
        ctx.update(team=team, team_sections=[
            {**section, "body": [
                team_paragraph_parts(paragraph, team_data["artistLinks"])
                for paragraph in section["body"]
            ]} for section in team["sections"]
        ])
        render(env, "team.html", rel_path(lang, "team/index.html"), ctx)
        pages += 1

        policy = EDITORIAL_POLICY[lang]
        ctx = base_ctx(
            lang, "policy", "editorial-policy/",
            title=f"{policy['title']}｜{t['siteName']}",
            description=policy["description"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (policy["title"], "editorial-policy/"),
        ])
        ctx.update(policy=policy,
                   contact_url="mailto:kass09221477@gmail.com")
        render(env, "editorial-policy.html",
               rel_path(lang, "editorial-policy/index.html"), ctx)
        pages += 1

        ctx = base_ctx(
            lang, "changelog", "changelog/",
            title=f"{t['changeTitle']}｜{t['siteName']}",
            description=t["changeSub"], ticker=ticker, build=build)
        ctx["structured_data"] = breadcrumb_structured_data(lang, [
            (t["siteName"], ""),
            (t["changeTitle"], "changelog/"),
        ])
        ctx.update(changelog=changelog_view(
            changelog_raw, lang, t["changeKinds"]))
        render(env, "changelog.html",
               rel_path(lang, "changelog/index.html"), ctx)
        pages += 1

        for sha, record in commit_records.items():
            sub = f"changelog/commits/{sha}/"
            record_ctx = base_ctx(
                lang, "changelog", sub,
                title=f"{sha[:7]}｜{t['commitRecordTitle']}｜{t['siteName']}",
                description=t["changeNotice"], ticker=ticker, build=build)
            record_ctx["commit_record"] = record
            record_ctx["raw_record_url"] = f"{BASE_PATH}/commit-records/{sha}.json"
            record_ctx["structured_data"] = breadcrumb_structured_data(lang, [
                (t["siteName"], ""),
                (t["changeTitle"], "changelog/"),
                (t["commitRecordTitle"], sub),
            ])
            render(env, "commit_record.html",
                   rel_path(lang, f"{sub}index.html"), record_ctx)
            pages += 1

    pages += render_usage_dashboard(env, build)
    pages += render_manual_workbench(env, build)
    pages += render_admin_page(env, SITE_DIR, ARTICLES_DIR, BASE_PATH)

    # 404 (zh chrome, bilingual body), served by GitHub Pages from the root
    ctx = base_ctx("zh", "none", "404.html", title=f"{L['zh']['siteName']} — 404",
                   description=L["zh"]["siteDesc"], ticker="", build=build,
                   hreflang=False)
    ctx["robots_meta"] = "noindex,follow"
    ctx["latest"] = [art_view(row, "zh") for row in
                     [a for a in articles if "zh" in a["available_languages"]][:4]]
    render(env, "404.html", "404.html", ctx)
    pages += 1

    ctx = base_ctx("en", "none", "404.html", title=f"{L['en']['siteName']} — 404",
                   description=L["en"]["siteDesc"], ticker="", build=build,
                   hreflang=False)
    ctx["robots_meta"] = "noindex,follow"
    ctx["latest"] = [art_view(row, "en") for row in
                     [a for a in articles if "en" in a["available_languages"]][:4]]
    render(env, "404.html", "en/404.html", ctx)
    pages += 1

    # Never promote a partial render or publish references to missing stories.
    if not failed:
        write_search_discovery_files(articles, briefings, now, commit_records, empty_briefings)

    catastrophic = render_failures_are_catastrophic(
        failed, expected_guarded_pages)
    print(f"build: {len(articles)} articles, {len(flashes)} flashes, "
          f"{len(incidents)} incidents, {pages} pages, {failed} failed "
          f"-> {SITE_DIR} (base='{BASE_PATH}') in {time.time() - t0:.2f}s")
    if catastrophic:
        ratio = failed / expected_guarded_pages if expected_guarded_pages else 1.0
        print(
            "::error::Build blocked: render failures exceeded the safety "
            f"budget ({failed}/{expected_guarded_pages}, {ratio:.2%}; "
            f"limits: {MAX_TOLERATED_RENDER_FAILURES} pages and "
            f"{MAX_TOLERATED_RENDER_FAILURE_RATIO:.0%})"
        )
        return 1
    if failed:
        print("::error::Incomplete publication manifest. Retaining the last deployed site.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
