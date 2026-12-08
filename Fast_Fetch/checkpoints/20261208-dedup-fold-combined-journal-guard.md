# Combined dedup_fold.py fix: journal keyed by work_key + relaxed suspect guard (2026-12-08)

## What was wrong

Two proven bugs in `Fast_Fetch/dedup_fold.py` blocked the remaining
year-fold pairs (63 stale + 181 held + 1 Hit Man = 245 pairs,
~24,887 links).

1. **Journal keyed by id (stale-journal failure, 16:02 PKT).**
   `dedup_fold_journal` is `PRIMARY KEY (merged_id)`, but work ids
   are reassigned on rebuild, so a journal row's `merged_id` can later
   refer to a completely different work. Proven: fold pair
   (87386 -> 37793) failed with "already journaled under 19281" —
   the journal row was old work "Are You There God Its Me Margaret"
   2023, while current work 87386 is "99 Songs" 2021. The full scan
   found 63 such stale pairs (0 genuine conflicts), holding 2,154
   links.
2. **Guard too strict (validation 14:54 PKT, 181 held pairs).**
   `_suspect_explained` blocked on (a) season-only reviews (122
   pairs — season-structure reviews say nothing about identity; the
   identity review's known false positives) and (b) year_conflict
   siblings outside the exact title group (59 pairs — sampled
   siblings are title variants of the same film: "Air Force Elite:
   Thunderbirds" vs "Air Force Elite Thunderbirds", "Blind Waters"
   vs "Blind Waters (2024)", "Dog" vs ".dog"). `_norm_title` is only
   strip+casefold, so punctuation variants landed outside the group.

## Fix

- **Journal (Option A2):** the partition in `apply_fold` now
  compares work_keys — a journal row counts as applying to a member
  only when its `merged_work_key` is the member's CURRENT
  `work_key`. A row whose key differs is stale (id reused for a
  different work) and does not block the pair. `_journal` uses
  `INSERT OR REPLACE` so the new fold supersedes the stale row; the
  gate backup preserves the pre-fold journal, so the old fold's
  audit record is not lost. A member row that is gone has no current
  key, so the old id-only rule applies to it (skip under the same
  survivor, raise otherwise) — the idempotent re-run case is
  unchanged. A matching key under a different survivor still raises.
- **Guard (Option B):** `_suspect_explained` skips season-only
  review kinds (`season_unresolved`, `season_pack_span_unresolved`)
  — they are not identity evidence — while `external_id_conflict`
  and any other non-year_conflict kind still block. New
  `_norm_title_group` normalizes punctuation and parenthetical
  years for the group scope (`_title_group_ids` and the misfile
  planner's suspect check): parenthetical year dropped, every
  non-word run folded to one space, whitespace collapsed. The
  fold's exact-title grouping (`_norm_title`) is unchanged — no new
  pairs are proposed, only the guard relaxes.
- **Not changed:** `fold.sql` has the same id-keyed journal guard
  (step 0) and `INSERT OR IGNORE` journaling; the gate uses
  `apply_fold` (Python), so the SQL path is a follow-up, not part
  of this change. The Hit Man pair (14322 -> 9279) is a sequencing
  artifact (its sibling 10169 was folded away by batch 1, so the
  sibling no longer exists) — the normalized group does not cover
  it; it stays held with its documented reason.

## Tests

9 new tests in `TestCombinedFoldFixes` (`test_dedup_fold.py`,
68 tests total, all OK): the exact 87386 stale-journal case
(applies, journal row superseded, verify clean), a stale row under
the same survivor (does not skip), a matching-key row (still
raises), season-only and season_pack_span reviews (do not block),
season + external_id_conflict (still blocks), the 8 proven title
variants (normalize equal), a variant sibling (counts as in-group,
pair validates + planner proposes), and a genuinely different
sibling (still blocks). Related suites green: `test_catalog_v2`,
`test_duration_backfill`, `test_onepiece_identity_fold`,
`test_orphan_sweep`, `test_work_ref`.

## Re-validation (read-only, current catalog)

Re-validated the remaining 245 pairs against the current merged
catalog with the fixed tool (no writes): see the lane report for
counts. The fold itself is a gated database operation the parent
runs separately after this validation.
