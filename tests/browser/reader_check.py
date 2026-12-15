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


def check(site):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=site)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as pw:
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
                    if width == 390:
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
    print("Reader browser QA: 20 layouts passed")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            print("- GA4 模擬初始化異常 0，20 組新聞版面回歸 0，測試失敗 0", file=stream)
