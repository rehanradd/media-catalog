# Nexus resolver — PoW challenge → /api/extract → hex URLs (netcap §6, P0)

**Date:** 2026-12-09. **Branch:** `fix/nexus-resolver`. **Base:** main `dbc8a899`.

## What was built

`unwrap_nexus` in `Fast_Fetch/importers/host_resolvers.py` (service `nexus`,
registered in `SERVICE_RESOLVERS` + `RESOLVER_BY_SERVICE`), with 28 new
tests in `Fast_Fetch/importers/test_host_resolvers.py` (suite 380 OK).

Chain (netcap multimovies §6, reproduced live from the Oracle VM):

1. `GET https://www.moviesnexus.fun/movie/<tmdbId>?sv=multi-audio` (200) —
   read its `/_next/static/chunks/*.js` list.
2. Fetch chunks (max 16) until both live-derived values are found: the
   hex-decode key (located by the decoder's shape,
   `parseInt(x.substring(y,y+2),16) ^ KEY.charCodeAt`, then the
   `KEY="<value>"` assignment in the same chunk) and the
   `getSecureExtractionToken` server-action id (a per-build hash read out
   of the `createServerReference(...)` call). Neither is stored in code —
   both are derived on every resolve. Two live-shape traps found while
   proving this: the reference is called as `(0,n.createServerReference)(...)`
   (a `)` sits between the name and the opening paren), and the action id
   is 42 hex chars, not 40 — the first two regexes missed it and the
   resolver reported "no extract action id" until both were fixed.
3. `POST` the same page URL with header `Next-Action: <live id>`,
   `Accept: text/x-component`, body `["<tmdbId>","movie"]` → Flight
   response; the `1:{...}` line carries `{token, nonce, timestamp,
   challengeSeed, difficulty:"000"}`.
4. Solve the PoW in stdlib `hashlib`: first `n` with
   `sha256("<seed>:<n>")` starting with the difficulty (live: 9,364
   iterations for the traced title); "0" past 200,000 tries.
5. `GET /api/extract?mediaType=movie&tmdbId=...&token=...&nonce=...&
   timestamp=...&challengeSeed=...&challengeAnswer=...` → 200, 4 servers
   (multi-audio mp4 + 9 audio tracks + 19 subtitles; server-4k, server-1080p,
   Alpha HLS). All `url`/`fallbackUrl`/audio-track URLs are hex-encoded;
   subtitle URLs are plain. The verdict's `bridge_url` is the endpoint
   only — the query carries the live challenge token and never belongs in
   a verdict, log, doc, or test.
6. Hex-decode with the live key and probe each server in extract order;
   the first endpoint answering real media becomes `final_url`.

## What verified live (Oracle VM, title TMDb 1582770, resolver itself)

- **STATUS active, final_url = the server-1080p HLS master**
  (`...workers.dev/animesalt/master.m3u8`), HTTP 200,
  `application/vnd.apple.mpegurl`, real `#EXTM3U` (3 variants), quality
  1080p, 4 sources, subtitles + audio tracks attached (audio falls back
  to the multi-audio server's tracks when the verified HLS server has none).
- The multi-audio mp4 and the 4K/Alpha masters answer the Workers relay's
  2-byte `text/plain` "OK" health reply to a stdlib fetch — the same
  endpoints the browser run left pending without bytes — so they are
  returned as shape-verified sources (decoded URLs match the netcap-observed
  `...workers.dev/bcdnxw/convert-h264/<hash>.mp4?sign=...&t=...` pattern
  exactly), not as the verified `final_url`. The 1080p variant relay
  inside the master 403s from the VM, exactly as the netcap run saw.
- One transient: a challenge POST with a fuller Chrome header set
  (sec-ch-ua etc.) 403'd once after several rapid minimal-header POSTs;
  the resolver sends the minimal header set that answered 200 repeatedly.

## Scope limits (honest)

- Movies only: `/tv/<id>/<s>/<e>` exists in the router but its extract
  shape is unproven — a TV URL returns `unknown` with a note.
- Chunk bodies are capped at the fetch layer's 200,000-byte read; the
  decoder/action chunk is ~131 KB live, so this is headroom, not a miss.
- The mp4 path is byte-unproven from stdlib (see above); a real browser
  may stream it — the netcap run never got bytes either.

## Tests

28 new, all offline with synthetic fixtures (invented key, invented
42-hex action id, invented challenge fields; the one hardcoded hex
literal pins the decoder against a value computed independently of the
code). `python3 -S Fast_Fetch/importers/test_host_resolvers.py` → 380 OK.
`python3 -S Fast_Fetch/test_docs_invariants.py` → OK.

## Next

VidBolt resolve resolver on `fix/vidbolt-resolve-resolver` (separate branch).
