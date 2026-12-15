/* Isolated Google tag queue and monotonic clock. No network transport. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync(require.resolve('../static/analytics.js'), 'utf8');

function visit(origin, path = '/news/test/', automated = false) {
  let now = 0, timer, overlay = false, top = 10;
  const listeners = {}, scripts = [];
  const on = (name, handler) => { listeners[name] = handler; };
  const paragraph = {getBoundingClientRect:() => ({top, bottom:top + 200, height:200})};
  const body = {querySelectorAll:() => [paragraph], closest:() => null, addEventListener:on};
  const document = {
    currentScript:{dataset:{stream:'G-TEST123456'}},
    referrer:'https://example.org/m/private/?token=unsafe',
    querySelector(selector) {
      if (selector.startsWith('meta')) return {content:'https://skytical.tech' + path};
      if (selector === '[data-article-body]') return body;
      return overlay;
    },
    querySelectorAll:() => [],
    addEventListener:on,
    createElement:() => ({}),
    head:{append:script => scripts.push(script)}
  };
  const window = {addEventListener:on, IntersectionObserver:class { observe() {} }};
  window.top = window;
  const context = vm.createContext({
    window,document,URL,URLSearchParams,innerHeight:800,
    location:{origin,pathname:path,search:'?q=unsafe&code=unsafe&utm_source=facebook&utm_campaign=test%40invalid.test'},
    navigator:{webdriver:automated},performance:{now:() => now},
    setTimeout(fn,delay) { timer = {fn,at:now+delay}; },
    clearTimeout() { timer = null; },
    IntersectionObserver:class { observe() {} },
    MutationObserver:class { constructor(fn) { listeners.modal = fn; } }
  });
  vm.runInContext(code,context);
  vm.runInContext(code,context);
  function tick(ms) {
    const end = now + ms;
    while (timer && timer.at <= end) {
      now = timer.at;
      timer.fn();
    }
    now = end;
  }
  return {window,document,tick,scripts,listeners,
    modal(open) { overlay = open; listeners.modal(); },
    move(y) { top = y; listeners.scrollend({isTrusted:true}); },
    events:() => Array.from(window.dataLayer).filter(item => item[0] === 'event').map(item => item[1])};
}

const origin = 'https://skytical.tech';
for (const host of ['http://localhost','http://127.0.0.1','null','https://preview.skytical.tech','https://example.github.io']) {
  assert.equal(visit(host).scripts.length,0);
}
for (const path of ['/u/private/','/m/private/','/%6d/private/','/admin/','/assets/traffic-dashboard-app.html']) {
  assert.equal(visit(origin,path).scripts.length,0);
}
assert.equal(visit(origin,'/',true).scripts.length,0);
const view = visit(origin);
assert.equal(view.scripts.length,1);
const configs = view.window.dataLayer.filter(item => item[0] === 'config');
assert.equal(configs.length,1);
assert.equal(configs[0][2].page_location,origin + '/news/test/?utm_source=facebook');
assert.equal(configs[0][2].page_referrer,'https://example.org/');
view.tick(999);
assert.deepEqual(view.events(),[]);
view.document.hidden = true;
view.listeners.visibilitychange();
view.tick(90000);
view.document.hidden = false;
view.listeners.visibilitychange();
view.move(10);
view.modal(true);
view.tick(30000);
view.modal(false);
view.tick(1000);
assert.deepEqual(view.events(),['article_read_start']);
view.listeners.pagehide();
view.tick(90000);
view.listeners.pageshow({persisted:true});
assert.equal(view.events().length,1);
view.move(10);
view.tick(46000);
assert(!view.events().includes('article_engaged_60s'));
view.move(10);
view.tick(30000);
assert.deepEqual(view.events(),['article_read_start','article_read_25','article_read_50','article_read_75',
  'article_read_complete','article_engaged_15s','article_engaged_30s','article_engaged_60s']);
view.listeners['notice-open']();
view.listeners['notice-close']();
for (const rss of [false,true]) {
  const link = {dataset:rss ? {} : {articleTopic:'taiwan'},hasAttribute:() => rss};
  view.listeners.click({isTrusted:true,target:{closest:() => link}});
}
assert.deepEqual(view.events().slice(-4),['update_notice_open','update_notice_close','article_topic_click','rss_link_click']);
const missing = visit(origin, '/404.html');
const home = {dataset:{},hasAttribute:() => false,closest:() => null,origin};
missing.listeners.click({isTrusted:true,target:{closest:() => home}});
assert.deepEqual(missing.events(),['page_not_found','recovery_click']);
const form = {matches:() => true,querySelector:() => ({value:'private search'})};
view.listeners.submit({isTrusted:false,target:form});
view.listeners.submit({isTrusted:true,target:form});
view.listeners['search-empty']();
for (const selector of ['.article-source-row','[aria-labelledby="related-articles-heading"]']) {
  const link = {dataset:{},hasAttribute:() => false,closest:query => selector === query};
  view.listeners.click({isTrusted:true,target:{closest:() => link}});
}
assert.deepEqual(view.events().slice(-4),['site_search_submit','search_no_results',
  'article_source_click','related_article_click']);
assert(!JSON.stringify(view.window.dataLayer).includes('private search'));
const skip = visit(origin);
skip.tick(100);
skip.move(-400);
skip.tick(60000);
assert.deepEqual(skip.events(),[]);
assert.equal(visit(origin,'/404.html').events()[0],'page_not_found');
assert(!/pushState|replaceState/.test(fs.readFileSync(require.resolve('../static/search.js'),'utf8')));
assert(!/gtag|analytics\.js/.test(fs.readFileSync(__dirname+'/../templates/article-redirect.html','utf8')));
console.log('GA4 queue, isolation, privacy, visible reading, idle and lifecycle checks passed');
