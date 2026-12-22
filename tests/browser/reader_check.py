"""Run against built files only, including when testing a production-like build."""
import functools
import http.server
import os
from pathlib import Path
import threading

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PATHS = ("news/a-20261022-2320-ci-a330-787-a350-fleet-transition/",
         "news/a-20261014-2328-sia-7779-firstflight/")


class ReaderServer(http.server.ThreadingHTTPServer):
    # A navigation requests the page's styles and scripts in parallel.
    request_queue_size = 64


def check_article_sections(page):
    # The page clips horizontal overflow, so inspect the actual section contents.
    metrics = page.locator(".article-sources").evaluate_all("""sections => sections.map(section => {
        const title = section.querySelector('h2');
        const box = section.getBoundingClientRect();
        const heading = title.getBoundingClientRect();
        const inset = Math.min(heading.left - box.left, box.right - heading.right);
        const overflow = [...section.querySelectorAll('h2, a, span, .article-source-row')]
          .filter(el => [...el.getClientRects()].some(r =>
            r.left < heading.left - 1 || r.right > heading.right + 1))
          .map(el => el.className || el.tagName);
        return {title: title.textContent, size: parseFloat(getComputedStyle(title).fontSize),
                inset, overflow};
    })""")
    assert metrics, page.url
    for section in metrics:
        assert section["inset"] >= 12, (page.url, section)
        assert 16 <= section["size"] <= 18, (page.url, section)
        assert not section["overflow"], (page.url, section)
    assert page.locator(".article-source-row").evaluate_all("""rows => rows.every(row => {
        const number = row.querySelector('.article-source-number').getBoundingClientRect();
        const link = row.querySelector('a').getBoundingClientRect();
        return number.right <= link.left && number.bottom > link.top;
    })"""), page.url


def check_phone_navigation(page, base, prefix):
    def header():
        page.wait_for_load_state("domcontentloaded")
        links = page.locator(".site-nav > a:visible").evaluate_all(
            "links => links.map(a => [a.href, a.offsetTop, a.offsetHeight])")
        expected = [base + prefix + section + "/" for section in
                    ("news", "briefings", "radar", "incidents")]
        assert [link[0] for link in links] == expected, (page.url, links)
        assert len({top for _, top, _ in links}) == 1 and all(h >= 44 for _, _, h in links), (page.url, links)
        assert page.locator(".utility-row .utility-clock:visible").count() == 2, page.url
        assert page.locator(".header-social-links > a:visible, .site-nav .nav-beta:visible").count() == 0
        assert page.locator(".mobile-search-toggle").is_visible()
        assert page.locator(".mobile-more summary").is_visible()
        assert page.locator(".header-search-form").is_visible() == page.url.endswith("/search/"), page.url
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.url

    page.goto(base + prefix)
    header()
    page.locator('.home-feed-row:not([target="_blank"])').first.click()
    page.locator(".article-title").wait_for()
    header()
    check_article_sections(page)
    assert page.locator(".site-nav .active").get_attribute("href") == "/" + prefix + "news/"
    assert page.locator(".article-meta time[datetime]").is_visible()
    assert page.locator(".article-byline").is_visible()
    info = page.locator(".article-info summary")
    assert not page.locator(".article-info-body").is_visible()
    info.click()
    assert page.locator(".article-info-body").is_visible()
    info.press("Enter")
    assert not page.locator(".article-info-body").is_visible()
    page.locator(".site-nav a:visible").first.click()
    for listing in ("news/", "news/page/2/", "topics/taiwan-aviation/"):
        if listing.startswith("topics"):
            page.goto(base + prefix + listing)
        page.wait_for_url(base + prefix + listing, wait_until="domcontentloaded")
        header()
        title = page.locator(".feed-row .feed-title, .news-story-title").first
        assert title.evaluate("el => getComputedStyle(el).fontSize") == "15px"
        summaries = page.locator(".feed-row .summary-preview:visible")
        assert not summaries.count()
        switch = page.locator(".feed-summaries")
        switch.click()
        assert summaries.count()
        switch.click()
        if listing == "news/":
            page.locator('.news-pagination a[href$="/page/2/"]').click()

    for path in ("briefings/", "incidents/", "radar/", "sources/", "about/", "team/", "search/"):
        page.goto(base + prefix + path, wait_until="domcontentloaded")
        header()
        if path == "incidents/":
            assert not page.locator(".incident-data:visible, .incident-photo-credit:visible").count()
            assert page.locator(".incident-summary .feed-title").first.evaluate(
                "el => getComputedStyle(el).fontSize") == "15px"
            page.locator(".feed-summaries").click()
            assert page.locator(".incident-details").first.is_visible()
            page.locator('[data-filter-sev="acc"]').click()
            assert page.locator(".incident-card:visible").count() == int(page.locator("#inc-count").inner_text())
            assert not page.locator('.incident-card:not([data-sev="acc"]):visible').count()
            page.locator('[data-filter-sev="all"]').click()
            page.locator(".feed-summaries").click()
            page.locator(".incident-article-link").first.click()
            page.locator(".article-title").wait_for()
            header()
    assert page.locator("#news-search-input").is_visible()
    page.locator(".mobile-more summary").click()
    assert page.locator(".mobile-more-panel > a:visible").count() == 3
    assert page.locator(".mobile-networks a:visible").count() == 2
    page.keyboard.press("Escape")
    page.set_viewport_size(dict(width=1440, height=900))
    page.locator(".utility-row .seg-lang").first.wait_for()
    assert page.locator(".site-nav > a").count() == 8
    assert page.locator(".header-social-links > a:visible").count() == 2


