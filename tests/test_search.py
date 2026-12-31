"""Offline regression checks for SKYTICAL's static full-text news search."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import build  # noqa: E402
from site_snapshot import ensure_site
from text_spacing import compact_text


def sample_article(title: str, *, en_title: str = "Airline search alias test",
                   airlines=()):
    return build.prep_article({
        "id": "a-search-alias-test",
        "publishedUtc": "2026-08-10T00:00:00Z",
        "cat": "ops",
        "primarySource": "Test source",
        "zh": {
            "title": title,
            "summary": "測試航空公司別名搜尋。",
            "body": ["航機抵達臺灣桃園國際機場。"],
        },
        "en": {
            "title": en_title,
            "summary": "Testing airline aliases in search.",
            "body": ["The aircraft arrived at Taoyuan Airport."],
        },
        "entities": {"airlines": list(airlines)},
        "sources": [{"name": "Test source", "url": "https://example.com/news"}],
    })


def normalize_search_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[^\w]+", " ", value).strip()


def suggestion_has_result(prompt: str, items: list[dict]) -> bool:
    terms = normalize_search_text(prompt).split()
    minimum_matches = len(terms)

    def matches(item: dict, required: int) -> bool:
        values = [
            item.get("id", ""), item.get("source", ""),
            item.get("date", ""), item.get("published", ""),
            item.get("search", ""),
        ]
        for field in ("title", "summary", "category"):
            localized = item.get(field, {})
            if isinstance(localized, dict):
                values.extend((localized.get("zh", ""), localized.get("en", "")))
            else:
                values.append(localized)
        haystack = normalize_search_text(" ".join(values))
        return sum(term in haystack for term in terms) >= required

    if any(matches(item, minimum_matches) for item in items):
        return True
    return len(terms) >= 3 and any(
        matches(item, minimum_matches - 1) for item in items)


def test_public_model_search_index():
    article = sample_article("華航新增航班")
    aliases = build.load_search_alias_groups()
    for writer, supplied, expected in [
        ("openai:gpt-6", None, ["GPT 6"]),
        ("manual:GPT 6.1 Sol", None, ["GPT 6.1 Sol"]),
        ("openai:gpt-6.1-sol", None, ["GPT 6.1 Sol"]),
        ("scheduled:ChatGPT", ["ChatGPT"], ["GPT 6.2 Sol"]),
        ("scheduled:Codex • GPT-6", ["Codex • GPT-6"], ["GPT 6.2 Sol"]),
        ("wechat:Deepseek-v4-flash", None, ["DeepSeek V4.1 Flash"]),
        ("nvidia:deepseek-ai/deepseek-v4-pro", None, ["DeepSeek V4.1 Flash"]),
        ("manual:owner", ["DeepSeek", "DeepSeek V4 Pro"], ["DeepSeek V4.1 Flash"]),
        ("manual:owner", ["GPT 6", "GPT 6.1 Sol"], ["GPT 6", "GPT 6.1 Sol"]),
        (None, None, []),
    ]:
        article["writer_model"] = build.writer_model(writer, supplied)
        item = build.search_index_item(article, aliases)
        assert item["models"] == expected
        assert "fallback" not in json.dumps(item, ensure_ascii=False).lower()
        assert "openai:" not in json.dumps(item, ensure_ascii=False).lower()


def main() -> None:
    test_public_model_search_index()
    aliases = build.load_search_alias_groups()
    assert len(aliases) >= 25
    catalog = build.load_airline_search_catalog()
    assert catalog["iata"]["DE"] == "CFG"
    assert catalog["icao"]["CFG"] == "CFG"
    assert catalog["icao"]["ASV"] == "ASV"
    assert catalog["iata"]["AV"] == "AVA"
    assert catalog["icao"]["AVA"] == "AVA"
    for title in ("哥倫比亞航空新增航班", "亞維安卡航空新增航班", "Avianca adds flights"):
        avianca = build.search_index_item(sample_article(title), aliases,
                                          airline_catalog=catalog)
        assert "AVA" in avianca["airlines"]
    unrelated = build.search_index_item(sample_article(
        "New flights available", en_title="New flights available"), aliases,
        airline_catalog=catalog)
    assert "AVA" not in unrelated["airlines"]
    assert "ASV" in catalog["identities"]
    assert "9S" not in catalog["iata"]

    condor = build.search_index_item(sample_article(
        "Condor A320因宵禁被拒降法蘭克福",
        en_title="Condor A320 denied landing at Frankfurt",
        airlines=("Condor",),
    ), aliases, airline_catalog=catalog)
    etihad = build.search_index_item(sample_article(
        "阿提哈德航空推出Beyond Borders全新客艙體驗",
        en_title="Etihad Airways unveils Beyond Borders cabin experience",
        airlines=("Etihad Airways",),
    ), aliases, airline_catalog=catalog)
    assert condor["airlines"] == ["CFG"]
    assert "CFG" not in etihad["airlines"]
    assert "ETD" in etihad["airlines"]

    formal = build.search_index_item(sample_article("中華航空新增航班"), aliases)
    formal_search = formal["search"]
    assert "中華航空" in formal_search
    assert "華航" in formal_search
    assert "china airlines" in formal_search
    assert "桃園機場" in formal_search
    assert "taoyuan airport" in formal_search
    assert "rctp" in formal_search
    assert "tpe" in formal_search

    short = build.search_index_item(sample_article("華航新增航班"), aliases)
    assert "中華航空" in short["search"]
    assert "china airlines" in short["search"]

    suggested = build.search_index_item(
        sample_article("維珍澳洲航空班機爆乘客滋擾"), aliases,
        ("維珍澳洲航班乘客事件", "Virgin Australia passenger incident"),
    )
    assert "維珍澳洲航班乘客事件" in suggested["search"]
    assert "virgin australia passenger incident" in suggested["search"]

    # Short Latin aliases require token boundaries: ordinary words must not
    # accidentally activate an airline group.
    assert "中華航空" not in build.expand_search_aliases(
        "The local calendar was updated.", aliases)

    ensure_site(build)
    payload = json.loads(
        (ROOT / "site" / "search-index.json").read_text(encoding="utf-8"))
    alias_payload = json.loads(
        (ROOT / "site" / "search-aliases.json").read_text(encoding="utf-8"))
    assert payload["version"] == 2
    assert payload["count"] == len(payload["items"]) == len(build.collect_articles())
    assert payload["items"]
    assert all(row["search"] and row["url"] for row in payload["items"])
    assert payload["airlineCodes"]["iata"]["DE"] == "CFG"
    assert payload["airlineCodes"]["icao"]["CFG"] == "CFG"
    assert payload["airlineCodes"]["icao"]["ASV"] == "ASV"
    assert "9S" not in payload["airlineCodes"]["iata"]
    items_by_id = {row["id"]: row for row in payload["items"]}
    client_search = subprocess.run(
        [
            "node",
            "-e",
            r"""
