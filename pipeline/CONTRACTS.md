# SKYTICAL pipeline data contracts

Every stage reads/writes JSON under `data/`. All timestamps are UTC in the
form `2026-07-26T05:47Z` (see `common.iso_minute`). All files are written with
`common.save_json` (UTF-8, 2-space indent, trailing newline).

Stage order (each is a standalone script, run from repo root):

```
python pipeline/fetch.py    # sources -> data/raw/*.json + data/sources.json
python pipeline/dedupe.py   # data/raw -> data/pending.json (new/updated story groups)
python pipeline/write.py    # data/pending.json -> data/articles/*.json, flashes.json,
                            #                      incidents.json, data/seen.json
python pipeline/build.py    # data/* -> site/ (static HTML)
```

A stage must NEVER crash the pipeline because one input is missing or one
source failed: degrade gracefully, log to stdout, exit 0. Non-zero exit is
reserved for programming errors.

config/changelog.json is a checked-in, bilingual history of meaningful
site changes. It is curated from the SKYTICAL project history and deliberately
includes only reader-visible site upgrades and major maintenance changes.
It excludes routine debugging, isolated content corrections, individual news
publishing, minor operational tuning, and automated hourly update, briefing
and flight-state data commits. Every historical row carries a full 40-character
commit SHA; the one current changelog-page row may use null until it has a
stable historical commit. Changelog commit links point to site-local detail
pages.

config/commit-records.json stores schemaVersion 2 public summary copies for
linked changelog commits: SHA, day-only change date, bilingual reader-facing
summary, and aggregate changed-file/addition/deletion counts. Author and
committer identities, exact timestamps, file paths, original messages and diffs
are excluded. build.py rejects legacy snapshots, extra fields and invalid
summary data before publishing. It emits bilingual detail pages under
changelog/commits/<sha>/ and downloadable summary JSON under
commit-records/<sha>.json. Existing SHA URLs remain stable.

## data/raw/<source_key>.json  (written by fetch.py, read by dedupe.py)

```jsonc
{
  "source": "faa",                  // key into common.SOURCES
  "fetchedUtc": "2026-07-26T05:02Z",
  "ok": true,                       // false when the fetch failed
  "error": null,                    // string when ok=false
  // On failure fetch.py CARRIES the previous snapshot's items (and stats)
  // forward, so ok=false files may still hold usable items; dedupe.py reads
  // them regardless of ok (staleness is bounded by its 48h age filter).
  // For items without a source-provided date, publishedUtc keeps the stamp
  // from the FIRST fetch that saw the URL. An earlier RSS update can
  // bound it from above. Neither is proof of publication. Both use
  // dateInferred=true, retained in the retry ledger until a real date arrives.
  "items": [
    {
      "title": "FAA Statement on ...",     // plain text, no HTML
      "url": "https://www.faa.gov/...",    // direct original link (unresolved Google News links are dropped)
      "publishedUtc": "2026-07-26T04:41Z", // best-effort; fetchedUtc when unknown
      "summary": "First ~500 chars of plain-text summary/description",
      "image": null                        // og:image / enclosure URL when cheaply available
    }
  ]
}
```

## data/sources.json  (written by fetch.py, read by build.py)

Array, one entry per key in `common.SOURCES`, in registry order:

```jsonc
[
  {
    "key": "faa",
    "name": "FAA",
    "kind": "official",           // official | industry | media | data
    "fmt": "RSS",
    "url": "https://www.faa.gov",
    "cover": {"zh": "...", "en": "..."},
    "public": true,                      // false = editorial input only; hidden from public source-status UI
    "lastFetchUtc": "2026-07-26T05:02Z",  // last SUCCESSFUL fetch (persisted across runs)
    "ok": true,                          // HTTP/parsing success, not coverage proof
    "itemCount": 0,                      // usable items; null on failure
    "emptyRuns": 3,                      // monitored feeds only
    "emptyWarning": true,                // 3 consecutive successful empty fetches
    "lastNonEmptyUtc": null              // last successful fetch with usable items
  }
]
```

