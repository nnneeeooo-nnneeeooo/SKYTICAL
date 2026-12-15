"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const app = fs.readFileSync(require.resolve("../static/app.js"), "utf8");

function openPage(section, lang, params) {
  const links = ["", "/en"].map(prefix => ({
    href: `https://example.com/site${prefix}/${section}/`
  }));
  const location = new URL(links[lang === "en" ? 1 : 0].href);
  location.search = new URLSearchParams(params);
  const input = Object.assign(new EventTarget(), { getAttribute: () => null });
  const filters = section === "incidents" ? ["week", "all", "ser"].map(filterSev =>
    Object.assign(new EventTarget(), {
      dataset: { filterSev }, classList: { toggle() {} }, setAttribute() {}
    })) : [];
  const nodes = { "news-search-input": input, "news-search-app": section === "search" };
  const groups = { ".seg-lang a[href]": links, "[data-filter-sev]": filters };
  class History {
    replaceState(state, title, url) {
      this.state = state;
      location.href = url;
    }
  }
  vm.runInNewContext(app, {
    document: {
      documentElement: { lang, dataset: {} },
      getElementById: id => nodes[id] || null,
      querySelector: () => null,
      querySelectorAll: selector => groups[selector] || []
    },
    History,
    window: { location, history: new History(), addEventListener() {} },
    setInterval() {}, URL, URLSearchParams
  });
  function expectLinks(expected) {
    for (const [i, link] of links.entries()) {
      const url = new URL(link.href);
      assert.equal(url.pathname, `/site${i ? "/en" : ""}/${section}/`);
      assert.deepEqual(Object.fromEntries(url.searchParams), expected);
    }
  }
  return { input, filters, expectLinks, location };
}

for (const lang of ["zh", "en"]) {
  const search = openPage("search", lang, { q: "A350", ref: "home" });
  search.expectLinks({ q: "A350" });
  search.input.value = "  華航 & A350+  ";
  search.input.dispatchEvent(new Event("input"));
  search.expectLinks({ q: "華航 & A350+" });
  search.input.value = "";
  search.input.dispatchEvent(new Event("input"));
  search.expectLinks({});

  const incidents = openPage("incidents", lang, { filter: "week", q: "unused" });
  incidents.expectLinks({ filter: "week" });
  incidents.filters.find(b => b.dataset.filterSev === "ser").dispatchEvent(new Event("click"));
  incidents.expectLinks({ filter: "ser" });
  assert.equal(incidents.location.searchParams.get("filter"), "ser");
  incidents.filters.find(b => b.dataset.filterSev === "all").dispatchEvent(new Event("click"));
  incidents.expectLinks({});
  assert.equal(incidents.location.searchParams.has("filter"), false);
  assert.equal(incidents.location.searchParams.get("q"), "unused");
  openPage("incidents", lang, { filter: "unknown" }).expectLinks({});
  openPage("news", lang, { q: "A350", filter: "week" }).expectLinks({});
}

console.log("PASS language navigation preserves the active search and incident filter");
