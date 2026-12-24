"""Offline regression checks for SKYTICAL search and Google News metadata."""
from __future__ import annotations

import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import feedparser
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import build  # noqa: E402
from text_spacing import compact_text


def _json_ld(html: str) -> list[dict]:
    return [json.loads(value) for value in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html,
        flags=re.DOTALL)]


def _schema_entities(html: str) -> list[dict]:
    entities = []
    for document in _json_ld(html):
        if not isinstance(document, dict):
            continue
        if document.get("@type"):
            entities.append(document)
        entities.extend(
            entity for entity in document.get("@graph", [])
            if isinstance(entity, dict)
        )
    return entities


def _check_archives(lang, pages, locations):
    prefix = "en/" if lang == "en" else ""
    root = ROOT / "site" / prefix
    for sub in ("", "sources/"):
        page = BeautifulSoup((root / sub / "index.html").read_text(encoding="utf-8"), "lxml")
        assert len(page.find_all("h1")) == 1 and page.h1.get_text(strip=True)
    if pages > 1:
        page = BeautifulSoup((root / "news/index.html").read_text(encoding="utf-8"), "lxml")
        links = page.select(".news-archive a[href]")
        assert [a["href"] for a in links] == [f"/{prefix}news/"] + [
            f"/{prefix}news/page/{n}/" for n in range(2, pages + 1)]
        assert page.select_one('.news-archive [aria-current="page"]') == links[0]

    index = BeautifulSoup((root / "briefings/index.html").read_text(encoding="utf-8"), "lxml")
    hrefs = [a["href"] for a in index.select(".briefing-archive a[href]")]
    files = list((root / "briefings").glob("*/index.html"))
    assert sorted(hrefs) == sorted(f"/{prefix}briefings/{p.parent.name}/" for p in files)
    titles = set()
    for path in files:
        text = path.read_text(encoding="utf-8")
        title = re.search(r"<title>(.*?)</title>", text)[1]
        assert title not in titles and path.parent.name[:10] in title
        titles.add(title)
        url = build.absolute_page_url(lang, f"briefings/{path.parent.name}/")
        refs = re.findall(r'class="briefing-citation" href="([^"]+)"', text)
        assert (url in locations) == bool(refs)
        if not refs:
            assert '<meta name="robots" content="noindex,follow">' in text
            assert not _json_ld(text)
            continue
        collection = next(e for e in _schema_entities(text) if e["@type"] == "CollectionPage")
        assert collection["url"] == url
        items = collection["mainEntity"]
        assert items["numberOfItems"] == len(refs)
        assert [item["url"] for item in items["itemListElement"]] == [
            build.SITE_ORIGIN + ref for ref in refs]