Aircraft/engine manufacturer feeds are maintained in
`config/manufacturer_sources.json` and merged into `common.SOURCES` at
startup.  Their official social-account URLs are metadata only and are never
fetched or passed to the model as evidence.  A hidden (`public=false`) feed
still produces `data/raw/<key>.json` and can supply a story group to
`write.py`; only its source-status row is suppressed.

## data/pending.json  (written by dedupe.py, read + consumed by write.py)

Only stories that are NEW this run (not in data/seen.json). Cross-source
coverage of one event is merged into a single `event` group. Separate,
title-backed The Aviation Herald occurrence notices may be collected into an
explicit `safety_roundup` group; its items remain independent events and must
never be presented as one occurrence.

```jsonc
{
  "generatedUtc": "2026-07-26T05:03Z",
  "groups": [
    {
      "id": "g-20260726-0503-1",
      "groupKind": "event",               // event | safety_roundup
      "independentEvents": false,          // true only for safety_roundup
      "editorialPriority": "standard",    // standard | major; deterministic
                                            // retention priority before cap
      "primarySource": "Reuters",          // display name of best source in group
      "items": [ /* raw items as above, each with extra "source" (display name) and "sourceKey" */ ]
    }
  ]
}
```

## data/news-retry.json (source-keyed retry ledger)

For missing evidence, optional `evidenceDigest` fingerprints current source fields
without storing fetched text. `recheckDraftUtc` bounds reuse of a negative result
to 24 hours. Refresh evidence every six hours as before. New material, priority
events and legacy rows bypass this delay. Independently recheck matching feed
pages before use. Automated per-story paid search is reserved for priority events.

A waiting story held after failed draft validation or final review has optional `editorialHold`
with `groupId`, `reason` (issues or unavailable), `groupKind` and
`revision`. Optional `check` is a local editorial rule code, never model text.
For `event_overlap`, `directive_overlap` and `protected_update`, optional
`articleId` identifies the prior story to verify, never a merge instruction.
`failureClass: editorial_protected` retains new coverage for the editor without
marking it seen, consuming retries or automatically re-injecting cached items.
An unchanged discovery record with this code stays available to the editor
without repeating model calls. New URLs reopen it under the normal policy.
The two-hour editor uses the current row and original URLs
to verify and correct before publication. Never persist failed drafts,
model feedback or fetched bodies here. Match by source URLs across runs,
not transient group IDs. A later failure replaces the marker and completion
removes the row. Never republish an existing story as a new one.

## data/seen.json  (written by write.py ONLY, read by dedupe.py)

Dedupe memory. `urls` maps normalized URL -> ISO date first seen. Only
write.py updates this file, and only for groups it actually published — so if
write.py is skipped (no API key) or fails on a group, the story remains
"unseen" and is re-emitted by dedupe.py on the next run. Entries older than
21 days are pruned by write.py.

```jsonc
{ "urls": {"https://www.faa.gov/newsroom/x": "2026-07-26T05:03Z"},
  "titles": [["faa statement denver 737", "2026-07-26T05:03Z"]] }
```

## data/articles/<UTC-hour>.json  e.g. data/articles/2026-07-26T05.json
(written by write.py, read by build.py; one batch file per pipeline hour,
absent when nothing new that hour)

`publishedUtc` is the actual first site publication and supplies article
metadata and RSS. `sortUtc` is required for new manual and scheduled records
and controls the visible news timeline, with `publishedUtc` as the fallback
for legacy records. An update preserves both and stamps `updatedUtc` when
editorial content changes. Image-only changes preserve all article clocks.

