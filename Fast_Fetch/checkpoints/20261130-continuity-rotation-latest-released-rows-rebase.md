# 2026-11-30 — CONTINUITY.md rotation (latest-released-rows re-rebase onto 15977be4)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of app-latest-released-rows onto main 15977be4 (adult-home-leak gate landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.
- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-30 — rotated out:** the four oldest session entries (Embedpk, Crack-xfs, Pixeldrain rebases, Adult content on Home) — verbatim in `checkpoints/20261130-continuity-rotation-adult-home-leak.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - Adult-home-leak rebase onto a6c32205 (t5-fallback landed)
- Rebased `dataflag-adult-home-leak` (51dde492) onto main a6c32205; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers (main's 1 + adult's 2); the Pixeldrain rebase entry stays rotated out (verbatim in `20261130-continuity-rotation-adult-home-leak.md`); count claim 247→249 / 244→246 dated (verified against `ls checkpoints/*.md` minus README). No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - T5-TMDb-fallback transience: write the TMDb repair back to posts
- A TMDb-sourced repair reverted to NULL at the next rebuild (projection re-votes from posts only; guard has no TMDb fallback by design). Fix on branch dataflag-t5-tmdb-fallback from 811f8f0f: repair --apply stamps the TMDb poster onto the work's earliest post (direct + post_sources paths, tmdb/imdb fallback; --no-write-back opts out). catalog_v2 untouched. Tests: 6 new in test_backfill_tmdb (56/56), rebuild-survival test in test_catalog_v2 (126/126), docs 22. LANDED 21:05 @ b65036de (main a6c32205).

## Rotated-out pointers (verbatim, second rotation — the file went over budget again when the CI-fix entry landed)

- **2026-11-30 — rotated out:** the one rotation bullet plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows.md`.
- **2026-11-30 — rotated out:** the three oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase.md`.
