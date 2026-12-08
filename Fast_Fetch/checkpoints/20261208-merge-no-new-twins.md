# 2026-12-08 — Merge-code twin fix (dedup plan §4): stop minting new twins

Branch `fix/merge-fuzzy-union`, from main `3c3fb39a`. The catalog-wide fold
fixes existing twins; this lane stops NEW ones from being created by the merge.

## The three fixes (Fast_Fetch, code only — no data written)

1. **Ambiguous fuzzy resolves to a same-work winner** (`fast_fetch.py`:
   `_find_fuzzy_title_year_match` + new `_resolve_same_work_fuzzy`).
   When the fuzzy fallback finds >1 candidate, it now checks whether every
   candidate resolves to the SAME work under the projector's `work_key_for`
   (same IMDb/TMDb id, or same normalized title+year with no conflicting
   ids). If yes, it attaches to one winner (deterministic: id-carrying
   first, then lowest id) instead of raising and dropping the post — that
   raise is how a refused post came back as a third twin row. The choice is
   recorded in `FUZZY_AMBIGUOUS_RESOLUTIONS` (module list, drained by the
   merge driver) and journalled in `merge_conflicts` with error
   `fuzzy-ambiguous-resolved-to-<winner_id>`, counted in the new stat
   `posts_fuzzy_resolved` — never in `posts_conflicted`. If the candidates
   resolve to DIFFERENT work keys, it still raises (that refusal is
   load-bearing: it stops two different movies merging). The adult-flag
   agreement check is unchanged — a candidate whose flag disagrees is not a
   candidate at all. Forward-looking only: the one historical
   "Fuzzy title+year match is ambiguous" row (hindilinks4u) is untouched.
   `work_key_for` / `work_type_for` are imported lazily from `catalog_v2`
   (which does not import `fast_fetch`, so no cycle) so the work key is
   exactly the projector's — a single source of truth, never a duplicate.
2. **Fuzzy-ambiguous fix + counters** (`merge_catalogs.py`: `merge_site_db`).
   New stat `posts_fuzzy_resolved`; a `resolved` list parallel to
   `conflicts`, inserted into `merge_conflicts` with the
   `fuzzy-ambiguous-resolved-to-<id>` error. A resolution recorded inside
   a failed save is drained and discarded so it cannot be mis-attributed
   to the next post.
3. **0-byte / empty-source guard** (`merge_catalogs.py`: `merge_site_db`).
   A 0-byte source file, a source with no `posts` table, or a source with
   zero posts now raises `ValueError` with a named reason instead of
   merging nothing and looking successful. The fleet driver already
   catches a per-site exception and records `{"error": ...}` without a
   fingerprint, so the site is retried next cycle instead of being skipped
   forever on an empty scrape.

## Tests (new file `Fast_Fetch/test_merge_union.py`, added to backend-ci.yml)

8 tests, all executing the apply path on real temp SQLite DBs
(`save_scraped_data` / `merge_site_db`, asserting on resulting rows):
same-key twin unions releases+sources (no duplicate post/URL); second
print adds its releases; single fuzzy candidate still attaches; ambiguous
fuzzy same-work resolves + journals (winner = lowest id, loser in the
journal, `posts_fuzzy_resolved` 1, `posts_conflicted` 0); ambiguous fuzzy
different works still raises (`posts_conflicted` 1, nothing merged);
0-byte source raises; empty source (0 posts) raises; source without a
posts table raises.

## One existing test updated in each of two files (intentional behaviour change, per plan §4)

`test_merge_catalogs.py::test_ambiguous_fuzzy_match_is_recorded_and_merge_continues`
pinned the OLD behaviour (ambiguous always refuses: `posts_conflicted` 1,
`posts_merged` 1). Its two Puli twins share one work key
(`movie:puli:2015`), so under §4 the incoming Puli now attaches to the
winner instead of refusing. Updated to assert the new behaviour
(`posts_conflicted` 0, `posts_fuzzy_resolved` 1, `posts_merged` 2, journal
error `fuzzy-ambiguous-resolved-to-<winner>`, still exactly one Puli
title, no third twin). The refusal itself is still pinned — by the new
`test_ambiguous_fuzzy_different_works_still_raises` (different IMDb ids).

`test_database.py::test_ambiguous_fuzzy_match_raises_and_creates_nothing`
pinned the same OLD behaviour at the `save_scraped_data` level (it
expected `ValueError` "Fuzzy title+year match is ambiguous"). Renamed to
`test_ambiguous_fuzzy_same_work_resolves_and_creates_nothing` and updated
to assert the new behaviour: the incoming attaches to the lowest-id
winner, no third row is created, and the resolution is recorded in
`FUZZY_AMBIGUOUS_RESOLUTIONS` (drained via
`take_fuzzy_ambiguous_resolutions`). No other file references the old
test name.

## Local verification (before push)

- `test_merge_union.py`: 8 tests, OK.
- `test_merge_catalogs.py`: 20 tests, OK (after the Puli update).
- `test_merge_fleet.py`: 20 tests, OK.
- `test_api_v2.py`: 172 tests, OK.
- `test_database.py`: the fuzzy-related tests pass (5/5, including the
  renamed same-work resolution test). A full-suite run on this box showed
  63 errors that do not reproduce in isolation or in the class group —
  they track the box's load / "database is locked" contention, not the
  change; CI on the hosted runner is the judge for the full suite.
- `test_docs_invariants.py`: run after this checkpoint (count claim
  332→333 / 329→330 dated, size-neutral).

## Gate (to do)

Rebase onto main, Backend + Android CI green on the exact tip, merge by
ref update. No data change, no live-DB write, no adult-flag logic change,
no fold-lane interference. Commit author
`rehanradd <199005610+rehanradd@users.noreply.github.com>`.
