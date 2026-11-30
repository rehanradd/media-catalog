# 2026-11-30 — CONTINUITY.md rotation (second-egress rebase onto a3f0c81c)

During the rebase of `loop-second-egress-recheck` onto main `a3f0c81c` (item 17 gate landed), the CONTINUITY.md merge was the union of both sides' rotation pointers (main's 4 + second-egress's 10), which put the index over its 12,000-byte budget. The eleven oldest rotation bullets below, plus the two oldest session entries, were rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11873 bytes after the rotation). (Count claim updated 227→232 / 224→229 dated: +4 second-egress files, +1 new rotation note.)

## Rotated-out history bullets

The eleven oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-item13-rebase.md`.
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

## 2026-11-29 - T3: My Penguin Friend dedupe
- Live: 6863 imdb:tt8609660/2024 + 72556 :2024 + 193102 :2026 (URL says 2024; only year_conflict reviews). dataflag-t3-dedupe: misfile fold + remap guard. Tests 48/48 + 119/119. NOT gated; gate applies plan JSON to staging + rollback CSV.
## 2026-11-29 - Second-egress re-check of the 8 down registry sites
- Re-probe 02:52–02:57 PKT, 3 egresses (Oracle direct, Oracle via WARP proxy :40000, hatch): 0 of 8 dead. 6 live (themoviebox 63,367 posts, 10xflix, harpalgeo, megacartoons, movienestbd, animeworld); hdtvb MOVED (hdboss.in 301 → hdhubs.in, remap owed); dramadog BOT-FILTERED (Cloudflare challenge, all 3 egresses). Dropgalaxy is not in the domain map (link host, not a registry site), so all 8 were checked, not 7. Report: checkpoints/20261129-second-egress-recheck.md. NO deletions, NO registry edits.
