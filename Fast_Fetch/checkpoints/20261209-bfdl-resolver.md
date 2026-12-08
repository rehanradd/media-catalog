# bfdl.link resolver — re-crack report §11 (2026-12-09)

Branch `fix/bfdl-resolver`, from main `a9cc5fe9`. Adds the bfdl.link
resolver — Bollyflix's bridge (`bollyflix3.asia`). Own code written
from the technique description — no copied code.

## Live trace (2026-12-09, from HATCH, Gunmaaster G9 chain)

- Download page `bfdl.link/download/watch-gunmaaster-g9-2026-hindi-hd?v=0`
  fetches 200 (66 KB) with a Chrome UA. The `/go/` links are NOT in
  href attributes — the tokens sit in the page JS as
  `go/<base64>.<signature>`: Server 1
  `Z3VubWFhc3Rlci1nOS0yMDI2OjA6MA.N06afbn4T5da` (base64 decodes to
  `gunmaaster-g9-2026:0:0`), Server 2
  `Z3VubWFhc3Rlci1nOS0yMDI2OjA6MQ.dqyZhDfVcbxn` (`...:0:1`).
- `/go/` hop 0: 302 — note the `Location` header arrives lowercase
  (`location`), so the resolver lowercases header names when reading
  it. Target: `go.moviesdl.site/d/gunmaaster-g9-2026/gunmaaster-g9-2026-720p-v2.mkv`.
- Hop 1: 302 → `dl1.moviesdl.site/dl/gunmaaster-g9-2026/gunmaaster-g9-2026-720p-v2.mkv?md5=…&expires=1796789095`.
- Hop 2: **206 video/x-matroska, 1,186,193,011 B** — matches the
  download page's "1.10 GB" exactly.
- Server 2's `/go/` link 302s to the same host
  (`go.moviesdl.site/.../gunmaaster-g9-2026-720p.mkv`).
- **Ultimate host: moviesdl.site** (`go.` → `dl1.`), signed with
  md5 + expires (~6 h from the trace). No body was downloaded at any
  hop — Range `bytes=0-0` requests only, headers only.

## Code

`Fast_Fetch/importers/host_resolvers.py`: `SERVICE_BFDL`,
`BFDL_GO_RE`, `BFDL_MAX_HOPS = 5`, `is_bfdl_url(url)`,
`_bfdl_follow(fetch, go_url)` (redirect-disabled Range hops; a hop
that answers the file itself comes back 206 with a header-sized
slice — the chain never downloads a body; the fetch layer also caps
every body at `PROBE_READ_BYTES`), `unwrap_bfdl(url, fetch=None,
verify=True, referer=None)` — GET the download page, read its `/go/`
tokens in page order (Server 1 first), follow each chain, Range-probe
the landing URL; a dead server falls through to the next; a `/go/`
link given directly skips the page fetch. The final URL is signed,
so the link is a result, never stored durably (`is_temporary=True`,
`expires_in` from `expiry_from_url`, which already reads `expires`).
Wired into `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`.

## Tests

9 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestBfdlRecognition` ×1, `TestUnwrapBfdl` ×8 — full chain active
from the download page, a `/go/` link skips the page fetch, server-1
failure falls through to server 2, page with no server link is
unknown, page failure shapes 404/410 dead, 403/429 blocked, 500
unknown, verify-off stops after the redirect chain, non-bfdl URL
refused before any request, dispatch routes by shape + service).
Fixtures use the REAL §11 values (tokens, hosts, final file,
size 1186193011; the server-2 final md5 is invented — server 2 was
traced only to its `go.moviesdl.site` hop). Two fixes during
writing: the scripted-fetch keys had to be full mid-URLs (the short
`720p-v2.mkv` key also matched the final URL and stole the probe),
and the `expires=` epoch is ~6 h from the trace, not ~1 year, so
the test pins the arithmetic (`expires_in == expires - now ± 5 s`)
instead of the remaining window. Full suite: 342 tests OK.
Backend CI on the branch (run id in the parent report).

## Caveat

Single-title chain (one movie, two servers). The resolver's
per-link Range probe is what guards generality. Registry note only:
Bollyflix moved .foo (dead) → bollyflix3.asia; bollyflix.us is
parked. The registry is not touched in this task.