```jsonc
{
  "articles": [
    {
      "id": "a-20260726-0547-denver737",   // a-YYYYMMDD-HHMM-<slug>
      "publishedUtc": "2026-07-26T05:47Z",
      "cat": "safety",                     // safety | reg | biz | ops | mil | feature
      "primarySource": "Reuters",
      "articleFormat": "full",             // full | brief | roundup
      "image": null,                       // og:image URL or null
      "archived": false,                   // OPTIONAL true = retained in data,
                                            // excluded from every public page
      "archivedUtc": "2026-07-27T08:56Z", // OPTIONAL audit timestamp
      "archiveReason": "...",              // OPTIONAL audit reason
      "redirectToArticleId": "a-...",      // OPTIONAL archived duplicate only, direct link to a live edition
      "zh": {"title": "...", "summary": "...", "body": ["至少4段；合計>=500實質字元"]},
      "en": {"title": "...", "summary": "...", "body": ["at least 4 paragraphs; >=250 words"]},
      "sources": [{"name": "FAA — Statement", "url": "https://..."}],  // >=1, REQUIRED
      "sourcePublishedUtc": "2026-07-23T04:00Z", // verified source publication
      "sourceDateOnly": false,             // true for date-only sources at 00:00Z
      "sortUtc": "2026-07-23T04:00Z",      // timeline timestamp; use original
                                            // verified source time for backfills
      "sortDateOnly": false,               // true if the timeline uses a date only
      "writer": "gemini:gemini-2.5-flash",  // OPTIONAL provenance "provider:model";
                                            // absent on pre-multi-provider articles
      "facts": [                            // OPTIONAL machine-verified evidence:
        {"factId": "F1", "claim": "...",    // each quote + URL is code-verified
         "sourceQuote": "...",
         "sourceUrl": "https://...",
         "evidenceScope": "source",         // source | archive
         "archiveEventId": null,
         "archiveContext": false}
      ],
      "archiveContext": {                   // OPTIONAL; only when archive facts used
        "archive_context_version": 1,
        "context_id": "deterministic-audit-id",
        "selected_events": [ /* max 3; facts only, no archive full text */ ]
      },
      "riskFlags": ["investigation"],       // OPTIONAL editorial risk flags
                                            // (subset of write.RISK_FLAGS; non-empty
                                            // only on human-approved articles)
      "eventStatus": "under_investigation", // OPTIONAL write.EVENT_STATUSES value
      "entities": {"airlines": ["KLM"]},    // OPTIONAL verified source wording
      "entityEvidence": [                   // OPTIONAL on legacy articles; REQUIRED
        {"entityType": "airlines",           // for every non-empty entity on v2 drafts
         "value": "KLM",
         "sourceQuote": "... KLM ...",
         "sourceUrl": "https://..."}
      ],
      "evidenceVersion": 2                  // OPTIONAL; absent on legacy articles
    }
  ]
}
```

`airportCodeEvidence` is optional and additive: each row contains `name`,
`code`, `sourceQuote` and `sourceUrl`. The writer extracts these exact
name/code pairs from current source title/summary/full text before discarding
fetched text, independently of model facts and entities. Background companions
are excluded. The publishing guard rechecks each quote against the airport
registry and the article's source URLs. Source-specific short names stay local
to that article; ambiguous city names never become global airport aliases.
Reviewed bilingual aliases supply display-name matching, with database-backed
annotation as the fallback when the source does not supply a code. Both writer
assembly and the pre-build guard apply the same first-mention rule.

Resolve editorial overrides before selecting archive evidence. A fact whose
explicit URL is no longer cited cannot inherit another source. Directly
redirected, archived sources may identify a repeat by URL, title and date.
They grant neither evidence nor revision rights on the destination.

## data/review.json and data/review-archive.json

Evidence v2 is deliberately additive and backward-compatible. Existing
articles without `entityEvidence` or `evidenceVersion` remain readable.
New drafts must bind every structured entity value to a verbatim current-source
quote. The writer also deterministically checks high-risk atoms inside each
fact claim (explicit dates/times, counts and technical identifiers) against
that fact's own `sourceQuote`; facts may not borrow those details from another
fact. The original evidence row is retained so future deterministic
alias/canonical-name layers can normalize search/display values without
discarding source provenance.

The former human-review mechanism is retired. `data/review.json` is read only
as a one-time migration source: rows no older than 14 days are re-checked by
the current deterministic source, quote, binding, glossary and fabrication
gates. Passing rows publish; failing or expired rows do not. Every row and its
`retirementResult`, reason and optional article ID is preserved in
`data/review-archive.json`, then `data/review.json` is cleared.

