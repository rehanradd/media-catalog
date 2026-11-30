# CONTINUITY.md rotation — deadart re-rebase2 onto e96387a6 (2026-12-01)

The ten oldest rotation bullets plus the two oldest session entries (Deadart re-rebase onto 7cc143bd; Live-health re-rebase onto 3f00da53), moved verbatim out of `Fast_Fetch/CONTINUITY.md` during the re-rebase of `sweep-catalog-deadart-20261130` onto main e96387a6 (latest-rows gate landed), to bring the index back under its 12,000-byte budget.

- **2026-11-30 — rotated out:** the thirteen oldest rotation bullets plus the three oldest session entries (Adult-home-leak rebase, Penguin re-rebase, Sweep dead posters) — verbatim in `checkpoints/20261130-continuity-rotation-deadart-rerebase.md`.
- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.
- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-30 — rotated out:** the four oldest session entries (Embedpk, Crack-xfs, Pixeldrain rebases, Adult content on Home) — verbatim in `checkpoints/20261130-continuity-rotation-adult-home-leak.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3: My Penguin Friend dedupe) + the five oldest rotation pointers — verbatim in `checkpoints/20261130-continuity-rotation-penguin.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-30 Pixeldrain rebase onto 16bce784) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rebase.md`.
- **2026-11-30 — rotated out:** the two oldest session entries (T5-TMDb-fallback, Penguin S1 phantom episodes) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rerebase.md`.
- **2026-11-30 — rotated out:** T3 My Penguin Friend dedupe — verbatim in `checkpoints/20261130-continuity-rotation-sweep-catalog-deadart.md`.

## 2026-11-30 - Deadart re-rebase onto 7cc143bd (penguin gate + re-pin landed)
- Rebased `sweep-catalog-deadart-20261130` (5dfb41b7) onto main 7cc143bd; conflicts in `test_backfill_tmdb.py` (kept both imports: poster_guard + repair_dead_posters) and `Fast_Fetch/CONTINUITY.md` (union of both sides' rotation pointers + session entries; thirteen oldest rotation bullets + three oldest session entries rotated verbatim into `20261130-continuity-rotation-deadart-rerebase.md`; count claim 252→254 / 249→251 dated, verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched, no local test runs (CI verifies). Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Live-health re-rebase onto 3f00da53 (watchdog gate + re-pin landed)
- Rebased `sweep-live-health-art-redirect-20261130` (65a98a6e) onto main 3f00da53; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers + the two oldest session entries (Penguin re-rebase; Live-health re-rebase) rotated verbatim into `20261130-continuity-rotation-live-health-rerebase2.md`; count claim 257→258 / 254→255 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

- **2026-11-30 — rotated out:** the seven oldest rotation pointers plus the two oldest session entries (Penguin re-rebase onto 15977be4; Latest-released rows re-rebase2 onto 7cc143bd) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
- **2026-11-30 — rotated out (re-rebase3, CI-fix replay):** the four oldest rotation pointers plus the two oldest session entries (Latest-released rows re-rebase2 onto 7cc143bd, updated; Latest-released rows: CI fix) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
