# 2026-11-30 — CONTINUITY.md rotation (item17 rebase onto 41498835)

During the rebase of `loop-item17-panel-health` onto main `41498835` (item 15 gate landed), the CONTINUITY.md merge was the union of both sides' rotation pointers (main's 4 + item17's 14), which put the index over its 12,000-byte budget. The fourteen oldest rotation bullets below, plus the two oldest session entries, were rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11213 bytes after the rotation). (Count claim updated 221→227 / 218→224 dated: +5 item-17 files, +1 new rotation note.)

## Rotated-out history bullets

The fourteen oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-30 — rotated out:** Backend-loop item 17 panel health check — verbatim in `checkpoints/20261130-continuity-rotation-item17-rebase.md`.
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

## Rotated-out session entries

The two oldest session entries were moved here verbatim:

## 2026-11-30 - Item 13 gate rebase onto e75f2c55 (T5 landed)
- Rebased `loop-item13-selfheal-residuals` (ac684af4) onto main e75f2c55 after the T5 gate landed; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): resolved as the union of both sides' rotated-out pointers (T5's 4 + item13's 9; both copies of the two overlapping entries exist verbatim in their target files) and the count claim 206→215 / 203→212 dated (verified against `ls checkpoints/*.md` minus README). No workflow files touched on either side. Fresh Backend + Android CI dispatched on the new tip; gate follows separately. (CONTINUITY.md 14,272 bytes after this rebase merge — over the 12,000-byte budget; Backend CI 46355669272 failed the byte-budget test on it, so the two oldest session entries + twelve oldest rotation bullets were rotated verbatim into `20261130-continuity-rotation-item13-gate-rebase.md`, bringing it to 11656 bytes.)
## 2026-11-29 - Backend-loop item 15: instant-play pool re-run
- Pool re-run 02:52–03:10 PKT, existing `reresolve_pool.py`, no code changed. Pre-flight: 40 unattempted of 1,475 (attempted 1,576). Load 5.83 at start — waited for < 4.0 (3.42 at 02:56). Merge finished during batch 27; sweep never stopped; no gate backup. Batches 27/28/29: 41 attempted, 39 resolved, 2 failed, 0 gated. Final: attempted 1,617, unattempted 0 — pool clear. Failures: 10118843 hubcloud.ist DB-locked, 7246351 vcloud.my no_playable_source. 9 of 39 resolved stored=false (pixeldrain API URL refused as non-media; 30 truly banked; resolver follow-up owed). Press REL=90212: 302 every time. Full note: checkpoints/20261129-pool-rerun.md.
