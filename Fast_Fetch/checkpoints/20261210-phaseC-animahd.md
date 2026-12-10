# Phase C — animahd harvest prep (2026-12-10)

Lane: Phase C harvester (H1), animahd only. Branch `fix/phaseC-animahd`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full probe log: `~/workspace/phaseC-h1/` (probe_enum/census/dryrun +
followup3/followup4 + reproof-out.txt).

## What the dry run proved (Frankfurt, 2026-12-10 01:23–01:40 UTC)

- WP-JSON live: `X-WP-Total: 240` (registry said 239, +1). Sitemap index
  has 5 sub-sitemaps; WP-JSON = sitemap exact. Sync queues 240.
- Full crawl: 240/240 series, 239 posts (15 movies, 224 series), 4,952
  releases, 9,877 sources, 1 declined, 0 failed, 42 s. ~2 sources per
  release: animahd-player 4,952 + gdrive 4,925. Releases with size:
  4,949/4,952 (3 NULL). With synopsis: 239/239. With IMDb: 0 (the site
  uses MAL data instead — `mal_score`/`mal_genres`/`mal_year`/`mal_season`
  stored in raw_meta). Releases/post up to 298 (Naruto Shippuden).
- The 1 declined post (`from-old-country-bumpkin-to-master-swordsman`,
  id 247) yields 0 releases: its page carries 0 sec_route links in its
  static HTML (reproduced twice — crawl + live `parse --url`), while a
  working post (365-days-to-the-wedding) carries 24. Its episode table
  is empty server-side; it parses fine otherwise (title, synopsis,
  rating 6.96, genres Action/Fantasy).
- Full-title census (240 titles): 0 adult markers, 0 MATURE_RE hits.
  No adult gap on this site.
- Held now (Mumbai, mode=ro): 161 posts, all 161 overlap the staged
  set — new = 78 posts.
- **Verified gaps (not code bugs): the registry's enrichment claims do
  not survive a live check.** (a) Subtitles: the site publishes NO
  subtitle/track sources — the 22 "track-pattern" source rows were
  file-ID substring false positives (`VTtoy` contains `vtt`, `LSrt`
  contains `srt`, case-insensitive); the source URL census is gdrive
  uc 4,925 + animahd-player 4,952 + other 0, and the page carries 0
  track mentions. (b) AniList/MAL external IDs: the WP-JSON record
  carries only `_mal_cached_*` metadata (score/genres/season/thumb/
  year) — no AniList/MAL ID or URL on the page or in the record. The
  importer stores the MAL metadata it is given; IDs would need an
  outside lookup at merge time.

## Code changes in this branch

1. `media_type_for()` falls back to the title's own `Season N` marker —
   the bumpkin post (0 episode rows, title says "Season 1") was filed
   as a movie. A bare "Season" without a number does not count, and the
   movie-category / `[MOVIE]` checks still win first.

## Live re-proof of the fix (Frankfurt, fixed importer)

- `parse --url` on the bumpkin post: parses, media_type is now
  "series" (was "movie"), releases still 0 (empty episode table —
  unchanged, as expected).

## Projected harvest (with this branch)

- Queued: 240 posts. Expected parsable ~239 (99.6%); expected new
  posts 78 (held 161). Expected releases ~4,950 (20.7/post).
  Expected sources ~9,880 (41.2/post, 2 per release).

## Merge-time verification owed (NOT fixed here)

- Re-check the bumpkin post at harvest: if its episode table renders
  by then it parses like any other post; if it is still empty it stays
  skipped (no work lost beyond this one title).
- Subtitle sources (`gdrive_tracks`) are still unfound — if subtitles
  are wanted, trace where the player page gets its tracks (the static
  post page and the WP record do not carry them).
- External-ID enrichment (AniList/MAL) needs an outside lookup — the
  site does not publish IDs in any field the importer fetches.

## Tests

- `test_animahd_import.py`: 49 tests, all OK (1 new: a Season title
  with no episode rows is still a series; a movie title stays a movie).
- Neighbours OK: `test_ci_manifest.py` 10 OK, `test_docs_invariants.py` 22 OK.
