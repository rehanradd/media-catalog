# linkszilla domain move (re-verify §5 item 14)

Date: 2026-12-09 (06:50 PKT) · Branch: `fix/linkszilla-domain-move` · Base: main `6496fba5`

## What the re-verify proved (live, VM probe 06:12–06:28 PKT, read-only)

- Fresh ssrmovies post (How to Rob a Bank, 2026) carries 4 view links on
  `https://secure.linkszilla.top/view/<id>`; a view page answers 200 and
  lists a 16-host mirror set (1fichier, gofile, hubcloud, megaup,
  multiup, direct-cloud, gdflix, streamtape, vikingfile, …).
- Bare `linkszilla.top` is DNS-dead (`gaierror: No address associated
  with hostname`) — there is no 301 to follow; it simply does not resolve.
- Correction to the task's premise: the stored domain was ALREADY the new
  one. Every stored reference in the tree already says
  `https://secure.linkszilla.top` (registry `fast_fetch.py:391`,
  `unwrap_linkszilla`, the ssrmovies button regex, the `fast_fetch.py:7173`
  extraction regex, `import_ssrmovies.py`, and all fixtures) — the move
  predates this branch, and the Lane B report's "domain moved" note
  describes the move from the bare host that the code had already
  absorbed. The one stored reference that was NOT pinned to the live host
  was the TLD-generic `bridge_tracer.py` pattern
  (`linkszilla\.[a-z]+/view/`), which would still match the dead bare
  domain.

## Changes

- `Fast_Fetch/bridge_tracer.py`: the `linkszilla_view` pattern is now
  `secure\.linkszilla\.top/view/([A-Za-z0-9_-]+)` — the live host only.
- `Fast_Fetch/test_site_scout.py` (`BridgeTracerTests`, +2): the secure
  view URL is recognised with its view id; the dead bare-domain and
  `.com` view URLs are not recognised.
- `Fast_Fetch/test_linkszilla_domain.py` (new, 4 tests, mocked
  `http_get`, offline): the registry pins
  `https://secure.linkszilla.top`; `unwrap_linkszilla` on a secure view
  URL returns the mirror rows (gofile / 1fichier / megaup / generic) and
  skips the self-link; on the dead bare domain it banks the single bridge
  fallback row and yields no mirrors; the ssrmovies extractor banks a
  linkszilla source for a secure button and no linkszilla URL at all for
  a bare-domain button.
- `.github/workflows/backend-ci.yml`: one step for
  `test_linkszilla_domain.py` (after `test_link_health.py`).

## Tests

- `test_linkszilla_domain.py`: 4 tests OK.
- `test_site_scout.py`: 32 tests OK (30 + 2 new).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## CI fix (first run failed, then fixed)

- Backend CI run 48206364408 FAILED on `test_linkszilla_domain.py`:
  `test_ssrmovies_button_requires_secure_host` — the ssrmovies extractor
  unwraps the linkszilla button LIVE, and on the hosted runner the
  unwrap succeeded, resolving the secure view URL into its real mirrors,
  so the URL no longer appeared verbatim in the sources. (Locally the
  same test passed only because HATCH egress cannot reach the bridge —
  an accidental pass, not a real one.) Fix: the test now stubs
  `fast_fetch.unwrap_linkszilla` to echo its input, so it tests the
  button regex — the thing it claims to test — with no network. The
  failed run's log contains short-lived presigned mirror URLs minted by
  that live unwrap; they expire within hours and are not stored anywhere
  in the repo.

## Notes for the merger

- No stored domain value changed: the registry, the unwrapper, and the
  ssrmovies regexes already carried the live host. This branch is the
  pin + the one generic pattern tightened. If the bridge rotates hosts
  again, the pattern and the registry value move together — the tests
  fail loudly if they drift apart.
- Unrelated: a sibling branch `fix/ssrmovies-linkszilla` (routable
  services for the Watch/GDrive/Download sets) touches the same
  `unwrap_linkszilla` region; it does not touch the domain.
