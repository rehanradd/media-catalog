# CONTINUITY.md rotation — live-health re-rebase onto 3f00da53 (2026-11-30)

The seven oldest rotation pointers plus the two oldest session entries rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of `sweep-live-health-art-redirect-20261130` onto main 3f00da53 (watchdog gate + re-pin landed), to bring the index back under its 12,000-byte budget.

## Rotated out (verbatim)

- **2026-11-30 — rotated out:** the fourteen oldest rotation pointers (branch side of the watchdog re-rebase union) plus the two oldest session entries (Adult-home-leak rebase onto a6c32205; Penguin re-rebase onto 15977be4) — verbatim in `checkpoints/20261130-continuity-rotation-watchdog-rerebase.md`.
- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.
- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-30 — rotated out:** the four oldest session entries (Embedpk, Crack-xfs, Pixeldrain rebases, Adult content on Home) — verbatim in `checkpoints/20261130-continuity-rotation-adult-home-leak.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3: My Penguin Friend dedupe) + the five oldest rotation pointers — verbatim in `checkpoints/20261130-continuity-rotation-penguin.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-30 Pixeldrain rebase onto 16bce784) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rebase.md`.
- **2026-11-30 — rotated out:** the two oldest session entries (T5-TMDb-fallback, Penguin S1 phantom episodes) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rerebase.md`.

## 2026-11-30 - Penguin re-rebase onto 15977be4 (adult-home-leak gate landed)
- Rebased `dataflag-penguin-episodes` (b370bd14) onto main 15977be4; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the two oldest session entries (T5, Penguin build) rotated verbatim into `20261130-continuity-rotation-penguin-rerebase.md`; count claim 249→252 / 246→249 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Live-health re-rebase onto 7cc143bd (penguin gate + re-pin landed)
- Rebased `sweep-live-health-art-redirect-20261130` (7290cb88) onto main 7cc143bd; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the twenty oldest rotation pointers rotated verbatim into `20261130-continuity-rotation-live-health-rerebase.md`; count claim 252→255 / 249→252 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
