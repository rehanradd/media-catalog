# Phase C — 4khdhub harvest prep (2026-12-10)

Lane: Phase C harvester, 4khdhub only. Branch `fix/phaseC-4khdhub`, from main
`c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-H3-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 01:25–01:40 UTC)

- Enumeration live: homepage `/?pagex=N`, 18 post links/page; page 422 has 14
  (last), page 423 serves 200 with 0 links and canonical back to 422.
  Full sync queued **7,592 post URLs** (421 x 18 + 14). Of these **2,257
  (29.7%) are series posts** and 5,342 match `-movie-` by LIKE; 7 slugs
  contain both words and are double-counted in those two LIKE tallies.
- Movie route works as B1 built it: crawl-60 sample (pre-fix) → 57 posts,
  261 releases (4.58/post), 1,946 sources (34.1/post, many greenmotors
  buttons per row), 0 transport failures; 3 failed rows were all series.
- **Series route was completely broken (the find of this lane).** Series
  pages carry NO `download-header` rows — the string occurs only in the
  page's CSS. All 3 series posts in the crawl-60 sample failed `no-content`
  and were parked dead (dark-series-8713, 12-12-12-series-8556,
  28-faces-of-the-moon-series-1893). Without the fix, 29.7% of the catalog
  (2,257 posts) harvests as nothing.
- Series pages instead have "Download Individual Episodes": per-quality
  groups (`S01 2160p WEB-DL SDR HEVC`, badges "Episodes 9" + languages)
  holding `episode-download-item` blocks — file title (`Dark S01E09 2160p
  ... .mkv`), `badge-size` (`9.09 GB`), two greenmotors buttons per file.
  Dark: 90 distinct greenmotors ids = 9 episodes x 5 qualities x 2 hosts.
- The "Download Complete Season" tab is EMPTY in the served HTML on both
  sampled series pages (266 chars = heading only, 0 buttons, 0 greenmotors
  refs). Season packs are not harvested; the fact is recorded in raw_meta.
- Poster + trailer were never captured (`poster_url` was always None):
  every sampled post page carries `<meta property="og:image">` (the post's
  own poster on catimages.org) and a `#trailer-btn` with
  `data-trailer-url="https://www.youtube.com/embed/<id>?..."`. The
  `image.tmdb.org` images on a post page belong to OTHER titles (the "You
  May Also Like" rail), never this post — they are not the poster.
- `media_type` was wrong for series: it keyed on the word "series" in the
  title, and series titles are bare ("Dark (2017)") — every series post
  would have filed as a movie. It now keys on the slug (`-series-` /
  `-movie-`).

## Code changes in this branch

1. New `series_rows()`: one dict per episode file (group quality header,
   SxxEyy, size badge, group + file-title languages, greenmotors links).
   Item segments end at the next item, the next group header, or page end,
   so the last item cannot swallow the page tail.
2. `build_record()` builds one release per episode file for series posts
   (label `Dark S01E09 [2160p]`, season/episode numbers, size, codec,
   flags), with `link_source` noting the empty complete-season tab.
3. Poster: `_og_image()` → `poster_url` (was always None).
4. Trailer: `_trailer()` → `raw_meta.trailer_url` + `trailer_youtube_id`
   (YouTube embed id; None when the page has no trailer button — 28 Faces
   of the Moon has none, correctly None, never fabricated).
5. `media_type` from the slug, not the title word.
6. `LANGUAGE_NAMES` gains German (live on Dark's badges; the list had no
   German and dropped it from every series release).
7. `fetch_record` no-content detail now names both row shapes.

**Tests (local, HATCH):** `test_4khdhub_import.py` **12 tests OK** (was 7):
4 new — series rows, series record, series fetch, group-without-items;
movie record extended with poster/trailer assertions; no-art page asserts
None trailer/poster. Neighbours OK: `test_docs_invariants.py` (22 tests —
required the CONTINUITY.md session-file bump 450 → 451 for this checkpoint).

## Post-fix verification (Frankfurt, fixed module, live pages)

- Dark (was no-content): **45 releases / 90 sources**, poster Y,
  trailer `ESEUoa-mz2c`; first release 9,760,313,180 B = 9.09 GB badge.
- 12-12-12 (was no-content): **25 releases / 50 sources**, trailer
  `pWdt8WMCqnc`.
- 28 Faces of the Moon (was no-content): **8 releases / 16 sources**,
  trailer None (page has no button).
- 2026 FIFA World Cup series (was http-503): **still http-503** — a
  transient server error, retryable; the importer reports it, it is not a
  parse failure.
- 1917 movie: **8 releases / 16 sources**, poster Y, trailer `gZjQROMAh_s`.

## Projected harvest (with this branch)

- Queued: 7,592 posts. Held now (Mumbai, mode=ro): **0 posts — fresh site**.
- Expected parsable ~7,500 (98.8%; the 503-class transients retry).
- Movies (~5,335): ~4.6 releases/post → ~24,500 releases; ~34 sources/post
  → ~181,000 sources (greenmotors buttons are many per row).
- Series (~2,257): 8–45 releases/post on the 3 verified posts (8, 25, 45)
  → on the order of ~20,000–45,000 releases; 2 sources/release.
- Total releases on the order of ~45,000–70,000; sources ~200,000–270,000.
  Ranges, not point estimates: series releases/post varies 5x across the
  3 verified posts, and the movie source count is button-multiplied.
  Re-count at harvest time from the staging DB.

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage for `uncensored`.** ADULT_RE flags 92/7,592 slugs
  (1.2%). 7 slugs carrying `---uncensored-` (Japanese pink films:
  happy-end, door-to-the-night, first-love, covet-island-of-desire,
  angel-is-dead, the-dog-eating-up-shadows, nukitashi-the-animation) are
  missed by BOTH the importer's ADULT_RE and merge-time `is_adult_title()`
  (verified firsthand: `is_adult_title('Happy End Uncensored')` → 0).
  Before these rows merge, verify the merge-time flag derivation catches
  `uncensored`, or 7 adult films enter the catalog unflagged. The other
  misses are CORRECT and must not be "fixed": `uncut` (South Park: Bigger,
  Longer & Uncut; Uncut Gems; Gangnam Blues Uncut — mainstream), `maxxxine`
  (MaXXXine, mainstream — the `\b` anchor correctly refuses the substring),
  `adults-series-7884` (the FX series Adults), `adulthood-movie-3624`
  (Adulthood, 2008). Zero `(18+)` / `(18＋)` markers in all 7,592 slugs —
  the mp4moviez full-width trap does not reproduce here.
- The FIFA World Cup series 503 needs a retry at harvest time; if it
  persists, the post is one row, not a route problem.
- Harvest run itself is NOT done — dry-run-only by task order. The real run
  is `sync` (queue 7,592) + `crawl` (staging DB `4khdhub.db`) +
  `export_staging` + merge, on Frankfurt, with the Phase C §3 hard stops.

## What was NOT done

- No live DB writes, no API/panel restarts, no merges, no `/opt/radd-stream`
  contact, no Frankfurt checker contact, no JAV work. No resolver files
  touched. No season-pack route built (the tab is empty server-side; a
  JS-loaded pack route, if one exists, is a follow-up, not this lane).
- No adult-flag rule changed (owner-sensitive; coverage is reported above
  for the merge-time check instead).