`DRAFT_SCHEMA.status` accepts `publish`, `publish_brief` and `reject`.
`manual_review` remains parser-compatible only for the one-time legacy
migration. Published article files do not persist the editorial status; they
persist `articleFormat` (`full`, `brief` or `roundup`) so old readers remain
compatible. A roundup must label itself as a collection of independent events,
use one numbered paragraph per source item, expand known ICAO aircraft type
codes on first mention, add configured country context to unfamiliar locations,
and avoid implying a causal or operational link. It
uses the neutral site fallback instead of selecting one event's image and does
not create a single `data/incidents.json` row for the whole collection.
Old article facts without the new evidence metadata remain readable. For
archive retrieval, an old fact is eligible only when it already has
`sourceUrl` or its article has exactly one unambiguous source.

## data/flightwatch/  (written by flightwatch.py; queue.json consumed by write.py)

Rare-aircraft monitor state, committed only when changed:

- `state.json`    per-aircraft/airport tracks, pruned to 60 min - NO
                  sensitive aircraft are ever tracked, positions are
                  rounded and never published
- `history.json`  arrival statistics for rarity scoring (operator/type/
                  registration windows; firstRunUtc drives bootstrap mode)
- `events.json`   event registry keyed by stable id
                  fw-sha256(hex|airport|arrival|date)[:16] - the duplicate
                  gate across 5-minute reruns
- `queue.json`    confirmed rare-arrival candidates awaiting the hourly
                  news stage; entries hold identities/times/counts ONLY
                  (never live coordinates). write.py drafts them with
                  prompts/rare-aircraft-news-zh.txt and publishes only after
                  deterministic source and evidence checks pass.

## data/flashes.json  (written by write.py, read by build.py)

Most recent first, max 10 kept:

Public flash and ticker labels use Taipei time for today's entries and
`MM/DD` for older entries, matching the news feed's date policy. The second
marquee pass is a visual duplicate only: it is hidden from assistive
technology and its links are excluded from keyboard navigation.

```jsonc
[ {"timeUtc": "2026-07-26T05:47Z", "hot": true, "pinned": true,
   "zh": "...", "en": "...",
   "articleId": "a-20260726-0547-denver737"} ]
```

## data/incidents.json  (written by write.py, read by build.py)

Most recent first, max 60 kept. Include source-supported actual civil and
military/state-aircraft occurrences regardless of the article's editorial
category. Apply ICAO Annex 13 classifications where applicable:

```jsonc
[
  {
    "date": "2026-07-26",
    "sev": "ser",                          // acc | ser | inc
    "aircraft": "B737-8",
    "operator": "United",                  // or {"zh": "...", "en": "..."}
    "phase": {"zh": "降落", "en": "Landing"},
    "location": {"zh": "丹佛", "en": "Denver"},
    "desc": {"zh": "...", "en": "..."},
    "status": "open",                      // open | closed | prelim
    "sources": ["FAA", "NTSB"],
    "articleId": "a-20260726-0547-denver737"   // may be null
  }
]
```

A single-event article and its direct redirects share one public row per
incident date, newest first. Keep distinct roundup components and orphan rows.
For edited single-event articles use the current summary and cited sources.
An editorial override may supply incidentDetails with a matching date and
corrected aircraft, operator, phase or location (string or bilingual object)
and status (open, closed or prelim). Never override count, severity or ID.
Both weekly statistics and the build use this projection without rewriting the
ledger. A missing incident ledger means the count is unavailable.

## data/stats.json  (written by write.py — optional FlightAware AeroAPI part; read by build.py)

The site-derived fields are always written. FlightAware values are optional;
`flightAwareStatus` distinguishes an unconfigured source from a temporary
failure instead of presenting either as a real zero:

```jsonc
{
  "updatedUtc": "2026-07-26T05:47Z",
  "seriousThisWeek": 3,        // write.py derives from incidents.json
  "flightAwareStatus": "ok",  // ok | unconfigured | unavailable
  "flightAwareUpdatedUtc": "2026-07-26T05:46Z",
  "delaysWorldwide": 4201,
  "cancellationsWorldwide": 318
}
```

