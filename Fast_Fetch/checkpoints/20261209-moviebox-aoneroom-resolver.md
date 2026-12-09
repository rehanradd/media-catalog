# MovieBox aoneroom resolver — download API chain + subtitles + trailer

2026-12-09 (05:26–06:00 PKT). Branch `fix/moviebox-aoneroom-resolver`, from main `6496fba5`.
Source: `~/workspace/lane-b-retry-20261209.md` §5 items 1–3 + `~/workspace/lane-b-retry/themoviebox.md` (Lane B retry).

## What was already there vs the gap

- `unwrap_moviebox` EXISTED in `Fast_Fetch/importers/host_resolvers.py` but used the
  OLD `/subject/play` endpoint (verified 2026-11-08 only), always sent `se=0&ep=0`,
  and took Referer = the `/movies/` player-page URL. It surfaced no captions and no
  trailer. So item 1 was NOT already done: the trace-proven chain is different.
- `import_themoviebox.py` already records the trailer URL in `raw_meta` evidence
  (never a source) and the declared tiers — that importer half stays untouched.

## Live re-verification (VM curl, read-only, ~4 s spacing, 2026-12-09 ~05:30 PKT)

- Detail Jagun Jagun 2: subjectId `6362380029225487048`, type 1 (movie), trailer
  `macdn.aoneroom.com/...-ld.mp4`, cover `pbcdnw.aoneroom.com/...jpg`.
- Download Jagun (movie, se/ep omitted, Referer = detail page): 360 + 480 free,
  1080 vipLocked + empty URL; 9 captions (ar, bn, en, es, fil, fr, hi, in_id, ur).
- Detail Prison Break: subjectId `2835060171381039112`, type 2 (TV).
- Download Prison S1E1 (se=1&ep=1, Referer = detail page): 360 + 480 + 720 free,
  1080 vipLocked + empty URL; 14 captions.
- Range probe of the fresh Jagun 480p URL: **206 video/mp4, 1024 B**.
- The OLD `/subject/play` endpoint still answers (4 streams, incl. 1080
  vipLocked:false with a URL) — but that 1080 claim contradicts the download
  endpoint and was never Range-proven, so the resolver no longer uses it.

## What changed

`Fast_Fetch/importers/host_resolvers.py`:
- `unwrap_moviebox` now calls `/wefeed-h5api-bff/subject/download` with
  Referer = the `/detail/` page URL. Movies omit se/ep; TV sends se+ep
  (1-based, default S1E1); when the detail payload names no subjectType the
  URL decides (se/ep present = episode ask).
- `_moviebox_pick_stream` reads `resolution` (singular, download endpoint)
  with a `resolutions` fallback; highest free MP4 wins — 480p movies, 720p
  TV; 1080p never wins (locked + empty everywhere). New helpers
  `_moviebox_resolution`, `_moviebox_captions`, `_moviebox_trailer`.
- Result now also carries `subtitles` (`{language, language_name, url}` per
  caption, SRT, re-minted with the download call) and `trailer`
  (`{url, cover_url, duration_seconds, width, height}` — a trailer record,
  never a play link), plus `quality` (`"480p"` / `"720p"`). Range probe keeps
  Referer = the detail page, GET Range only, never HEAD.
- Module comment updated to the download chain; the play endpoint is named
  as superseded, with the reason.
`Fast_Fetch/fast_fetch.py`: the MovieBox branch comment updated to the
download chain (same facts, no behaviour change).

## Tests (all mocked fetches, offline)

- `Fast_Fetch/importers/test_host_resolvers.py`: 8 new tests —
  `test_moviebox_pick_stream_reads_singular_resolution` +
  `TestUnwrapMovieboxDownload` (7): movie full chain (480p + 4 subtitles +
  trailer record + Referer + no se/ep + no `/subject/play` call), TV full
  chain (720p S1E1), TV without se/ep defaults to S1E1, movie URL with stray
  se/ep still omits them, all-locked is unknown (no probe call), verify=False
  is unverified without probing, captions + trailer survive a 429 probe.
  Suite: **360 tests OK**.
- `Fast_Fetch/test_database.py`: the two Session 104b MovieBox tests
  re-fixtured from the play endpoint to the download endpoint
  (`_MOVIEBOX_PLAY` → `_MOVIEBOX_DOWNLOAD`, downloads[] + captions[]; the
  old "1080p free on 123moviesfree" expectation corrected to 480p best free,
  per the Lane B proof). Third test (no subjectId → unknown) unchanged
  except a docstring word; fourth test (series episode uses se/ep) now uses
  a series detail fixture (subjectType 2) and asserts the download call
  carries se=1&ep=2 with Referer = the detail page. Suite: **261 tests OK
  (skipped=1)**.
- TheMovieBox suites: detail_api 22 OK, gapfill 9 OK, import 61 OK,
  links 7 OK, search 19 OK. `test_docs_invariants.py`: 22 OK.

## Not done / not attempted

- 1080p VIP: never served, never retried (owner-only; no subscribe/buy).
- MP4 `sign=` expiry window still unmeasured (re-mint at serve time covers it).
- Watch Online click flow still needs a real browser (parent assignment B1);
  it does not block this resolver.

## Push / CI

- Branch: `fix/moviebox-aoneroom-resolver`, tip `c469474a`. Backend CI
  workflow `398476976`, run `48199032913`, conclusion **success** on the
  exact tip. Nothing merged — parent merges.
