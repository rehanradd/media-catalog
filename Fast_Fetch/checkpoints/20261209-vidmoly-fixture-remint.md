# Vidmoly fixture re-mint (2026-12-09)

## What broke
- Backend CI run 48294729946 (main head e62adfe3, branch 41 tip) FAILED on
  `test_database.py::TestVidmolyTrembed.test_full_chain_reaches_the_master_with_post_id_and_audio`:
  `AssertionError: -108 not greater than 0` — `expires_in` went negative.
- Root cause: the fixture's signed token used a FROZEN `s=1796773486` (minted
  04:44 PKT 9 Dec during the vidmoly lane) with `e=43200` (12 h). It expired
  16:44 PKT 9 Dec. Every Backend CI run after that moment fails the same test.
- NOT the ssrmovies commit and NOT the test_redact flake: run 48291479216's
  test_redact tearDown race did NOT recur — test_redact passed on both newer
  tips (48293562894 on c5d49069 SUCCESS, 48294155664 on 62a69e4c SUCCESS). The
  62a69e4c run passed only because its test_database.py ran minutes before
  the expiry.

## Fix (test-only, no production code)
- `Fast_Fetch/test_database.py::TestVidmolyTrembed`: the signed token's `s`
  is now minted at import time (`_S = str(int(time.time()))`); `MASTER_URL`
  builds it by concatenation, `EMBED_HTML` / `MASTER_PLAYLIST` carry a
  `__VIDMOLY_S__` placeholder replaced at class definition time. All six
  occurrences of the frozen epoch replaced; no other fixture in the file
  computes an expiry against `now` (the streamtape / current-hosts epochs
  are plain string assertions, left alone).
- Assertions unchanged: `0 < expires_in <= 43200`, audio tracks hi/ml.

## Tests
- `python3 -S -m unittest test_database.TestVidmolyTrembed` — 6 tests OK.
- Backend CI on this branch is the gate for the full suite.

## Merge note
- Unblocks branch 41 (`fix/fastxmp4-dark-feathers-exclude`, tip e62adfe3) and
  every later branch in the backend-merge queue: all of their CIs would fail
  the same test until this lands. Merge this first, then rebase 41 onto the
  new main and re-CI it.
