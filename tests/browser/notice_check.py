"""Real Chromium checks against the built site, or --url after deployment."""
import argparse
import functools
import http.server
import json
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
KEY = "skytical:update-notice:read:v1"
INTERVAL = 10_800_000
START = 1_794_787_200_000


def check_stack(ctx, url, width, count):
    """Exercise real template markup even when this edition has only one photo."""
    from jinja2 import Environment, FileSystemLoader
    page = ctx.new_page()
    mobile = width < 600
    path = "en/" if mobile else ""
    page.goto(url + path)
    data = page.locator("#site-update-data").evaluate("e=>JSON.parse(e.textContent)")
    # Use a real published image, with unique labels to track each position.
    data["station"] = data.get("station") or {"message": "A note from neo", "email": ""}
    data["station"]["photos"] = [
        {"file": "neo-year-end.jpg", "alt": str(i)} for i in range(count)
    ]
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    markup = env.get_template("_update_notice.html").render(
        update_notice=data, base=url.rstrip("/"), asset_version="test", changelog_url="#")
    def fixture(route):
        html = (ROOT / "site" / path / "index.html").read_text(encoding="utf8")
        start = html.index('<script id="site-update-data"')
        end = html.index("</dialog>", start) + len("</dialog>")
        route.fulfill(content_type="text/html", body=html[:start] + markup + html[end:])
    page.route(url + path, fixture)
    page.reload()
    page.locator("[data-notice-open]").click()
    stack = page.locator(".station-photo-window")
    page.wait_for_selector(".station-photo-fit")
    assert "/" not in page.locator(".station-portrait figcaption").inner_text()
    front = stack.locator("[data-side=front]")
    def verify(index):
        actual = front.get_attribute("alt")
        assert actual == str(index % count), (width, count, index % count, actual)
        front.evaluate("img=>img.decode()")
    verify(0)
    box = stack.bounding_box()
    x, y = box["x"] + box["width"]/2, box["y"] + box["height"]/2
    session = ctx.new_cdp_session(page)
    def swipe(dx, dy=0):
        if mobile:
            def touch(kind, scale):
                points = [] if kind == "touchEnd" else [{"x": x+dx*scale, "y": y+dy*scale}]
                session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
            touch("touchStart", 0)
            touch("touchMove", .5)
            touch("touchMove", 1)
            touch("touchEnd", 1)
        else:
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x+dx, y+dy, steps=6)
            page.mouse.up()
        page.wait_for_timeout(60)
    swipe(-48)
    verify(1)
    moving = stack.evaluate("s=>s.getAnimations({subtree:true}).length")
    assert bool(moving) == (count > 2)
    page.wait_for_timeout(400)
    swipe(48)
    verify(0)
    page.wait_for_timeout(400)
    swipe(2, -42)
    verify(0)
    page.wait_for_timeout(400)
    stack.scroll_into_view_if_needed()
    for side, expected in ([("left", -1), ("right", 0)] if count > 2 else [("right", 1)]):
        # Find an exposed area of the actual photo outside the arrow buttons.
        point = stack.locator("[data-side="+side+"]").evaluate("""img=>{
          const r=img.getBoundingClientRect();
          // Require a hit well inside the card after integer touch rounding.
          for(let y=Math.ceil(r.top)+6;y<r.bottom-5;y+=2)
            for(let x=Math.ceil(r.left)+6;x<r.right-5;x+=2)
              if([-5,0,5].every(dx=>[-5,0,5].every(dy=>
                document.elementFromPoint(x+dx,y+dy)===img)))return [x,y];
        }""")
        assert point, (width, side)
        (page.touchscreen.tap if mobile else page.mouse.click)(*point)
        page.wait_for_timeout(400)
        verify(expected)
    stack.locator('[data-step="1"]').click()
    verify(expected+1)
    stack.locator('[data-step="-1"]').click()
    verify(expected)
    stack.locator('[data-step="-1"]').press("ArrowLeft")
    verify(expected-1)
    if not mobile:
        page.mouse.move(x, y)
        page.mouse.wheel(60, 0)
        page.mouse.wheel(40, 0)
        page.wait_for_timeout(100)
        verify(expected)
    page.close()




