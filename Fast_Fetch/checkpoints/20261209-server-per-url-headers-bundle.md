# Server half of app fix #1: per-URL headers + cookie session (2026-12-09)

Branch: `fix/server-per-url-headers-bundle` (base `d42efc59`).

## What the app already does, and what was missing

The app (branch `fix/per-url-headers-cookie-session` @ `0fe38ff7`, Android
CI 48220005599 SUCCESS) parses `http_headers` on every play candidate
(`WirePlayCandidate.httpHeaders` → `Rendition.headers` →
`PlaybackInfo.httpHeaders`) and sends those headers verbatim on every
request path — player, keeps, ahead buffer, downloads, subtitle fetches
(the subtitle fetch uses the active rendition's headers:
`PlayerViewModel.fetchSubtitleText`). It also parses `http_headers` on the
ladder rung's link (`QualityLadder.kt`) and on the download descriptor
(`Models.kt`). The server sent NO `http_headers` on any play/download
response, so headers were empty in practice and a header-gated host could
never play. This lane is the server half.

## The mechanism

One new pure module, `Fast_Fetch/per_url_headers.py` (stdlib only, no I/O,
no database): `headers_for_link(service, embed_url, final_url,
live_cookie=None)`. The table mirrors what each resolver's own media
probe already carries — the probe headers ARE the headers the player
will need for the same file URL — keyed by service, falling back to the
embed/final URL's host, so chained resolves and hostname services match
too. First matching rule wins; a rule that matches but cannot build its
value answers `{}`.

| Host | Header served | Grounded in |
|---|---|---|
| vidrift | `Referer: https://embed.vidrift.net/` (static) | `unwrap_vidrift` media probe |
| cineverse | `Referer: https://embed.vidrift.net/` (static) | `unwrap_cineverse` direct-vidrift probe — the file IS a vidrift stream |
| doodstream | `Referer: <embed page>` | `unwrap_doodstream` probe (`Referer: landed`); stored URL may name the pre-redirect brand host (playmogo etc.) |
| vidout | `Referer: <embed page>` | `unwrap_vidout`: master, variant and segment fetches all carry `Referer: <page>`; bare GET 404s |
| iqsmart | `Referer: https://hanerix.com/` (static) | `unwrap_iqsmart` media probe |
| filmu | `Referer: https://vidly.pro/` (static) | `unwrap_filmu` media probe |
| kisskh | `Referer: <embed page>` | App G1 contract ONLY (`V2CatalogWireTest`: "a header-gated link (KissKH Referer, vidrock Origin)"); no server-side KissKH resolver exists |
| vidrock | `Origin: <embed origin>` | App G1 contract ONLY; no vidrock presence anywhere server-side |

Deliberately NOT in the table (checked, not overlooked): vidbolt (its
media probe is bare — the `Referer: vidbolt.xyz` is for the server-side
API fetch only), animahd (bare media probe — the Referer gate is on the
secure *page* fetch the server does, and the comment there proves no
cookie is needed), mediafire ("the download endpoint itself needs no
Referer" — the Referer in `MEDIAFIRE_PAGE_HEADERS` is for the page
fetch), mxdrop (must NOT receive a Referer — it 403s on the wrong one,
so it stays out of the table entirely).

Rules the helper enforces, pinned by tests:

- **Referer names the embed page, never the file itself.** When the
  stored URL IS the file (a direct link: `url == final_url`, or a media
  suffix), there is no page to name, so embed-derived values are omitted
  rather than invented.
- **Cookie is served only with a live value in hand.** `live_cookie` is
  a parameter no caller passes today — no resolver verdict carries a
  session cookie — so no bundle carries a Cookie today. No stored,
  hardcoded, placeholder or stale cookie is ever served; a value with
  control characters is refused (header injection).
- **Only gating headers travel.** `User-Agent` and the rest of a
  resolver's browser fingerprint stay with the player; hop-by-hop and
  framing names (`Host`, `Range`, `Content-Length`, ...) are dropped by
  `sanitize_headers` (the server-side mirror of the app's
  `HttpHeaders.sanitize`). The vidrift probe also needs the full Chrome
  header set (Cloudflare-gated host) — this half serves the Referer the
  contract names; whether the phone's ExoPlayer UA is challenged there
  is an open follow-up, not something this half guesses at.