def check(site):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=site)
    with ReaderServer(("127.0.0.1", 0), handler) as server, sync_playwright() as pw:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/"
        browser = pw.chromium.launch()
        page = browser.new_page()
        external = []
        errors = []

        def intercept(route):
            if route.request.url.startswith(base):
                return route.continue_()
            external.append(route.request.url)
            route.abort()

        page.route("**/*", intercept)
        page.on("pageerror", lambda err: errors.append(str(err)))
        for prefix in ("", "en/"):
            page.set_viewport_size(dict(width=390, height=844))
            check_phone_navigation(page, base, prefix)
        for width, height in [(320, 568), (390, 844), (768, 1024), (1363, 936), (1440, 900)]:
            page.set_viewport_size(dict(width=width, height=height))
            for prefix in ("", "en/"):
                for path in PATHS:
                    page.goto(base + prefix + path)
                    title = page.locator(".article-title").bounding_box()
                    lead = page.locator("[data-lead]")
                    assert title["y"] <= 220, (path, width, title)
                    if width >= 1363 and not prefix:
                        assert lead.bounding_box()["y"] <= 450
                    if width == 390 and not prefix:
                        assert lead.bounding_box()["y"] <= height - 64
                    assert page.locator(".article-paragraph").all_text_contents().count(lead.inner_text()) == 1
                    assert not page.locator("dialog[open]").count()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    if width <= 768:
                        check_article_sections(page)
                    if width == 390:
                        sizes = page.evaluate("""() => ['.article-title', '[data-lead]', '.article-meta-published']
                            .map(s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize))""")
                        assert 22 <= sizes[0] <= 24 and sizes[1] == 16 > sizes[2], sizes
                        page.locator(".mobile-more summary").click()
                        assert page.locator(".mobile-more-panel .seg-lang").first.is_visible()
                        page.keyboard.press("Escape")
                        page.locator(".mobile-search-toggle").click()
                        assert page.locator("#news-search-input").is_visible()
        page.goto(base + "incidents/?filter=week")
        page.locator('[data-filter-sev="all"]').click()
        assert page.url == base + "incidents/"
        page.reload()
        assert page.locator('[data-filter-sev="all"]').get_attribute("aria-pressed") == "true"
        page.locator('[data-filter-sev="week"]').click()
        assert page.url.endswith("/incidents/?filter=week")
        assert not errors, errors
        assert not any("googletagmanager" in url or "google-analytics" in url for url in external)
        browser.close()
        server.shutdown()


if __name__ == "__main__":
    check(ROOT / "site")
    print("Reader browser QA: bilingual cross-page navigation and 20 reader layouts passed")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            print("- GA4 模擬初始化異常 0，20 組新聞版面回歸 0，測試失敗 0", file=stream)
