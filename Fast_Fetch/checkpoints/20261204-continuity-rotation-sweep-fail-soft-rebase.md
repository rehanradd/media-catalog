# Continuity rotation — Projector-prune + oldest pointers (2026-12-04)

Rotated verbatim from `Fast_Fetch/CONTINUITY.md` during the sweep-fail-soft rebase onto main `932171ea`, to keep that file under its 12,000-byte cap. Nothing was reworded or summarized.

## 2026-12-04 - Projector-prune (backend-projector-prune-stale-ledger-release, unlanded)
- 1-8 fix: a deleted ledger release left its `ledger_release` map row behind (append-only), so the translator resolved the dead id to a wrong print (22928 -> 47703).
- Fix in `catalog_v2.project()`: `_prune_stale_ledger_release_map` deletes `ledger_release` rows with old_id not in `releases` (anti-join). Every projection, kind='ledger_release' only.
- Tests: 3 new in `test_catalog_v2.py`. Tests 1+3 fail pre-fix. Local OK: test_catalog_v2 135.
- Backend CI pending. Do NOT merge - parent gates. Gate must run a projection to confirm 22928 -> 47703 is gone.

## Rotated-out pointers (verbatim)

- **2026-12-02 — rotated out:** the two oldest session entries (Verdict-state fix; Legacy-id identity fallback) — verbatim in `checkpoints/20261202-continuity-rotation-stream-404-fix.md`.
- **2026-12-03 — rotated out:** the five oldest rotation pointers — verbatim in `checkpoints/20261203-continuity-rotation-stream-404-recheck-backfill.md`.
- **2026-12-03 — rotated out:** the 2026-12-02 stream-404 diagnostics entry — verbatim in `checkpoints/20261203-continuity-rotation-stream-404-diag.md`.
