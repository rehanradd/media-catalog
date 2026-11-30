# 2026-11-30 item-10 retry pass — release-less posts/works: diagnosis + repair

Branch: `dataflag-item10-retry`, base main `cb0c7f8d`. Investigated 05:22–07:00 PKT
30 Nov 2026, all live reads read-only (`sqlite3 ...?mode=ro` over SSH). No gate
run, no live writes, no restart. Dry-run evidence below is from a 19 MB extract
(`/tmp/item10-extract.db`, built on the VM from live SELECTs only: all 1,349
release-less posts + 500 newest healthy posts + their releases/queue/work rows).

## Re-verified counts (live)

- Release-less posts: **1,349** (gate 29 Nov: 1,348 — +1 arrival).
  Release-less works (`release_count = 0`): **1,240** (unchanged).
- By site (posts): moviesflix 780, mp4moviez 157, katmoviehd 144, filmyhit 129,
  themoviebox 55, aryplus 45, multimovies 23, filmyzilla 8, 7starhd 3, hdhub4u 2,
  vegamovies 2, filmywap 1. Works by site: vegamovies 1,047, katmoviehd 63,
  themoviebox 56, aryplus 45, multimovies 17, moviesflix 7, filmyzilla 7,
  7starhd 3, hdhub4u 2 (site rows are projection-attributed, so the
  moviesflix posts mostly surface under vegamovies works).

## Classes (why they have no releases)

- **A — moviesflix links_pending stubs: 780 posts / ~782 works.** The 2026-11-22
  bulk import saved real movie/series pages with metadata but zero releases
  and `raw_meta.links_pending = 1` (series pages publish links later via the
  request box). 104 links_pending posts have since gained releases, so
  re-crawling fills them. Recurrence bug found: `export_staging` booked
  `scraped = 1` on every successful save, so all 967 staging pending posts
  became invisible to `crawl_pending` (`PENDING_SELECT` only takes
  `scraped IN (0, 2)` or parked rows under the error budget).
- **B — queue-eligible, 168 posts:** a `sitemap_cache` row still inside the
  retry budget (`scraped = 0` or `scraped = -1` with `attempts < 3`, transient
  `last_cause` — `select_crawl_candidates` already re-selects these, so the
  normal autocrawl heals them with no write. Raw SQL eligible count is 174;
  6 are junk-shaped and classified junk-first. 2 rows exhausted the budget
  (`attempts >= 3`) but both are junk (vegamovies homepage, hdhub4u
  `xmlrpc.php`), so the classified reset set is **0**.
- **C — projection-stale works: 4.** Their releases landed 2026-11-29, after
  the last projection (`projected_at` 2026-11-27 23:36:57 UTC; 185,797
  releases post-date it): Pratap [Hindi] (122901), O.M: Operation Mole
  (192280), Snow Bride Season 1 (192308), Immaculate 2024 Hollywood
  (427891). The next projection fixes them; nothing here touches `cat_*`.
- **D — junk, 115 posts: never retried, never deleted.** OST pages 32,
  Trailer pages 26, category listings 47, homepages 3, info pages 7,
  endpoint (`xmlrpc.php`) 1. Deleting them is an owner-only call.
- **Manual re-crawl, 285 posts** (no queue row, real titles): filmyhit 129,
  mp4moviez 110 (real movies — only 47 of 157 mp4moviez are listings),
  themoviebox 29, aryplus 13, multimovies 3, filmywap 1. 84 release-less
  posts have no work at all (orphans, mostly junk).

## The repair (this branch)

- `Fast_Fetch/retry_release_less.py` (new): audit (dry-run default, opens
  DBs `mode=ro`) + `--apply` (ledger budget reset scoped to the audit's
  classified set; staging requeue of links_pending posts for
  `crawl_pending`); idempotent; prints the verification SQL.
- `Fast_Fetch/importers/import_moviesflix.py`: a links_pending page now
  books `scraped = 2` (retryable) instead of 1, capped at
  `MAX_PENDING_RETRIES = 2` re-marks so a series whose links never appear
  does not spin the queue forever; the retry script can requeue it
  deliberately afterwards.
- 18 offline tests, folded 2026-12-01 into `Fast_Fetch/test_backfill_tmdb.py` (`Item10*` classes) so the branch pushes without touching `.github/workflows/*`; the standalone module was deleted.
- NOT in this branch (task rule): no `.github/workflows/*` touch, so no CI
  step was added for the new test module — it runs locally only until a
  later lane adds the step; it is recorded in
  `test_docs_invariants.py` UNREGISTERED as known debt (the suite-coverage
  test enforces the ledger). The gate still runs the existing 235 🧪 steps.

## Dry-run evidence (extract, exact script output)

```
[DRY-RUN] ledger: /tmp/item10-extract.db
release-less posts: 1349  release-less works: 1240
class A pending moviesflix (re-crawl fills): 780
class B queue-eligible (autocrawl retries, no write): 168
class B queue-exhausted (this script resets on --apply): 0
class D junk (never retried, never deleted): {'ost-page': 32, 'trailer-page': 26, 'category-listing': 47, 'homepage': 3, 'endpoint-page': 1, 'info-page': 7}
retry-manual by site (no queue row, needs importer re-crawl): {'multimovies': 3, 'aryplus': 13, 'filmyhit': 129, 'filmywap': 1, 'themoviebox': 29, 'mp4moviez': 110}
class C projection-stale works (next projection fixes): 0 []
orphan release-less posts (no work at all): 84
```

Class C reads 0 on the extract because healthy posts were sampled
newest-500 only — the 4 stale works' posts are older healthy posts outside
the sample. Live SQL proved the 4 (see above); the classifier logic for
them is covered by the fixture test.

Apply evidence (on a COPY of the extract, never live): `--apply` reset
0 ledger rows; a second `--apply` also reset 0 (idempotent). Unit tests
prove the staging requeue path (1 row requeued, second run 0) on fixtures.

## What the gate does (no agent action taken live)

1. Gate backup first, then run the script `--apply` against the live ledger
   (expect: 0 ledger resets) and `--staging-db moviesflix.db --apply`
   (expect: 967 staging rows requeued — the live staging count, verified
   30 Nov; the extract has no staging DB).
2. Re-crawl the requeued staging rows
   (`import_moviesflix.py crawl`, operator-run on the VM), merge, re-project.
3. Re-run the script's printed verification queries: release-less posts
   should drop by up to ~780 (moviesflix) + ~168 (autocrawl self-heal over
   the next cycles) + 4 (projection) as those land; junk 115 and manual 285
   stay until their own re-crawl / owner decision.
4. The 285 manual posts still need per-importer re-crawls (filmyhit,
   mp4moviez, themoviebox, aryplus, multimovies importers all have a
   `crawl` subcommand) — a follow-up item, not this branch.
