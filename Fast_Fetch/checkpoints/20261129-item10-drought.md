# 2026-11-29 item 10 — catalog drought: diagnosis + /related fix

Branch: `loop-item10-catalog-drought`, base main `4d1dbd7`.
Investigated 02:52–03:20 PKT 29 Nov 2026, all live reads read-only
(`sqlite3 ...?mode=ro` over SSH, `systemctl`, `journalctl`, logs).
No gate run, no sweep stop, no backup, no restart, no live writes.

## Verdict: OPERATIONAL, not a code bug — no fix owed to the pipeline

The pipeline is running. Inserts are slow because the feeds have
almost nothing genuinely new to insert, and what they do deliver
already exists in the catalog under another URL (canonical-key
dedup), so crawl and merge mostly upsert instead of inserting.

## Ground truth (measured live)

- Posts 461,611 at 19:09 PKT 28 Nov → 461,654 at 02:48 PKT 29 Nov
  (+43 in ~7.5 h), and STILL 461,654 at 03:08 PKT — a full autocrawl
  cycle (02:00) plus its merge added **0 posts**.
- New posts by day (`created_at` is UTC `CURRENT_TIMESTAMP`):
  Nov 16: 404, Nov 17: 33, Nov 18: 68, Nov 19: 8, Nov 22: 1,503,
  Nov 23: 5, Nov 24: 234,088 (javmost bulk), Nov 25: 20,
  Nov 26: 172, Nov 27: 180, Nov 28: 93. The current ~100–180/day is
  the normal rate of the last two weeks outside bulk imports.
- `MAX(created_at)` 2026-11-28 21:43:12 UTC (= 02:43:12 PKT 29 Nov),
  set during the 02:00 cycle's crawl, before its merge started.
- Last 24 h by source: katmoviehd 84, 7starhd 16, ssrmovies 8,
  multimovies 6, vegamovies 6, filmyzilla 1, rogmovies 1 (122 total).

## Timers and runs — all healthy

- `radd-fleet.timer` (03,09,15,21:30 PKT + 600 s random delay):
  active/waiting, last fired 28 Nov 21:39:17, next 29 Nov 03:32.
  Last 8 runs all exit 0 in 2–75 s (world4ufree 21:40,
  vegamovies 15:37, toonworld4all 09:49, ssrmovies 03:38, …).
- `radd-autocrawl.timer` (02,08,14,20:00 PKT): all 4 cycles on
  28 Nov completed SUCCESSFULLY; the 02:00 cycle on 29 Nov also
  completed 03:00:25. Step 1 sync ~38,32x posts cached every
  cycle (flat); Step 2 crawled 144–171 posts/cycle; Step 3 merged
  1–2 sites/cycle, 0 missing, 0 errored.
- `radd-prefetch.timer`: last run 00:32 PKT, next 06:36 — healthy,
  irrelevant to inserts.
- Load 6.35 at 02:52 → 0.18 at 03:08; disk 34 G free; memory fine.
  The 02:00 merge ran 17 min (1019.0 s vs the usual 65–203 s) —
  see below; it finished cleanly, do not re-run it.

## Why so few new posts — three measured layers

1. **The sitemap feeds are stale upstream.** The live vegamovies
   sitemap index (fetched from the VM 02:59) has newest
   `lastmod` 2026-11-26T06:10:42Z — the site's own sitemap has
   not been updated in ~3 days. (Its `sitemap.xml` 301s to
   `sitemap_index.xml`; the sync follows it fine — the 301 is
   benign.) Queued (`scraped=0`) rows' newest `lastmod` per site:
   ssrmovies 2026-11-26, vegamovies 2026-11-24, rogmovies
   2026-11-20, 10xflix 2026-11-11, katmoviehd 2026-08-01;
   filmyzilla / 7starhd / hdhub4u / multimovies have NO lastmod
   on queued rows at all. Only 43 queued rows site-wide have a
   `lastmod` in the last 7 days. The sync faithfully caches what
   the sites publish — and they are publishing almost nothing
   new through the sitemap.
2. **Crawl and merge mostly upsert.** The 02:00 cycle crawled 155
   posts, but the merge that followed created **0** new posts:
   world4ufree merged 10,384 posts / 75,956 releases / 143,376
   sources with `posts_created: 0` and 4,384 conflicts — its 212
   newly staged titles (fleet sync 21:40 PKT) already exist in
   the catalog under other sites' URLs, so the canonical-key
   match updates them instead of inserting. Same shape on the
   crawl side: queued URLs are NOT already in `posts.url`
   (overlap ≈ 0 except multimovies 392), so the upsert happens
   through `_find_existing_post` by canonical key / title-year —
   the sites re-post the same works under new URLs.
3. **The queue is deep but newest-first.** `sitemap_cache`:
   71,384 queued, 9,019 scraped, 935 parked. Queued by site:
   vegamovies 28,237, filmyzilla 24,777, rogmovies 15,880,
   multimovies 1,997, ssrmovies 317, rest < 100. Crawl budget is
   25/site/cycle, so the backlog drains at most ~100/day/site —
   but newest-first means fresh arrivals are still reached
   promptly; the depth gates old backlog, not new titles.

## Dead suspects (checked, ruled out)

- `scraped=1` on crawl success DOES happen, inside
  `save_scraped_data` via `flag_loc` (`fast_fetch.py`, the
  `queue_loc or url` line) — the crawl loop's success path marks
  the row; the `record_crawl_attempt(indexed=True)` branch is
  unused but the marking is not missing. No queue-freeze bug.
