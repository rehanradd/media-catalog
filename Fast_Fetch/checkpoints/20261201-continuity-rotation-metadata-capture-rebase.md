# CONTINUITY.md rotation — 2026-12-01 (metadata-capture re-rebase onto e96387a6)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of
`dataflag-metadata-capture` onto main e96387a6 (latest-rows gate landed), to bring
the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated rotation pointers (oldest seven)

- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3: My Penguin Friend dedupe) + the five oldest rotation pointers — verbatim in `checkpoints/20261130-continuity-rotation-penguin.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-30 Pixeldrain rebase onto 16bce784) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rebase.md`.
- **2026-11-30 — rotated out:** the two oldest session entries (T5-TMDb-fallback, Penguin S1 phantom episodes) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rerebase.md`.
- **2026-11-30 — rotated out:** the two oldest session entries (embedpk rebase, crack-xfs rebase) plus the oldest rotation bullet — verbatim in `checkpoints/20261130-continuity-rotation-metadata-capture.md`.
- **2026-11-30 — rotated out:** the oldest session entry (metadata-capture build) — verbatim in `checkpoints/20261130-continuity-rotation-metadata-capture-rebase.md`.
- **2026-11-30 — rotated out:** the oldest session entry (T5-TMDb-fallback transience) — verbatim in `checkpoints/20261130-continuity-rotation-metadata-capture-rerebase.md`.
- **2026-11-30 — rotated out:** 3 oldest rotation bullets + 2 oldest session entries (Penguin re-rebase, Adult rebase) — verbatim in `checkpoints/20261130-continuity-rotation-metadata-capture-rebase2.md`.

## Rotated session entries (oldest two)

## 2026-11-30 - Metadata-capture re-rebase2 onto 7cc143bd (penguin gate landed)
- Rebased (a1f2b033) onto main 7cc143bd; only conflict `Fast_Fetch/CONTINUITY.md` (log rotation, union of both sides' pointers); 3 oldest rotation bullets + 2 oldest session entries rotated verbatim into `20261130-continuity-rotation-metadata-capture-rebase2.md`. No code changes. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
## 2026-11-30 - Metadata-capture re-rebase onto 15977be4 (adult-home-leak landed)
- Rebased `dataflag-metadata-capture` (c281c9ca) onto main 15977be4; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' pointers (main's 2 + branch's 2); count verified against `ls checkpoints/*.md` minus README (253 / 250 dated with the new rotation note). Oldest entry (T5 transience) rotated verbatim into `20261130-continuity-rotation-metadata-capture-rerebase.md`. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## Additional rotated session entry (next-oldest, byte budget)

## 2026-11-30 - Live-health re-rebase onto 3f00da53 (watchdog gate + re-pin landed)
- Rebased `sweep-live-health-art-redirect-20261130` (65a98a6e) onto main 3f00da53; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers + the two oldest session entries (Penguin re-rebase; Live-health re-rebase) rotated verbatim into `20261130-continuity-rotation-live-health-rerebase2.md`; count claim 257→258 / 254→255 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
