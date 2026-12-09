# photolinx /action envelope → Workers direct file (2026-12-09)

Branch `fix/photolinx-action-envelope`, from main `6496fba5`. Re-verify
report §5 item 5 (Lane B §S2).

## What was built

`Fast_Fetch/importers/host_resolvers.py`: `is_photolinx_url`,
`unwrap_photolinx` (`SERVICE_PHOTOLINX = "photolinx"`), dispatch
entries in `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`, plus a new
`probe_head` helper (HEAD-only existence check) and one small
`probe_range` improvement (a 200's `content-length` is the true size
when no `content-range` is present).
`Fast_Fetch/importers/test_host_resolvers.py`: `TestProbeHead` (4
tests) + `TestUnwrapPhotolinx` (12 tests) — suite 352 → 368 OK.

## The chain

GET the file page (Referer fastilinks.beauty, the bridge that links
it), read the `generate_url` element's uid + access_token (the same
element shape photojin uses — its two regexes are reused), POST
`{"type": "DOWNLOAD_GENERATE", "payload": {"uid", "access_token"}}`
as JSON to `{final-origin}/action`, and take its `download_url` —
accepted only when it names `workers.dev` or `googleusercontent.com`
(the importer's rule). The uid/token rotate on every page load, so
the link is a result, never stored durably.

## The live probe changed the design (measured 2026-12-09, VM)

The first live run of the shipped code minted a real Workers URL
(`crimson-heart-ccdc.world4ufree-pw.workers.dev/download/Dc2bYdZzkrC`)
but reported `error`: HEAD answers **500** on this Workers script
while GET serves the file — HEAD is not a contract it keeps. The
resolver now falls back to the capped `probe_range` whenever HEAD is
refused (405/501) **or inconclusive** (5xx / transport error); a dead
(404/410) or blocked (401/403/429) HEAD stays a verdict. The Range
fallback is bounded — the fetch layer caps bodies at 200,000 B even
though Workers ignores Range and streams (a raw curl Range GET read
103 MB in 20 s before its own timeout cut it; the first bytes are
real Matroska magic). Second live run: **active**, 200 video/mkv,
2,197,267,669 B (`Street.Fighter.2026.1080p.Hindi.(Line).HDTC_
World4ufree.Vu.mkv`), notes `HEAD inconclusive (HTTP 500); fell back
to a capped Range probe` + `full_body`.

## Tests

`python3 -S Fast_Fetch/importers/test_host_resolvers.py`: 368 OK
(352 baseline + 16 new). `python3 -S
Fast_Fetch/test_docs_invariants.py`: OK. The tests assert the file
is only ever HEADed on the happy path (no GET on workers.dev) and
that a 405 **and** a 500 HEAD both fall back to the capped Range
probe.