- Sync upsert (`ON CONFLICT(loc) DO UPDATE SET lastmod, slug,
  site`) never touches `scraped` — no reset bug.
- `select_crawl_candidates` orders never-tried (`scraped=0`)
  before parked retries — correct.
- `merge_fleet.py` fingerprint skip is sound (count / max id /
  max updated_at / size); 24 sites skipped as unchanged this
  cycle, 2 merged, 0 errored. The 1019 s merge is slow, not
  stuck: world4ufree's 10k-post / 143k-source merge under sweep
  load on 1 vCPU (the sweep's `fast_probe` PID 1267751 was
  running throughout). Watch the next cycle's merge time; if it
  stays >15 min, the merge-vs-sweep contention needs its own
  item — do not kill a running merge to "fix" it.
- Fleet worker runs sync-only by design (it never touches live
  posts; merging is `merge_fleet.py`'s job) — not a stall.

## 10xflix: transient, not dead

All 25 10xflix fetches in the 02:00 cycle failed `HTTP 0`,
but the site is alive from the VM minutes later
(`https://10xflix.beer/` 200 in 0.58 s; `/m` 301). Treat as a
transient egress/fetch blip; the parked rows retry inside
their attempts budget. No domain change owed.

## "No versions for this title yet" (Revyl, 2 movie Details)

Measured: `cat_works` 428,117, of which **1,240 (0.29%) have
zero `cat_releases`**; ledger `posts` with zero `releases`:
**1,335 of 461,654 (0.29%)**. A real but small data gap, not a
widespread outage: a work whose post was created while its
releases failed to parse/save (e.g. `parse_no_releases` — 54
parked in the filmyzilla crawl alone) shows no versions. The
drought explains the shape (few new works, and the ones that
arrive sometimes arrive release-less). No code fix in this
branch; the follow-up is a re-crawl/retry pass over the 1,335
release-less posts (separate item, needs a gate decision).

## The code fix in this branch: GET /api/v1/related 503

Parent measured 02:55 PKT (load 3.89, merge running):
`GET /api/v1/related?work_id=461644&page=1&limit=18` → 503
`{"success": false, "error": "search_timeout"}` 3/3 tries at
10.19 / 10.06 / 10.05 s — the ~10 s `SEARCH_DEADLINE`. Seed
461644 is "The Great Punjab Robbery (2026)", Action/Adventure,
Hollywood, movie, 2026; **194,564 of 461,654 rows score > 0**.

Mechanism, measured on the live catalog (sqlite3 CLI, warm
cache): the COUNT is 0.30 s and a score-only top-18 is 0.37 s —
the LIKE scans are NOT the problem. The joined page query is:
3.2 s in the CLI, and on the 1-vCPU box under sweep+merge load
it stretches past the 10 s deadline. The page query LEFT
JOINed every scored row to `releases` + `download_sources`
(4.7 M rows) and GROUPed before the LIMIT.

Fix (`Fast_Fetch/viewer.py`, `api_v1_get_related`): two-phase,
exact semantics — the score formula, the order (score, then
release+source count, then id), and the total are unchanged.
Phase 1 runs the score once with no join (total = rows scored
> 0). Phase 2 joins only the rows that can reach this page:
every row scoring above the page-boundary score, plus the
whole tie group at the boundary (a row past the slice on id
order can still win the page on the tiebreak). Counts are
fetched for those ids in 900-id IN-list chunks, then the page
is ordered in Python. `SEARCH_DEADLINE` untouched.

Tests (`Fast_Fetch/test_home_rails.py`, already in CI):
- All 66 pass locally (was 64 + 2 new).
- New `test_boundary_tie_group_can_win_the_page`: a row past
  the slice on id order with more prints+mirrors displaces
  into page 1 — pins the tie-group expansion.
- New `test_join_covers_page_candidates_only`: traces SQL and
  asserts every `download_sources` join carries an `IN (` list
  and no statement carries the old `HAVING _rel_score`.
- Scale proof (throwaway `/tmp/related_scale_check.py`, not
  committed): on a 2,000-post ledger the new shape answers
  byte-identically to the old joined shape (total 1,977,
  pages 1/2/3/7 identical).
- `test_docs_invariants.py`: 22 tests OK.

Enrich (`POST /api/v2/enrich`) is NOT touched — owned by the
item-13 agent. Nothing found about it beyond the parent's
measurement (work 12 → 200 in 6.75 s, `no_match` with a
synopsis filled).

## What the parent should do (no agent action taken live)

1. Nothing urgent: no timer, service, or merge needs a restart;
   the 02:00 cycle completed cleanly at 03:00:25 PKT.
2. Watch the next autocrawl merge time (08:00 cycle): if it is
   again >15 min, open a merge-vs-sweep contention item.
3. Follow-ups (separate items, not this branch): re-check the
   vegamovies/rogmovies/filmyzilla sitemap freshness in a few
   days (if their sitemaps stay frozen, the sites may have
   moved feeds/domains — domain-probe lane); consider raising
   `AUTOCRAWL_CRAWL_LIMIT` above 25/site for the three big-queue
   sites to drain the 71k backlog; a retry pass over the 1,335
   release-less posts.
4. Gate checklist: branch `loop-item10-catalog-drought` (one commit,
   6 files, +321/−27; exact tip in the session report to the
   coordinator); local `test_home_rails.py` 66/66,
   `test_docs_invariants.py` 22/22; scale check identical;
   no live state changed by this item; CI (Backend 398476976 +
   Android 398476977) to be dispatched on push if GitHub auth
   revives — see the session report.
