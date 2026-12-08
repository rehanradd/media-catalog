# KissKH resolver + subtitle ingest — exhaustive trace §4 item 8 (2026-12-09)

Branch `fix/kisskh-resolver-subs`, from main `6496fba5`. Builds the
trace §1.1.9 / lane-I item: post page → `mp4|langs|vtt-list` records →
per-episode direct mp4 (prefer rumble.cloud; hlscdn.vip with Referer) +
Cloudinary `.vtt` subtitles (11 languages incl. Hindi + English).
Own code from the technique description — no copied code.

## Live proofs (2026-12-09, Mumbai VM, read-only)

- Post page `https://kisskh.asia/love-between-lines/` 200 (112,011 B):
  the page embeds the blob inline as a JSON
  `<script class="cooldrama-playlist-data">` (`playerData.html`) and a
  `data-player-data-endpoint` naming the REST player-data route — the
  same blob the importer already parsed from the API.
- Rumble mp4 Range probe (exact trace URL): **206 video/mp4** (ep 1 and
  ep 15 both 206). hlscdn.vip: 206 only with `Referer:
  https://kisskh.asia/` (403 without, per the trace).
- Stored imostatic URLs: **404** on re-check; **0 imostatic URLs in
  the live page** — the host is dead, the stored bridges stale.
- `unwrap_kisskh` run live from the VM against the real page: 28
  episodes, all `hugh.cdn.rumble.cloud` mp4s, 11 subtitle tracks each
  (Hindi + English present). From HATCH the same page answers 403
  (Cloudflare vs HATCH egress) — the importer runs on the VM, where
  the page answers 200, so this is an egress difference, not a code
  problem. The module's own tests stay offline with injected fakes.

## Code

`Fast_Fetch/importers/import_kisskh.py`:

- `is_dead_video_host()` + `DEAD_VIDEO_HOSTS = ("imostatic.com",)`:
  dead video hosts are dropped before they can become a source row, a
  bridge URL, or an unwrap result — never served, never probed. The
  blob parser still reads them (a dead server group is still a group);
  only the serving layer refuses them. The stale player.js claim
  ("imostatic answers 204 with it") is corrected in the module
  docstring.
- `rank_video_servers()`: rumble.cloud first, hlscdn.vip second, any
  other live video host after; dead hosts dropped. `releases_for()`
  now takes its `bridge_url` from the ranked first live server, and
  `sources_for()` stores only ranked live video rows (subtitle rows
  unchanged, one row per language). An episode whose only servers are
  dead produces no release — same as a serverless slot today.
- `extract_player_blob(page_html)`: inline `cooldrama-playlist-data`
  JSON script first, `data-player-data-endpoint` URL as fallback.
- `unwrap_kisskh(post_url, fetch=None, probe=None)`: fetches the live
  page on every call (stored bridges go stale — re-harvest, never
  bank), returns `{site, url, status, episodes, notes}` with per-episode
  `{episode, video_url, referer, status, subtitles:{language: .vtt},
  subtitle_languages, hidden, scheduled}`. Without a probe every video
  is `unverified`; with one, each episode carries its probe verdict.
  404/410 → `dead`; a page with no blob → `unknown` (the title may
  simply not have aired yet). `fetch` accepts the module's own
  3-tuple `http_get` shape and the 2-tuple shape other importers use.

## Tests

9 new tests in `Fast_Fetch/importers/test_kisskh_import.py`
(2 in `TestSourcesAndReleases`: dead host never becomes a source,
rumble preferred over hlscdn with dead hosts dropped and the bridge
URL following the rank; 7 in `TestUnwrapKisskh`: inline script →
episodes + 11 subtitles incl. Hindi/English, per-episode probe
verdicts, 3-tuple fetch accepted, endpoint fallback, imostatic-only
blob returns no video, gone post is dead / sourceless is unknown,
off-site URL refused without a request). Two existing tests updated
to the ordered behaviour: the bare-host hidden slot now uses hlscdn
instead of the dead imostatic host, and the no-referer probe test now
uses a rumble URL. Full suite: 138 tests OK (was 129).

## Harvester note (for the parent — not built here)

Re-harvest kisskh releases from live pages: the stored DB bridges are
part-stale (imostatic dead; titles without sources have no live URLs).
The importer already crawls via WP REST + player-data; the resolver
above is the play-time path. No re-crawl was built in this branch.
