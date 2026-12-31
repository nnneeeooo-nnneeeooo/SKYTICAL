/* SKYTICAL static full-text news search. The build expands configured aliases
   into each record, so official names and common short names are equivalent.
   Model filters follow public credits, including DeepSeek V4.1 Flash. */
(function () {
  "use strict";

  function normalize(value) {
    return String(value || "")
      .normalize("NFKC")
      .toLocaleLowerCase()
      .replace(/[^\p{L}\p{N}_]+/gu, " ")
      .trim();
  }

  function queryTerms(value) {
    var normalized = normalize(value);
    return normalized.match(
      /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]+|[^\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\s]+/gu
    ) || [];
  }

  function termMatcher(term) {
    if (/^[a-z0-9]{1,3}$/.test(term)) {
      var word = new RegExp("(?:^|\\s)" + term + "(?=\\s|$)");
      return function (text) { return word.test(text); };
    }
    // Compile gaps once per query instead of stripping spaces from every body.
    if (/^[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]{2,}$/u.test(term)) {
      var phrase = new RegExp(Array.from(term).join("\\s*"), "u");
      return function (text) { return phrase.test(text); };
    }
    return function (text) { return text.indexOf(term) !== -1; };
  }

  function termMatches(haystack, term) {
    return termMatcher(term)(haystack);
  }

  function parseAirlineCodeQuery(query, codeIndex) {
    var raw = String(query || "").trim();
    var explicit = /^(iata|icao|airline)\s*:\s*([A-Za-z0-9]{2,3})(?:\s+(.+))?$/i.exec(raw);
    var automatic = explicit ? null : /^([A-Za-z0-9]{2,3})$/.exec(raw);
    var combined = explicit || automatic ? null : /^([A-Z0-9]{2,3})\s+(.+)$/.exec(raw);
    var requestedType = explicit ? explicit[1].toLowerCase() : "airline";
    var code = String(
      explicit ? explicit[2] : automatic ? automatic[1] : combined ? combined[1] : ""
    ).toUpperCase();
    var remainder = String(
      explicit ? explicit[3] || "" : combined ? combined[2] || "" : ""
    ).trim();
    if (!code) return null;

    var source = codeIndex && typeof codeIndex === "object" ? codeIndex : {};
    var iata = source.iata && typeof source.iata === "object" ? source.iata : {};
    var icao = source.icao && typeof source.icao === "object" ? source.icao : {};
    var labels = source.labels && typeof source.labels === "object" ? source.labels : {};
    var key = "";
    var type = "";
    if (requestedType === "iata") {
      key = iata[code] || "";
      type = "IATA";
    } else if (requestedType === "icao") {
      key = icao[code] || "";
      type = "ICAO";
    } else if (iata[code]) {
      key = iata[code];
      type = "IATA";
    } else if (icao[code]) {
      key = icao[code];
      type = "ICAO";
    }
    if (!key || !labels[key] || typeof labels[key] !== "object") return null;
    return { key: key, code: code, type: type, remainder: remainder, label: labels[key] };
  }

  function localized(record, field, lang) {
    var value = record[field] || {};
    var fallbackLang = lang === "zh" ? "en" : "zh";
    return value[lang] || value[fallbackLang] || "";
  }

  function localizedValues(record, field) {
    var value = record[field] || {};
    if (typeof value === "string") return [value];
    return [value.zh || "", value.en || ""];
  }

  var normalizedBodies = false;
  var searchFields = new WeakMap();
  function recordSearchText(record) {
    var metadata = normalize([
      record.id,
      record.source,
      record.date,
      record.published,
      localizedValues(record, "title").join(" "),
      localizedValues(record, "summary").join(" "),
      localizedValues(record, "category").join(" "),
    ].join(" "));
    // Version 2 already normalizes the full bilingual body at build time.
    var body = normalizedBodies ? record.search || "" : normalize(record.search);
    return [metadata, body, normalize((record.models || []).join(" "))].join(" ");
  }

  function scoreRecord(fields, criteria, matchedTerms) {
    var score = 1;
    if (criteria.normalizedQuery && fields.title.includes(criteria.normalizedQuery)) score += 100;
    matchedTerms.forEach(function (matches) {
      if (matches(fields.title)) score += 20;
      if (matches(fields.summary)) score += 6;
    });
    return score;
  }

  function matchingRecords(records, criteria, minimumMatches) {
    var strict = [];
    var fallback = [];
    records.forEach(function (record) {
      var airlines = Array.isArray(record.airlines) ? record.airlines : [];
      if (criteria.model && (record.models || []).indexOf(criteria.model) === -1) {
        return;
      }
      if (criteria.airlineKey && airlines.indexOf(criteria.airlineKey) === -1) {
        return;
      }
      var fields = searchFields.get(record);
      if (!fields || fields.lang !== criteria.lang) {
        fields = {
          lang: criteria.lang,
          text: recordSearchText(record),
          title: normalize(localized(record, "title", criteria.lang)),
          summary: normalize(localized(record, "summary", criteria.lang))
        };
        searchFields.set(record, fields);
      }
      var title = fields.title;
      var query = criteria.normalizedQuery;
      // Match headline text even when the keyword tokenizer splits CJK and
      // adjacent numbers differently. Prefer lead phrases over roundup mentions.
      var titleRank = query && title === query ? 2 :
        query.length >= 8 && title.startsWith(query) ? 1 : 0;
      var matchedTerms = criteria.matchers.filter(function (matches) {
        return matches(fields.text);
      });
      if (titleRank || matchedTerms.length === criteria.matchers.length) {
        if (fallback.length) fallback.length = 0;
        strict.push({ record: record, titleRank: titleRank,
          score: scoreRecord(fields, criteria, matchedTerms) });
      } else if (!strict.length && matchedTerms.length >= minimumMatches) {
        // Keep partial hits only until the first strict match. Defer scoring
        // so successful strict searches never rank fallback candidates.
        fallback.push({ record: record, fields: fields, terms: matchedTerms });
      }
    });
    if (strict.length) return strict;
    return fallback.map(function (hit) {
      return { record: hit.record, titleRank: 0,
        score: scoreRecord(hit.fields, criteria, hit.terms) };
    });
  }

  var modelPatterns = new WeakMap();
  function compiledModels(records) {
    // Only public credits enter this index. Match versions as a whole and
    // accept spaces, hyphens, credit bullets or compact spelling without
    // exposing internal IDs.
    // The loaded index is immutable. Avoid scanning every article and
    // recompiling all credit filters for every keystroke.
    var cached = modelPatterns.get(records);
    if (cached && cached.length === records.length) return cached.patterns;
    var labels = Array.from(new Set(records.flatMap(function (record) {
      return Array.isArray(record.models) ? record.models : [];
    }))).sort(function (a, b) { return b.length - a.length; });
    var patterns = labels.map(function (label) {
      var parts = label.normalize("NFKC").match(/[\p{L}\p{N}]+/gu) || [];
      var pattern = parts.map(function (part) {
        return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      }).join("[\\s.•·-]*");
      return { label: label, regex: new RegExp("^" + pattern + "(?![\\p{L}\\p{N}]|\\.\\d)", "iu") };
    });
    modelPatterns.set(records, { length: records.length, patterns: patterns });
    return patterns;
  }

  function parseModelQuery(records, query) {
    for (var entry of compiledModels(records)) {
      var match = entry.regex.exec(query);
      if (match) return { model: entry.label, remainder: query.slice(match[0].length).trim() };
    }
    return null;
  }

  function searchRecords(records, query, airlineCodes, lang) {
    query = String(query || "").trim();
    lang = lang === "en" ? "en" : "zh";
    if (!normalize(query)) {
      return { matches: [], airlineQuery: null, highlightQuery: "" };
    }

    var airlineQuery = parseAirlineCodeQuery(query, airlineCodes);
    var textQuery = airlineQuery ? airlineQuery.remainder : query;
    var modelQuery = parseModelQuery(records, textQuery.normalize("NFKC"));
    if (modelQuery) textQuery = modelQuery.remainder;
    var normalizedQuery = normalize(textQuery);
    var terms = queryTerms(textQuery);
    var criteria = {
      normalizedQuery: normalizedQuery,
      matchers: terms.map(termMatcher),
      airlineKey: airlineQuery ? airlineQuery.key : "",
      model: modelQuery ? modelQuery.model : "",
      lang: lang
    };
    // Daily suggestions may paraphrase one phrase from the source title.
    var allowFallback = terms.length >= 3 && !modelQuery && !/^gpt[\s-]*\d/i.test(textQuery);
    var matches = matchingRecords(records, criteria, allowFallback ? terms.length - 1 : terms.length);
    matches.sort(function (left, right) {
      if (right.titleRank !== left.titleRank) return right.titleRank - left.titleRank;
      if (right.score !== left.score) return right.score - left.score;
      return String(right.record.published || "").localeCompare(
        String(left.record.published || ""));
    });

    var highlightQuery = airlineQuery ? (
      airlineQuery.remainder || localized(airlineQuery, "label", lang)
    ) : query;
    return {
      matches: matches,
      airlineQuery: airlineQuery,
      highlightQuery: highlightQuery
    };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      normalize: normalize,
      queryTerms: queryTerms,
      termMatches: termMatches,
      parseAirlineCodeQuery: parseAirlineCodeQuery,
      searchRecords: searchRecords
    };
  }

  var root = typeof document === "undefined" ? null :
    document.getElementById("news-search-app");
  if (!root) return;

  var input = document.getElementById("news-search-input");
  var status = document.getElementById("news-search-status");
  var results = document.getElementById("news-search-results");
  var lang = root.dataset.lang === "en" ? "en" : "zh";
  var otherLang = lang === "zh" ? "en" : "zh";
  var records = [];
  var airlineCodes = { iata: {}, icao: {}, labels: {} };
  var ready = false;
  var loading = null;
  var inputFrame = 0;
  var resultObserver = null;

  function recordUrl(record, highlightQuery) {
    var urls = record.url || {};
    var rawUrl = urls[lang] || urls[otherLang] || "#";
    if (rawUrl === "#") return rawUrl;
    try {
      var url = new URL(rawUrl, window.location.href);
      if (url.origin !== new URL(window.location.href).origin || url.pathname.startsWith("//")) return "#";
      if (highlightQuery) url.searchParams.set("highlight", highlightQuery);
      return url.pathname + url.search + url.hash;
    } catch (error) {
      return "#";
    }
  }

  function textNode(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    return node;
  }

  function resultCard(record, highlightQuery) {
    var card = document.createElement("article");
    card.className = "search-result";

    var meta = document.createElement("div");
    meta.className = "search-result-meta";
    var formatLabel = record.articleFormat === "brief"
      ? root.dataset.briefLabel
      : (record.articleFormat === "roundup" ? root.dataset.roundupLabel
        : (record.articleFormat === "announcement" ? root.dataset.announcementLabel : ""));
    var categoryLabel = localized(record, "category", lang);
    var tagClass = formatLabel ? "tag-neutral" : "tag-outline";
    if (formatLabel) categoryLabel += " · " + formatLabel;
    meta.appendChild(textNode("span", "tag " + tagClass, categoryLabel));
    meta.appendChild(textNode("time", "text-muted", record.date || ""));
    card.appendChild(meta);

    var url = recordUrl(record, highlightQuery);
    var link = document.createElement("a");
    link.className = "search-result-link";
    link.href = url;
    link.appendChild(textNode("h2", "", localized(record, "title", lang)));
    card.appendChild(link);

    var summary = localized(record, "summary", lang);
    if (summary) card.appendChild(textNode("p", "text-muted", summary));

    var footer = document.createElement("div");
    footer.className = "search-result-footer";
    footer.appendChild(textNode("span", "text-muted", record.source || ""));
    var more = document.createElement("a");
    more.href = url;
    more.textContent = root.dataset.readMore;
    footer.appendChild(more);
    card.appendChild(footer);
    return card;
  }

  var submitted = "";
  function runSearch() {
    var query = input.value.trim();

    if (resultObserver) resultObserver.disconnect();
    resultObserver = null;
    results.replaceChildren();

    if (!query) {
      status.textContent = root.dataset.prompt;
      return;
    }

    if (!normalize(query)) {
      status.textContent = searchStatus(query, null, 0);
      return;
    }

    if (!ready) {
      status.textContent = root.dataset.loading;
      if (!loading) loadIndex().then(runSearch, showLoadError);
      return;
    }

    var outcome = searchRecords(records, query, airlineCodes, lang);
    var matches = outcome.matches;
    var highlightQuery = outcome.highlightQuery;
    status.textContent = searchStatus(query, outcome.airlineQuery, matches.length);
    if (submitted === query) {
      submitted = "";
      if (!matches.length) document.dispatchEvent(new Event("search-empty"));
    }
    if (!matches.length) return;

    // Rank the entire index, but only lay out cards near the viewport.
    var offset = 0;
    var batchSize = window.IntersectionObserver ? 16 : matches.length;
    function appendBatch() {
      var fragment = document.createDocumentFragment();
      matches.slice(offset, offset + batchSize).forEach(function (row) {
        fragment.appendChild(resultCard(row.record, highlightQuery));
      });
      results.appendChild(fragment);
      offset += batchSize;
      if (offset < matches.length) resultObserver.observe(results.lastElementChild);
    }
    if (matches.length > batchSize) {
      resultObserver = new window.IntersectionObserver(function (entries, observer) {
        if (observer !== resultObserver || !entries[0].isIntersecting) return;
        observer.disconnect();
        appendBatch();
      }, { rootMargin: "800px" });
    }
    appendBatch();
  }

  function searchStatus(query, airlineQuery, count) {
    if (airlineQuery) {
      var template = count ? root.dataset.airlineCodeCountTemplate :
        root.dataset.airlineCodeEmptyTemplate;
      return airlineStatus(template, airlineQuery, count);
    }
    if (lang === "en" && count === 1) return "1 article found";
    return count ? root.dataset.countTemplate.replace("{count}", String(count)) :
      root.dataset.emptyTemplate.replace("{query}", query);
  }

  function airlineStatus(template, airlineQuery, count) {
    var label = localized(airlineQuery, "label", lang) || airlineQuery.key;
    if (lang === "en" && count === 1) template = String(template || "").replace("articles found", "article found");
    return String(template || "")
      .replace("{code}", airlineQuery.code)
      .replace("{type}", airlineQuery.type)
      .replace("{airline}", label)
      .replace("{count}", String(count));
  }

  // Native GET on explicit submit keeps shareable URLs and normal back/forward.
  // Live suggestions and category filters do not navigate.
  function queueSearch(event) {
    if (event.isComposing || inputFrame) return;
    inputFrame = window.requestAnimationFrame(function () {
      inputFrame = 0;
      runSearch();
    });
  }
  input.addEventListener("input", queueSearch);
  input.addEventListener("compositionend", queueSearch);
  try {
    input.value = new URL(window.location.href).searchParams.get("q") || "";
  } catch (error) {
    input.value = "";
  }

  function showLoadError() {
    ready = false;
    loading = null;
    if (!normalize(input.value)) return;
    results.replaceChildren();
    status.textContent = root.dataset.error;
  }

  function loadIndex() {
    if (ready) return Promise.resolve();
    if (loading) return loading;
    var request = window.skyticalIndexRequest;
    window.skyticalIndexRequest = null;
    loading = (request || fetch(root.dataset.indexUrl, { credentials: "same-origin" }))
      .then(function (response) {
        if (!response) throw new Error("Search index unavailable");
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (payload) {
        if (!payload || !Array.isArray(payload.items) ||
            (payload.count != null && payload.count !== payload.items.length)) {
          throw new Error("Incomplete search index");
        }
        normalizedBodies = payload.version === 2;
        records = payload.items;
        airlineCodes = payload.airlineCodes &&
          typeof payload.airlineCodes === "object" ? payload.airlineCodes :
          { iata: {}, icao: {}, labels: {} };
        ready = true;
      });
    return loading;
  }

  input.addEventListener("focus", function () {
    if (ready || loading || input.value.trim()) return;
    if (navigator.connection && navigator.connection.saveData) return;
    loadIndex().then(runSearch, showLoadError);
  }, { once: true });

  submitted = input.value.trim();
  if (submitted) runSearch();
  else status.textContent = root.dataset.prompt;
})();
