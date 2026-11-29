# CONTINUITY.md rotation (phase5-rebase2 lane) — 2026-11-29

The oldest session entry (backend-loop item 14: link-scoring flaws) was rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the rebase of loop-phase5-resolver-coverage onto main c78072a0, to bring the index back under its 12,000-byte budget (13,237 bytes after the rebase). Nothing was reworded. Count claim updated 194→198 / 191→195 dated (+1 rotation note, +3 rebase files the stale claim had missed).

## 2026-11-29 - backend-loop item 14: link-scoring flaws
- Branch `loop-item14-link-scoring` from `4d1dbd78`. Dead could still win: the prior's -450 lost to +800 stacked bonuses (dead stream 350 > live resolve_required 220), and `for_release` named dead copies as tier link/backup. Fix: `RANK_SCORE_EXPR` zeroes dead/expired; `for_release` excludes dead from winner/backup pool (dead-only tier: band kept, `link: None`); `merge()` ranks link-less tiers last. Expired counted playable+dead: `_finalize` counts now exclude dead/expired states. HDR-as-4K was already fixed by `8096172d`; new matrix test pins it. Tests: tiers 68, catalog_v2 118, catalog_api 183, api_v2 125, docs_invariants 22. No gate. Push/CI pending GitHub auth.

## Rotated-out history bullets

The five oldest rotation bullets, moved verbatim out of `Fast_Fetch/CONTINUITY.md` in the same rotation (the complete index is `checkpoints/README.md`).

- **2026-11-28 — rotated out:** the two oldest session entries (2026-11-28 HDR banding fix; 2026-11-28 projection reset=False upsert fix) — verbatim in `checkpoints/20261128-continuity-rotation-importer-wiring.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 http_get keep-alive) — verbatim in `checkpoints/20261128-continuity-rotation-probe-schedule.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 importer domain-resolver wiring) — verbatim in `checkpoints/20261128-continuity-rotation-sweep-hardening.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 probe schedule + domain map) — verbatim in `checkpoints/20261128-continuity-rotation-dead-host-rebase.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 sweep-load hardening) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
