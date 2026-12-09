# HarPal Geo via AMP — re-verify §5 item 2 / Lane D (2026-12-09)

Branch `fix/harpalgeo-amp-hls`, from main `6496fba5`. New
`unwrap_harpalgeo(episode_url)` in `Fast_Fetch/fast_fetch.py`: episode
page → `<link rel="amphtml">` → AMP page → 5centscdn HLS master, with
a capped Range probe of the playlist as the gate. A resolve branch in
`resolve_live_source` (same shape as vidmoly's) re-derives the master
when the cached copy failed or is stale. Own code from the technique
description — no copied code.

## Live proofs (2026-12-09, Mumbai VM)

- Episode `/program/Nashtar/26816` 200, 303,721 B, amphtml link to
  `phpstack-1262058-4541515.cloudwaysapps.com/amp/program/Nashtar/26816`;
  AMP page 200, 28,619 B; the 5centscdn playlist URL sits inside the
  Brightcove / vod.jeem.tv wrapper URLs — the extractor returns the
  5centscdn URL itself, never the wrapper.
- Playlist 206, 831 B, valid `#EXTM3U`, 1280x720 @1,244,662 bps /
  854x480 @726,774 bps / 426x240 @341,924 bps, all `avc1.640029,mp4a.40.2`,
  30 fps. Same playlist URL at 00:41 UTC (Lane D) and 01:20 UTC —
  no token, no expiry seen, so `is_temporary` is False.
- The new code itself, run on the VM against the branch: status
  `active`, final URL the 5centscdn playlist, 3 renditions with
  absolute variant URIs, HTTP 206, `application/vnd.apple.mpegurl`,
  831 B, note "HLS master playlist".
- The episode page itself still carries the .m3u8 in raw HTML (twice),
  so the unwrapper falls back to it when a page has no amphtml link;
  the AMP route stays primary (the rendered DOM shows no video
  headlessly — the player XHR never fires).

## Code

- `Fast_Fetch/fast_fetch.py`: `unwrap_harpalgeo`,
  `extract_harpalgeo_amp_url`, `extract_harpalgeo_stream`,
  `harpalgeo_renditions`, `_harpalgeo_probe_playlist`; resolve branch
  keyed on "harpalgeo" in the source/cached URL.
- `Fast_Fetch/test_database.py`: 8 new offline tests in
  `TestHarpalgeoAmp` (full chain, wrapper rejection, rendition
  parsing, episode-page fallback, neither-link-nor-stream, non-site
  URL, stream-less AMP page, verify=False). Full suite 269 OK
  (261 existing + 8 new, skipped=1); `test_docs_invariants.py` 22 OK.

## Open / not done here

- Live TV (`/live`) is out of scope: its player URL never fires
  headlessly (video.js MEDIA_ERR_SRC_NOT_SUPPORTED) — needs the
  optional browser DevTools capture from the re-verify report §6.
- The importer (`import_harpalgeo.py`) already stores the direct .m3u8
  at import time; this resolver is the play-time re-derivation when
  that copy is stale or missing. No importer change in this branch.
