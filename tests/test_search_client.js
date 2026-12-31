"use strict";

const assert = require("assert");
const search = require("../static/search.js");

const codes = {
  iata: { DE: "CFG", CI: "CAL", IT: "TTW", AV: "AVA" },
  icao: { CFG: "CFG", CAL: "CAL", TTW: "TTW", ASV: "ASV", AVA: "AVA" },
  labels: {
    AVA: { iata: "AV", icao: "AVA", zh: "哥倫比亞航空", en: "Avianca" },
    CFG: { iata: "DE", icao: "CFG", zh: "德國神鷹航空", en: "Condor" },
    CAL: { iata: "CI", icao: "CAL", zh: "中華航空", en: "China Airlines" },
    TTW: { iata: "IT", icao: "TTW", zh: "台灣虎航", en: "Tigerair Taiwan" },
    ASV: { iata: "", icao: "ASV", zh: "Astravia", en: "Astravia" }
  }
};

function parsed(query) {
  return search.parseAirlineCodeQuery(query, codes);
}

assert.deepStrictEqual(
  { key: parsed("DE").key, type: parsed("DE").type, remainder: parsed("DE").remainder },
  { key: "CFG", type: "IATA", remainder: "" }
);
assert.strictEqual(parsed("de").key, "CFG");
assert.strictEqual(parsed("CFG").key, "CFG");
assert.strictEqual(parsed("CFG").type, "ICAO");
assert.strictEqual(parsed("iata:de").key, "CFG");
assert.strictEqual(parsed("icao:cfg").key, "CFG");
assert.strictEqual(parsed("airline:DE A320").remainder, "A320");
assert.strictEqual(parsed("DE A320").key, "CFG");
assert.strictEqual(parsed("DE A320").remainder, "A320");
assert.strictEqual(parsed("de A320"), null);
assert.strictEqual(parsed("9S"), null);
assert.strictEqual(parsed("ZZ"), null);
assert.strictEqual(parsed("ASV").type, "ICAO");
assert.strictEqual(parsed("AV").key, "AVA");
assert.strictEqual(parsed("av").key, "AVA");
assert.strictEqual(parsed("AVA").key, "AVA");
assert.strictEqual(parsed("iata:AV A320").remainder, "A320");

const beyond = search.normalize("Etihad launches Beyond Borders cabins");
assert.strictEqual(search.termMatches(beyond, "de"), false);
assert.strictEqual(search.termMatches(search.normalize("DE A320"), "de"), true);
assert.strictEqual(search.termMatches(search.normalize("waiting for passengers"), "it"), false);
assert.strictEqual(search.termMatches(search.normalize("IT flight 216"), "it"), true);
assert.strictEqual(search.termMatches(beyond, "beyond"), true);
assert.strictEqual(search.termMatches("中 華 航空", "華航"), true);
assert.strictEqual(search.termMatches("中 華 A350 航空", "華航"), false);
assert.strictEqual(search.termMatches("桃園 TPE 直飛".toLowerCase(), "tpe"), true);
assert.strictEqual(search.termMatches("tpe1 tpetpe atpe", "tpe"), false);

