# 2026-12-10 — Phase C topmovies harvester fixes (H2-REDO)

**Branch:** `fix/phaseC-topmovies` — **Base:** main `c618b3ae`.

**Source:** Phase C lane H2 enumeration + route proof
(`~/workspace/scraper-fix-backfill/phaseC-h2-20261210.md` §§1–6): topmovies
3,306 queued posts (0 already held in the live catalog), route proof
30/30 leechpro bridges, sitemap current (newest posts Dec 2026).
Projected harvest ~9,900 releases / ~110,000 sources (see dry-run note
below — the live hubs are thinner than the B1 fixture suggested).

**Built (`Fast_Fetch/importers/import_topmovies.py`):**
- SITEMAP_INDEX_URL `/sitemap` -> `/sitemap_index.xml`: live the old URL
  is the site homepage (200, 0 `<loc>`s), so `sync` queued 0 posts; the
  registry's `/sitemap_index.xml` 200s. Without this one-line fix the
  importer harvests nothing. Live sync now queues 3,315 (3,316 locs −
  homepage).
- DETAIL_RE accepts any single-segment slug (was `download-` only): the
  full-sitemap census showed the old pattern dropped 9 real posts with
  typo prefixes (`ownload-` x8, `mdownload-` x1). `__trashed-`, the
  homepage and multi-segment paths stay dropped.
- Adult flag unchanged: no rule touched. Title-level count from the
  full dry run: 1/3,287 `is_18_plus=1` (LSD 2, `sex` token).

**Tests:** `python3 -S Fast_Fetch/importers/test_topmovies_import.py` →
8 tests OK (6 existing + 2 new: typo-prefix slug_from, a sync run that
keeps typo posts while dropping homepage/trashed).
`python3 -S Fast_Fetch/test_docs_invariants.py` → 22 tests OK.

**Dry-run (Frankfurt, scratch DB `/home/ubuntu/topmovies-dryrun.db`,
branch code, no live/merged DB writes):** sync queues 3,315;
`--limit 50 --workers 4 --delay 0.4` → 50/50 posts (42 movies,
8 series), 173 releases (3.46/post), 776 sources (15.5/post,
4.49/release), 0 failed, 24 s, no hub 429s (leechpro.blog tolerates the
sample rate, unlike modpro.blog). Services: thenaukriadda 603, leechpro
173 — no urlflix file links and no gdrivepro in the sample: the current
leechpro hubs carry ~1 thenaukriadda button (the five-button hub shape
is from older posts; B1's Vakeel Saab fixture).

**Full crawl COMPLETE (Frankfurt, scratch DB
`/home/ubuntu/topmovies-dryrun.db`):** sync 3,315; crawl
`--workers 8 --delay 0.4` → 3,287/3,315 posts (2,649 movies, 638
series), 12,539 releases (3.81/post), 50,078 sources (15.2/post,
3.99/release), 12 min wall. Services: leechpro 12,539, thenaukriadda
37,519, urlflix 20. **28 parked (scraped=-1) after 3 attempts, all one
kind: "post carries no leechpro bridge link"** — verified live on two
of them (Baby 2015, Dear Death): the pages return 200 with a full
title but NO download buttons at all (no leechpro, no other host) —
bridgeless/removed posts, not a parser gap. **Exact title-level
adult-flag count: 1/3,287 `is_18_plus=1`** — "LSD 2: Love, Sex Aur
Dhokha 2" (fires on the importer's existing ADULT_RE `sex` token;
mainstream 2024 film, correct flag per the current rule).

**Not done / notes:** thenaukriadda final hop stays unverified
(browser/JS — known, stored as an unverified bridge, no invented final
URL); gdrivepro stays `dead`; merge-time adult-flag derivation over the
full dry-run output still owed before any harvest merge; no
CONTINUITY.md log entry on this lane (parent owns the merge-time
recount — only the tested session-file count claim was bumped 450→451).
