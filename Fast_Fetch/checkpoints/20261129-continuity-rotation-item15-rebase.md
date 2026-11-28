# CONTINUITY.md rotation (backend-loop item 15 rebase onto main 2eb0ce76)

- 2026-11-29 — CONTINUITY.md rotation (backend-loop item 15 rebase): the oldest session entry (2026-11-29 backend-loop item 14: link-scoring flaws) rotated out of `CONTINUITY.md` verbatim during the rebase onto main 2eb0ce76, to bring the index back under its 12,000-byte budget. Full note: `20261129-continuity-rotation-item15-rebase.md`. (Count claim updated 193→196 / 190→193 dated: +2 item-15 files, +1 rotation note.)

## Rotated-out session entry (verbatim)

## 2026-11-29 - backend-loop item 14: link-scoring flaws
- Branch `loop-item14-link-scoring` from `4d1dbd78`. Dead could still win: the prior's -450 lost to +800 stacked bonuses (dead stream 350 > live resolve_required 220), and `for_release` named dead copies as tier link/backup. Fix: `RANK_SCORE_EXPR` zeroes dead/expired; `for_release` excludes dead from winner/backup pool (dead-only tier: band kept, `link: None`); `merge()` ranks link-less tiers last. Expired counted playable+dead: `_finalize` counts now exclude dead/expired states. HDR-as-4K was already fixed by `8096172d`; new matrix test pins it. Tests: tiers 68, catalog_v2 118, catalog_api 183, api_v2 125, docs_invariants 22. No gate. Push/CI pending GitHub auth.

## Rotated-out history bullets (verbatim)

- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261128-continuity-rotation-dropgalaxy-remap.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2: interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 triage) — verbatim in `checkpoints/20261129-continuity-rotation-item9-p2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item9-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
