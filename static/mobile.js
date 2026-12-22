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
  var home = document.querySelector('[data-mobile-label]');
  var homeLabel = home && home.textContent;
  var homepage = header.closest('.page--home');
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
      if (['about', 'sources', 'team'].includes(section)) move(el, panel);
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
      if (homepage) compactHeader();
      document.querySelectorAll('.utility-row .seg').forEach(function (el) {
        if (homepage) {
          el.dataset.caption = el.querySelector('[data-set-theme]') ?
            (english ? 'Display' : '顯示模式') : (english ? 'Language' : '語言');
        }
        move(el, panel);
      });
      if (homepage) {
        panel.append(networks);
      } else {
        document.querySelectorAll('.site-nav a').forEach(function (link) {
          if (/\/(about|team|sources)\/$/.test(link.pathname)) move(link, panel);
        });
        if (!header.closest('.reading')) move(header.querySelector('.header-social-links'), panel);
      }
      document.querySelectorAll('.utility-row .utility-clock').forEach(function (el) { move(el, timezone); });
      (homepage ? document.querySelector('.utility-row') : panel).appendChild(timezone);
      if (home) home.textContent = home.dataset.mobileLabel;
      if (help) {
        help.parentNode.insertBefore(helpPanel, help);
        move(help, helpPanel);
        move(document.querySelector('.search-help-note'), helpPanel);
      }
      searchState(!!document.getElementById('news-search-app'));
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
      if (home) home.textContent = homeLabel;
    }
  }
  toggle.addEventListener('click', function () {
    var open = !header.classList.contains('is-search-open');
    searchState(open);
    menu.open = false;
    var input = document.getElementById('news-search-input');
    if (open && input) input.focus();
  });
  menu.addEventListener('toggle', function () { if (menu.open && active) searchState(false); });
  if (homepage) {
    var trigger = menu.querySelector('summary');
    var openLabel = trigger.getAttribute('aria-label');
    menu.addEventListener('toggle', function () {
      trigger.setAttribute('aria-label', menu.open ? (english ? 'Close menu' : '收合選單') : openLabel);
    });
    menu.addEventListener('focusout', function (event) {
      if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
    });
    var feed = homepage.querySelector('.mobile-latest-head');
    var summaries = feed.querySelector('.feed-summaries');
    function visibleRows() {
      return homepage.querySelectorAll('.home-feed-row:not(.is-hidden)');
    }
    summaries.addEventListener('click', function () {
      var rows = visibleRows();
      var edge = feed.getBoundingClientRect().bottom;
      var anchor = Array.from(rows).find(function (row) {
        return row.getBoundingClientRect().bottom > edge + 1;
      });
      var show = homepage.classList.toggle('with-summaries');
      summaries.setAttribute('aria-checked', String(show));
      if (anchor && anchor !== rows[0]) {
        window.scrollBy({top: anchor.getBoundingClientRect().top - edge, behavior: 'instant'});
      }
    });
    // Capture the feed origin before app.js hides rows under the sticky filters.
    feed.addEventListener('click', function (event) {
      if (!active || !event.target.closest('[data-filter-cat]')) return;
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
