# 2026-12-01 — CONTINUITY.md rotation (bundled-posters re-rebase onto 0bfc617b)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of dataflag-bundled-posters-catalog onto main 0bfc617b (metadata gate + re-pin landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3: My Penguin Friend dedupe) — verbatim in `checkpoints/20261130-continuity-rotation-bundledcat.md`.
- **2026-11-30 — rotated out:** the seven oldest rotation pointers plus the two oldest session entries (Penguin re-rebase onto 15977be4; Latest-released rows re-rebase2 onto 7cc143bd) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
- **2026-11-30 — rotated out (re-rebase3, CI-fix replay):** the four oldest rotation pointers plus the two oldest session entries (Latest-released rows re-rebase2 onto 7cc143bd, updated; Latest-released rows: CI fix) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - Bundled-posters catalog fix (prep, NOT gated)
- dataflag-bundled-posters-catalog from cb0c7f8d: fix_bundled_posters.py repairs 4 poster srcs (7752/7644 Amazon 404; 107752/107795 goojara 403, ArtUrlPolicy-blocked) to TMDb w500 posters, all 200 from VM egress. Dry-run default, live-DB refusal, rollback SQL. Tests 12/12 folded into registered test_backfill_tmdb.py; 0 workflow files. Staging-proven; live DB untouched.

## 2026-11-30 - Latest-released rows re-rebase3 onto 317fa455 (live-health gate landed)
- Rebased `app-latest-released-rows` (37933b1b) onto main 317fa455; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the eleven oldest rotation pointers plus the seven oldest session entries rotated verbatim into `20261130-continuity-rotation-latest-released-rows-rebase3.md` (in two rounds: on the log commit and on replaying the CI-fix commit); count claim 258→262 / 255→259 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
