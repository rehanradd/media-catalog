# CONTINUITY.md rotation — watchdog re-rebase onto 7cc143bd (2026-11-30)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the rebase of `sweep/watchdog-a1-false-crit-20261130` onto main 7cc143bd (penguin gate landed), to bring the index back under its 12,000-byte budget.

## Rotated-out pointers (branch side of the union)

- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 resolver-coverage entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 2 entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Phase 5 fix round 4) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase.md`.
- **2026-11-29 — rotated out:** (Item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-t3.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 4 entry — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 10: catalog drought + /related 503) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase3.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3 dedupe) — verbatim in `checkpoints/20261130-continuity-rotation-t3.md`.

## Rotated-out session entries

## 2026-11-30 - Adult-home-leak rebase onto a6c32205 (t5-fallback landed)
- Rebased `dataflag-adult-home-leak` (51dde492) onto main a6c32205; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers (main's 1 + adult's 2); the Pixeldrain rebase entry stays rotated out (verbatim in `20261130-continuity-rotation-adult-home-leak.md`); count claim 247→249 / 244→246 dated (verified against `ls checkpoints/*.md` minus README). No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Penguin re-rebase onto 15977be4 (adult-home-leak gate landed)
- Rebased `dataflag-penguin-episodes` (b370bd14) onto main 15977be4; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the two oldest session entries (T5, Penguin build) rotated verbatim into `20261130-continuity-rotation-penguin-rerebase.md`; count claim 249→252 / 246→249 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
