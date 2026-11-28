# Backend-loop item 9 — sitemap backlog + parse_error triage (2026-11-29)

Branch `loop-item9-sitemap-parse` from main `4d1dbd7`. All live numbers below are
read-only (`sqlite3 "file:/home/ubuntu/radd-stream-data/merged_catalog_20261025.db?mode=ro"`
over SSH, 02:52 PKT 29 Nov 2026). No live crawls, no live writes, no gate actions.

## Re-measured live

`sitemap_cache` 81,338 rows: `scraped=0` backlog **71,384** (plan time 67,595 → **+3,789**),
`scraped=1` 9,019, `scraped=-1` 935.

Failure causes (935 rows carry one): `parse_no_releases` 617 (66.0%),
`parse_error` **315 (33.7% of failures**, plan time ~28% → up), `sqlite_locked` 3.
Attempts: 930 rows at attempts=1 (still retryable), 5 at attempts=3 (exhausted).
`last_attempt` spans 2026-11-16 → 2026-11-28: **~78 attempts/day** against ~300+/day
net backlog growth.

`parse_error` by site: multimovies 87, katmoviehd 76, vegamovies 54, rogmovies 40,
filmyzilla 25, 7starhd 20, ssrmovies 13.
`parse_no_releases` by site: 10xflix 275, katmoviehd 199, multimovies 80, filmyzilla 54,
hdhub4u 4, 7starhd 3, vegamovies 2.

Backlog by lastmod: 26,845 rows NULL/empty, 44,539 dated. Only 12/315 `parse_error`
locs already exist as posts by URL (55 by slug) — the rest are real losses, not dupes.
0 `parse_error` locs are malformed (no spaces, bad ports, brackets) — the
malformed-URL theory is ruled out on live data.

## Triage findings (code audit + offline probe, fixtures only)

1. **`parse_error` is a black box.** `classify_crawl_failure` records only the cause
   word; the exception type/message is printed to the crawl stdout and lost. The 315
   rows are un-triagable beyond site + URL shape from data alone. The fixes below
   shrink the bucket going forward; the historical rows keep the label.
2. **HTTPError misclassification (FIXED).** `classify_crawl_failure` read `exc.code`
   and then returned `"parse_error"` — the code dispatch below it was unreachable
   for exceptions. Any HTTP error escaping as an exception (404/403/429/5xx) booked
   as "our parser broke". Proven by probe: `HTTPError(404)` → `parse_error`.
3. **Unguarded unwrapper call sites (FIXED, 5).** katmoviehd `fetch_kmhd_bridge`,
   7starhd + 10xflix `unwrap_mobilejsr`, ssrmovies `unwrap_linkszilla`, multimovies
   `unwrap_hubcloud` — a raising bridge propagated out of `extract_post_data_*` and
   failed the whole page as `parse_error`. Proven by probe (stubbed raiser → page
   raise). Each site now banks the bridge row unverified (the shape the unwrapper
   itself returns on failure) and keeps the release — the same degradation the
   generic Vegamovies path already had per release.
4. **Validator refusals mis-bucketed (FIXED).** `save_scraped_data` raises ValueError
   for a payload with no usable title / no attributable site / a non-HTTP(S) URL,
   and the crawl booked it transient `parse_error`. Those three are now `not_a_post`
   (permanent — retrying cannot grow the page a title). Adapter-shape refusals
   ("missing its source URL", "releases/sources must be a list") stay `parse_error`.
5. **Degenerate HTML is `parse_no_releases`, not `parse_error`.** All 8 adapters
   return a release-less dict (never raise) on empty / challenge / title-only /
   quality-only / unknown-title / no-title fixtures — pinned by tests.
6. **Backlog starvation by construction.** `select_crawl_candidates` orders by
   `lastmod DESC`; NULL/`""` lastmod sorts last. Filmyzilla's feed carries no
   `<lastmod>` (all 24,777 backlog rows undated), multimovies 1,997, 7starhd 54,
   katmoviehd 11, hdhub4u 6 — **26,845 rows (37.6% of the backlog)** are never
   selected by the unfiltered crawl while any dated row exists. Site-filtered
   crawls still reach them (ties fall back to rowid order).

## Fixes on the branch

- `Fast_Fetch/fast_fetch.py`: `classify_crawl_failure` HTTPError fall-through to
  the code dispatch + `_is_not_a_post_error` mapping (findings 2, 4); five adapter
  bridge guards (finding 3).
- `Fast_Fetch/test_sitemap_parse.py` (new, 25 tests, offline — temp DB, stubbed
  unwrappers, no network) + CI step in `.github/workflows/backend-ci.yml`
  (233 → 234 🧪 steps).
- Local: `test_sitemap_parse` 25/25, `test_docs_invariants` 22/22, neighbours
  `test_hindilinks4u_retry` 13/13, `test_katmoviehd` 5/5, `test_import_katmoviehd`
  40/40, `test_ssrmovies_import` 13/13, `test_multimovies_import` 14/14,
  `test_filmyzilla_import` 20/20, `test_hdhub4u_import` 27/27 — 179 total, all green.
  Full backend gate is CI's job, not run locally.

## Parked, with reasons

- **P1 — `parse_no_releases` bridge-rotation hypothesis (10xflix 275 + katmoviehd 199
  = 77% of the class).** Shape fits "page carries no mobilejsr.com/view/ links" /
  "page carries no links.kmhd.me/file/ links", but it is UNPROVEN: confirming it
  needs live page reads, and this item ran no live crawls. Next step is one live
  page check per site, then an adapter fix if the bridge host moved.
- **P2 — crawl candidate ordering / drain rate.** No ordering change made here:
  undated-first would stall fresh-post intake for ~344 days at ~78 attempts/day;
  dated-first starves filmyzilla forever. The drain is an ops call (crawl limit
  defaults to 5/invocation; ~78 attempts/day vs +300/day net growth) for the
  coordinator, not a silent reorder in this item.
- **P3 — quality-only-titled pages file as junk posts.** The validator falls back
  `clean_title → title`, so a "Download 720p" page files as a post titled
  "Download 720p" (key `unknown`). Changing the fallback is a validator behaviour
  change, beyond this item; pinned by a test so a future change notices.
- **P4 — the 5 exhausted (attempts=3) + 930 retryable failed rows.** Re-queueing is
  the crawler's normal schedule, not a data fix here. Their causes are correctly
  bucketed going forward; the historical 315 cannot be re-bucketed from data
  (finding 1).
