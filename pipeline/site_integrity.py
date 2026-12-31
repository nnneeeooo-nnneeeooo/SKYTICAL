"""Offline publish gate for a clean SKYTICAL build. Never fetch remote URLs."""
import argparse
import json
import os
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

from lxml import html


@lru_cache(maxsize=65536)
def resolve(raw, source="/"):
    url = urlsplit(urljoin(source, raw))
    if url.scheme not in ("", "http", "https") or url.hostname not in (None, "skytical.tech"):
        return None
    path = unquote(url.path)
    return path, unquote(url.fragment)


def structured_links(value, field=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from structured_links(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from structured_links(child, field)
    elif isinstance(value, str) and field in {"@id", "url", "image", "item", "logo", "mainEntityOfPage"}:
        # JSON-LD node identifiers are not DOM anchors.
        yield value.split("#")[0] if field == "@id" else value


def private(path):
    return path.startswith(("/m/", "/u/", "/admin/", "/assets/traffic-dashboard-app"))


def check(root, quick=False, previous=None, *, base="", retired=None):
    base = base.rstrip("/")
    retired = retired or {}
    if not all(path.startswith("/") and isinstance(reason, str) and reason.strip()
               for path, reason in retired.items()):
        raise ValueError("Each retired path needs a documented archival or withdrawal reason")
    files = {"/" + p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    pages = {p for p in files if p.endswith(".html") and not private(p)}
    ids = {}
    redirects = {}
    anchors = set()
    blocked = set()
    discovered = set()
    issues = Counter()
    checked = 0

    def flag(source, message):
        issues[(source, message)] += 1

    def link(source, raw, discovery=False):
        nonlocal checked
        result = resolve(raw) if raw.startswith(("/", "https:", "http:")) else resolve(raw, base + source)
        if not result:
            if discovery:
                flag(source, "external discovery target")
            return None
        path, fragment = result
        if base and path.startswith(base + "/"):
            path = path[len(base):]
        checked += 1
        if private(path):
            flag(source, "private target")
            return None
        if path.endswith("/"):
            path += "index.html"
        elif path not in files and path + "/index.html" in files:
            path += "/index.html"
        if path not in files:
            flag(source, "missing " + path)
        if fragment and path in pages:
            anchors.add((source, path, fragment))
        if discovery:
            discovered.add((source, path))
        return path

    topic_feeds = sorted(p for p in files if p.startswith(("/topics/", "/en/topics/"))
                         and p.endswith("/feed.xml"))
    for source in ("/sitemap.xml", "/news-sitemap.xml", "/feed.xml", "/en/feed.xml", *topic_feeds):
        tree = ElementTree.parse(root / source[1:])
        for element in tree.iter():
            field = element.tag.split("}")[-1]
            if field in {"loc", "link", "guid"} and element.text:
                link(source, element.text, True)
            if field == "link" and element.get("href"):
                link(source, element.get("href"), True)
    articles = json.loads((root / "search-index.json").read_text())["items"]
    for row in articles:
        for url in row["url"].values():
            link("/search-index.json", url, True)

    if previous:
        for loc in ElementTree.parse(previous).iterfind(".//{*}loc"):
            if urlsplit(loc.text).path not in retired:
                link("previous sitemap", loc.text)

    if not quick:
        # lxml's default XPath smart strings retain the entire HTML tree
        # through their parent pointers. Keep only plain anchor names.
        parser = html.HTMLParser(encoding="utf-8")
        for source in sorted(pages):
            doc = html.fromstring((root / source[1:]).read_bytes(), parser=parser)
            ids[source] = set(doc.xpath("//@id | //a/@name", smart_strings=False))
            for tag in doc.iter("a", "img", "script", "link", "meta", "form", "source", "iframe"):
                if tag.tag == "meta":
                    content = tag.get("content", "")
                    if tag.get("name") == "robots" and "noindex" in content:
                        blocked.add(source)
                    if tag.get("http-equiv", "").lower() == "refresh":
                        redirects[source] = link(source, content.partition("=")[2], True)
                    if tag.get("property") in {"og:url", "og:image"} or tag.get("name") == "twitter:image":
                        link(source, content)
                if tag.get("type") == "application/ld+json":
                    for url in structured_links(json.loads(tag.text)):
                        link(source, url)
                for attr in ("href", "src", "action", "data-fallback-src"):
                    raw = tag.get(attr)
                    if not raw:
                        continue
                    canonical = tag.get("rel") == "canonical" or bool(tag.get("hreflang"))
                    if canonical and urlsplit(raw).query:
                        flag(source, "query in canonical or hreflang")
                    link(source, raw, canonical)
                for candidate in tag.get("srcset", "").split(","):
                    if candidate.strip():
                        link(source, candidate.strip().split()[0])
        for source, path, fragment in anchors:
            if fragment not in ids[path]:
                flag(source, "missing anchor " + path + "#" + fragment)
        for source, path in discovered:
            if path in blocked or path in redirects:
                flag(source, "unindexable or chained target " + path)

    print(f"Integrity: {len(pages)} public HTML files, {checked} references, {sum(issues.values())} failures")
    for (source, error), count in issues.most_common(15):
        print(f"{source} → {error} ({count})")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            print(f"網站檢查 {len(pages)} 個 HTML、{len(articles)} 篇新聞、{checked} 個引用", file=stream)
            for label, suffix in [("Sitemap", "sitemap.xml"), ("RSS", "feed.xml")]:
                count = sum(n for (source, _), n in issues.items() if source.endswith(suffix))
                print(f"- {label} 不一致 {count}", file=stream)
            print(f"- 本次失效引用 {sum(issues.values())}，基準容許失效連結 0", file=stream)
            if not quick:
                count = sum(n for (source, _), n in issues.items() if source in redirects)
                print(f"- 轉址異常 {count}", file=stream)
    return issues


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("site"))
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--retired", type=Path, help="JSON mapping of withdrawn paths to review notes")
    args = parser.parse_args()
    exceptions = json.loads(args.retired.read_text()) if args.retired else {}
    raise SystemExit(bool(check(args.root, args.quick, args.previous,
                                base=os.getenv("AVWIRE_BASE_PATH", ""), retired=exceptions)))
