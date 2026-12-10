# 2026-12-10 — Phase C uhdmovies harvester fixes (H2-REDO)

**Branch:** `fix/phaseC-uhdmovies` — **Base:** main `c618b3ae`.

**Source:** Phase C lane H2 enumeration + route proof
(`~/workspace/scraper-fix-backfill/phaseC-h2-20261210.md` §§1–6): uhdmovies
5,508 queued posts (0 already held in the live catalog), route proof
30/30 thenaukriadda bridges, sitemap current (newest posts Dec 2026).
Projected harvest ~11,000 releases / ~137,000 sources.

**Built (`Fast_Fetch/importers/import_uhdmovies.py`):**
- SITEMAP_INDEX_URL `/sitemap` -> `/sitemap_index.xml`: live the old URL
  is a 404, so `sync` returned 0; the registry's `/sitemap_index.xml`
  200s. Without this one-line fix the importer harvests nothing. Live
  sync now queues 5,541 (5,545 locs − homepage − trashed).
- DETAIL_RE accepts any single-segment slug (was `download-` only): the
  full-sitemap census showed the old pattern dropped ~36 real posts —
  the flagship alt family `1080p-bluray-movie-download-…`,
  `1080p-web-dl-series-download-…`, `2160p-bluray-movie-download-…`
  (1080p/2160p Remux / HDR / Dolby Vision posts) plus 1 typo slug.
  `__trashed-`, the homepage and multi-segment paths stay dropped.
- Adult flag unchanged: no rule touched. Sample title-level count: 0/50
  `is_18_plus=1` (full-crawl count owed from the full dry run).

**Tests:** `python3 -S Fast_Fetch/importers/test_uhdmovies_import.py` →
8 tests OK (7 existing + 1 new: a sync run that queues an alt-family
post while dropping homepage/trashed; slug_from extended to all three
alt-family shapes).
`python3 -S Fast_Fetch/test_docs_invariants.py` → 22 tests OK.

**Dry-run (Frankfurt, scratch DB `/home/ubuntu/uhdmovies-dryrun.db`,
branch code, no live/merged DB writes):** sync queues 5,541;
`--limit 50 --workers 4 --delay 0.4` → 50/50 posts (37 movies,
13 series), 103 releases (2.06/post), 1,033 sources (20.7/post,
10.0/release), 0 failed, 7 s. Services: thenaukriadda 1,033 only
(direct links per quality/mirror, no hub fetches — nothing to 429).
Sample-based full-crawl projection: ~11,400 releases / ~114,000
sources.

**Full crawl COMPLETE (Frankfurt, scratch DB
`/home/ubuntu/uhdmovies-dryrun.db`):** sync 5,541; crawl
`--workers 8 --delay 0.4` → 5,541/5,541 posts (4,116 movies, 1,425
series), 11,434 releases (2.06/post), 100,392 sources (18.1/post,
8.78/release), 0 dead, 0 retryable, ~16 min wall. Services:
thenaukriadda 100,392 only. **Exact title-level adult-flag count:
13/5,541 `is_18_plus=1`** — Sex Education (S1–4), Sex Life S1 + S2,
Dying for Sex, How to Have Sex, Money Shot: The Pornhub Story, The
Threesome, Sex, Party and Lies, sex, lies, and videotape, Ashley
Madison: Sex, Lies & Scandal, Days with My Stepsister, Friends Sex and
Games, The Ugly Stepsister. All fire on the importer's existing
ADULT_RE (`sex` / `threesome` / `porn` / `step-sister`); "The Ugly
Stepsister" is a mainstream 2025 horror film flagged only by the
`step(?:sis|…)` token — a possible over-flag for the merge-time adult
audit (`is_adult_title()` / `audit_adult_flags.py`), NOT a rule change
here (no flag rule was touched on this lane).

**Not done / notes:** thenaukriadda final hop stays unverified
(browser/JS — known, stored as an unverified bridge, no invented final
URL); gdrivepro stays `dead`; merge-time adult-flag derivation over the
full dry-run output still owed before any harvest merge; no
CONTINUITY.md log entry on this lane (parent owns the merge-time
recount — only the tested session-file count claim was bumped 450→451).
