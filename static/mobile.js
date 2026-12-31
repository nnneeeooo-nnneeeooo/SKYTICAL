/* Reuse the native controls and URLs; restore their positions on wider screens. */
(function () {
  'use strict';
  var root = document.documentElement;
  var media = window.matchMedia('(max-width: 720px)');
  var header = document.querySelector('.header-search-row');
  var toggle = document.querySelector('.mobile-search-toggle');
  var menu = document.querySelector('.mobile-more');
  var panel = menu && menu.querySelector('.mobile-more-panel');
  if (!header || !toggle || !panel) return;
  var relocations = [];
  var page = header.closest('.page');
  var english = root.lang.startsWith('en');
  var labels = new Map();
  var networks = document.createElement('div');
  networks.className = 'mobile-networks';
  var active = false;
  var timezone = document.createElement('div');
  timezone.className = 'mobile-timezones';
  var help = document.querySelector('.search-help');
  var helpPanel = document.createElement('details');
  helpPanel.className = 'mobile-search-help';
  var helpSummary = document.createElement('summary');
  helpSummary.textContent = root.lang.indexOf('zh') === 0 ? '搜尋方式與範例' : 'Search tips and examples';
  helpPanel.appendChild(helpSummary);

  function move(node, destination) {
    if (!node) return;
    var marker = document.createComment('mobile-control-position');
    node.parentNode.insertBefore(marker, node);
    relocations.push({node: node, marker: marker});
    destination.appendChild(node);
  }
  function searchState(open) {
    header.classList.toggle('is-search-open', open);
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', open ? toggle.dataset.closeLabel : toggle.dataset.openLabel);
  }
  function compactHeader() {
    var names = english ? {radar: 'Radar', incidents: 'Incidents'} :
      {sources: '新聞來源', team: 'SKYTICAL 團隊'};
    document.querySelectorAll('.site-nav a, [data-short-label]').forEach(function (el) {
      var section = el.pathname && el.pathname.split('/').slice(-2)[0];
      var label = el.dataset.shortLabel || names[section];
      if (label) {
        labels.set(el, el.textContent);
        el.textContent = label;
      }
      if (el.hasAttribute('data-mobile-secondary')) move(el, panel);
    });
    var social = header.querySelector('.header-social-links');
    move(social, header);
    toggle.before(social);
    social.querySelectorAll('a').forEach(function (link) { move(link, networks); });
  }
  function updateLayout() {
    var next = media.matches;
    if (next === active) return;
    active = next;
    root.classList.toggle('mobile-refresh', active);
    if (active) {
      compactHeader();
      document.querySelectorAll('.utility-row .seg').forEach(function (el) {
        el.dataset.caption = el.querySelector('[data-set-theme]') ?
          (english ? 'Display' : '顯示模式') : (english ? 'Language' : '語言');
        move(el, panel);
      });
      panel.append(networks);
      document.querySelectorAll('.utility-row .utility-clock').forEach(function (el) { move(el, timezone); });
      document.querySelector('.utility-row').appendChild(timezone);
      if (help) {
        help.parentNode.insertBefore(helpPanel, help);
        move(help, helpPanel);
        move(document.querySelector('.search-help-note'), helpPanel);
      }
      searchState(!!document.getElementById('news-search-app'));
      header.classList.add('search-initialized');
    } else {
      menu.open = false;
      searchState(false);
      relocations.forEach(function (entry) { entry.marker.replaceWith(entry.node); });
      relocations = [];
      networks.remove();
      labels.forEach(function (text, el) { el.textContent = text; });
      labels.clear();
      timezone.remove();
      helpPanel.remove();
    }
  }
  toggle.addEventListener('click', function () {
    var open = !header.classList.contains('is-search-open');
    searchState(open);
    menu.open = false;
    var input = document.getElementById('news-search-input');
    if (open && input) input.focus();
  });
  var trigger = menu.querySelector('summary');
  var openLabel = trigger.getAttribute('aria-label');
  menu.addEventListener('toggle', function () {
    if (menu.open && active) searchState(false);
    trigger.setAttribute('aria-label', menu.open ? (english ? 'Close menu' : '收合選單') : openLabel);
  });
  menu.addEventListener('focusout', function (event) {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
  });
  var feed = page.querySelector('.mobile-latest-head, .incidents-toolbar');
  var summaries = page.querySelector('.feed-summaries');
  function visibleRows() {
    return page.querySelectorAll('.feed-row:not(.is-hidden)');
  }
  if (summaries) {
    summaries.addEventListener('click', function () {
      var rows = feed ? visibleRows() : [];
      var edge = feed ? feed.getBoundingClientRect().bottom : 0;
      var anchor = Array.from(rows).find(function (row) {
        return row.getBoundingClientRect().bottom > edge + 1;
      });
      var show = page.classList.toggle('with-summaries');
      summaries.setAttribute('aria-checked', String(show));
      if (anchor && anchor !== rows[0]) {
        window.scrollBy({top: anchor.getBoundingClientRect().top - edge, behavior: 'instant'});
      }
    });
  }
  if (feed) {
    // Capture the feed origin before app.js hides rows under the sticky filters.
    feed.addEventListener('click', function (event) {
      if (!event.target.closest('[data-filter-cat], [data-filter-sev]')) return;
      if (getComputedStyle(feed).position !== 'sticky') return;
      var first = visibleRows()[0];
      if (!first) return;
      var top = first.getBoundingClientRect().top - feed.offsetHeight;
      if (top < 0) window.scrollTo({top: window.scrollY + top, behavior: 'instant'});
    }, true);
  }
  document.addEventListener('click', function (event) {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || !active) return;
    if (menu.open) { menu.open = false; menu.querySelector('summary').focus(); }
    else if (header.classList.contains('is-search-open')) { searchState(false); toggle.focus(); }
  });
  media.addEventListener('change', updateLayout);
  new MutationObserver(updateLayout).observe(root, {attributes: true, attributeFilter: ['data-theme']});
  updateLayout();
})();