def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--output", default="notice-browser-results")
    args = parser.parse_args()
    output = Path(args.output); output.mkdir(parents=True, exist_ok=True)
    server = None
    if args.url:
        url = args.url.rstrip("/") + "/"
    else:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "site"))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        def context(width=1440, height=900, **kwargs):
            ctx = browser.new_context(viewport={"width": width, "height": height}, **kwargs)
            ctx.add_init_script(f"Date.now=()=>{{try{{return Number(localStorage.getItem('__qa_notice_now'))||{START};}}catch(e){{return {START};}}}};")
            def resource(route):
                request = route.request
                if "googletagmanager.com" in request.url or "google-analytics.com" in request.url or (request.resource_type == 'image' and not request.url.startswith(url)):
                    route.abort()
                else:
                    route.continue_()
            ctx.route("**/*", resource)
            return ctx
        if not args.url:
            for width, count in ((1440, 5), (390, 3), (320, 2), (768, 2)):
                ctx = context(width, 820, has_touch=width < 600,
                              reduced_motion="reduce" if count == 2 else "no-preference")
                check_stack(ctx, url, width, count)
                ctx.close()
        def ready(page, path=""):
            page.goto(url + path, wait_until="load")
            page.locator('[data-notice-open]').wait_for(state='visible')
        def check(name, value):
            if not value:
                page.screenshot(path=str(output / 'failure.png'))
                (output / 'results.json').write_text(json.dumps(results + [{"name": name, "pass": False}], indent=2), encoding='utf-8')
            assert value, name
            results.append({"name": name, "pass": True})
        ctx = context(); page = ctx.new_page(); errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        ready(page)
        dialog = page.locator('#site-update-notice')
        check("first visit unobstructed", not dialog.is_visible())
        pending = '[data-notice-open][data-unread]'
        edition = page.locator("#site-update-data").evaluate("el=>JSON.parse(el.textContent).version")
        check("unread only when an edition exists", page.locator(pending).count() == int(bool(edition)))
        other = ctx.new_page()
        ready(other, "en/")
        page.locator('[data-notice-open]').click()
        check("manual open", dialog.is_visible())
        check("close button initially focused", page.locator('[data-notice-close]').first.evaluate('(el)=>el===document.activeElement'))
        protected = page.locator(".station-photo-window img, .station-signoff")
        check("scoped save restrictions", page.evaluate("""()=>{
            const allowed = (el,type)=>el.dispatchEvent(new Event(type,{bubbles:true,cancelable:true}));
            const note = document.querySelector('.station-note');
            return [...note.querySelectorAll('.station-photo-window img,.station-signoff')].every(el=>
                !allowed(el,'contextmenu') && !allowed(el,'dragstart') && getComputedStyle(el).userSelect==='none')
                && allowed(note.querySelector('a'),'contextmenu')
                && ['ctrlKey','metaKey'].every(mod=>!document.activeElement.dispatchEvent(
                    new KeyboardEvent('keydown',{key:'s',[mod]:true,bubbles:true,cancelable:true})));
        }"""))
        page.emulate_media(media="print")
        check("print hides portrait and signoff", protected.evaluate_all(
            "els=>els.every(el=>!el.getClientRects().length)"))
        page.emulate_media(media="screen")
        other.locator(pending).wait_for(state="detached")
        check("English tab shares read version", not other.locator('#site-update-notice').is_visible())
        page.locator('.notice-primary').click()
        check("continue returns directly to homepage", not dialog.is_visible() and page.url == url)
        page.evaluate("value=>localStorage.setItem('__qa_notice_now',String(value))", START + INTERVAL)
        for path in ("en/news/", "404.html", "news/a-20261014-2328-sia-7779-firstflight/"):
            ready(page, path)
            check(path + " stays closed after three hours", not dialog.is_visible() and not page.locator(pending).count())
        page.reload(wait_until="load")
        check("reload stays closed", not dialog.is_visible())
        page.locator('[data-notice-open]').click()
        page.keyboard.press("Escape")
        check("Escape closes notice", not dialog.is_visible())
        check("no uncaught browser errors", not errors)
        ctx.close()
        for lang, path in (("zh", ""), ("en", "en/")):
            for width, height in ((1440, 900), (768, 1024), (390, 844), (320, 740)):
                ctx = context(width, height)
                page = ctx.new_page(); ready(page, path)
                page.locator('[data-notice-open]').click()
                image = page.locator('#site-update-notice .station-portrait img')
                if image.count():
                    image.first.evaluate('(el)=>el.decode()')
                    caption = page.locator('.station-portrait figcaption')
                    check(f"{lang}/{width} caption fits", caption.evaluate(
                        "el=>el.scrollWidth<=el.clientWidth+1 && el.textContent===JSON.parse(document.querySelector('#site-update-data').textContent).ui.photoCaption"))
                if image.count() > 1:
                    stack = page.locator('.station-photo-window [data-step="1"]')
                    order = image.evaluate_all("imgs=>imgs.map(i=>[i.src,i.alt])")
                    for expected in order[1:] + order[:1]:
                        stack.press("Enter")
                        check(f"{lang}/{width} next photo", page.locator('.station-cards [data-side=front]').evaluate("async i=>{await i.decode();return [i.src,i.alt]}") == expected)
                metrics = page.evaluate("""()=>{const d=document.querySelector('#site-update-notice');const r=d.getBoundingClientRect();const x=d.querySelector('.notice-close').getBoundingClientRect();const f=d.querySelector('.notice-footer').getBoundingClientRect();return {overflow:document.documentElement.scrollWidth>innerWidth||d.scrollWidth>d.clientWidth,inside:r.left>=0&&r.right<=innerWidth,close:x.top>=0&&x.bottom<=innerHeight,footer:f.bottom<=innerHeight,dates:[...d.querySelectorAll('time')].every(t=>/^\\d{2}\\/\\d{2}$/.test(t.textContent)),oldDate:!!d.querySelector('.edition')};}""")
                check(f"{lang}/{width} responsive dialog and controls", not metrics['overflow'] and metrics['inside'] and metrics['close'] and metrics['footer'])
                check(f"{lang}/{width} short per-item dates", metrics['dates'] and not metrics['oldDate'])
                check(f"{lang}/{width} mail link", page.locator('#site-update-notice .station-note a').get_attribute('href') == 'mailto:kass09221477@gmail.com')
                if lang == 'en':
                    text = page.locator('#site-update-notice').inner_text()
                    check(f"English/{width} fully translated", not any('\u4e00' <= c <= '\u9fff' for c in text))
                page.screenshot(path=str(output / f"{lang}-{width}.png"))
                page.locator('.notice-copy').evaluate('(el)=>el.scrollTop=el.scrollHeight')
                check(f"{lang}/{width} close remains visible after scroll", page.locator('.notice-close').is_visible())
                page.locator('.notice-close').click()
                check(f"{lang}/{width} cross closes overlay", not page.locator('#site-update-notice').is_visible())
                ctx.close()
        for theme in ('light', 'dark', '8bit'):
            for lang, path in (('zh', ''), ('en', 'en/')):
                for width, height in ((1440, 900), (1280, 800), (1024, 768), (768, 1024), (390, 844), (320, 740)):
                    phone = width <= 720
                    label = f'{theme}/{lang}/{width}'
                    ctx = context(width, height, is_mobile=phone, has_touch=phone)
                    ctx.add_init_script(f"localStorage.setItem('skytical-8bit-unlocked','true');localStorage.setItem('avwire-theme','{theme}');")
                    page = ctx.new_page(); ready(page, path)
                    page.locator('[data-notice-open]').wait_for(state='attached')
                    page.wait_for_timeout(100)
                    check(label + ' theme applied', page.locator('html').get_attribute('data-theme') == theme)
                    metrics = page.evaluate("""()=>{
                        const h=document.querySelector('.header-search-row');
                        const nodes=innerWidth<=720
                            ? [h.querySelector(document.documentElement.dataset.theme==='8bit'?'.pixel-brand':'.brand-link'),
                               h.querySelector('.header-announcement-button'),h.querySelector('.mobile-search-toggle'),
                               h.querySelector('.mobile-more summary')]
                            : [h.querySelector('.header-search-form'),...h.querySelectorAll('.header-social-links>a,.header-announcement-button')];
                        const rects=nodes.map(n=>{const r=n.getBoundingClientRect();return {left:r.left,right:r.right,cy:(r.top+r.bottom)/2,height:r.height};});
                        return {overflow:h.scrollWidth>h.clientWidth+1,rects,mobile:document.documentElement.classList.contains('mobile-refresh')};
                    }""")
                    rects = metrics['rects']
                    check(label + ' aligned header without overlap', not metrics['overflow'] and max(r['cy'] for r in rects)-min(r['cy'] for r in rects)<2 and all(r['left']>=0 and r['right']<=width and r['height']>=30 for r in rects) and all(rects[i-1]['right']<=rects[i]['left']+1 for i in range(1,len(rects))))
                    if phone:
                        check(label + ' current phone layout', metrics['mobile'])
                        nav = page.locator('.site-nav > a:visible').evaluate_all(
                            "links => links.map(a => [a.pathname, a.offsetTop, a.offsetHeight])")
                        check(label + ' four primary links in one row',
                              [link[0] for link in nav] == [f'/{path}{section}/' for section in
                                                          ('news', 'briefings', 'radar', 'incidents')]
                              and len({link[1] for link in nav}) == 1 and min(link[2] for link in nav) >= 44)
                        check(label + ' announcement visible with menu and search closed',
                              page.locator('[data-notice-open]').is_visible()
                              and not page.locator('.mobile-more-panel').is_visible()
                              and not page.locator('.header-search-form').is_visible())
                        page.locator('.mobile-more summary').click()
                        panel = page.locator('.mobile-more-panel')
                        check(label + ' secondary pages, language, theme and social links in menu',
                              panel.locator(':scope > a:visible').count() == 3
                              and panel.locator('.seg-lang:visible').count() == 2
                              and panel.locator('.mobile-networks a:visible').count() == 2)
                        page.keyboard.press('Escape')
                        page.locator('.mobile-search-toggle').click()
                        check(label + ' search opens and focuses input',
                              page.locator('#news-search-input:focus').count() == 1 and not panel.is_visible())
                        page.keyboard.press('Escape')
                        check(label + ' compact feed with optional summaries',
                              page.locator('.home-feed-row .feed-title').first.evaluate(
                                  'el=>getComputedStyle(el).fontSize') == '15px'
                              and page.locator('.home-feed-row .summary-preview:visible').count() == 0)
                        switch = page.locator('.feed-summaries')
                        switch.click()
                        check(label + ' summaries expand', switch.get_attribute('aria-checked') == 'true'
                              and page.locator('.home-feed-row .summary-preview:visible').count() > 0)
                        switch.click()
                        page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
                    elif theme == '8bit':
                        check(label + ' single pixel brand', not page.locator('.header-search-row .brand-link').is_visible() and page.locator('.header-search-row .pixel-brand').is_visible())
                    page.screenshot(path=str(output / f'header-{theme}-{lang}-{width}.png'), clip={'x':0,'y':0,'width':width,'height':190})
                    check(label + ' initially unread', page.locator(pending).count() == int(bool(edition)))
                    page.locator('[data-notice-open]').click()
                    dialog = page.locator('#site-update-notice'); dialog.wait_for(state='visible')
                    check(label + ' wing visible', page.locator('[data-notice-wing]').is_visible())
                    if page.locator('.station-portrait').count():
                        page.wait_for_function("document.querySelector('.station-note').classList.contains('station-photo-fit')")
                        portrait = page.evaluate("""()=>{
                            const n=document.querySelector('.station-note'),p=n.querySelector('[data-station-message]'),f=n.querySelector('.station-portrait');
                            n.classList.remove('station-photo-fit');const baseline=n.getBoundingClientRect(),old=f.querySelector('.station-photo-window').getBoundingClientRect();
                            n.classList.add('station-photo-fit');const r=n.getBoundingClientRect(),photo=f.getBoundingClientRect(),t=p.getBoundingClientRect(),frame=n.querySelector('.station-photo-window').getBoundingClientRect();
                            return {same:Math.abs(r.height-baseline.height)<.6&&Math.abs(r.width-baseline.width)<.6,inside:photo.left>=r.left&&photo.right<=r.right&&photo.top>=r.top&&photo.bottom<=r.bottom+.5&&t.bottom<=r.bottom+.5,larger:frame.width*frame.height>old.width*old.height};
                        }""")
                        check(label + ' unchanged note footprint with bounded photo', portrait['same'] and portrait['inside'] and portrait['larger'])

                    check(label + ' marks version read', not page.locator(pending).count() and
                          page.evaluate(f"localStorage.getItem('{KEY}')") == edition)
                    pane = page.locator('.notice-copy')
                    check(label + ' scrollbar hidden with native scrolling', pane.evaluate("el=>getComputedStyle(el).scrollbarWidth==='none'&&getComputedStyle(el).overflowY==='auto'"))
                    pane.locator('p').first.click()
                    check(label + ' content click stays open', dialog.is_visible())
                    scrolled = pane.evaluate("el=>{el.scrollTop=100;return el.scrollHeight<=el.clientHeight||el.scrollTop>0;}")
                    check(label + ' overflowing content still scrolls', scrolled)
                    pane.evaluate('el=>el.scrollTop=0')
                    if width in (1440,390):
                        page.screenshot(path=str(output / f'notice-{theme}-{lang}-{width}.png'))
                    if theme == '8bit':
                        check(label + ' pixel colors and type', dialog.evaluate("el=>getComputedStyle(el).backgroundColor==='rgb(18, 32, 57)'&&getComputedStyle(el).fontFamily.includes('Fusion Pixel')"))
                    if not phone:
                        point = pane.locator('p').first.bounding_box()
                        page.mouse.move(point['x']+5,point['y']+5)
                        page.mouse.down(); page.mouse.move(2,2); page.mouse.up()
                        check(label + ' dragging out does not dismiss', dialog.is_visible())
                    if phone:
                        page.touchscreen.tap(2,2)
                    else:
                        page.mouse.click(2,2)
                    check(label + ' outside gesture closes dialog', not dialog.is_visible())
                    focused = page.locator('[data-notice-open]')
                    page.wait_for_function("selector=>document.querySelector(selector)===document.activeElement", arg='[data-notice-open]')
                    check(label + ' focus restored', focused.evaluate('el=>el===document.activeElement'))
                    ctx.close()
        ctx = context(390, 844, reduced_motion="reduce")
        page = ctx.new_page(); ready(page, "team/")
        page.locator('[data-notice-open]').click()
        page.locator('[data-notice-wing]').click()
        check("reduced motion respected on team page", not page.locator('[data-notice-wing]').evaluate("el=>el.classList.contains('is-playing')"))
        page.evaluate("document.documentElement.dataset.theme='dark'")
        page.screenshot(path=str(output / "zh-dark-reduced-motion.png"))
        ctx.close()
        ctx = context()
        ctx.add_init_script("Object.defineProperty(window,'localStorage',{configurable:true,get(){throw new Error('blocked');}})")
        page = ctx.new_page(); ready(page)
        page.locator('[data-notice-open]').click()
        page.locator('.notice-close').click()
        page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
        check("blocked storage and pageshow stay closed", not page.locator('#site-update-notice').is_visible())
        ctx.close(); browser.close()
    if server:
        server.shutdown()
    (output / 'results.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(f"Notice browser QA: {len(results)} checks passed")


if __name__ == '__main__':
    main()
