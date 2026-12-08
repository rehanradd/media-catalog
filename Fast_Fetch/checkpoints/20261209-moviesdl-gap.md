# moviesdl gap — bfdl.link relative /go/ tokens (2026-12-09)

Branch `fix/moviesdl-gap`, from main `6496fba5`. Item 1 of the
exhaustive-trace HubCDN group (§4 HIGH 1): verify `unwrap_bfdl`
covers the trace §1.1.1 chain, build the gap if there is one.

## Verdict: ALMOST covered — one real gap, fixed here

`unwrap_bfdl` (merged from the same §11 evidence) already implements
the whole chain: download page → `/go/` tokens in page order →
`go.moviesdl.site` → `dl1.moviesdl.site`, signed md5 + expires,
Range probe, 6 h life, fall-through to the next server. The chain
itself re-proved live from the VM on the Gunmaaster G9 page:

- `/go/` hop: 302 → `go.moviesdl.site/d/gunmaaster-g9-2026/gunmaaster-g9-2026-720p-v2.mkv`.
- Next hop: 302 → `dl1.moviesdl.site/dl/...?md5=…&expires=1796795300`
  (now 1796773700 UTC → 21,600 s = exactly 6 h life).
- Final: **206 video/x-matroska, bytes 0–1023/1186193011** — the
  1,186,193,011 B file from the §11 trace.

The gap is the token extraction. The live download page TODAY prints
the tokens as root-relative anchors —
`<a href="/go/<token>" target="_blank" ... data-umami-event-server="Fast Server">` —
and the absolute `bfdl.link/go/` form appears NOWHERE on it
(`BFDL_GO_RE` found 0 matches on the 66,108-byte live page, run
against the real page text on HATCH). Against that page the merged
resolver answered "download page carries no server link" — the whole
chain was unreachable from a fresh page fetch. (The §11 session log
says the tokens "sit in the page JS" and "are NOT in href
attributes" — the page shape has since changed to href anchors; the
fix covers both forms, since the regex matches anywhere in the page
text.)

## Code

`Fast_Fetch/importers/host_resolvers.py`: `BFDL_GO_RE` now matches
an optional `https?://bfdl.link` host prefix, so both
`bfdl.link/go/<token>` and root-relative `/go/<token>` are captured.
The match still runs only on a bfdl.link page (`is_bfdl_url` gates
the unwrap), and a token that does not redirect is skipped, so a
stray `/go/` path elsewhere on the page buys nothing. One-line
change + comment recording the live measurement.

## Tests

2 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestUnwrapBfdl`): the relative-href live page shape resolves the
full chain to the same final URL + size, and duplicate tokens across
forms (absolute + relative, static HTML + embedded payload) are
followed exactly once, in page order. The relative test FAILS on the
old regex (proven by running it against `HEAD`'s
`host_resolvers.py`) and passes on the new one. Full suite:
354 tests OK.

## Not done here

No live token or signed URL is stored anywhere (fixtures reuse the
§11 session's tokens, which are deterministic per-title signatures,
not credentials). The `hubcdn.club/file` → `hubcdn.wiki` →
inventoryidea chain is the sibling branch `fix/hubcdn-lphp-routes`.
