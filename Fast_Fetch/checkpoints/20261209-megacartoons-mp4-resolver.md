# Megacartoons direct-MP4 resolver — exhaustive trace §4 item 10 (2026-12-09)

Branch `fix/megacartoons-mp4-resolver`, from main `6496fba5`. Builds
the trace §1.1.11 / lane-H item: post HTML → direct
`ww.megacartoons.net/cartoons/<series>/<slug>.mp4`. Own code from the
technique description — no copied code.

## Live proofs (2026-12-09, Mumbai VM, read-only)

- `unwrap_megacartoons` run live from the VM:
  - `https://www.megacartoons.net/the-insidious-six/` → **active**,
    `https://ww.megacartoons.net/cartoons/spider-man-the-animated-series/the-insidious-six.mp4`
    (Range 206 video/mp4, extracted from the page's JW Player `file:`).
  - `https://www.megacartoons.net/woo-oo/` → **active**,
    `https://ww.megacartoons.net/cartoons/ducktales/woo-oo.mp4`.
- Page structure measured live (`/tmp/probe1209/mc.html`, 64,197 B):
  the mp4 appears twice (JW Player `file:` + JSON-LD `contentUrl`);
  the series folder is also named on the page by a
  `video-series-<slug>` CSS class (`video-series-spider-man-the-animated-series`)
  and `/video-serie/<slug>/` links — that is what the construction
  fallback reads. `video-series-wrap` / `video-series-list` are
  layout classes, not series, and are excluded by name.

## Code

`Fast_Fetch/importers/import_megacartoons.py`:

- `construct_mp4_url(page_html, post_url)`: builds
  `https://ww.megacartoons.net/cartoons/<series>/<slug>.mp4` from the
  series named on the page + the post slug. Returns None when the
  page names no series — a slug without a folder is not a URL.
- `unwrap_megacartoons(post_url, fetch=None, probe=None)`: post page
  → extracted mp4, or the constructed URL when the page carries no
  file. No signing, no login, no expiry — the file is self-hosted and
  the URL is stable. Without a probe the file is `unverified`; with
  one, 206 + video/* is `active`, anything else is `dead` (404/410)
  or `blocked` (401/403/429). A constructed URL whose probe fails is
  dropped, not served — it was a guess, and the probe proved it
  wrong. Returns `{site, url, status, mp4_url, constructed,
  poster_url, notes}`.

## Tests

12 new tests in `Fast_Fetch/importers/test_megacartoons_import.py`
(3 `TestConstructMp4Url`: class + slug, layout classes excluded, no
series → None; 9 `TestUnwrapMegacartoons`: extracted mp4 unverified
/ active / 404-dead, constructed mp4 unverified / active / 404
dropped-not-served, no file + no series → unknown, gone post dead,
off-site URL refused without a request). Full suite: 25 tests OK
(was 13).

## Harvester note (NOT built here — parent)

Backfill enumeration is the WordPress API, already used by this
importer's `sync`: `GET /wp-json/wp/v2/posts?per_page=100&page=N`
(`X-WP-Total: 2823` measured 2026-12-09), series terms from
`/wp-json/wp/v2/video-series?include=<ids>`. The catalog is frozen
at Dec 2024 (newest post 2024-12-17), so a re-crawl is a one-time
2,823-post pass, not an ongoing feed. The resolver above is the
deliverable; no re-crawl is built in this branch.