def main() -> None:
    assert build.SITE_ORIGIN == "https://skytical.tech"
    assert build.BASE_PATH == ""
    # Production uses its build-start clock for the two-day News sitemap.
    # Freeze that instant; a long build and RSS checks may cross the cutoff.
    build_started = build.now_utc()
    with patch.object(build, "now_utc", return_value=build_started):
        assert build.main() == 0

    verification = ROOT / "site" / "google83f7fe8f9aeba973.html"
    assert verification.read_text(encoding="utf-8").strip() == (
        "google-site-verification: google83f7fe8f9aeba973.html")

    sitemap = ET.parse(ROOT / "site" / "sitemap.xml").getroot()
    ns = {"sm": build.SITEMAP_NS, "news": build.NEWS_NS}
    locations = [node.text for node in sitemap.findall("sm:url/sm:loc", ns)]
    sitemap_rows = {
        row.findtext("sm:loc", namespaces=ns): row
        for row in sitemap.findall("sm:url", ns)
    }
    assert len(locations) == len(set(locations))
    assert f"{build.SITE_ORIGIN}{build.BASE_PATH}/" in locations
    assert f"{build.SITE_ORIGIN}{build.BASE_PATH}/en/" in locations
    assert (f"{build.SITE_ORIGIN}{build.BASE_PATH}/editorial-policy/"
            in locations)
    for slug in build.TOPICS:
        assert (f"{build.SITE_ORIGIN}{build.BASE_PATH}/topics/{slug}/"
                in locations)
    articles = build.collect_articles()
    localized_zh_count = sum(
        "zh" in article["available_languages"] for article in articles
    )
    expected_zh_pages = max(
        1, math.ceil(localized_zh_count / build.NEWS_PAGE_SIZE))
    if expected_zh_pages > 1:
        assert (f"{build.SITE_ORIGIN}{build.BASE_PATH}/news/page/2/"
                in locations)
    localized_en_count = sum(
        "en" in article["available_languages"] for article in articles
    )
    expected_en_pages = max(
        1, math.ceil(localized_en_count / build.NEWS_PAGE_SIZE))
    if expected_en_pages > 1:
        assert (f"{build.SITE_ORIGIN}{build.BASE_PATH}/en/news/page/2/"
                in locations)
    for slug in build.TOPICS:
        assert (f"{build.SITE_ORIGIN}{build.BASE_PATH}/en/topics/{slug}/"
                in locations)
    for path in ("/", "/news/", "/topics/taiwan-aviation/",
                 "/en/", "/en/news/", "/en/topics/taiwan-aviation/"):
        lastmod = sitemap_rows[f"{build.SITE_ORIGIN}{path}"].findtext(
            "sm:lastmod", namespaces=ns)
        assert lastmod and lastmod.endswith("Z")

    news_index = ROOT / "site" / "news" / "index.html"
    en_news_index = ROOT / "site" / "en" / "news" / "index.html"
    assert news_index.is_file() and en_news_index.is_file()
    news_html = news_index.read_text(encoding="utf-8")
    assert "https://skytical.tech/news/" in news_html
    assert "塑膠包材循環示範聯盟" not in news_html

    for lang in ("zh", "en"):
        localized = [a for a in articles if lang in a["available_languages"]]
        for slug in ["", *build.TOPICS]:
            prefix = f"topics/{slug}/" if slug else ""
            path = ROOT / "site" / build.rel_path(lang, prefix + "feed.xml")
            data = path.read_bytes()
            feed = feedparser.parse(data)
            assert not feed.bozo and feed.version == "rss20"
            assert feed.feed.link == build.absolute_page_url(lang, prefix or "news/")
            assert feed.feed.language == ("zh-tw" if lang == "zh" else "en")
            assert any(link.rel == "self" and link.href == build.SITE_ORIGIN + "/" +
                       path.relative_to(ROOT / "site").as_posix() for link in feed.feed.links)
            expected = build.topic_articles(localized, slug) if slug else localized
            items = ET.fromstring(data).findall("channel/item")
            assert len(items) == len(feed.entries) == min(50, len(expected))
            assert len({entry.id for entry in feed.entries}) == len(items)
            if not slug:
                assert items
            else:
                topic = BeautifulSoup(path.with_name("index.html").read_bytes(), "html.parser")
                topic_url = build.page_url(lang, prefix + "feed.xml")
                # Some readers subscribe to the first discovered feed without asking.
                assert [node["href"] for node in topic.select('link[type="application/rss+xml"]')] == [
                    topic_url, build.page_url(lang, "feed.xml")]
                assert topic.select_one('main a[data-rss-subscribe]')["href"] == topic_url
            by_pub = sorted(expected, key=lambda a: a["published_dt"], reverse=True)
            for item, entry, article in zip(items, feed.entries, by_pub):
                assert entry.link == entry.id == build.absolute_page_url(
                    lang, f"news/{article['id']}/")
                assert parsedate_to_datetime(entry.published) == article["published_dt"].replace(microsecond=0)
                assert entry.tags[0].term == build.CATS[article["cat"]][lang]
                assert item.findtext("{http://purl.org/dc/terms/}modified") == article["modified_iso"]
                refs = item.findall("{http://purl.org/dc/terms/}references")
                assert refs and {r.text for r in refs} == {s["url"] for s in article["sources"]}
                assert not any("news.google.com" in r.text for r in refs)
                assert item.find("source") is None

    news_sitemap = ET.parse(ROOT / "site" / "news-sitemap.xml").getroot()
    news_rows = news_sitemap.findall("sm:url", ns)
    assert news_rows and len(news_rows) <= 1000
    cutoff = build_started - timedelta(days=2)
    expected_news_urls = {
        build.absolute_page_url(lang, f"news/{article['id']}/")
        for article in articles if article["published_dt"] >= cutoff
        for lang in article["available_languages"]
    }
    actual_news_urls = [row.findtext("sm:loc", namespaces=ns) for row in news_rows]
    assert len(actual_news_urls) == len(set(actual_news_urls))
    assert set(actual_news_urls) == expected_news_urls
    for row in news_rows:
        assert row.findtext("sm:loc", namespaces=ns).startswith(
            f"{build.SITE_ORIGIN}{build.BASE_PATH}/")
        assert row.findtext("news:news/news:publication/news:name",
                            namespaces=ns) == "SKYTICAL"
        assert row.findtext("news:news/news:publication/news:language",
                            namespaces=ns) in {"zh-tw", "en"}
        published = build.parse_iso(row.findtext(
            "news:news/news:publication_date", namespaces=ns))
        assert published >= cutoff
        assert row.findtext("news:news/news:title", namespaces=ns)

    robots = (ROOT / "site" / "robots.txt").read_text(encoding="utf-8")
    assert "User-agent: *" in robots and "Allow: /" in robots
    policy = RobotFileParser()
    policy.parse(robots.splitlines())
    for agent in ("OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Perplexity-User",
                  "Claude-SearchBot", "Claude-User", "Googlebot", "bingbot"):
        assert all(policy.can_fetch(agent, path) for path in
                   ("/news/", "/en/briefings/", "/topics/taiwan-aviation/", "/feed.xml"))
        assert not policy.can_fetch(agent, "/admin/")
    directory = (ROOT / "site/llms.txt").read_text(encoding="utf-8")
    directory_links = set(re.findall(r"\]\(([^)]+)\)", directory))
    xml = {build.absolute_page_url(lang, (f"topics/{slug}/" if slug else "") + "feed.xml")
           for lang in ("zh", "en") for slug in ["", *build.TOPICS]}
    xml.update({build.SITE_ORIGIN + path for path in ("/sitemap.xml", "/news-sitemap.xml")})
    assert xml <= directory_links <= xml | set(locations)
    for lang, count in (("zh", expected_zh_pages), ("en", expected_en_pages)):
        _check_archives(lang, count, set(locations))
    assert f"Sitemap: {build.SITE_ORIGIN}{build.BASE_PATH}/sitemap.xml" in robots
    assert (f"Sitemap: {build.SITE_ORIGIN}{build.BASE_PATH}/news-sitemap.xml"
            in robots)

    home = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    home_schema = _json_ld(home)
    assert home_schema and home_schema[0]["@context"] == "https://schema.org"
    assert {node["@type"] for node in home_schema[0]["@graph"]} == {
        "Organization", "WebSite"}
    assert '<html lang="zh-Hant-TW">' in home
    assert '<meta name="robots" content="index,follow,max-image-preview:large">' in home
    assert '<meta name="author" content="SKYTICAL">' in home
    assert '<meta property="og:image:width" content="1200">' in home
    assert '<meta property="og:image:height" content="630">' in home
    assert '<meta property="og:image:type" content="image/png">' in home
    assert '<link rel="alternate" hreflang="zh-Hant-TW"' in home
    assert "SKYTICAL航空新聞｜臺灣與全球即時航空快訊" in home
    assert "可追溯來源" in home
    assert "設計原型" not in home and "示意樣本" not in home
    assert "即時航班雷達" in home
    assert "全球延誤與取消" in home and "查看即時統計" in home
    assert 'href="https://www.flightaware.com/live/cancelled/today/"' in home
    assert "今日全球延誤" not in home and "今日全球取消" not in home
    assert "來源未設定" not in home
    assert "全球延誤率" not in home and "生效中 NOTAM" not in home
    assert 'type="application/rss+xml"' in home

    if expected_zh_pages > 1:
        page_two = (ROOT / "site" / "news" / "page" / "2" /
                    "index.html").read_text(encoding="utf-8")
        assert 'rel="prev" href="https://skytical.tech/news/"' in page_two
        assert 'rel="next" href="https://skytical.tech/news/page/3/"' in page_two
        assert "第2 / " in page_two
        assert page_two.count('class="feed-row"') <= build.NEWS_PAGE_SIZE
    if expected_en_pages > 1:
        en_page_two = (ROOT / "site" / "en" / "news" / "page" / "2" /
                       "index.html").read_text(encoding="utf-8")
        assert 'rel="prev" href="https://skytical.tech/en/news/"' in en_page_two
        assert "Page 2 of " in en_page_two
        assert en_page_two.count('class="feed-row"') <= build.NEWS_PAGE_SIZE

    source_dated = next(row for row in articles
                        if "zh" in row["available_languages"] and row["source_meta_ts"]
                        and not row.get("author"))
    article_path = ROOT / "site" / "news" / build.public_article_id(source_dated["id"])
    article = (article_path / "index.html").read_text(encoding="utf-8")
    article_entities = _schema_entities(article)
    article_schema = next(
        entity for entity in article_entities
        if entity.get("@type") == "NewsArticle")
    article_breadcrumb = next(
        entity for entity in article_entities
        if entity.get("@type") == "BreadcrumbList")
    assert article_schema["@type"] == "NewsArticle"
    assert article_schema["headline"]
    assert article_schema["datePublished"].endswith("Z")
    assert article_schema["datePublished"] == source_dated["published_iso"]
    assert article_schema["dateModified"].endswith("Z")
    assert article_schema["inLanguage"] == "zh-Hant-TW"
    assert article_schema["author"]["name"] == "SKYTICAL"
    assert article_schema["publisher"]["name"] == "SKYTICAL"
    assert [item["position"] for item in
            article_breadcrumb["itemListElement"]] == [1, 2, 3]
    assert article_breadcrumb["itemListElement"][1]["item"].endswith(
        "/news/")
    assert '<meta property="og:type" content="article">' in article
    assert '<meta property="article:published_time"' in article
    assert '<meta property="article:section"' in article
    assert '<meta property="article:author" content="SKYTICAL">' in article
    assert f'<time datetime="{article_schema["datePublished"]}"' in article
    assert "發布：" in article and "來源時間：" in article
    assert "SKYTICAL編輯系統" in article
    # Authored columns must retain their own author rather than inherit the
    # ordinary SKYTICAL newsroom byline, including their structured metadata.
    for authored in (row for row in articles if row.get("cat") == "column"
                     and row.get("author") == "neo"):
        for lang in authored["available_languages"]:
            path = ROOT / "site" / build.rel_path(
                lang, f"news/{authored['id']}/index.html")
            authored_html = path.read_text(encoding="utf-8")
            entity = next(e for e in _schema_entities(authored_html)
                          if e.get("@type") == "NewsArticle")
            assert entity["author"]["name"] == "neo"
            assert entity["publisher"]["name"] == "SKYTICAL"
            assert '<meta property="article:author" content="neo">' in authored_html
    # The first figure in a roundup is a noscript fallback, not its lead image.
    pictured = [a for a in articles if "zh" in a["available_languages"] and a["image"]]
    for sample in (
        next(a for a in pictured if not a["roundup_images"] and len(a["images"]) <= 1),
        next(a for a in pictured if not a["roundup_images"] and len(a["images"]) > 1),
        next(a for a in pictured if a["roundup_images"] and a["roundup_images"][0]["image"]),
    ):
        path = ROOT / "site/news" / build.public_article_id(sample["id"]) / "index.html"
        text = path.read_text(encoding="utf-8")
        page = BeautifulSoup(text, "html.parser")
        lead = page.select_one(".article-figure > img.article-image, .article-figure #hero-story-image")
        assert lead and lead["fetchpriority"] == "high" and lead["decoding"] == "async"
        assert lead.get("loading") != "lazy"
        schema = next(e for e in _schema_entities(text) if e.get("@type") == "NewsArticle")
        assert page.select_one('meta[property="og:image"]')["content"] == schema["image"][0]

    search = (ROOT / "site" / "search" / "index.html").read_text(
        encoding="utf-8")
    not_found = (ROOT / "site" / "404.html").read_text(encoding="utf-8")
    assert '<meta name="robots" content="noindex,follow">' in search
    assert '<meta name="robots" content="noindex,follow">' in not_found

    taiwan_hub = (ROOT / "site" / "topics" / "taiwan-aviation" /
                  "index.html").read_text(encoding="utf-8")
    assert "<h1>臺灣航空新聞</h1>" in taiwan_hub
    assert 'href="/news/' in taiwan_hub
    assert any(entity.get("@type") == "BreadcrumbList"
               for entity in _schema_entities(taiwan_hub))
    for slug in build.TOPICS:
        assert f'href="/topics/{slug}/"' in article

    topic_member = next(row for row in build.topic_articles(articles, "taiwan-aviation")
                        if {"zh", "en"} <= set(row["available_languages"]))
    expected_topics = [slug for slug in build.TOPICS
                       if build.topic_articles([topic_member], slug)]
    article_id = build.public_article_id(topic_member["id"])
    for lang, sub in (("zh", ""), ("en", "en/")):
        page_html = (ROOT / "site" / sub / "news" / article_id / "index.html").read_text(
            encoding="utf-8")
        page = BeautifulSoup(page_html, "html.parser")
        topic_links = page.select('nav[aria-labelledby="article-topics-heading"] a')
        story = next(e for e in _schema_entities(page_html) if e["@type"] == "NewsArticle")
        assert story["publishingPrinciples"] == build.absolute_page_url(lang, "editorial-policy/")
        assert [item["url"] for item in story["citation"]] == list(dict.fromkeys(
            link["href"] for link in page.select(".article-source-row a")))
        assert [item["url"] for item in story["about"]] == [
            build.SITE_ORIGIN + link["href"] for link in topic_links]
        assert [link["data-article-topic"] for link in topic_links] == expected_topics
        for link, slug in zip(topic_links, expected_topics):
            assert link["href"] == build.page_url(lang, f"topics/{slug}/")
            assert link.get_text() == build.TOPICS[slug][lang]["title"]
        assert page.select_one(".site-footer a[data-rss-subscribe]")["href"] == (
            build.page_url(lang, "feed.xml"))

    policy = (ROOT / "site" / "editorial-policy" / "index.html").read_text(
        encoding="utf-8")
    assert "編輯、更正與聯絡政策" in policy
    for sub in ("", "en/"):
        contact_policy = (ROOT / "site" / sub / "editorial-policy" /
                          "index.html").read_text(encoding="utf-8")
        contact_soup = BeautifulSoup(contact_policy, "html.parser")
        assert "kass09221477@gmail.com" in contact_soup.main.get_text()
        contact_link = contact_soup.select_one("main a.btn-primary")
        assert contact_link["href"] == "mailto:kass09221477@gmail.com"
        assert not contact_link.has_attr("target")
        assert "GitHub Issues" not in contact_soup.main.get_text()
    assert 'href="/editorial-policy/"' in article

    for lang, sub, label in (("zh", "", "SKYTICAL團隊"),
                             ("en", "en/", "SKYTICAL Team")):
        team_url = f"{build.SITE_ORIGIN}{build.BASE_PATH}/{sub}team/"
        assert team_url in locations
        team = (ROOT / "site" / sub / "team" / "index.html").read_text(
            encoding="utf-8")
        assert f"<h1>{label}</h1>" in team
        assert f'<link rel="canonical" href="{team_url}">' in team
        assert 'hreflang="zh-Hant-TW"' in team and 'hreflang="en"' in team
        soup = BeautifulSoup(team, "html.parser")
        assert soup.select_one("#team-name").get_text(strip=True) == "neo"
        signature = soup.select_one("#team-name .team-name-signature")
        assert [letter.get_text() for letter in signature.select("span")] == list("neo")
        wordmarks = soup.select(".team-lead .team-brand-signature")
        assert len(wordmarks) == (2 if lang == "zh" else 1)
        assert all([part.get_text() for part in mark.select("span")] ==
                   ["SKY", "TI", "CAL"] for mark in wordmarks)
        name_logos = soup.select("#team-name img")
        assert len(name_logos) == 2
        assert "/assets/skytical-team-mark.svg?v=" in name_logos[0]["src"]
        assert "/assets/skytical-mark-8bit.svg?v=" in name_logos[1]["src"]
        assert all(image["alt"] == "" and image["aria-hidden"] == "true"
                   for image in name_logos)
        assert 'href="https://www.instagram.com/ks.17___/"' in team
        assert 'href="mailto:kass09221477@gmail.com"' in team
        assert "Frank Ocean" in team and "Daniel Caesar" in team
        artist_links = soup.select(".team-artist-link")
        expected_artists = [
            ("Frank Ocean", "442122051"), ("Daniel Caesar", "1019899019"),
            ("keshi", "430144465"), ("Joji", "1258279972"),
            ("Royel Otis", "1537647213"), ("LANY", "867853783"),
            ("Cigarettes After Sex", "1069739468"),
            ("周杰倫" if lang == "zh" else "Jay Chou", "300117743"),
            ("Abel", "479756766"),
        ]
        assert [a.get_text() for a in artist_links] == [
            name for name, _ in expected_artists]
        for anchor, (_, artist_id) in zip(artist_links, expected_artists):
            url = urlsplit(anchor["href"])
            assert url.scheme == "https" and url.netloc == "music.apple.com"
            assert url.path.startswith("/tw/artist/")
            assert url.path.endswith("/" + artist_id)
            assert anchor["target"] == "_blank"
            assert {"noopener", "noreferrer"} <= set(anchor["rel"])
        team_config = json.loads((ROOT / "config/team.json").read_text(
            encoding="utf-8"))[lang]
        for section, expected in zip(soup.select(".team-chapter"),
                                     team_config["sections"]):
            assert [p.get_text() for p in section.select("p")] == [
                compact_text(text) for text in expected["body"]]
        assert "/assets/team-neo.jpg?v=" in team
        nav = re.search(r'<nav class="site-nav".*?</nav>', team,
                        flags=re.DOTALL).group(0)
        assert nav.index(f'/{sub}about/') < nav.index(f'/{sub}team/')
        assert f'class="nav-link active" href="{build.BASE_PATH}/{sub}team/"' in nav
        assert any(entity.get("@type") == "BreadcrumbList"
                   for entity in _schema_entities(team))
    assert "創辦人・營運與維護顧問" in (
        ROOT / "site/team/index.html").read_text(encoding="utf-8")
    assert '我是<strong>neo，</strong>歡迎來到<span class="team-brand-signature">' in (
        ROOT / "site/team/index.html").read_text(encoding="utf-8")
    assert "與我聯絡．找尋合作" in (
        ROOT / "site/team/index.html").read_text(encoding="utf-8")
    assert (ROOT / "site/assets/team-neo.jpg").read_bytes() == (
        ROOT / "static/team-neo.jpg").read_bytes()

    print("test_seo: OK")


if __name__ == "__main__":
    main()
