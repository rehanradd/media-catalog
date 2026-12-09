# Dramadog /px/ relay as manifest fetcher (2026-12-09)

Branch `fix/dramadog-px-relay`, from main `6496fba5`. Robots re-check
2026-12-09 §2 F1 (Q1, P0 — the top item): Dramadog's `player.js`
relays manifests through the site's own `/px/` when the upstream host
matches the PX regex, and the relay returns the upstream bytes
verbatim, dodging the CORS/Referer blocks the upstream hosts enforce
in browsers.

## Live proof (re-probed from the Mumbai VM this session)

- `/api/eps/34670` via Obscura `--stealth` returns a
  `video-v6.mydramawave.com` manifest list (Obscura wraps the JSON in
  a minimal HTML shell — strip it before parsing).
- Relaying ep1 as
  `/px/video-v6.mydramawave.com/vt/vision/35696/1_00880a2a0f9c211857fdf811138eeb56_h264.m3u8`
  → **200, 1,750 B, valid #EXTM3U, byte-identical to the direct
  fetch** — the exact numbers the report gives (1,750 B).
- Bare `/px/` → 400 (needs a target — expected).
- Hosts rotate per episode inside one drama (ep1 on v6, ep3 on v10
  in the same `/api/eps/34670` answer), so the host is always taken
  from the live `/api/eps` response, never hardcoded.

## What shipped

`Fast_Fetch/importers/import_dramadog.py` (addition only — the
pushed, CI-green `fix/dramadog-resolver` branch is untouched):

- `PX_RE` — the player.js regex verbatim:
  `^https://(video-v\d+\.mydramawave\.com|video\.toonshort\.com|oss\.sixthshort\.com)/`
  (mydramawave proven live; toonshort/sixthshort regex-listed, not
  yet sampled — implemented as listed, not hardcoded to the sampled
  host).
- `px_relay_url(manifest_url, base_url)` — the relay URL, or None
  when the host is not in PX. Mirrors `viaRelay` (`'/px/' +
  u.slice(8)`). The regex requires `/` right after the host, so a
  lookalike suffix host (`video-v1.mydramawave.com.evil.com`) does
  not match.
- `relayed_manifest_url(...)` — relay URL when PX matches, the
  manifest URL itself otherwise.
- `fetch_manifest(...)` — one manifest fetch through the relay when
  PX matches; returns `{status, body, via_relay, is_playlist, url}`;
  a non-200 or a non-playlist body is a failed fetch, never a staged
  guess.
- `build_record(..., base_url=...)` — on the `/api/eps` path each
  PX-host manifest stages as its `/px/` relay URL; the upstream URL
  is kept in `raw_meta.upstream_url` and `raw_meta.via_relay` marks
  it. The `v.dramadog.app` pattern path is not relayed (not a PX
  host). Probes in `build_record` hit the staged (relay) URLs, so a
  staged episode is proven through the relay. `sync` passes its base.

## Tests

8 new tests in `TestPxRelay`
(`Fast_Fetch/importers/test_dramadog_import.py`): relay URL for each
PX host (v6/v81/v10, toonshort, sixthshort); rejection of non-PX
hosts, http, lookalike suffix hosts, empty/None; passthrough for
non-PX manifests; `fetch_manifest` uses the relay (fake fetch records
the URL) and fails closed on 404 / non-playlist; `build_record`
stages the relay URL with the upstream kept, pattern path untouched.
Three existing API-path assertions updated to the relay form (the
trim test's failing set is relay URLs now — the probe sees staged
URLs). Full suite: **38 tests OK** (was 30).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated on rebase onto main
  `dbc8a899` (harpalgeo merged): +1 new session note.
- Rebase note: the CONTINUITY rotation conflict resolved by keeping
  main's rotation (harpalgeo had already rotated out the same three
  oldest pointer lines); no second rotation on this branch — the
  index stays under budget at 11,6xx bytes.
