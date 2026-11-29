# 2026-11-30 — CONTINUITY.md rotation (seasons rebase onto 6e3f5162)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the rebase of `dataflag-phantom-seasons` onto main `6e3f5162`, to bring the index back under its 12,000-byte / 120-line cap. The thirteen oldest rotation bullets plus the oldest session entry. Nothing was reworded or summarized.

## Rotated-out session entry (oldest)

## 2026-11-30 - Second-egress rebase onto a3f0c81c (item 17 landed)
- Rebased `loop-second-egress-recheck` (b4bc87f3) onto main a3f0c81c after the item-17 gate landed; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (main's 4 + second-egress's 10) and the count claim 227→232 / 224→229 dated (verified against `ls checkpoints/*.md` minus README; +4 second-egress files from the branch commit +1 new rotation note). The ten oldest rotation bullets plus the two oldest session entries rotated verbatim into `20261130-continuity-rotation-egress-rebase2.md`, bringing it to 11873 bytes. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately (docs-only, plain ff + HEAD assert).

## Rotated-out rotation bullets (oldest first)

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
- **2026-11-29 — rotated out:** the FLAG 5 phantom-seasons entry (branch `dataflag-phantom-seasons`) — verbatim in `checkpoints/20261130-continuity-rotation-seasons-rebase.md`.
