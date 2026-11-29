# 2026-11-30 — CONTINUITY.md rotation (filesize rebase onto 3374d0f1)

During the rebase of `dataflag-filesize-floor` onto main `3374d0f1` (second-egress gate landed), the CONTINUITY.md merge was the union of both sides' rotation pointers (main's 3 + filesize's 13), which put the index over its 12,000-byte budget. The fourteen oldest rotation bullets below, plus the oldest session entry, were rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11599 bytes after the rotation). (Count claim updated 232→235 / 229→232 dated: +2 filesize files, +1 new rotation note.)

## Rotated-out history bullets

The fourteen oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-30 — rotated out:** the fourteen oldest rotation bullets — verbatim in `checkpoints/20261130-continuity-rotation-item15-rebase2.md`.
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
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-filesize.md`.
- **2026-11-30 — rotated out:** the oldest session entry (data flag 4: fileSizeBytes=513 floor) — verbatim in `checkpoints/20261130-continuity-rotation-filesize-rebase.md`.

## Rotated-out session entries

The oldest session entry was moved here verbatim:

## 2026-11-30 - Item 17 gate rebase onto 41498835 (item 15 landed)
- Rebased `loop-item17-panel-health` (48663d6a) onto main 41498835 after the item-15 gate landed; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (main's 4 + item17's 14) and the count claim 221→227 / 218→224 dated (verified against `ls checkpoints/*.md` minus README; +5 item-17 files from the branch commit +1 new rotation note). The fourteen oldest rotation bullets plus the two oldest session entries rotated verbatim into `20261130-continuity-rotation-item17-rebase2.md`, bringing it to 11213 bytes. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately (panel deploy route). Drift note: workspace `backup_guard.py` + `run.py` docstrings still say markers live at /home/ubuntu, live tree says /home/ubuntu/radd-stream-data — sync via the deploy route at the gate.
