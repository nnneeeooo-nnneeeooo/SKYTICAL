/* Public, production-only GA4. Never derive page identity from arbitrary input. */
(() => {
  'use strict';
  const tag = document.currentScript;
  let path;
  try { path = decodeURIComponent(location.pathname); } catch (_) { return; }
  if (!tag || location.origin !== 'https://skytical.tech' || navigator.webdriver ||
      window.top !== window || window.skyticalMeasured ||
      /^\/(?:en\/)?(?:admin|m|u|assets)(?:\/|$)/i.test(path)) return;
  const id = tag.dataset.stream;
  if (!/^G-[A-Z0-9]{6,16}$/.test(id)) return;
  const identity = document.querySelector('meta[property="og:url"]')?.content;
  if (!identity) return;
  const page = new URL(identity);
  page.search = '';
  page.hash = '';
  if (page.origin !== location.origin) return;
  const missing = page.pathname.endsWith('/404.html');
  const params = new URLSearchParams(location.search);
  for (const key of ['utm_source','utm_medium','utm_campaign','utm_content','utm_id']) {
    const value = params.get(key);
    if (value && /^[a-z0-9][a-z0-9._-]{0,99}$/i.test(value) && !/\d{9}|token|secret|password/i.test(value)) {
      page.searchParams.set(key, value);
    }
  }
  let referrer = '';
  if (document.referrer) {
    try { referrer = new URL(document.referrer).origin + '/'; } catch (_) {}
  }
  window.skyticalMeasured = true;
  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }
  window.gtag = gtag;
  gtag('js', new Date());
  gtag('config', id, {
    page_location: page.href,
    page_referrer: referrer,
    allow_google_signals: false,
    allow_ad_personalization_signals: false
  });
  const script = document.createElement('script');
  script.async = true;
  script.referrerPolicy = 'no-referrer';
  script.src = 'https://www.googletagmanager.com/gtag/js?id=' + id;
  document.head.append(script);

  function send(name, details = {}) {
    try { gtag('event', name, details); } catch (_) { /* Analytics is optional. */ }
  }
  if (missing) send('page_not_found', {language_group: location.pathname.startsWith('/en/') ? 'en' : 'zh'});
  document.addEventListener('notice-open', () => send('update_notice_open'));
  document.addEventListener('notice-close', () => send('update_notice_close'));
  document.addEventListener('search-empty', () => send('search_no_results'));
  document.addEventListener('submit', event => {
    if (!event.isTrusted || !event.target.matches('[role="search"]')) return;
    if (event.target.querySelector('[name="q"]')?.value.trim()) {
      send('site_search_submit');
      if (missing) send('recovery_click', {destination: 'search'});
    }
  });
  document.addEventListener('click', event => {
    if (!event.isTrusted) return;
    const link = event.target.closest('a[href]');
    if (!link) return;
    if (link.dataset.articleTopic) send('article_topic_click', {topic_slug: link.dataset.articleTopic});
    else if (link.hasAttribute('data-rss-subscribe')) send('rss_link_click');
    else if (link.closest('.article-source-row')) send('article_source_click');
    else if (link.closest('[aria-labelledby="related-articles-heading"]')) send('related_article_click');
    else if (missing && link.origin === location.origin) send('recovery_click', {destination: 'link'});
  });

  const body = document.querySelector('[data-article-body]');
  if (!body || !('IntersectionObserver' in window)) return;
  const paragraphs = Array.from(body.querySelectorAll('.article-paragraph'));
  if (!paragraphs.length) return;
  const format = body.closest('article')?.dataset.format || 'full';
  const milestones = [
    [1, 0, 'read_start'], [3, .25, 'read_25'], [6, .50, 'read_50'],
    [9, .75, 'read_75'], [12, 1, 'read_complete']
  ];
  const times = [15, 30, 60];
  let lastInput = performance.now();
  let elapsed = 0;
  let activeSince = null;
  let timer;
  let suspended = false;
  let visibleSince = 0;
  let previousTarget = null;

  // Only text contributes to depth. Re-evaluate after scrolling settles,
  // never on each animation frame. Require dwell at successive thresholds.
  function measure() {
    const boxes = paragraphs.map(node => node.getBoundingClientRect());
    const total = boxes.reduce((sum, box) => sum + box.height, 0);
    let before = 0;
    let visible = false;
    let targetVisible = false;
    const fraction = milestones[0]?.[1];
    for (const box of boxes) {
      const pixels = Math.min(innerHeight, box.bottom) - Math.max(0, box.top);
      if (pixels >= Math.min(20, box.height) && box.height > 0) {
        visible = true;
        const offset = total * fraction - before;
        const y = box.top + offset;
        if (!fraction || (offset >= 0 && offset <= box.height && y >= 0 && y <= innerHeight + 1)) {
          targetVisible = true;
        }
      }
      before += box.height;
    }
    return {visible, targetVisible};
  }

  function update() {
    clearTimeout(timer);
    const now = performance.now();
    const idleAt = lastInput + 45000;
    if (activeSince !== null) elapsed += Math.max(0, Math.min(now, idleAt) - activeSince);
    activeSince = null;
    const foreground = !suspended && !document.hidden && now < idleAt &&
      !document.querySelector('dialog[open], [aria-modal="true"]:not([hidden])');
    const {visible, targetVisible} = foreground ? measure() : {};
    if (!visible) {
      previousTarget = null;
      return;
    }
    activeSince = now;
    let delay = idleAt - now;
    const target = targetVisible ? milestones[0] : null;
    if (target !== previousTarget) visibleSince = now;
    previousTarget = target;
    if (target) {
      const wait = Math.max(target[0] * 1000 - elapsed, 800 - (now - visibleSince));
      if (wait <= 0) {
        send('article_' + target[2], {article_format: format});
        milestones.shift();
        delay = 1;
      } else delay = Math.min(delay, wait);
    }
    if (times.length && elapsed >= times[0] * 1000) {
      send('article_engaged_' + times.shift() + 's', {article_format: format});
    }
    if (times.length) delay = Math.min(delay, times[0] * 1000 - elapsed);
    if (times.length || milestones.length) timer = setTimeout(update, Math.max(1, delay));
  }
  function resume(event) {
    if (!event.isTrusted) return;
    if (activeSince !== null && performance.now() >= lastInput + 45000) update();
    lastInput = performance.now();
    update();
  }
  const observer = new IntersectionObserver(update, {threshold: [0, .01, .5, 1]});
  paragraphs.forEach(node => observer.observe(node));
  const dialogs = new MutationObserver(update);
  document.querySelectorAll('dialog').forEach(node => dialogs.observe(node, {attributes: true, attributeFilter: ['open']}));
  document.addEventListener('visibilitychange', update);
  window.addEventListener('pagehide', () => { suspended = true; update(); });
  window.addEventListener('pageshow', () => { suspended = false; update(); });
  window.addEventListener('resize', update);
  for (const event of ['pointerdown', 'keydown', 'scrollend']) {
    document.addEventListener(event, resume, {passive: true});
  }
  body.addEventListener('load', update, true);
  update();
})();