The FlightAware disruption endpoint does not provide a denominator for a
worldwide delay rate or an active-NOTAM total. Neither value may be inferred
from this response.

## site/  (written by build.py)

```
site/
├─ index.html                  zh home        /
├─ en/index.html               en home        /en/
├─ news/index.html             zh news index  /news/
├─ en/news/index.html          en news index  /en/news/
├─ news/<id>/index.html        zh article     /news/<id>/
├─ en/news/<id>/index.html     en article
├─ feed.xml                    zh RSS feed    /feed.xml
├─ en/feed.xml                 en RSS feed    /en/feed.xml
├─ incidents/index.html        + en/incidents/
├─ sources/index.html          + en/sources/
├─ about/index.html            + en/about/
├─ changelog/index.html        + en/changelog/
├─ changelog/commits/<sha>/     + en/changelog/commits/<sha>/
├─ commit-records/<sha>.json    public commit summary copies
├─ assets/modernist.css        copied from static/
├─ assets/site.css
├─ assets/app.js
├─ 404.html
└─ .nojekyll
```

All internal links are prefixed with `common.BASE_PATH` (empty by default for
the `https://skytical.tech` custom-domain root).
Every page rendered through `base.html` includes a language-correct footer
button linking to its changelog page.

## data/briefings/  (written by briefing.py, read by build.py)

```
data/briefings/
├─ index.json            {"briefings": [{briefing_id, date, edition,
│                          status published|partial|failed, cutoff_time,
│                          generated_at, item_count}]}
├─ <date>-<edition>.json one briefing per edition (schema in briefing.py:
│                          fixed trailing-24-hour Asia/Taipei window,
│                          sections, coverage_notes, checked_sources,
│                          warnings, generation_mode)
└─ event_index.json      cross-edition event/update tracking: {"events": {event_id:
                           {fingerprint, urls, fact_keys, updates, ...}}}
```

Each morning, afternoon and evening edition is an independently readable
24-hour snapshot, so an event may remain visible across editions while it is
still in-window. Briefings select from published article records after
applying data/editorial-overrides/, plus search results linked to those
records. Each linked row stores article_copy_digest of the bilingual copy,
facts, risk flags and citations (not images). The site uses the canonical
article title, summary and sources if the digest is absent or mismatched,
if writing used the extractive fallback, or if the article has an editorial
override. Edited articles also bypass the briefing writer; they cannot recover
old wording from saved keywords or generated intros. When identity anchors
are absent, separate article IDs cannot collapse solely by same day/category.
As before,
failed runs never modify briefing files and never downgrade a
published/partial index row. build.py renders /briefings/ and
/briefings/<id>/ for published|partial only.
Briefing item source links must be direct original `http(s)` URLs; unsafe
schemes and Google News aggregator links are discovery-only and are dropped
before persistence or reader-facing rendering.

## data/images.json + article "image"  (written by images.py)

`article.images` is an ordered gallery of at most five verified image objects.
Bounded provider searches deduplicate CDN/thumbnail variants and rank event/airframe/model
relevance. `article.image` mirrors its first image for legacy/feed consumers.
Industry roundups retain one image per item (at most three curated images per edition) at
`roundupItems[i].images` and `roundupItems[i].image`, scoped to each item's evidence. `editorialImageLocked`
protects manual galleries. `subjectEn` supplies the English caption. Every
gallery image is independently checked again at render time. Multiple images
reuse the accessible carousel; single images and empty fallbacks remain valid.
The automatic gallery pass runs after `images.py`; `data/image-galleries.json`
tracks retry times independently of the original cover lookup cache.

images.py (after write.py) may set article.image =
{url, link, credit, license, provider,
 kind airframe_photo|file_photo, matched} — an external embed from