const articles = [
  {
    id: "exact", title: { zh: "華航新航線", en: "New routes" },
    summary: { en: "China Airlines expands" }, airlines: ["CAL"],
    published: "2026-10-01", url: { en: "/en/news/exact/" }
  },
  {
    id: "recent", title: { en: "New routes announced" },
    summary: { en: "Condor expands" }, airlines: ["CFG"],
    published: "2026-10-15", url: { en: "/en/news/recent/" }
  },
  {
    id: "older", title: { en: "New routes announced" },
    summary: { en: "Condor expands" }, airlines: ["CFG"],
    published: "2026-10-14", url: { en: "/en/news/older/" }
  },
  { id: "unrelated", title: { en: "Airport terminal" }, search: "航廈" }
];
const originalArticles = JSON.stringify(articles);
const aviancaArticles = [
  { id: "avianca", airlines: ["AVA"], search: "A320", title: { en: "Avianca adds flights" } },
  { id: "available", search: "available aviation A320" }
];
for (const query of ["AV", "av", "AVA", "iata:AV", "AV A320"]) {
  assert.deepStrictEqual(ids(find(query, "en", aviancaArticles)), ["avianca"]);
}
const modelArticles = [
  { id: "six", models: ["GPT 6"], search: "華航", airlines: ["CAL"] },
  { id: "sol", models: ["GPT 6.1 Sol"], search: "華航" },
  { id: "mixed", models: ["GPT 6.1 Sol", "DeepSeek V4.1 Flash"] },
  { id: "other", models: ["DeepSeek V4.1 Flash"], search: "GPT 6.1 Sol 華航" },
  { id: "uncredited", search: "GPT 6.1 Sol 華航" },
  { id: "devin", models: ["Devin • Fable 5.2"], search: "鹿兒島" }
];
const separateIndex = [{ id: "new", models: ["GPT 6.2 Sol"] }];
assert.deepStrictEqual(ids(find("GPT6.2Sol", "en", separateIndex)), ["new"]);
separateIndex.push({ id: "added", models: ["GPT 7"] });
assert.deepStrictEqual(ids(find("GPT7", "zh", separateIndex)), ["added"]);
for (const lang of ["zh", "en"]) {
  for (const query of ["GPT 6", "GPT6", "gpt-6", "ＧＰＴ６"]) {
    assert.deepStrictEqual(ids(find(query, lang, modelArticles)), ["six"]);
  }
  for (const query of ["GPT 6.1 Sol", "GPT6.1Sol", "gpt-6.1-sol"]) {
    assert.deepStrictEqual(ids(find(query, lang, modelArticles)), ["sol", "mixed"]);
  }
  assert.deepStrictEqual(ids(find("GPT6 華航", lang, modelArticles)), ["six"]);
  assert.deepStrictEqual(ids(find("CI GPT6", lang, modelArticles)), ["six"]);
  assert.deepStrictEqual(ids(find("GPT 6.1 Sol missing", lang, modelArticles)), []);
  assert.deepStrictEqual(ids(find("GPT 6.2 Sol", lang, modelArticles)), []);
  assert.deepStrictEqual(ids(find("GPT6 Unknown", lang, modelArticles)), []);
  for (const query of ["Devin • Fable 5.2", "Devin Fable 5.2", "Devin • Fable 5.2 鹿兒島"]) {
    assert.deepStrictEqual(ids(find(query, lang, modelArticles)), ["devin"]);
  }
  assert.deepStrictEqual(ids(find("Devin • Fable 5.2 華航", lang, modelArticles)), []);
  for (const query of ["DeepSeek", "DeepSeek V4.1 Flash", "DeepSeekV4.1 Flash", "deepseek-v4.1-flash"]) {
    assert.deepStrictEqual(ids(find(query, lang, modelArticles)), ["mixed", "other"]);
  }
}
function find(query, lang = "en", items = articles) {
  return search.searchRecords(items, query, codes, lang);
}
function ids(outcome) {
  return outcome.matches.map(row => row.record.id);
}

// Exact titles beat newer partial matches; ties retain newest-first ordering.
assert.deepStrictEqual(ids(find("New routes")), ["exact", "recent", "older"]);
assert.deepStrictEqual(ids(find("華航", "zh")), ["exact"]);
assert.deepStrictEqual(ids(find("航廈")), ["unrelated"]);
assert.deepStrictEqual(ids(find("CI")), ["exact"]);
assert.deepStrictEqual(ids(find("DE")), ["recent", "older"]);
assert.strictEqual(find("CI", "zh").highlightQuery, "中華航空");
assert.strictEqual(find("CI").highlightQuery, "China Airlines");
assert.strictEqual(find("DE new routes").highlightQuery, "new routes");
assert.deepStrictEqual(ids(find("DE new routes")), ["recent", "older"]);
assert.deepStrictEqual(ids(find("DE airport")), []);
assert.deepStrictEqual(ids(find("ZZ")), []);
// A complete multilingual headline and its leading phrase beat a recap
// that embeds the same headline, including numbers joined to Han characters.
{
  const title = "星宇航空決議辦理現金增資發行3億股 募資主要用於償還銀行借款";
  const recent = [
    {id:"roundup", title:{zh:"航空短訊彙整 " + title}, search:"3 億", published:"2026-11-28"},
    {id:"article", title:{zh:title}, published:"2026-11-27"}
  ];
  for (const query of [title, "星宇航空決議辦理現金增資", "星宇航空決議辦理現金增資發行3億股"]) {
    assert.equal(ids(find(query, "zh", recent))[0], "article", query);
  }
}
// Three-term fallback runs only if strict matching finds nothing.
assert.deepStrictEqual(ids(find("new routes missing")), ["recent", "older", "exact"]);
assert.deepStrictEqual(ids(find("routes missing")), []);
assert.deepStrictEqual(ids(find("new routes announced")), ["recent", "older"]);
// A relaxed match should reuse the first scan, including the airline filter.
{
  let checks = 0;
  const items = articles.map(article => {
    const airlines = [...(article.airlines || [])];
    airlines.indexOf = key => { checks++; return Array.prototype.indexOf.call(airlines, key); };
    return { ...article, airlines };
  });
  const hits = find("DE new routes missing", "en", items).matches;
  assert.deepStrictEqual(hits.map(row => [row.record.id, row.titleRank, row.score]),
    [["recent", 0, 41], ["older", 0, 41]]);
  assert.strictEqual(checks, items.length);
}
assert.deepStrictEqual(ids(find("GPT 6 華航 six missing", "zh", modelArticles)), []);
assert.deepStrictEqual(ids(find("GPT 8 missing", "en", [{search: "GPT 8"}])), []);
assert.strictEqual(find("  華航  ", "zh").highlightQuery, "華航");
for (const query of ["", "   ", "!!!", "。？！", "✈️"]) {
  assert.deepStrictEqual(ids(find(query)), []);
}
assert.deepStrictEqual(ids(find("routes", "en", [])), []);
assert.strictEqual(JSON.stringify(articles), originalArticles);

