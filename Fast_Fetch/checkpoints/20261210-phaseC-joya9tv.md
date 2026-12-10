# Phase C — joya9tv harvest prep (2026-12-10)

Lane: Phase C harvester, joya9tv only. Branch `fix/phaseC-joya9tv`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-joya9tv-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 06:23–06:40 UTC)

- Sitemap index MOVED: `/sitemap` now 404s; `/sitemap_index.xml` is live —
  58 sub-sitemaps, 57 movie sub-sitemaps, 11,357 detail posts. `sync_catalog`
  queues 11,356 (the one dropped loc is `__trashed-2/`, correctly rejected
  by the detail filter). No non-ASCII locs (0/11,357).
- Chain works end to end: post mirror table (`<tr id='link-N'>`) ->
  `/links/<slug>/` 301 -> `joya9links.com/view/<id>` -> mirror list
  (gdxfiles, new2/new3.multicloudlinks, gdflix.vip, new4.filepress.lat;
  fpgo x0 on sampled views). Random 60-post stratified sample: 60 OK,
  0 failures; 163 releases / 202 sources (2.72 rel/post, 1.24 src/rel).
- Held now (Mumbai live catalog, `mode=ro`): 0 posts — joya9tv was never
  harvested, so all 11,356 queued posts are new.

## Code changes in this branch

1. `SITEMAP_INDEX_URL` `/sitemap` -> `/sitemap_index.xml` (old URL 404s;
   with it `sync_catalog` queued 0). Docstring updated.
2. Season/episode parsing: `S04E14` / `S01E01-03` titles now yield
   `media_type="series"` + season/episode numbers on releases (the old
   word-only `series|season` check missed them, e.g. Dance Deewane S04E14).

## Adult-filter census (the merge-time verification owed)

- Importer `ADULT_RE` flags **0/65** sampled titles. Merge-time
  `is_adult_title()` flags **5/65** (the Ullu titles).
- Full-sitemap slug census (11,357): ullu 236, vivamax 171, mastram 20,
  primeplay 42, kooku 1, hulchul 44, bullapp 22, teflix 3, naughty 3,
  hot-short-film 5, xxx 5, "hot-web-series" 246, soltalkies 18, uncut 253
  (edition label, not a marker), "18" 347 (mostly the year 2018; `18+` /
  full-width `18＋` occur 0 times in slugs — the mp4moviez trap does NOT
  reproduce here).
- Merge-time `is_adult_title()` catches ~356 slugs (ullu/primeplay/kooku/
  hulchul/bullapp/teflix/naughty/hot-short-film) but **misses vivamax (171)
  and mastram (20)** — neither token is in `ADULT_TITLE_PATTERNS` nor in
  the importer's `ADULT_RE` (proven live: 5/5 sampled Ullu/Vivamax posts
  parsed fine with `is_18_plus=0`, incl. "69 (2025) Tagalong Vivamax").
  "Hot Web Series" (246) is unjudged by any rule. **Do not merge this
  harvest until the merge-time flag check covers Vivamax/Mastram** (owner
  call on the pattern list; this lane changed no flag rule). Harvest-time
  filter count if those markers are honoured: ~356 merge-flagged + 191
  vivamax/mastram + 246 hot-web-series undecided.

## Projected harvest (with this branch)

- Queued: 11,356 posts, all new. Expected parsable ~11,356 (60/60 sample);
  expected releases ~30,900; expected sources ~38,200 (bridge + mirrors).
  Mirror sources are STUB bridges (gdxfiles / multicloudlinks / fpgo
  unprobed, B-8 gates them); no final URL is invented.

## Tests

- `test_joya9tv_import.py`: 9 tests, all OK (8 + 1 new: season/episode
  series title; sync test updated to the new index URL).
- Live-verified on Frankfurt: Dance Deewane S04E14 -> series, seasons [4],
  label "Dance Deewane S04E14 [720p]".
