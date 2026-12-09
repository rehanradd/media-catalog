# xprimehub fastdl hop-skip — 2026-12-09

Branch: `fix/xprimehub-fastdl-hopskip`. Source of truth: netcap rollout
report `~/workspace/netcap-rollout-20261209.md` §5 (xprimehub) + the
fastdl-gdrive branch `fix/xprimehub-fastdl-gdrive` (CI-green, untouched).

## What was built

The netcap rig proved the chain post → nexdrive → fastdl `embed.php` →
`dl.php?link=<G-Drive direct>`, and that the dl.php hop is skippable:
the direct URL sits in `dl.php?link=`. The hop-skip is a new piece on
top of the existing fastdl path, in both resolvers:

- `Fast_Fetch/current_hosts.py` — `_unwrap_fastdl` now asks for an
  embed URL (`/embed.php?download=` or the old `/embed?download=`)
  with `follow_redirects=False` first: a 3xx whose Location carries
  `dl.php?link=` hands back the direct URL with the landing page never
  fetched; a 200 is parsed from its own already-fetched `var reurl`
  (no second fetch). A 3xx elsewhere falls back to the followed fetch +
  page parse; non-embed saved URLs (a dl.php page) keep the old path
  unchanged. New pure helpers `_fastdl_direct_from_dlphp_url` and
  `_fastdl_direct_from_page` (the latter also covers the bare
  googleusercontent embed variant, mirroring the gdrive branch).
- `Fast_Fetch/fast_fetch.py` — `unwrap_fastdl` gets the same hop-skip
  via a new `_fastdl_embed_probe` (one no-redirect GET returning
  status/location/body, modelled on the gdflix probe, WARP-capped
  timeout), and the page parsing is factored into the same two helpers
  so the probe-200 branch and the `http_get` fallback share one parse.
  The bare-googleusercontent fallback from the gdrive branch is
  included in the shared helper — it overlaps that unmerged branch's
  diff; whichever lands second rebases around it.

## Live evidence (re-probed from the VM, 2026-12-09 ~07:40 PKT)

- Fresh nexdrive bridge page (from the report's xprimehub chain)
  carries a live `fastdl.beer/embed.php?download=<id>`.
- The embed page answers **200, no redirect** (with Referer and with
  nexdrive cookies too) and carries
  `var reurl = "https://fastdl.beer/dl.php?link=<googleusercontent URL>"`
  — so the server-side shape is the 200+reurl one; the 3xx Location
  shape is the browser-session one from the rig. Both are handled.
- The minted file URL was **never fetched** (Range rule held):
  googleusercontent ignores Range and returns the full body, so the
  implementation resolves the URL only and leaves verification to
  `probe_media`'s capped Range read, as before.
- Live check of the new code on the VM (branch files copied to /tmp,
  live tree untouched): NOT RUN — the HATCH egress proxy went down
  mid-task (banner-exchange timeout to 198.19.0.1:3128, confirmed by
  the parent 07:57 PKT as a HATCH-side outage, not a VM problem; the
  VM was verified healthy 07:28 PKT). The scp of the branch files
  stalled in the outage and the check was killed, not left hanging.
  What stands instead: the live page shape the code handles (200 +
  `var reurl`) was proven by curl from the VM before the outage, and
  the mocked tests cover that exact shape plus the 302 Location shape
  from the rig. The 302 shape itself is rig-observed, not curl-proven
  — if CI is green but a later live run shows the embed never 302s
  server-side, that branch is dead code, not a wrong result.

## Tests (all mocked fetches, offline; fixture googleusercontent
## addresses are obvious fakes, never live mints)

- `Fast_Fetch/test_current_hosts.py` — new `FastdlHopskipTests`, 9
  tests: 302 Location skips the dl.php page (1 fetch, no-redirect);
  200 reurl uses the fetched page once; 302 without link= falls back
  to the followed fetch; bare googleusercontent resolves; 200 without
  reurl is unverified; 403 blocked; dl.php saved URL keeps the followed
  fetch; old `/embed?download=` form; `resolve_copy` probes only the
  minted URL. Full suite: 101 OK.
- `Fast_Fetch/test_database.py` — 5 new hop-skip tests + the existing
  dead-page test updated to stub `_fastdl_embed_probe` (it would
  otherwise make a real network call): 302 Location never calls
  http_get; 200 reurl uses the probe body (http_get never called);
  302 without link= falls back to http_get; old embed form; non-embed
  URL never runs the probe. Full suite: exit 0 (266 test methods in
  file; the tail showed only `[init_db] database is locked, retrying`
  noise from parallel test DB init).
- `Fast_Fetch/test_resolver_stage2.py` — 20 OK (unchanged).
- `Fast_Fetch/test_docs_invariants.py` — 22 OK.

## Notes / follow-ups

- The dl.php landing page fetch is the remaining hop only in
  `fast_fetch.unwrap_fastdl`'s fallback path (3xx elsewhere); the
  primary paths never fetch it.
- `fix/xprimehub-fastdl-gdrive` was not touched. Its bare-URL fallback
  is now also present in this branch's shared helper (see above).
- No live token/signature values in code, tests, or docs. No .har
  content used or copied.