Planespotters.net (same airframe, by registration) or Wikimedia Commons
(free-licensed file photo), never a claimed event photo. images.json
caches per-article match/none results. build.normalize_image() is the
only reader; templates always show kind + credit + license + backlink.
The resolver revalidates only the current seven-day article window, prefers
the headline's verified primary carrier, gives airport-operation headlines
priority over generic aircraft matches, and rejects logos, diagrams, interiors,
civic buildings, wreckage and other deterministic false matches. If no
confident replacement exists, the article keeps the neutral site fallback.

`pipeline/image_qa.py` also maintains `data/image-qa.json`, a seven-day
maintainer queue of current image provenance for manual visual inspection.
Its `status` may be kept as `pending`, `approved` or `rejected` by the
maintainer; the queue is not copied to `site/`.

## News scope and search index

The browser cache key is derived from the serialized search payload excluding
only generatedUtc. Stable content can reuse an existing response across builds.
The timestamp in a cached response describes that response, not the site clock.

Broad feeds require both a keyword hit and a transport subject in the
headline. A carrier mentioned only in a summary cannot make an unrelated
headline enter the editorial queue. During a build, stored articles with a
headline outside the same subject gate are omitted from public pages and
orphaned ticker entries are omitted as well; source JSON remains preserved.

`site/search-index.json` keeps titles, summaries and display metadata in their
structured fields and stores body/source text plus matched aliases in its
search field. The search page loads the index only when a query is made, so
visiting the page without searching does not download the full index.
Version 2 also publishes a verified `airlineCodes` map and an `airlines` list
of canonical ICAO identity keys on each record. Exact IATA/ICAO queries filter
by those keys instead of treating short codes as ordinary substrings; an
optional remaining phrase (for example `DE A320`) is then matched only within
that carrier's articles. Membership comes from structured airline entities;
only older rows without airline entity data fall back to an exact reviewed
airline name in the headline. A translated label or passing body mention cannot
override a present entity list. Legacy radar-only IATA aliases are intentionally not
published to the news search index. Short Latin full-text terms of up to three
characters require whole-token matches.
Daily search-box suggestions are also indexed as exact aliases of their linked
article, so every displayed suggestion resolves without weakening ordinary
full-text matching. Previously displayed suggestions stay searchable after the
daily set rotates; a missing historical article only drops its own aliases and
does not invalidate the rest of the batch.

Published article pages may include up to three same-language related links.
The hourly build refreshes Gemini Embedding 2 vectors for recent individual
stories, using only their published titles and summaries. A manually dispatched
article build can refresh them with `refresh_article_embeddings` as well.
All Pages builds can read the same Actions cache. Content changes invalidate individual
vectors. Missing embeddings omit the corresponding links and do not block the
build. The cache is build-only and no vectors or credentials enter site output.

## data/search-prompts.json  (written by search_prompts.py, read by build.py)

A daily set of up to six bilingual search-box questions. `targetDateTpe` prevents
repeat generation for the current version on the same Taipei calendar day.
`generationMode` is `llm` only after every question passes article-ID, question
form, safety, uniqueness and title-anchor validation. A manually curated set
uses `editorial`. `sourceArticleIds` records the published articles used.
The three ordered lists (`sourceArticleIds`, `prompts.zh`, and `prompts.en`) are
one-to-one. If all providers fail, the generator uses complete titles that fit
a question in both languages, which can yield fewer than six pairs.
The site also shows built-in search examples with explicit query values. An
empty submission uses the displayed question or the example’s query value.
No model reasoning is stored.

## data/search-prompt-aliases.json  (written by search_prompts.py, read by build.py)

Bounded history of validated bilingual daily suggestions and their source
article IDs. The generator repairs or creates this registry even when the
current Taipei-day prompt file is already up to date, appends each new daily
set, de-duplicates identical mappings and keeps at most 4,096 rows. The build
ignores malformed or orphaned rows individually and indexes every remaining
prompt as an exact alias of its linked published article.

## data/usage.json  (written by usage.py, read by build.py)

Cumulative LLM API spend: per-model-label {calls, inputTokens,
outputTokens, unknownCalls} + rolling 120-day daily series. Providers
capture usage from each API response; write.py/briefing.py flush once
per run via usage.record_providers(). build.py renders it on a PRIVATE
dashboard at site/u/<AVWIRE_USAGE_TOKEN>/ (noindex, linked from
nowhere) only when that secret is set. Reference list prices live in
config/model_prices.json - theoretical value only; free-tier spend is 0.

