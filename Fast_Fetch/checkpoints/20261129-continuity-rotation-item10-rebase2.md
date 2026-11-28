# CONTINUITY.md rotation (item10 rebase onto 492b0f70) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-item10-catalog-drought onto main 492b0f70,
to bring the index back under its 12,000-byte budget. Nothing was reworded.
Count claim updated 198→202 / 195→199 dated (+1 rotation note, +1 drought file,
+1 dropgalaxy rotation note, +1 rebase rotation note).

## 2026-11-29 - Phase 5 fix round 4 (backend-loop)
- CI 46258775365: 1 failure, test_hubcloud_drop_10g pin (RV 17 vs 18).
- Fix: test-only — pin 17 → 18, docstring updated; production untouched.
- Tests: hubcloud_drop_10g 8/8, database 245/245, fix1_dispatch 7/7, host_resolvers 325/325, docs 22/22, ci_manifest 10/10.

## Rotated-out history bullets (verbatim)
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 sweep-load hardening) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 dead-host re-verification) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261128-continuity-rotation-dropgalaxy-remap.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item10-dropgalaxy.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2: interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase2.md`.
