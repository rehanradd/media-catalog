# 2026-11-30 — CONTINUITY.md rotation (item13 rebase onto cb0c7f8d)

During the rebase of `loop-item13-selfheal-residuals` onto main `cb0c7f8d` (T3 gate landed), the entry below was rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11935 bytes after the rebase). The T3 entry stays newest-first in the index. (Count claim updated 206→210 / 203→207 dated: +3 item13 rotation notes the stale claim had missed +1 new rotation note.)

## 2026-11-29 - Backend-loop item 13 residuals (+ enrich deadline)
- Branch loop-item13-selfheal-residuals from 4d1dbd78. (a) Siblings also bank in resolved_cache (fail_count 0; non-media writes no cache row). (b) §3r2: FileMoon 401/403 at use drops the token at once. (c) §3r3: HubCDN all-mirrors-fail queues html_shell hosts for the §1b check. §3r1/r4/r5 already landed. Enrich: 8 s upstream deadline (app timeout 15 s); 3 s write busy_timeout; locked write → 503. Tests: hubcdn 65, filemoon 29, oneround 20, press_busy 7, resolved_cache 124, expiry 36, backfill 95, api_v2 127, docs 22 (13 new).

## Rotated-out history bullets

The oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 resolver-coverage entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 2 entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Phase 5 fix round 4) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase2.md`.