- **A fresh dict every call** — callers may mutate the result without
  touching the table.

## Where the headers ride

- **Play bundle** — `catalog_api._link_view` now always carries
  `"http_headers"` (a `{}` when the host needs none, so the key is
  present on every candidate and the app reads it unconditionally).
  That one seam covers candidates, stream candidates, alternates and
  download options (all `_link_view` dicts) AND `tiers[].link` (the
  ladder keeps the view itself, never a copy — pinned by test). The
  same dict also covers the v2 detail print links, which are built
  from the same views.
- **Download bundle** — `route_download_prepare` builds each quality
  entry with `"http_headers"` from the SERVING row's embed page (new
  `_prepare_embed_rows`: one SELECT for the verified set, fail-open)
  and the resolved file URL. The app's download descriptor parses the
  key (`Models.kt`).
- **Subtitles** — no per-track field is served, deliberately: the app
  has no `WireSubtitleTrack.http_headers` to read (Gson would drop
  it), and the app fetches a track with the ACTIVE RENDITION's headers
  ("a subtitle URL belongs to the link it came with"). The link's
  headers therefore ARE the subtitle mechanism, and they are right for
  the measured norm (vidrift subtitles live on `embed.vidrift.net`,
  the host the Referer already names). A track on a differently-gated
  host is a known limitation: it needs an app-side
  `WireSubtitleTrack.http_headers` field first.
- **NOT wired: `/resolve`.** `WireResolveResponse` has no `http_headers`
  field, and the 302 path cannot carry request headers for the redirect
  target anyway. If the app lane adds the field, the resolve JSON
  answer is the place a live-minted cookie could ride (via the
  `live_cookie` seam); until then, adding the key would be dead data.

## Deliberate publication vs the provenance edge

A `Referer` value names an upstream page, which the provenance edge
otherwise never lets through. It is published anyway because it is not
navigation — no client is sent to that page; the value is only attached
as a request header on the file the resolver already proved, and
without it the file 403s. Same pattern as the `decrypt: "aes-ctr"`
marker. Consequences handled:

- `redact.PROVENANCE` deliberately does NOT list `http_headers`, so
  the key survives `scrub_public` (verified: the live bundle below
  carries no provenance keys and the key is not one).
- `sweep_public_edge.assert_clean` now scans the body with
  `http_headers` values removed (`_without_http_headers`), so the
  sweep keeps flagging every other upstream host while tolerating
  exactly this one deliberate publication. Pinned by tests: a Referer
  naming `embed.vidrift.net` passes, the same host named anywhere else
  still flags.

## Live probe (read-only, 09:12–09:16 PKT 9 Dec 2026)

Baseline only — the live tree predates this branch, so the probe
reproduces the gap; a post-deploy re-probe is owed before this is
called live-proven.

- `GET https://raddstream.duckdns.org/api/v1/posts?q=Inception&limit=3`
  → 200, 1 result: Inception (2010), id 462517, 36 releases, 103 sources.
  (The plain-HTTP fallback `http://92.4.95.252/...` 301s; duckdns is
  the working host.)
- `POST https://raddstream.duckdns.org/api/v2/play
  {"release_id": 462517}` → 200, `ok: true`, `playable: false`,
  `reason: "download_only"`, `candidate_count: 1`, `release_id: 462517`,
  `work_id: 17652`. The single candidate (link 1336754, download,
  group 3, active) carries NO `http_headers` key — and neither does
  the tier link nor the download option: `"http_headers"` appears
  nowhere in the 4,893-byte bundle. Gap reproduced on live.

## Tests run locally (from repo root, `python3 -S`)

- `Fast_Fetch/test_per_url_headers.py` — 33 OK (new: table fixtures
  incl. KissKH Referer + vidrock Origin, no-headers hosts, direct-link
  suppression, cookie rule, sanitize, link-view shape, tier
  pass-through, `_ordered_links` seam, download embed lookup, sweep
  carve-out)
