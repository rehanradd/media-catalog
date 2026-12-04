# Continuity rotation — Verify-fold subset check (2026-12-04)

Rotated verbatim from `Fast_Fetch/CONTINUITY.md` during the projector-prune rebase onto main `60daf0ce`, to keep that file under its 12,000-byte cap. Nothing was reworded or summarized.

## 2026-12-04 - Verify-fold subset check (backend-verify-fold-subset, unlanded)
- `verify_fold` false-positived on every DB with a prior fold: it compared the whole cumulative `dedup_fold_journal` (`journaled != merged`) against this fold's members, so a correct second fold reported "journal covers 5 of 5 merged members" as a problem and forced manual fallback. The live DB already has the Doraemon fold journaled.
- Fix in `dedup_fold.py` `verify_fold` (lines 1755–1761): subset check — `missing = merged - journaled`, flag only when a member of THIS fold is unjournaled. Message format unchanged; extra journal entries from earlier folds are ignored. Keyed-tables check untouched (it is a global invariant).
- Tests: new `test_verify_second_fold_with_prior_journal_passes` (fails pre-fix with the false positive, passes post-fix) and `test_verify_catches_unjournaled_member` (true positive, passes pre- and post-fix) in `test_dedup_fold.py`. Local OK: test_dedup_fold 59 (57 + 2 new, 2 skipped).
- Backend CI pending on the exact tip. Do NOT merge - parent gates.
