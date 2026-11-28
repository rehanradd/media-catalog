# CONTINUITY.md rotation (item10 rebase onto 2eb0ce76) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-item10-catalog-drought onto main 2eb0ce76,
to bring the index back under its 12,000-byte budget. Nothing was reworded.
Count claim updated 193→196 / 190→193 dated (+1 drought file, +1 dropgalaxy rotation note, +1 rebase rotation note).

## 2026-11-29 - backend-loop item 14: link-scoring flaws
- Branch `loop-item14-link-scoring` from `4d1dbd78`. Dead could still win: the prior's -450 lost to +800 stacked bonuses (dead stream 350 > live resolve_required 220), and `for_release` named dead copies as tier link/backup. Fix: `RANK_SCORE_EXPR` zeroes dead/expired; `for_release` excludes dead from winner/backup pool (dead-only tier: band kept, `link: None`); `merge()` ranks link-less tiers last. Expired counted playable+dead: `_finalize` counts now exclude dead/expired states. HDR-as-4K was already fixed by `8096172d`; new matrix test pins it. Tests: tiers 68, catalog_v2 118, catalog_api 183, api_v2 125, docs_invariants 22. No gate. Push/CI pending GitHub auth.

## Rotated-out history bullets (verbatim)
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 importer domain-resolver wiring) — verbatim in `checkpoints/20261128-continuity-rotation-sweep-hardening.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 probe schedule + domain map) — verbatim in `checkpoints/20261128-continuity-rotation-dead-host-rebase.md`.
