# B2 desiserials — 2026-12-09

Phase B lane B2, branch `fix/b2-desiserials`. Verify-only: the importer
was complete on paper and the catalog gap (30 of 4,727 posts, ZERO
episode posts) is a stale backfill, not a code gap.

## What was verified (firsthand, this branch)

- `players_from_page` captures EVERY allow-listed iframe via `finditer`
  + dedupe and `build_record` puts one source per player on the episode's
  single release — no first-only capture anywhere. Pinned by 2 new tests:
  a fixture page carrying upbolt + vkspeed + vkprime iframes proves all
  three land as sources (in page order, with resource_ids), and a
  `build_record` test proves all three land on the release with
  `player_count: 3` in `raw_meta`. The ad frame on the same fixture is
  still dropped.
- `PLAYER_HOST_RE` covers vkspeed/vkprime/vkseed/upbolt/streamkit/hubvideo/
  desiash with TLDs com/to/net/xyz/club/video/fun; `PLAYER_PATH_RE`
  covers `embed-`/`emb-`/`e/`/`v/`/`embed/` paths (upbolt `emb-…`,
  vkspeed `embed-…` both match).
- Enumeration: `MAX_PAGES=60` × 100 = 6,000 covers the live total.
  `X-WP-Total: 4727` re-measured firsthand from Frankfurt 2026-12-09
  (was 3,646 in October); docstring counts updated to 4,727.
- No code change to the importer was needed. The upbolt m3u8 extraction
  is resolver-side (an `upbolt-hls` worktree already exists for it) and
  was NOT built here.

## Tests

`test_desiserials_import.py`: 61 OK (was 59). `test_docs_invariants.py`: 22 OK.

## Ready for Phase C

Re-run the crawl (`sync` + `crawl_pending`) against a fresh staging DB;
the importer will queue all 4,727 episodes and write every player iframe
per episode. No importer fix gates it.