const assert = require("assert").strict;
const search = require("./static/search.js");
const index = require("./site/search-index.json");
const result = search.searchRecords(
  index.items,
  "SAS SK916折返紐瓦克",
  index.airlineCodes,
  "zh"
);
assert.ok(
  result.matches.some(({record}) => record.id === "a-sas-sk916-jfk-turnback-20261025"),
  JSON.stringify({
    queryTerms: search.queryTerms("SAS SK916折返紐瓦克"),
    matchIds: result.matches.map(({record}) => record.id)
  })
);
const electionId = "a-20261126-0847-taiwan-caa-says-some-island-flights-are";
for (const [lang, question] of [
  ["zh", "選舉返鄉期間，離島航班的訂位情況如何？"],
  ["en", "How full are island flights for election travel?"]
]) {
  const {matches} = search.searchRecords(index.items, question, index.airlineCodes, lang);
  assert.equal(matches[0]?.record.id, electionId, question);
}
for (const query of ["JX", "CAL", "AA1494", "A350", "TPE", "GPT 6.1 Sol"]) {
  for (const lang of ["zh", "en"]) {
    const {matches} = search.searchRecords(index.items, query, index.airlineCodes, lang);
    assert.ok(matches.length, query + " (" + lang + ")");
  }
}
""",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert client_search.returncode == 0, (
        client_search.stdout + client_search.stderr)
    live_condor = items_by_id[
        "a-20260915-0811-simple-flying-reports-condor-a320-missed"]
    beyond_borders = items_by_id[
        "a-20260916-0014-etihad-airways-unveils-beyond-borders-ca"]
    assert "CFG" in live_condor["airlines"]
    assert "CFG" not in beyond_borders["airlines"]
    assert "ETD" in beyond_borders["airlines"]
    assert any(
        "中華航空" in row["search"] and "華航" in row["search"]
        for row in payload["items"]
    )
    assert alias_payload["version"] == 1
    assert ["中華航空", "華航", "China Airlines"] in alias_payload["groups"]

    zh = (ROOT / "site" / "search" / "index.html").read_text(encoding="utf-8")
    en = (ROOT / "site" / "en" / "search" / "index.html").read_text(
        encoding="utf-8")
    home = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    article = (ROOT / "site" / "news" / live_condor["id"] / "index.html").read_text(
        encoding="utf-8")
    script = (ROOT / "static" / "search.js").read_text(encoding="utf-8")
    highlight_script = (ROOT / "static" / "highlight.js").read_text(
        encoding="utf-8")
    app_script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "site.css").read_text(encoding="utf-8")

    assert 'id="news-search-input"' in zh
    assert 'data-search-placeholders=' in zh
    zh_placeholders = json.loads(re.search(
        r"data-search-placeholders='([^']+)'", zh).group(1))
    en_placeholders = json.loads(re.search(
        r"data-search-placeholders='([^']+)'", en).group(1))
    local_headlines = build.collect_articles()
    for lang, placeholders in (("zh", zh_placeholders), ("en", en_placeholders)):
        headline_hints = build.header_search_headline_hints(local_headlines, lang)
        assert headline_hints
        assert placeholders == [*headline_hints, *build.header_search_placeholders(lang)]
    for lang, page, placeholders in (
        ("zh", zh, zh_placeholders), ("en", en, en_placeholders),
    ):
        hints = json.loads(re.search(
            r"data-search-hint-queries='([^']+)'", page).group(1))
        code_hints = build.L[lang]["headerSearchHintQueries"]
        headline_hints = build.header_search_headline_hints(local_headlines, lang)
        assert hints == {**headline_hints, **code_hints}
        headline_display = json.loads(re.search(
            r"data-search-headlines='([^']+)'", page).group(1))
        assert headline_display == {
            example: build.compact_text(" ".join(title.split()))
            for example, title in headline_hints.items()
        }
        assert all(title.startswith(example) for example, title in headline_display.items())
        assert not set(code_hints) & headline_display.keys()
        assert set(code_hints.values()) == {"JX", "CAL", "AA1494", "A350", "TPE", "GPT 6.1 Sol"}
        indexed_titles = {row["title"][lang] for row in payload["items"] if lang in row["url"]}
        assert set(headline_hints.values()) <= indexed_titles
        questions = [prompt for prompt in placeholders if prompt not in hints]
        assert all(build.is_search_question(prompt, lang) for prompt in questions)
        assert all(suggestion_has_result(prompt, payload["items"]) for prompt in questions)
    prompt_rows = build.daily_search_prompt_rows()
    for article_id, zh_prompt, en_prompt in prompt_rows:
        article_id = build.public_article_id(article_id)
        if article_id not in items_by_id:
            # An archived prompt must have a real redirect and a searchable target.
            assert re.fullmatch(r"a-[a-zA-Z0-9_-]+", article_id)
            legacy = ROOT / "site" / "news" / article_id / "index.html"
            target = re.search(r'content="0;url=/news/([a-zA-Z0-9_-]+)/"',
                               legacy.read_text(encoding="utf-8"))
            assert target
            article_id = target[1]
        assert article_id in items_by_id
        indexed = items_by_id[article_id]["search"]
        assert normalize_search_text(zh_prompt) in indexed
        assert normalize_search_text(en_prompt) in indexed
    alias_rows = build.search_prompt_alias_rows()
    assert (
        "a-20260913-0748-virgin-australia-passengers-restrained-a",
        "維珍澳洲航班乘客事件",
        "Virgin Australia passenger incident",
    ) in alias_rows
    historical = items_by_id[
        "a-20260913-0748-virgin-australia-passengers-restrained-a"]
    assert "維珍澳洲航班乘客事件" in historical["search"]
    assert "virgin australia passenger incident" in historical["search"]
    for article_id, zh_prompt, en_prompt in alias_rows:
        article_id = build.public_article_id(article_id)
        if article_id not in items_by_id:
            continue
        indexed = items_by_id[article_id]["search"]
        assert normalize_search_text(zh_prompt) in indexed
        assert normalize_search_text(en_prompt) in indexed
    assert suggestion_has_result(
        "亞馬遜空運 貨機 邁阿密 衝出跑道", payload["items"])
    assert zh.count('id="news-search-form"') == 1
    assert 'class="header-search-form"' in home
    assert 'class="header-search-form"' in article
    assert 'data-article-body' in article
    assert 'data-search-aliases-url="/search-aliases.json"' in article
    assert re.search(r'/assets/highlight\.js\?v=[0-9a-f]{10}', article)
    assert 'action="/search/"' in home
    assert 'action="/en/search/"' in en
    assert re.search(r'/assets/site\.css\?v=[0-9a-f]{10}', zh)
    assert re.search(r'/assets/app\.js\?v=[0-9a-f]{10}', zh)
    assert re.search(r'/assets/search\.js\?v=[0-9a-f]{10}', zh)
    assert home.index('class="header-search-row"') < home.index('id="clock-utc"')
    assert home.index('class="header-search-row"') < home.index('class="brand-row"')
    for page in (home, article, en):
        social = BeautifulSoup(page, "html.parser").select_one(
            ".header-search-row .header-social-links")
        assert social is not None and social.find_parent("form") is None
        links = social.select("a")
        assert [link["href"] for link in links] == [
            "https://www.facebook.com/profile.php?id=61595860824748",
            "https://www.instagram.com/skyticalnews/",
        ]
        for link in links:
            assert link["target"] == "_blank"
            assert {"noopener", "noreferrer"} <= set(link["rel"])
            assert "SKYTICAL" in link["aria-label"]
            assert link.select_one('svg[aria-hidden="true"]') is not None
    main_markup = re.search(r'<main class="search-page">(.*?)</main>', zh,
                            re.DOTALL).group(1)
    assert "<form" not in main_markup
    index_url = BeautifulSoup(zh, "html.parser").select_one("#news-search-app")["data-index-url"]
    assert index_url.startswith(f"/search-index.json?v={build.ASSET_VERSION}&build=")
    assert index_url.split("&build=")[1]
    for page in (home, article, zh, en):
        assert BeautifulSoup(page, "html.parser").select_one("#news-search-form")["data-index-url"] == index_url
    assert BeautifulSoup(en, "html.parser").select_one("#news-search-app")["data-index-url"] == index_url
    assert 'href="/en/search/"' in en
    assert "border-radius: 999px" in css
    assert ".header-search-form:focus-within" in css
    assert ".header-search-input:not(:placeholder-shown) + .header-search-clear" in css
    assert ".header-search-submit" in css
    assert "航空公司IATA／ICAO代碼" in zh
    assert "airline IATA/ICAO codes" in en
    for markup, language in ((zh, "zh"), (en, "en")):
        header = BeautifulSoup(markup, "html.parser").select_one(".search-header")
        groups = header.select(".search-help-group")
        assert len(groups) == 3
        assert [group.select_one("dt").text for group in groups] == [
            compact_text(group["label"])
            for group in build.L[language]["searchHelpGroups"]]
        for group, expected in zip(groups, build.L[language]["searchHelpGroups"]):
            terms = group.select(".search-help-term")
            assert len(terms) == len(expected["terms"])
            assert all(term.text.startswith(compact_text(label))
                       for term, label in zip(terms, expected["terms"]))
        assert header.select_one(".search-help-note").text == compact_text(
            build.L[language]["searchHelpNote"])
        assert header.find("p", string=build.L[language]["searchSub"]) is None
    assert "data-airline-code-count-template" in zh
    assert "data-airline-code-empty-template" in en
    assert "function matchingRecords" in script
    assert "function parseAirlineCodeQuery" in script
    assert "function termMatches" in script
    assert "record.airlines" in script
    assert "terms.length - 1" in script
    assert "function loadIndex()" in script
    assert "function recordSearchText" in script
    assert "submitted = input.value.trim();" in script
    assert "if (submitted) runSearch();" in script
    assert "history.replaceState" not in script
    assert 'method="get" role="search"' in zh
    assert "textContent" in script
    assert "replaceChildren" in script
    assert "innerHTML" not in script
    assert "URLSearchParams" not in script  # URL.searchParams is used directly
    assert 'url.searchParams.set("highlight", highlightQuery)' in script
    assert "resultCard(row.record, highlightQuery)" in script
    assert 'searchParams.get("highlight")' in highlight_script
    assert "payload.groups" in highlight_script
    assert 'mark.className = "search-hit"' in highlight_script
    assert 'mark.classList.add("search-hit-pulse")' in highlight_script
    assert 'mark.classList.remove("search-hit-pulse")' in highlight_script
    assert ", 3000);" in highlight_script
    assert "prefers-reduced-motion: reduce" in css
    assert "@keyframes search-hit-pulse" in css
    assert 'headerSearchClear.addEventListener("click"' in app_script
    assert 'getAttribute("data-search-placeholders")' in app_script
    assert "JSON.parse" in app_script
    assert "Math.floor(Math.random() * searchPlaceholders.length)" in app_script
    assert 'headerSearchForm.addEventListener("submit"' in app_script
    assert 'getAttribute("data-search-hint-queries")' in app_script
    assert "if (headerSearchInput.value.trim()) return" in app_script
    assert "headerSearchInput.value = suggestedQuery" in app_script
    assert 'document.getElementById("news-search-app")' in app_script
    assert "event.preventDefault()" in app_script
    assert 'searchUrl.searchParams.set(headerSearchInput.name || "q", suggestedQuery)' in app_script
    assert "window.location.assign(searchUrl.toString())" in app_script
    assert 'headerSearchInput.value = ""' in app_script
    assert 'new Event("input", { bubbles: true })' in app_script

    original_data_dir = build.DATA_DIR
    try:
        with tempfile.TemporaryDirectory() as tmp:
            build.DATA_DIR = Path(tmp)
            build.daily_search_prompt_rows.cache_clear()
            build.search_prompt_alias_rows.cache_clear()
            build.header_search_placeholders.cache_clear()
            assert build.daily_search_prompt_rows() == ()
            (build.DATA_DIR / "search-prompt-aliases.json").write_text(
                json.dumps({
                    "version": 1,
                    "items": [
                        {
                            "dateTpe": "2026-08-10",
                            "articleId": "a-search-alias-test",
                            "zh": "保留這筆推薦詞",
                            "en": "Keep this suggestion",
                        },
                        {
                            "dateTpe": "2026-08-10",
                            "articleId": "a-archived",
                            "zh": "重稿合併後仍可搜尋",
                            "en": "Keep the merged suggestion",
                        },
                        {
                            "dateTpe": "2026-08-10",
                            "articleId": "a-missing-article",
                            "zh": "缺少來源文章",
                            "en": "Missing source article",
                        },
                        {"articleId": "", "zh": "bad", "en": "bad"},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            build.search_prompt_alias_rows.cache_clear()
            isolated = build.search_index_payload(
                [dict(sample_article("測試航空新增航班"), redirect_from=["a-archived"])],
                build.now_utc(),
            )
            assert "保留這筆推薦詞" in isolated["items"][0]["search"]
            assert "重稿合併後仍可搜尋" in isolated["items"][0]["search"]
            assert "keep the merged suggestion" in isolated["items"][0]["search"]
            assert "缺少來源文章" not in isolated["items"][0]["search"]
            assert build.header_search_placeholders("zh") == tuple(
                build.L["zh"]["headerSearchHintQueries"])
            title = "星宇航空決議辦理現金增資發行3億股 募資主要用於償還銀行借款"
            article = sample_article(title)
            hints = build.header_search_headline_hints([article], "zh")
            assert hints == {"星宇航空決議辦理現金增資發行3億股": title}
            assert not build.header_search_headline_hints(
                [dict(article, available_languages=["en"])], "zh")
    finally:
        build.DATA_DIR = original_data_dir
        build.daily_search_prompt_rows.cache_clear()
        build.search_prompt_alias_rows.cache_clear()
        build.header_search_placeholders.cache_clear()

    print("test_search: OK")


if __name__ == "__main__":
    main()
