# 2026-12-09 — B4 katmoviehd: SvelteKit host + WP-JSON fallback + /go/ vidxone library

Branch: `fix/b4-katmoviehd-wpjson` (from main `dbc8a899`). Phase B lane B4, rank 10.

## The premise that was wrong

The brief said "the SvelteKit `__data.json` 404s — replace enumeration with
WP-JSON". Live probes (Frankfurt, 2026-12-09) overturned half of it:

- `https://katmoviehd.mom/sinners-2025-hindi/__data.json` → **404** (SvelteKit
  404 page). But `https://new.katmoviehd.top/sinners-2025-hindi/__data.json`
  → **200, 11,566 B**. And `https://new.katmoviehd.top/__data.json?page=1`
  → **200, 17,662 B** — `parse_sveltekit_chunk` on the live body yields
  **12 items** (first slug `dark-s1-hindi`). The SvelteKit API is alive; it
  lives on the **.top host**, not the registry base (.mom).
- WP-JSON on the registry base is also alive:
  `/wp-json/wp/v2/posts?per_page=3&page=2` → **200** (posts 23835/23836/23882).
  But `content.rendered` (6,739 B, Sinners) has **ZERO per-quality download
  links** — only catimages, a vidxone.com/ homepage link, and IMDb. WP-JSON
  enumerates; it does not resolve.
- The SvelteKit detail chunk (11,550 B) has the info block (`Director:`,
  `IMDb Rating:-7.5/10`, Stars, Genres as a `<ul>`) but **ZERO `/go/`
  anchors and ZERO `vidxone`**. The download buttons live ONLY in the
  rendered post page's download library (`fe-dl-lib`): 6 variants on Sinners
  — Watch Online + 480p [647MB] + 720p 10bit [944MB] + 720p [1.28GB] +
  1080p 10bit 5.1 [2.31GB] + 2160p HDR DV [6.07GB] — every button a
  `/go/<slug>/` vidxone gateway, quality + size in the variant title.
  The old parser yielded **0 releases** on the live Sinners page.
- The page's `/category/` tokens are the site-wide nav (35 tokens); feeding
  the raw page HTML into the identity vote would swamp it (every page votes
  series via `tv-series-dubbed`/`complete-season`). Metadata still comes
  from the chunk, links from the page library — the two sources stay separate.

## What changed (`Fast_Fetch/import_katmoviehd.py`)

- `SVELTEKIT_API_BASE = "https://new.katmoviehd.top"` — enumeration AND the
  detail chunk are fetched from the SvelteKit host, never the registry base.
  Permalinks still use the registry base (the post page answers 200 there).
- New `parse_katmoviehd_download_library(page_html, default_season)` — reads
  the `fe-dl-lib` variants into release dicts (source_type `vidxone`,
  quality/size from the variant title, size via `_parse_kmhd_size_bytes`).
- `resolve_file_sources` gains a `vidxone` branch: the gateway is stored
  verbatim (service `vidxone`, `is_temporary` 0, final_url = gateway). No
  session is ever minted at harvest — the file behind the gateway needs a
  vidxone session (15-min) + a browser for the server-select / FindEdition
  steps (Lane D, `fix/vidxone-server-list` checkpoint).
- `extract_post_data_katmoviehd_detailed`: chunk from `SVELTEKIT_API_BASE`;
  then fetches the post page HTML and prefers the download library when
  present, falling back to the content parse for older pages. Release size
  falls back to the parser-measured `size_bytes` when resolve returns None.
- New `sync_wpjson_api_to_db` (+ `normalize_wp_post`): WP-JSON enumeration
  on the registry base (`per_page=100`, 5-empty-pages stop), normalized into
  the cached-item shape the detail extractor reads (categories are numeric
  ids in WP-JSON, so they store as `[]`; identity falls back to slug/title).
- New `sync_catalog_to_db`: SvelteKit first, WP-JSON only when it finds 0.
  CLI: `--sync-api` now runs it; `--sync-sveltekit` / `--sync-wpjson` run
  one route. All existing parsers kept (never delete parsers).
- Drive-by fix found by the new detail test: the IMDb rating regex missed
  the site's live format `IMDb Rating:-7.5/10` (colon + hyphen before the
  digits) — added the optional `-?`. Rating was silently None on every
  current post.

## Tests (`Fast_Fetch/test_katmoviehd_import.py`, 15 → 24)

New: `DownloadLibraryTests` (live Sinners library shape: 6 releases,
qualities, sizes incl. 647MB = 678,428,672 B), `VidxoneResolveTests`
(verbatim storage, no network), `WpJsonTests` (normalize + a stubbed sync
into a temp DB: 2 rows), `SveltekitHostTests` (host constant + the sync
queries the .top host), `DetailExtractorLibraryTests` (chunk → info,
page → 6 vidxone releases, rating 7.5, director Ryan Coogler).

Local: `test_katmoviehd_import.py` **24 OK**, `test_import_katmoviehd.py`
**40 OK**, `test_katmoviehd.py` **5 OK**, `test_docs_invariants.py` **22 OK**.

## Live verification (Frankfurt, real branch code, temp DB) — MEASURED

- `--sync-sveltekit --max-pages 1`: **12 titles stored** (page-1, matches
  the live `__data.json` item count).
- `--sync-wpjson --max-pages 1`: **100 titles stored**. Total sitemap
  rows after both: **112** (no overlap between the two routes' page-1s).
- Sinners detail extraction (real client, `resolve_direct=False`):
  cause `ok`; title Sinners, year 2025, rating 7.5, director Ryan Coogler;
  **6 releases**, all service `vidxone`, sizes 647MB / 944MB / 1.28GB /
  2.31GB / 6.07GB (+ Watch Online, no size label — correct).

## Backend CI

Push-triggered run **48217975303** on tip `115dd8b0`: **success** (the push
itself triggers Backend CI — `paths: Fast_Fetch/**` — so the manual
dispatch was redundant; a second run 48219621158 was also in progress on
the same tip). No code change after the tip, so the success stands.

## What it does NOT capture

- The file behind a `/go/` gateway. Vidxone's select POST is cookie-bound
  (curl replay → HTTP 419) and the FindEdition journey needs a real browser
  (Lane D). Harvest stores the gateway; the browser lane resolves it.
- WP-JSON categories (numeric ids, no names without `_embed`) — stored as
  `[]`; identity falls back to slug/title. Acceptable: the chunk path
  carries the real categories for SvelteKit-enumerated titles.
- The stale dandndn JWT REST route (`KMHD_API_BASE`) is untouched — it is
  the legacy lookup fallback, not in this lane's scope.
