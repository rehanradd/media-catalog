# CONTINUITY.md rotation — press-honest-409 (2026-12-03)

The two oldest session entries, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the press-honest-409 fix, to bring the index back under its 12,000-byte budget.

## 2026-12-03 - E92 187s stream stall: warm off the critical path (backend-e92-warm-off-path, unlanded)
- `_warm_sibling_bands` ran synchronously between the bank and the 302; its fill scan took ~90 s on One Piece (8,316 releases) → 187 s press, player gave up at 50 s. Now dispatched to a daemon thread (`_start_sibling_warm`, preresolve-semaphore bounded, fail-closed); stream + download routes both use it.
- `fill_links_for_post` capped at FILL_MAX_RELEASES=200 releases (was unbounded): 8,316-release fill 21.1 s → 0.21 s locally, same links. Small posts unchanged.
- `[stream-slow]` gains warm_ms (dispatch cost only). 7 new tests (fill cap x2, dispatcher x4, slow-line warm_ms x1). Local OK: prefetch_worker 30, shared_cache 37, serve_verify 89.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.

## 2026-12-03 - Title-variant fold rule, Doraemon 2026 (backend-title-variant-fold)
- `TITLE_VARIANT_RULE` (`dedup_fold.py`): id-keyed survivor absorbs same-year title-variant twins via the search dedupe's `group_work_rows` token cores (exact same year; no shared token needed; conflicting ids hold the group). New `--plan-title-variant` planner + validator.
- Live-verified read-only: 52/86648/127031 validate into 3959; posts 44980/72615 belong too (40949/63998) — five members; the 1983 original (65798/130697) refuses.
- 9 new tests. Local OK: test_dedup_fold 57 passed, 2 skipped (pre-existing). Backend CI pending; parent lands (ff, no restart) then runs the fold gate.
