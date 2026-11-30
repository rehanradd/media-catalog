# CONTINUITY rotation — pixeldrain rebase onto 16bce784 (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the rebase of
`loop-item15-pixeldrain-media-url` onto main `16bce784`, to keep the ledger under
the 12,000-byte / 120-line caps: the seventeen oldest rotation bullets plus the
two oldest session entries. Nothing reworded or summarized.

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

- **2026-11-30 — rotated out:** the thirteen oldest rotation bullets plus the oldest session entry — verbatim in `checkpoints/20261130-continuity-rotation-crack-xfs-rebase.md`.
- **2026-11-30 — rotated out:** the T3 dedupe entry — verbatim in `checkpoints/20261130-continuity-rotation-embedpk.md`.
- **2026-11-30 — rotated out:** the thirteen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-embedpk-rebase.md`.
- **2026-11-30 — rotated out:** T3 dedupe entry — verbatim in `checkpoints/20261130-continuity-rotation-item15pixeldrain.md`.
## Rotated-out session entries (verbatim)

## 2026-11-30 - EMBEDPK soft-delete prep refresh
- Branch dataflag-embedpk-softdelete from cb0c7f8d. Live re-count: 16338 ds (16338 live) + 16329 cl (16292 live) — identical to 29 Nov prep; fresh CSVs md5-identical to committed CSVs, no refresh. Plan: checkpoints/20261130-embedpk-prep.md. NOT applied, NOT gated.
## 2026-11-30 - Item-15 follow-up: pixeldrain media URL
- Bare `/api/file/<id>` refused by the bank's media probe (9 rows resolved, stored:false). Unwrap now returns `/api/file/<id>?download`. 6 new tests; 1,027 green, 22 modules. Branch `loop-item15-pixeldrain-media-url` from `cb0c7f8d`. NOT gated.
