# Dramadog resolver — exhaustive trace §4 item 9 (2026-12-09)

Branch `fix/dramadog-resolver`, from main `6496fba5`. Builds the
trace §1.1.10 / lane-A item: drama page → `/api/eps/<id>` → prefer
the `v.dramadog.app` mirror → per-episode `playlist.m3u8`. Own code
from the technique description — no copied code.

## Live proofs (2026-12-09, Mumbai VM, read-only)

- `GET /api/eps/21726` via Obscura `--stealth fetch --dump
  original`: 200, a 2-object JSON array — `{"host":
  "v.73920583.xyz", "urls": [51 × …/pk/2772/e001…e051/
  playlist.m3u8]}` first, `{"host": "v.dramadog.app", "urls":
  [51 × …/hls/blinkdrama/11302/ep1…ep51.m3u8]}` second.
- `v.dramadog.app` ep1 manifest via Obscura: **valid `#EXTM3U`,
  `#EXT-X-VERSION:6`, `#EXT-X-TARGETDURATION:10`, 10 s segments** on
  `video.provideoshrot.com` — verified live.
- The xyz mirror's ep1 manifest via Obscura: **Cloudflare challenge
  page** — the rotating mirror is gated even for a headless browser,
  which is why the resolver prefers the `.app` mirror.
- Plain curl/WARP on the drama page and `/api/eps`: **403
  Cloudflare** — the chain needs a CF-passing fetcher. This module
  has no clearance/bypass helper and none was invented: the fetch
  seam (`fetch=` / `fetcher=`) is where the operator's CF-passing
  fetcher is injected, and a 403 is reported as `blocked` with a
  note naming the seam, never as a dead title.

## Code

`Fast_Fetch/importers/import_dramadog.py`:

- `PREFERRED_API_HOST = "v.dramadog.app"` + `prefer_api_mirror(data)`:
  picks the preferred mirror by host from the API response (host field
  or URL host), falling back to the first entry carrying URLs. The
  rotating `v.<digits>.xyz` hostname is never named anywhere in this
  module — a rotation cannot silently re-point the resolver at the
  gated mirror. `fetch_episode_urls()` now routes through it (it
  previously took `data[0]` blindly — the gated mirror).
- `unwrap_dramadog(drama_url, fetch=None, probe=None)`: drama page →
  embedded `v.dramadog.app` pattern, or `/api/eps/<drama_id>` when
  the page carries no stream → per-episode `playlist.m3u8` with
  `Referer: https://dramadog.app/` on every episode (the CDNs are
  hotlink-gated). Without a probe episodes are `unverified`; with
  one, episode 1 and the last carry the verdict (the staging rule in
  `build_record`). Returns `{site, url, status, slug, title,
  drama_id, mirror_host, episodes, notes}`.

## Tests

7 new tests in `Fast_Fetch/importers/test_dramadog_import.py`
(1 mirror-preference test in `TestEpisodeApi`: app mirror wins over
the rotating mirror listed first, single-mirror and dict-shape
fallbacks; 6 in `TestUnwrapDramadog`: pattern path yields all 66
episodes with the site Referer, probe marks first/last only, API
path prefers the app mirror, CF 403 is blocked-not-dead, empty API
answer is unknown, non-drama URL refused without a request). Full
suite: 37 tests OK (was 30).

## Live-verification note

The offline suite uses fixtures shaped from the live API answer and
manifest above. An end-to-end `unwrap_dramadog` run on the VM with
an Obscura fetch seam was attempted twice; both attempts failed at
the HATCH-side proxy (`Connection to 198.19.0.1 port 3128 timed
out` during SSH banner exchange) before reaching the VM — a
transport failure, not a code failure. The underlying chain (API
JSON + manifest) was already proven live via Obscura in the probe
runs above; retry the VM driver run (`/tmp/probe1209/dd_live.py`)
when the proxy recovers.
