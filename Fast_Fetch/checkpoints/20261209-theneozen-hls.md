# theneozen HLS — re-verify §5 item 8 / Lane E (2026-12-09)

Branch `fix/theneozen-hls`, from main `6496fba5`. New
`unwrap_theneozen(embed_url)` in `Fast_Fetch/fast_fetch.py`: embed
page → mymovieapi (Referer-gated) → Insertunit fallback link printed
on the same embed page → signed interkh master.m3u8, with a capped
Range probe of the master as the gate. A resolve branch in
`resolve_live_source` (same shape as vidmoly's) re-resolves the master
when the cached copy failed or is stale. Own code from the technique
description — no copied code.

## Live proofs (2026-12-09, Mumbai VM)

- Embed `streams.theneozen.com/embed/movie/tt35866986?key=<key>` 200
  (13,535 B), FinalID/idType/myKey inline in the page.
- `/mymovieapi?imdbid=tt35866986&key=<key>` with Referer: the embed
  URL → 200 `{"success": true, "data": [{"filename": "How to Rob a
  Bank 2026 1080p AMZN WEB DL Hindi English DDP5 1 H 265",
  "fileslug": "gvjk20t", "fsize": "2 GB"}]}`; bare (no Referer) →
  403 `{"error":"Invalid dg"}` — the Referer is the gate, and the
  resolver sends it on the API call (via `_theneozen_fetch_referer`,
  since `http_get` carries no Referer). Player URL
  `pro.theneozen.com/evid/gvjk20t`.
- Insertunit fallback page `api.insertunit.ws/embed/imdb/tt35866986`
  200 (17,077 B) publishing the signed master in plain HTML; master
  200, 4,422 B, valid #EXTM3U, 2 renditions (1258x680 @1,469,585 bps,
  666x360 @651,196 bps), audio Russian-default + Ukrainian, failover
  host x-bc.interkh.com, `t=` expiry 864,000 s (~10 d) from mint.
- The new code itself, run on the VM against the branch: status
  `active`, final URL the interkh master, fileslug gvjk20t, player URL
  as above, expires_in 863,999, renditions 1258x680/666x360, audio
  ru (default) / uk / uk, failover `['x-bc.interkh.com']`, HTTP 200,
  `application/vnd.apple.mpegurl`, 4,422 B.
- Failover hosts are read off the master's own `failover-...`
  groups, not off every host in the manifest: the variant URIs live
  on fazhzcezbdi.interkh.com while the master URL is on
  hye1eaipby4w.interkh.com, and that is a primary host, not a
  failover (first live run misreported both; fixed and re-proven).

## Audio languages are read per title, never assumed

How to Rob a Bank is Russian-default + Ukrainian, NO English — but
the multimovies double-verify (06:20 PKT 9 Dec) proved Sinners on
the same stream carries 9 audio tracks including English `eng8`.
The resolver parses the tracks off each title's own master and
notes them (`audio languages: ru (default), uk, uk`) so the ranker
places the copy correctly; no language is hardcoded anywhere. A
test pins this with a Sinners-shaped master.

## Code

- `Fast_Fetch/fast_fetch.py`: `unwrap_theneozen`,
  `_theneozen_fetch_referer`, `theneozen_audio_tracks`,
  `theneozen_renditions`, `_theneozen_probe_playlist`; resolve branch
  keyed on "theneozen" in the source/cached URL.
- `Fast_Fetch/test_database.py`: 8 new offline tests in
  `TestTheneozenHls` (full chain, per-title audio, rendition dedupe,
  API-failure fallback, master-less insertunit page, URL-id fallback,
  non-site URL, verify=False). Full suite 269 OK (261 existing + 8
  new, skipped=1); `test_docs_invariants.py` 22 OK.

## Overlap — for the merge coordinator

The GD-mirror group builds the same interkh stream via the
insertunit path on fix/gd-mirror-vidrock-hls. This branch's
insertunit fetch + interkh master parsing live inside
`unwrap_theneozen` (the theneozen path: the fallback link is printed
on the theneozen embed page itself). If both land, unify the master
parser (renditions + audio tracks + failover hosts + `t=` expiry)
into one shared helper; the theneozen-native steps (embed ids,
mymovieapi with Referer, fileslug/player URL) stay theneozen-only.

## Open / not done here

- The native pro.theneozen.com player sets its video iframe from
  obfuscated JS (`/assets/piliyerxnew.js`); the stream inside it was
  not extracted headlessly and is not needed — the embed page's own
  Insertunit fallback yields the same interkh master.
- Series embeds (`/embed/tv/<id>`, idType tmdbid) have no insertunit
  fallback on the page; the resolver reports unknown with the player
  URL recorded for those. Movie/imdbid evidence only.
- The insertunit page also prints subtitle .vtt URLs; they carry no
  language label, so they are not surfaced.
