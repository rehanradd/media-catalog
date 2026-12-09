# movieshub session-bound resolve — 2026-12-09

Branch: `fix/movieshub-session-resolve`. Source of truth: netcap
rollout report `~/workspace/netcap-rollout-20261209.md` §6 (movieshub).

## What was built

`Fast_Fetch/current_hosts.py` — the movieshub watch option lives on
`movieshub.rpmplay.xyz` as `/#<file-hash>`; the page JS calls
`GET /api/public/resolve?file1=<hash>&host=<host>` with
`X-Forwarded-Host: <host>` + the page as Referer, after a page load in
the same session. New code:

- `_unwrap_movieshub(saved_url, fetch)`: parses the hash from the URL
  fragment and the host from the URL; loads the page first (collecting
  any Set-Cookie into a jar); then calls `/api/public/resolve` with
  the jar, `X-Forwarded-Host`, and the fragment-carrying page as
  Referer. A 200 with `{"ok": true, "url": ...}` yields one candidate
  with kind_hint "embed" plus `host2`/`file2`. Failure classes are
  honest: page 403 → "blocked", transport → "transport", resolve 404
  or `ok: false` → "movieshub_unverified" (the bare-curl 404 is a
  session issue, never a dead file), missing fragment/host →
  "movieshub_unverified" with no fetch at all.
- `resolve_movieshub_page(saved_url, fetch)`: public wrapper returning
  `{"ok", "url", "host2", "file2", "failure"}` — the resolve step only,
  for the follow-up capture that finds the file URL inside turboembed.
- `classify_backend` recognises `movieshub.rpmplay.xyz` (exact +
  subdomains; lookalikes such as `notmovieshub.rpmplay.xyz` stay
  unknown).
- `resolve_copy` dispatches the backend, but the resolve lands on a
  turboembed player page, not media: no probe ever runs on it and the
  copy cannot win watch/download. It reports failure "embed_only"
  with `kind: "embed"` and the resolved address preserved as
  `embed_url` (never as `url`, so no consumer mistakes it for media).

Deliberately NOT built: the turboembed file-URL source — the rollout
report leaves it unproven (no file URL in turboembed's `/api/stream`;
the Play run produced no video element or file request). That is the
owed follow-up capture, not this item.

## Live evidence (re-probed from the VM, 2026-12-09 ~07:38 PKT)

- Session-carrying curl replay (page GET with a cookie jar, then the
  resolve with jar + `X-Forwarded-Host` + Referer): **200
  `{"ok": true, "url": "https://turboembed.com/<code>", "host1":
  "rpm", "file1": <hash>, "host2": "turbovio", "file2": <code>}** —
  the report's sample hash still resolves, ~4.5 h after Lane G minted
  it. Bare curl of the same endpoint still 404s (re-confirmed in the
  report's pre-check). The page set no cookies in the curl jar, so the
  session is the page load itself, not a cookie — the resolver
  reproduces the exact flow (page load, then resolve with whatever jar
  the load set) rather than assuming a cookie.
- Live check of the new code itself on the VM: NOT RUN — the HATCH
  egress proxy went down (banner-exchange timeout to 198.19.0.1:3128,
  confirmed by the parent 07:57 PKT as a HATCH-side outage, not a VM
  problem) and SSH to the VM is still refused; from HATCH egress the
  page GET itself fails with transport, so the code cannot be exercised
  live from here either. What stands instead: the live endpoint
  behaviour was proven by curl from the VM before the outage, and the
  mocked tests assert the exact call sequence, headers, cookies, and
  parsing of that flow. Re-run the in-code live check from the VM when
  the egress proxy recovers.

## Tests (all mocked fetches, offline; fixture hashes and turboembed
## codes are obvious fakes, never live values)

- `Fast_Fetch/test_current_hosts.py` — new `MovieshubSessionResolveTests`,
  9 tests: happy path carries session + headers in order (page, then
  resolve); `ok: false` is unverified; resolve 404 is unverified, not
  dead; page 403 blocked; page transport; missing fragment unverified
  with zero fetches; host classification incl. lookalikes;
  `resolve_movieshub_page` wrapper ok/fail shapes; `resolve_copy`
  reports "embed_only" with the embed URL preserved and the probe
  never called (it raises if invoked). Full suite: 101 OK.
- `Fast_Fetch/test_resolver_stage1.py` — 36 OK (unchanged).
- `Fast_Fetch/test_docs_invariants.py` — 22 OK.

## Notes / follow-ups

- The turboembed file-URL capture (longer Play wait or JWPlayer-config
  inspection) is owed before any movieshub copy can play.
- No live token/signature values in code, tests, or docs. The report's
  sample hash was used only in the live curl replay, never stored in
  the repo. No .har content used or copied.
