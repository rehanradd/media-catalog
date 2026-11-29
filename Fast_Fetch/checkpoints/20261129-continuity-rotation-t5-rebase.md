# CONTINUITY.md rotation — T5 poster lane rebase (2026-11-29)

The backend-loop item 14 session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim on 2026-11-29 during the rebase onto main `c78072a0` (item-14 landing),
to make room for the FLAG 2 / T5 poster re-attach entry plus the CI-fix entry.
Nothing was reworded or summarized.

## 2026-11-29 - backend-loop item 14: link-scoring flaws
- Branch `loop-item14-link-scoring` from `4d1dbd78`. Dead could still win: the prior's -450 lost to +800 stacked bonuses (dead stream 350 > live resolve_required 220), and `for_release` named dead copies as tier link/backup. Fix: `RANK_SCORE_EXPR` zeroes dead/expired; `for_release` excludes dead from winner/backup pool (dead-only tier: band kept, `link: None`); `merge()` ranks link-less tiers last. Expired counted playable+dead: `_finalize` counts now exclude dead/expired states. HDR-as-4K was already fixed by `8096172d`; new matrix test pins it. Tests: tiers 68, catalog_v2 118, catalog_api 183, api_v2 125, docs_invariants 22. No gate. Push/CI pending GitHub auth.

## Also rotated out — seven oldest index bullets

The byte budget (12,000) needed more room than the one session entry freed, so the
seven oldest bullets of the "Rotated session history" list were moved here
verbatim. They stay indexed in `checkpoints/README.md`, which is the complete index.

- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 importer domain-resolver wiring) — verbatim in `checkpoints/20261128-continuity-rotation-sweep-hardening.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 probe schedule + domain map) — verbatim in `checkpoints/20261128-continuity-rotation-dead-host-rebase.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 sweep-load hardening) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 dead-host re-verification) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261128-continuity-rotation-dropgalaxy-remap.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2: interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 triage) — verbatim in `checkpoints/20261129-continuity-rotation-item9-p2.md`.

## Also rotated out — four more oldest index bullets (CI-fix entry)

Room was needed for the T5 CI-fix session entry below, so four more of the
oldest bullets were moved here verbatim.

- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item9-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Item 9 P2 interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-t5.md`., together with the seven oldest index bullets below.
