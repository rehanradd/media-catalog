# test_redact tearDown retry (2026-12-09)

## What broke
- Backend CI run 48298447753 (branch 41 tip 475a43d1) FAILED 17:11 PKT:
  test_redact.py 1 error of 138 — ERROR PublicEdgeHttpTests
  .test_public_payloads_still_play_the_whole_catalog, traceback line 1738
  tearDown -> line 206 tearDown -> self.temp_dir.cleanup() ->
  shutil.rmtree -> OSError: [Errno 39] Directory not empty.
- SAME race as run 48291479216 (16:45 PKT, different test method in the
  same class). The 16:45 condition is met ("if it fails again the same
  way, apply the argon-style retry fix"). Main tip 1c7a93f0 stays GREEN
  (push run 48298022888 SUCCESS) — main is NOT red; the race hits
  branch CI runs. A second vidmoly failure (run 48296003812,
  expires_in -569) was the same frozen-token time-bomb, already fixed
  by the re-mint (1c7a93f0).

## Fix (test-only, no production code)
- `Fast_Fetch/test_redact.py`: new module-level `_cleanup_temp_dir`
  helper — retries TemporaryDirectory.cleanup up to 5 times with a
  0.2 s sleep, re-raising on the last attempt. `FixtureMixin.tearDown`
  (line 206, the shared choke point every FixtureMixin subclass funnels
  through, including PublicEdgeHttpTests line 1738) now calls it instead
  of bare `self.temp_dir.cleanup()`.
- The argon commit 1fd99057 itself is not reachable from this clone
  (fetch by sha fails; not in local history), so the pattern was
  re-implemented from its description ("retry temp-dir cleanup past a
  mid-rmtree daemon") rather than copied verbatim. Same shape: retry +
  short sleep + re-raise.
- 2 new tests in `TempDirCleanupRetryTests`: transient OSError is
  retried (3rd call succeeds), permanent failure still raises after
  the attempts are exhausted.

## Tests
- `python3 -S -m unittest test_redact.TempDirCleanupRetryTests` — 2 OK.
- Full `test_redact` locally: 140 tests, FAILED (errors=4) — all 4 are
  pre-existing 10 s loopback TimeoutErrors on this loaded box
  (PublicEdgeHttpTests / AdultDenialOnBothPortsTests), the same
  baseline-proven flakiness the server-remint session documented on
  unmodified main d42efc59. None is the tearDown race (no OSError 39)
  and none is caused by this change. Backend CI on the hosted runner
  is the real gate for this suite.
- Scope note: `NeedleLargeDbTests._make_big_ledger` (line ~1421) also
  registers bare `self.temp_dir.cleanup` via addCleanup — a different
  class, same race shape, unobserved. Left alone per the fix order
  (shared line 206 only); follow-up if it ever fails the same way.

## Merge note
- Merge this FIRST (ahead of branch 41). After it lands, rebase 41
  onto the new main and re-CI it — its tip 475a43d1 carries the old
  test_redact.py, so its failed run cannot go green by re-run. Same
  for batch 6 (42–46): their stacked tips predate the fix and their
  in-flight CIs may hit the same race; rebase + re-CI after the fix
  merges.
