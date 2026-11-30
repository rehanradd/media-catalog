# CONTINUITY rotation — latest-released-rows build (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the
latest-released-rows build, to keep the ledger under the 12,000-byte /
120-line caps: the one rotation bullet plus the two oldest session
entries. Nothing reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - T5-TMDb-fallback transience: write the TMDb repair back to posts
- A TMDb-sourced repair reverted to NULL at the next rebuild (projection re-votes from posts only; guard has no TMDb fallback by design). Fix on branch dataflag-t5-tmdb-fallback from 811f8f0f: repair --apply stamps the TMDb poster onto the work's earliest post (direct + post_sources paths, tmdb/imdb fallback; --no-write-back opts out). catalog_v2 untouched. Tests: 6 new in test_backfill_tmdb (56/56), rebuild-survival test in test_catalog_v2 (126/126), docs 22. NOT gated, NOT landed; stacks on T5, lands only after T5.

## 2026-11-30 - Pixeldrain rebase onto 16bce784 (embedpk landed)
- Rebased `loop-item15-pixeldrain-media-url` (eeba3bc1) onto main 16bce784; single-commit replay, no code changes. Two conflicts: `Fast_Fetch/test_database.py` import hunk (main's `repair_implausible_sizes` vs the branch's `resolved_cache` — both kept, the branch's tests use `resolved_cache`, main's use `repair_implausible_sizes`) and `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (main's 3 + pixeldrain's 14) and the count claim verified against `ls checkpoints/*.md` minus README. The seventeen oldest rotation bullets plus the two oldest session entries rotated verbatim into `20261130-continuity-rotation-pixeldrain-rebase.md`. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
