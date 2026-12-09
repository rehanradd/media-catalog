# 2026-12-09 — B2 branch 6: subtitle gaps (rank 19) — filmywap / themoviebox / fzmovies / kisskh

Branch `fix/b2-subtitles`, from main `78f2dd1d`. Four importers, one branch; no
resolver files touched (`host_resolvers.py`, `stream_resolvers.py` untouched).

## filmywap (`import_filmywap.py`)

- Captions promoted from `raw_meta`-only to real subtitle sources: new
  `_subtitle_sources(stream)` builds one source per caption (`playback_type=
  'subtitle'`, name = language or code, signed `.srt` URL as both URLs,
  `is_temporary=1`, status unverified — the KissKH model); `releases_from_stream`
  appends a copy per release to every release built from that stream payload.
  Captions without a URL are skipped, never invented. `raw_meta["captions"]`
  is kept too.
- Second enumeration surface: `/llms-full.txt` (new `LLMS_URL` + `parse_llms`,
  filter to `/movie/` via the existing `MOVIE_URL_RE`, deduped against the
  sitemap rows, non-fatal on failure) fetched in `sync_catalog` alongside the
  sitemap. Docstring count refreshed 1,584 → 2,886 (sitemap measured
  2026-12-09; 2,803 of them `/movie/` detail pages; llms file 454 lines,
  428 URLs, 344 `/movie/` links).
- Tests: `test_filmywap_import.py` 37 OK (was 35; new: captions land as
  subtitle sources on every release, MP4 stays first, per-release copies are
  distinct dicts, URL-less caption dropped; llms parsing filters + dedupes).

## themoviebox (`import_themoviebox.py`)

- Captions live in the **download API, not the play API** (proven Frankfurt
  2026-12-09 on Prison Break S1E1: `/subject/play` carries 0 `.srt`/caption
  hits; `/subject/download?subjectId=…&se=1&ep=1&detailPath=…` with the player
  page as Referer returns 200 with `data.captions` — 14 items, keys
  `delay, id, lan, lanName, size, url`, signed `.srt` on
  `cacdn.hakunaymatata.com` — and `data.downloads` with per-item `vipLocked`).
- New `download_api_url` / `fetch_download` (returns `(captions,
  vip_locked_by_quality)`, `{}`/`{}` on any failure) / `_subtitle_source`
  / `_attach_download_captions` (one call per season the record carries —
  movies se=0/ep=0, series se=N/ep=1 matching the declared releases'
  `?se=N&ep=1` detail URLs; captions land as subtitle sources on every
  release of that season, deduped on `source_url`; per-resolution `vipLocked`
  recorded on the release `raw_meta` and the full map on the record
  `raw_meta["download_vip_locked"]`). `http_get`/`_request` gained an optional
  `referer` param; the Referer is built the way `unwrap_moviebox` builds it
  (`{base}/movies/{slug}?id={subjectId}&type=/movie/detail&detailSe=&detailEp=
  &lang=en`). Wired into `crawl_pending.handle()` for subjectId rows only,
  behind try/except so a download-API failure never loses the record; new
  optional `downloader=None` param on `crawl_pending` for tests.
- Tests: `test_themoviebox_detail_api.py` 27 OK (was 22; new `DownloadApiTests`:
  URL shape, captions + vip map parsing, failure → empty not fatal, attach
  adds 40 subtitle sources for the 5-season fixture and dedupes on re-attach,
  no subjectId → no calls). The queued-subjectId crawl test now asserts the
  5 download calls and `sources` 20 → 60 (40 subtitle rows stored).
  `test_themoviebox_import.py` 61 OK, `gapfill` 9 OK, `links` 7 OK,
  `search` 19 OK — all unchanged.

## fzmovies (`import_fzmovies.py`)

- Item pages carry a `--subtitle.htm` link (proven 2026-12-09). `parse_item`
  now appends it as its own subtitle release + source pair (label
  "Subtitles", `playback_type='subtitle'`, the subtitle *page* URL as both
  URLs, status unverified, `is_temporary=0`) — `write_result` zips releases
  and sources 1:1, so a subtitle source must ride its own release row. No
  `.srt` URL is fabricated: the subtitle page is JS/list-rendered and no
  direct `.srt`/`.zip` file link appears in its static HTML.
- Tests: `test_import_fzmovies.py` 73 OK (was 72; redirect-only invariants
  now scoped to redirect sources; new test pins the subtitle pair; schema
  counts 2 → 3 releases/sources). The subtitle release carries `"hits": None`
  so the per-release counter shape stays uniform.

## kisskh (`import_kisskh.py`)

- One-line fix: `build_post` derived `year` from the WP post date
  (`date[:4]` when numeric, else None) — the site publishes no release year
  anywhere else and the column stayed NULL. KissKH is otherwise already the
  subtitle model (all 11 languages as `playback_type='subtitle'` sources).
- Tests: `test_kisskh_import.py` 130 OK (was 129; new: year 2026 from the
  fixture date, release_date kept, malformed date → None).

## What this does NOT capture

- filmywap: file playback still 429s from VM egress — metadata/captions are
  harvested, playback needs browser/residential proof (not this lane).
- themoviebox: `vipLocked` is recorded, not acted on; the download API's MP4
  `downloads[]` are not stored as sources (the detail-URL source remains the
  playable route via the unwrapper).
- fzmovies: per-language subtitle file links are not extractable headlessly
  from the subtitle page's static HTML — only the page URL is stored.
- kisskh: nothing known missing beyond this fix.

## Verification

- Local: filmywap 37 OK, themoviebox detail_api 27 OK, gapfill 9 OK, import
  61 OK, links 7 OK, search 19 OK, fzmovies 73 OK, kisskh 130 OK.
- Docs invariants: `test_docs_invariants.py` run after the CONTINUITY +
  checkpoint + README edits (see lane report for the result).
- Backend CI on the branch tip: see the lane report
  (`~/workspace/scraper-fix-backfill/lane-B2-existing-importer-fixes.md`).
