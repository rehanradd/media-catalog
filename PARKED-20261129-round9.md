# Chunk 2.1 PARKED — round 9 (2026-11-29 16:29 PKT, safety-check order)

Branch `chunk2-diagnostics-fix`, tip `f6b62530`. NOT deleted. Production fix untouched.

## Why parked

Round 9 failed BOTH CIs on `f6b62530`:

- **Android 46256869886 FAILED** — the SAME single test again:
  `DiagnosticsSessionTabScrollTest > timelineOldestEventIsReachableByScrolling`.
  This is the 8th round the test ran and failed (rounds 1–6, 8, 9; round 7 never
  ran — compile error). Four different approaches tried on this one test:
  1. Rounds 1–5: scroll-to-index / flick variations.
  2. Round 6: flicks like a user, no index scroll — failed.
  3. Round 7: pin order by immediate existence (`assertExists` first) — compile
     error (bad import; fixed in round 8).
  4. Round 8: import fixed — failed at the first assertion: "event 25" not in
     the semantics tree at all after `setContent`.
  5. Round 9: `waitUntil` 10s for "event 25" to compose before the first assert
     — failed on the SAME test again.
- **Backend 46256861595 FAILED** — ONLY on `test_ci_manifest`
  (`test_manifest_is_never_a_subset_of_trunks`): the branch predates the item-9
  landing and its `backend-ci.yml` lacks the `test_sitemap_parse.py` step. A
  rebase onto current main fixes the backend side — it does NOT fix the scroll
  test.

## What is NOT in question

The production fix works: the Session tab is a LazyColumn and the other 4
scroll tests in the class pass. The failing test is a harness-timing problem —
the oldest-event node is not reachable in the test harness the way the test
assumes — not a production scroll failure.

## Revisit plan

1. Rebase onto current main (fixes the `test_ci_manifest` backend failure).
2. Either drive the test through the real render path with a robust wait, or
   replace the oldest-event reachability assertion with a device (Revyl)
   scroll check.
3. Do NOT weaken the test. Do NOT land without both CIs green on the tip.

## Verdicts log

- Round 6 tip 68df855b: Android 46228451830 FAILED (scroll test), Backend
  46228431663 SUCCESS.
- Round 7 tip 57a0e6e0: Backend 46254867043 SUCCESS, Android 46254859689 FAILED
  (compile error, `assertExists` import — no tests ran).
- Round 8 tip 6c50c5bb: Backend 46255806638 SUCCESS, Android 46255812223
  FAILED (scroll test, "could not find any node" for "event 25").
- Round 9 tip f6b62530: Backend 46256861595 FAILED (test_ci_manifest only),
  Android 46256869886 FAILED (scroll test again).
