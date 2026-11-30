# Continuity rotation — metadata-capture re-rebase2 (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the re-rebase of `dataflag-metadata-capture` onto main 7cc143bd, to hold the 12,000-byte cap. Nothing reworded or summarized.

- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.
- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-30 — rotated out:** the four oldest session entries (Embedpk, Crack-xfs, Pixeldrain rebases, Adult content on Home) — verbatim in `checkpoints/20261130-continuity-rotation-adult-home-leak.md`.

## 2026-11-30 - Penguin re-rebase onto 15977be4 (adult-home-leak gate landed)
- Rebased `dataflag-penguin-episodes` (b370bd14) onto main 15977be4; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the two oldest session entries (T5, Penguin build) rotated verbatim into `20261130-continuity-rotation-penguin-rerebase.md`; count claim 249→252 / 246→249 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Adult-home-leak rebase onto a6c32205 (t5-fallback landed)
- Rebased `dataflag-adult-home-leak` (51dde492) onto main a6c32205; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers (main's 1 + adult's 2); the Pixeldrain rebase entry stays rotated out (verbatim in `20261130-continuity-rotation-adult-home-leak.md`); count claim 247→249 / 244→246 dated (verified against `ls checkpoints/*.md` minus README). No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