`recentRuns` contains sanitized per-work execution diagnostics for hourly
articles, flightwatch events and optional model-assisted briefings. Each row
may contain provider attempts, stable failure classes, fallback order, actual
HTTP/JSON-repair call counts and precisely measured stage durations. It never
contains prompts, source/fulltext bodies, article bodies, headers, keys,
tokens or private dashboard URLs. `usage.record_run()` prunes rows older than
30 days (inclusive boundary) and caps the collection at 1,000 newest rows;
the private renderer validates and applies the same 30-day filter again.
The existing `daily` series remains independent at 120 days.
`nonApiReference` contains purpose-separated official API comparison rates
for work completed through ChatGPT Work/Codex rather than the site's API
pipeline. These rows never contribute calls, tokens, or dollars to the API
ledger totals.
`gptFamilyReference` contains the official standard API text-token rates for
the GPT-5 family. It is a read-only comparison catalogue on the same private
dashboard and likewise never contributes to the usage ledger or totals.

## config/codex_usage.json  (manually refreshed task snapshot)

Checked-in token totals exported from Codex task usage metadata for SKYTICAL
website development. It contains no conversation content, local paths, task
identifiers, credentials or private dashboard URL. `build.py` validates each
row, matches it to `gptFamilyReference`, and calculates a separate theoretical
API-equivalent cost. Cached input is a subset of input and reasoning output is
a subset of output, so neither is counted twice. This snapshot is displayed on
the private dashboard but never merged into `data/usage.json` or its totals.

## Automatic news spending policy

### Free-route availability and admission

`config/free_provider_probe.json` contains one fixed public news source with
quote-verified excerpts. `free_provider_probe.py` checks each free route against
its account model catalog and then the existing draft, evidence and article
construction checks. Only a publishable result grants admission for 24 hours.
`data/provider-routes.json` persists route IDs, finite sanitized diagnostics,
probe version and cooldown timestamps; it contains no prompts or API bodies.
Unavailable model IDs wait 24 hours; failed probes and route-local 400/429 errors
wait six hours. Increment `PROBE_VERSION` when the probe contract changes.

Automatic Super routing is disabled. A hosted NIM Qwen 3.5 fallback is
subject to the same catalog and publication gates. The validation workflow
uses free-service credentials only and never publishes its probe article.
Probes allow the writer's existing single content-repair attempt within 360
seconds. Gemini native-schema HTTP 400 permits one JSON-mode attempt with
the entire schema in the prompt; successful compatibility mode is cached
with admission. All local schema and evidence gates remain mandatory.
Probe HTTP calls and tokens remain in the usage ledger, with separate
`provider_probe` execution traces. Catalog GETs are not generation calls.
Free Gemini/NIM/OpenRouter calls have a 180-second attempt ceiling and a
360-second group budget; the batch cap is five groups. Existing per-platform
cooldowns and per-news paid eligibility still apply. No failed free probe
authorizes a paid fallback for a free-only story.

`editorial_policy.news_policy` derives priority and paid eligibility from current
source headlines/excerpts, excluding archive and background companions. The
owner's eleven examples (routine tests, limited certification, local second-seat
policy, general-aviation orders, small aviation-services stakes, fleet asset
sales, concept mockups, overseas passenger rerouting/bus transfers, regional
counter-drone legal powers and seasonal route/schedule changes) use free-quota
Gemini/NVIDIA or explicit OpenRouter
`:free` routes only. Ordinary news is also free-only. Taiwan relevance can
raise ordering but does not authorize paid calls. Fallback/subscription/other paid
fallbacks are allowed only for explicit critical safety, major operational
interruptions or achieved full type/commercial-passenger approvals. Persisted
`mustReport`/`editorialPriority` flags cannot authorize spend.

