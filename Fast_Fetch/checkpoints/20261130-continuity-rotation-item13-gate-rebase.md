# 2026-11-30 — CONTINUITY.md rotation (item13 gate rebase onto e75f2c55)

During the gate rebase of `loop-item13-selfheal-residuals` onto main `e75f2c55` (T5 gate landed), Backend CI 46355669272 failed `ByteBudgetTests.test_session_logs_are_indexes_not_archives`: `Fast_Fetch/CONTINUITY.md` was 14,272 bytes after the rebase merge (the union of two lanes' rotation pointers), over the 12,000-byte budget. The entries below were rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11656 bytes after the rotation). (Count claim updated 215→216 / 212→213 dated: +1 new rotation note.)

## 2026-11-29 - T3: My Penguin Friend dedupe
- Live: 6863 imdb:tt8609660/2024 + 72556 :2024 + 193102 :2026 (URL says 2024; only year_conflict reviews). dataflag-t3-dedupe: misfile fold + remap guard. Tests 48/48 + 119/119. NOT gated; gate applies plan JSON to staging + rollback CSV.

## 2026-11-29 - FLAG 2 / T5 CI fix: a cleared poster still carries a poster dict
- Backend CI 46272059039 failed 2 BrowseTests: the guard cleared no-alternate posters to NULL and `catalog_api._images` emitted `poster: None` against the documented grid shape. Fix: `_images` now falls back to the work's own art handle (`_missing_art_src`, minted as `public_art_value` mints one; the art route 404s it until real art exists) — never a fabricated URL, never a null poster. Backdrops unchanged (a missing backdrop stays absent). New tests in BrowseTests (NULL poster + absolute-handle form). Tests: catalog_api 185, catalog_v2 122, backfill_tmdb 50, redact 127, docs 22, ci_manifest 10. Rebased onto c78072a0; CI re-dispatched.

## Rotated-out history bullets

The twelve oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase.md`.
- **2026-11-29 — rotated out:** (Item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-t3.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 4 entry — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 10: catalog drought + /related 503) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase3.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Item 9 P2 interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-t5.md`., together with the seven oldest index bullets below.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-t5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 4 session entry — verbatim in `checkpoints/20261129-continuity-rotation-t5-rebase2.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 FLAG 2 / T5 poster re-attach) — verbatim in `checkpoints/20261130-continuity-rotation-t5-rebase4.md`, together with the nine oldest index bullets below.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 sweep-load hardening) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 dead-host re-verification) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261128-continuity-rotation-dropgalaxy-remap.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2: interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase2.md`.
