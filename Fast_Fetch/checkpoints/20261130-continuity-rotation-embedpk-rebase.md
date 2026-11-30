# CONTINUITY rotation — embedpk rebase onto e8499be6 (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the rebase of
`dataflag-embedpk-softdelete` onto main `e8499be6`, to keep the ledger under
the 12,000-byte / 120-line caps: the thirteen oldest rotation bullets plus the
oldest session entry. Nothing reworded or summarized.

## Rotated-out pointers (verbatim)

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

## Rotated-out session entry (verbatim)

## 2026-11-30 - Filesize rebase onto 3374d0f1 (second-egress landed)
- Rebased `dataflag-filesize-floor` (c45a3a9b) onto main 3374d0f1 after the second-egress gate landed; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (main's 3 + filesize's 13) and the count claim 232→235 / 229→232 dated (verified against `ls checkpoints/*.md` minus README; +2 filesize files from the branch commit +1 new rotation note). The fourteen oldest rotation bullets plus the oldest session entry rotated verbatim into `20261130-continuity-rotation-filesize-rebase2.md`, bringing it to 11599 bytes. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately (filesize gate: pixeldrain-only apply, dry-run re-run on the fresh gate backup).

## 2026-11-30 - Seasons rebase onto 6e3f5162 (filesize landed)
- Rebased `dataflag-phantom-seasons` (1f3ca1da) onto main 6e3f5162 after the filesize gate landed; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (main's 2 + seasons' 13) and the count claim 235→238 / 232→235 dated (verified against `ls checkpoints/*.md` minus README; +2 seasons files from the branch commit +1 new rotation note). The thirteen oldest rotation bullets plus the oldest session entry rotated verbatim into `20261130-continuity-rotation-seasons-rebase2.md`, bringing it to 11548 bytes. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