// Exercise the browser entry point: punctuation must never load/render all news.
const vm = require("vm");
const fs = require("fs");
const source = fs.readFileSync(require.resolve("../static/search.js"), "utf8");
for (const query of ["!!!", "。？！", "✈️", "  ---  "]) {
  const input = { value: "", addEventListener() {} };
  const status = { textContent: "" };
  let cleared = false;
  const nodes = {
    "news-search-app": { dataset: { emptyTemplate: 'No results: {query}' } },
    "news-search-form": { addEventListener() {} },
    "news-search-input": input,
    "news-search-status": status,
    "news-search-results": { replaceChildren() { cleared = true; } }
  };
  vm.runInNewContext(source, {
    document: { getElementById(id) { return nodes[id]; } },
    window: {
      location: { href: "https://example.com/search/?q=" + encodeURIComponent(query) },
      history: { replaceState() {} }
    },
    URL,
    fetch() { throw new Error("Punctuation search must not fetch the index"); }
  });
  assert.strictEqual(status.textContent, "No results: " + query.trim());
  assert.strictEqual(cleared, true);
}

console.log("test_search_client: OK");

// Only article suggestions use the width fitter. Every suggestion submits its original query.
{
const vm = require('node:vm');
const appSource = require('node:fs').readFileSync(require('node:path').join(__dirname, '../static/app.js'), 'utf8');
const headerController = appSource.slice(appSource.indexOf('  /* — global header search:'), appSource.indexOf('  /* — mobile navigation:'));
for (const [hint, query, hintQueries, searchPage, fitted] of [
  ['選舉返鄉期間，離島航班的訂位情況如何？', '選舉返鄉期間，離島航班的訂位情況如何？', {}, false],
  ['How full are island flights for election travel?', 'How full are island flights for election travel?', {}, true],
  ['星宇航空決議辦理現金增資發行3億股', '星宇航空決議辦理現金增資發行3億股 募資主要用於償還銀行借款',
    {'星宇航空決議辦理現金增資發行3億股': '星宇航空決議辦理現金增資發行3億股 募資主要用於償還銀行借款'},
    false, '星宇航空決議辦理現金增資…'],
  ['輸入「JX」查看星宇航空的新聞。', 'JX', {'輸入「JX」查看星宇航空的新聞。': 'JX'}, false],
  ['Enter “GPT 6.1 Sol” to find articles written by that model.', 'GPT 6.1 Sol',
    {'Enter “GPT 6.1 Sol” to find articles written by that model.': 'GPT 6.1 Sol'}, true]
]) {
  function control() { return {events:{},addEventListener(type, fn){this.events[type]=fn;}}; }
  const input = Object.assign(control(), {placeholder:'搜尋新聞', value:'', name:'q',
    getAttribute(name) {
      if (name === 'data-search-placeholders') return JSON.stringify([hint]);
      if (name === 'data-search-hint-queries') return JSON.stringify(hintQueries);
      return JSON.stringify(fitted ? { [hint]: query } : {});
    }, dispatchEvent(){}, focus(){}});
  const form = Object.assign(control(), {action:'https://skytical.tech/search/'});
  const clear = control(); let navigation;
  const context = vm.createContext({URL, Event:class {}, fitMobileSearchHeadline(control, example, title) {
    assert.equal(example, hint);
    assert.equal(title, query);
    control.placeholder = fitted;
  },document:{
    getElementById(id) {
      return {
        'news-search-form': form, 'news-search-input': input, 'news-search-clear': clear,
        'news-search-app': searchPage ? {} : null
      }[id] || null;
    }
  },window:{location:{href:'https://skytical.tech/',assign(url){navigation=url;}}}});
  vm.runInContext(headerController,context);
  assert.equal(input.placeholder,fitted || hint);
  form.events.submit({preventDefault(){}});
  assert.equal(input.value, query);
  if (searchPage) assert.equal(navigation, undefined);
  else assert.equal(new URL(navigation).searchParams.get('q'), query);
  input.value='787'; navigation=null;
  form.events.submit({preventDefault(){throw Error('Typed query must not be replaced');}});
  assert.equal(input.value,'787'); assert.equal(navigation,null);
  clear.events.click(); assert.equal(input.value,''); assert.equal(input.placeholder,fitted || hint);
}
console.log('PASS header search: questions, example queries, typed query and clear');
}
