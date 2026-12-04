# Continuity rotation — Sweep fail-soft + oldest pointers (2026-12-04)

Rotated verbatim from `Fast_Fetch/CONTINUITY.md` while logging the poster-guard bracket-URL fix, to keep that file under its 12,000-byte cap. Nothing was reworded or summarized.

## 2026-12-04 - Sweep DB-lock fail-soft (backend-sweep-fail-soft-lock, unlanded)
- Sweep batch crashed on DB lock: `VerdictWriter.finish()` re-raised after retries → exit 1; 3 consecutive exits stop the loop (proven Nov 21). 28 identical crashes Nov 19–Dec 3; 1-11 crash 2026-12-02T11:22:56Z.
- Fix in `fast_probe.py` `finish()`: a "locked" `OperationalError` returns stats (exit 0, `lock_errors` > 0) instead of raising; any other error still raises. Dropped rows re-probe later.
- Tests: `test_lock_exhaustion_drops_batch_softly` (renamed from `test_lock_exhaustion_fails_loud`; fails pre-fix) + new `test_non_lock_error_still_raises`. Local: test_fast_probe 89
- Backend CI pending on the exact tip (rebased onto 932171ea). Do NOT merge - parent gates.

## Rotated-out pointers (verbatim)

- **2026-12-03 — rotated out:** the two oldest session entries (Stream-404 recheck-refresh backfill; Stream-slowness fail-open serve) — verbatim in `checkpoints/20261203-continuity-rotation-e92-warm-fix.md`.
- **2026-12-03 — rotated out:** the two oldest session entries (E92 187s stream stall; Title-variant fold rule) — verbatim in `checkpoints/20261203-continuity-rotation-press-honest-409.md`.
- **2026-12-03 — rotated out:** the oldest session entry (Press-honest-409) — verbatim in `checkpoints/20261203-continuity-rotation-press-rank-1-19.md`.