- `Fast_Fetch/test_tiers.py` — 69 OK
- `Fast_Fetch/test_catalog_api.py` — 213 OK
- `Fast_Fetch/test_docs_invariants.py` — 22 OK
- `Fast_Fetch/test_ci_manifest.py` — 10 OK (failed first on the
  untracked new module; cleared by committing it — see Housekeeping)
- `Fast_Fetch/test_redact.py` — 138 run: 1 failure + 4 errors, all
  pre-existing flakiness in the local-HTTP-server tests (same five
  fail on the base commit with the branch stashed; one passes alone
  with the branch applied — socket timeouts under this box's load)
- `Fast_Fetch/test_api_v2.py` — 195 OK (after fixing the one failure
  the new key caused: `test_verified_cache_hit_lists_only_that_quality`
  now expects `"http_headers": {}`)

### test_redact / test_api_v2 local failures — DIAGNOSED

- `test_api_v2.py` (1 failure) was MINE: the new `"http_headers"`
  key on download-prepare qualities broke the exact-dict assertion
  in `V2DownloadPrepareTests.test_verified_cache_hit_lists_only_that_quality`.
  Fixed by adding `"http_headers": {}` to the test's expected dict
  (the DUNE-CDN fixture host needs no headers) — the fixture now
  asserts the new key is present. Full suite re-run after the fix:
  195 OK.
- `test_redact.py` (1 failure + 4 errors, all in
  `PublicEdgeHttpTests` / `AdultDenialOnBothPortsTests`) is
  PRE-EXISTING flakiness, not this branch: the same five tests fail
  on the base commit with the branch stashed (full base run: 138
  tests, 2 errors; the five tests alone on base: 1 failure + 3
  errors), and one of them (`test_the_operator_port_is_never_gated`)
  passes alone WITH the branch applied. All five boot a real local
  HTTP server and the failures are socket timeouts / a stale-token
  timing read under this box's load — they vary run to run on both
  sides of the branch. No code change was made for them; Backend CI
  (hosted runner) is the verdict that counts.

## Files changed

- `Fast_Fetch/per_url_headers.py` (new): the table + `headers_for_link`
  + `sanitize_headers`.
- `Fast_Fetch/catalog_api.py`: import + `"http_headers"` in `_link_view`.
- `Fast_Fetch/api_v2.py`: import + `_prepare_embed_rows` +
  `"http_headers"` on each download-prepare quality.
- `Fast_Fetch/sweep_public_edge.py`: `_without_http_headers` carve-out
  in `assert_clean`.
- `Fast_Fetch/test_per_url_headers.py` (new): 33 tests.
- `.github/workflows/backend-ci.yml`: 🧪 step for the new suite.

## Housekeeping

- Count claim updated 353→354 / 350→351 dated: +1 new session note.
- The 3 oldest rotation pointers rotated out of `CONTINUITY.md`
  verbatim into the existing shared rotation file
  `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (appended; no second rotation file created).
- Backend CI: dispatched after push (workflow 398476976); run id +
  conclusion in the lane report to the parent (this log was written
  before dispatch).

## Open items / follow-ups for the parent

1. Post-deploy re-probe owed: the live probe above is a pre-change
   baseline. After merge + deploy, re-request the Inception play bundle
   (or any gated title) and confirm candidates carry `http_headers`.
2. vidrift Cloudflare/UA question: the file probe needs the full Chrome
   header set, this half serves only the Referer. If the phone's
   ExoPlayer UA is challenged on vidrift files, a follow-up must decide
   whether to serve the browser UA set per link.
3. `/resolve` + Cookie: no resolver verdict carries a live session
   cookie today and the app reads no headers from `/resolve`. If a
   host ever needs a live cookie on the file request, both halves need
   the seam wired (`live_cookie` → resolve JSON → `WireResolveResponse`).
4. Subtitle on a differently-gated host: needs an app-side
   `WireSubtitleTrack.http_headers` field first (server would then
   serve per-track headers from the same table).
5. Table growth: `Fast_Fetch/fast_fetch.py`'s own `unwrap_*` family was
   not mapped (its media probes carry no `req_headers`, so no evidence
   the player needs headers there). If a future probe proves one
   gated, add a row to `per_url_headers._RULES` with the measurement
   cited — never a guess.
