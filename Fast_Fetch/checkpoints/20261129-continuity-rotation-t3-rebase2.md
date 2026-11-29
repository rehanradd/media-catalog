# 2026-11-29 — CONTINUITY.md rotation (T3 rebase2 onto a5df3b5a)

During the rebase of `dataflag-t3-dedupe` onto main `a5df3b5a` (phase-5 tip + re-pin),
the entry below was rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the
index back under its 12,000-byte budget (12,143 bytes after the rebase). The T3 entry
stays newest-first in the index. (Count claim updated 200→201 / 197→198 dated: +1
rotation note.)

## 2026-11-29 - Phase 5 fix round 4 (backend-loop)
- CI 46258775365: 1 failure, test_hubcloud_drop_10g pin (RV 17 vs 18).
- Fix: test-only — pin 17 → 18, docstring updated; production untouched.
- Tests: hubcloud_drop_10g 8/8, database 245/245, fix1_dispatch 7/7, host_resolvers 325/325, docs 22/22, ci_manifest 10/10.

## Rotated-out history bullets

The two oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 dead-host re-verification) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261128-continuity-rotation-dropgalaxy-remap.md`.
