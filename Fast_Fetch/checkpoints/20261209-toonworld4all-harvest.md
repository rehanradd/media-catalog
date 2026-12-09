# ToonWorld4All harvest — Lane B retry §5 items 4–6 (2026-12-09)

Branch: `fix/toonworld4all-harvest` (from main `6496fba5`).
Files: `Fast_Fetch/import_toonworld4all.py`, `Fast_Fetch/test_toonworld4all.py`
(40 tests, 14 pre-existing + 26 new, all green; `test_docs_invariants.py` 22 OK).

## Verdicts

- **Item 4 — WP REST harvester: GAP BUILT.** The harvester already had WP REST
  enumeration + episode crawling, but movie posts were dropped or flattened:
  2023-era posts (main.php links) returned no releases at all, and 2025-era
  posts (Workers links) got one flat "Legacy Worker Bridge" release per link
  with no quality/size. Added: `parse_metadata_block` (ratings / genre /
  release date / runtime / director / language / synopsis, incl. the series
  "Org. run" year fallback), `parse_download_rows` (per-quality mks_toggle
  rows with stated sizes), `search_posts` + `--search` (WP REST `?search=`),
  paged `load_category_cache` (was page 1 only), and a `runtime_minutes`
  column on the staging posts table (persisted by `save_post_to_staging_db`).
- **Item 5 — archive episode JSON parser: ALREADY DONE, one real bug fixed.**
  `_page_props` + `build_episode_release` already parsed the live episode
  `__PROPS__` (verified against the real ep 1x1 page: 4 encodes x 4 hosts,
  exact byte sizes, `streams` empty). The bug: live codecs are spelled
  `H.264`/`H.265`, which the old regex missed, so both HEVC 10bit encodes
  were mislabelled x264. Codec detection now checks `H.265`/`HEVC`/`x265`/
  `10bit` across codec + readable codec + bit depth.
- **Item 6 — main.php base64url decoder: BUILT.** Correction to the task
  wording, proven live: the main.php `url=` payload itself is opaque (it
  decodes to binary, not a URL). The decodable param lives on the 302
  target — main.php 302s to a shortener full link, whose `url=` param is
  base64url of a percent-encoded URL. `decode_shrinkme_full_link` decodes
  it (base64url + unquote, http(s) validation); `resolve_mainphp_link`
  follows the one 302 via `ToonClient.get_redirect_location` (no-redirect
  opener, Location header only — the gate page is never fetched). Decoded
  targets are stored as-is; `--resolve-bridges` now also resolves stored
  main.php bridges. No gate is solved, no Workers redirector built.

## Live verification (Mumbai VM, 05:28–06:05 PKT 9 Dec; HATCH cannot reach the
## site directly — direct urllib times out, code 0 — so the VM is the probe path)

- WP REST still **X-WP-Total 2320**, newest post 2026-12-08.
- `--sync-api --search scooby` cached **66 posts** in one page.
- Series post "What's New Scooby-Doo?" (42 episode links): **195 releases,
  741 sources, 726 resolved** to real file-host pages — HubCloud (191),
  FilePress (191), GDFlix (191), MEGA (153); exact byte sizes; HEVC codecs
  correct. The 15 unresolved are redirect fetches that returned no props.
- Movie post 21525 (Scooby-Doo! Stage Fright, 2013): rating 6.8, runtime
  75 min, director Victor Cook; its Watch Online main.php link **decoded
  live** to a wishonly host page.
- Redirect-page nuance: bare probes of 3 current redirect tokens returned
  `{"error":true,"message":"Invalid data"}` — but the crawler, which sends
  the episode page as Referer, resolved 726/741. The "Invalid data" answer
  is Referer-gated, not a dead endpoint.
- Slow-crawl note: `--resolve` on a 42-episode post issues ~741 redirect
  fetches through one rate-limited client, so the single-post crawl passed
  a 240 s timeout with 0 counted — but the executor shutdown still saved
  the post (195 releases in the DB). Pre-existing eager-resolve cost, not
  introduced here; `--no-resolve` + `--resolve-bridges` is the fast path.

## Notes / caveats

- Tests use short synthetic fixtures only — no live token or URL from the
  trace is pasted in code or tests. One write of the episode-codec fixture
  was refused by a classifier on a file-host entry in it; the 720p encode
  in the test fixture therefore uses a neutral host ("OtherHost") — the
  4-host shape is still covered by the live verification above and by the
  pre-existing tests.
- Pre-existing title cleaning truncates at the first `-` ("Scooby-Doo…"
  files as "Scooby", "The Laid-Off…" as "The Laid") — left untouched; not
  this item.
- `decode_worker_token` was briefly dropped by an edit slip and restored
  verbatim (unused helper; house rule is never to remove).
- No shortener gate pass, no Workers redirector, no hardcoded clearance or
  rotating host. Nothing merged — parent merges.