The retry scheduler used by both dedupe and write reserves an early slot for
the oldest eligible niche story and caps niche work at two groups per run.
The existing two-retry cap, 2/6/24-hour backoff and freshness window remain.
At equal priority, rotate the second retry to another feed when possible.
With equal urgency and material, repeated evidence shortages rank behind other retries.
Due overflow precedes cooling rows in pending. Background companions are
excluded from retry keys, rediscovery and current-event recovery searches.
When free routes fail or are unavailable, keep the source unseen and queued;
never age a story into paid eligibility. Free-only drafts reserve no Fallback time.
All normal evidence, refusal and publication gates still apply. Routine updates
prefer a concise brief; headline/summary narration cannot pad thin evidence.
Recent-run telemetry records `editorialTier`, `routeReason` and
`paidFallbackAllowed` so the spending decision can be audited.

## Rule-based official announcement briefs

`config/announcement_rules.json` enables a bounded, single-source official-notice route before provider admission/probing. Supported affirmative English sentence grammars produce Chinese/English templates for deliveries, route launches/resumptions, weekly frequency changes and airport facility opening/closure. Full text, explicit fresh publication time, headline/entity binding and a reviewed publisher/actor relationship are mandatory. Ambiguous wording, corrections, unsupported languages/grammars and missing evidence return to the existing model path.

Only the internal compiler calls `validate_draft(..., announcement=True)`; the model JSON schema and ordinary full/brief thresholds remain unchanged. The result still passes verbatim fact verification, evidence binding, atomic claim checks, entity binding, glossary and scope gates. A one-paragraph `articleFormat: announcement` carries `writer: rules:announcement-v1`, `generationMode: rules` and a rule version. It is labelled as an official notice and rule-based compilation across article/home/index/search views, without a model credit. No API key or model probe is needed for an eligible notice. Existing editorial articles stay on their protected revision path.


## Industry-roundup image slots

For `roundupKind: "industry"`, `roundupItems` is the ordered image-slot list:
there is exactly one slide per item, including missing images. Each item has
`image` (the standard image object, or `null` for the branded fallback),
`imageContext` (frozen bilingual component copy, source URLs, entities and
source image candidates), and optional `editorialImageLocked`.

Manual GPT image assignments must update **every intended item's `image`**,
retain credits/licence/source links and `imageContext`, and set that item's
`editorialImageLocked: true` and the reviewed image's `curated: true` (retain
its actual provider). Update any editorial override as well as the article
record. Never replace the list with one top-level image.
The top-level `image` is a backwards-compatible cover derived from the first
available slot; `roundupItemNumber` identifies which item it represents.

Both standard image selection and Terra process each item as a separate job,
with independent cache keys and the component's own evidence. Missing or
rejected images remain `null` and render a fallback slide. The article uses
the same carousel implementation as the homepage. Safety roundups remain
excluded from automatic single-event image selection.

## Concurrent writes to published data  (data_merge.py)

Editors, Devin, Meta Muse and the data workflows all push to `main`, and a
workflow run can take over an hour. When a run replays its data commit on the
branch tip, `data/articles/*.json`, `data/flashes.json` and
`data/incidents.json` merge through `pipeline/data_merge.py` (a git merge
driver named in `.gitattributes` and installed by the workflow), not by line:

- An article or roundup item changed by one side only keeps that side.
- The image fields (`image`, `images`, `imageSelection`,
  `editorialImageLocked`) move as one group. The branch's group stays when the
  branch changed it after the run started or holds `editorialImageLocked: true`.
- All other fields move as one group too. The branch's text stays when the
  branch changed it or the article is editorially managed; the run's redraft
  of that article is dropped with a warning.
- Articles added on either side are kept; an article removed on the branch
  stays removed. Without a common ancestor the branch copy wins.
- Flash and incident rows the run added go on top of the branch's rows.

After the rebase, `data_merge.py guard <tip>` restores from the tip any locked
image the working tree changed, any article it lost and any batch that no
longer parses, and drops a flash or incident row the run added for a redraft
that was not kept. Bot-owned caches and ledgers still resolve with `-X theirs`.
A workflow that commits `data/articles` must install the driver before its
rebase and run the guard after it (`tests/test_data_merge.py` checks this).
