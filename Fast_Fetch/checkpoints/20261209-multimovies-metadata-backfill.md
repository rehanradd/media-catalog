# MultiMovies metadata backfill fetcher + parser (checkup §11 item 7, 2026-12-09)

Branch `fix/multimovies-metadata-backfill`, from main `dbc8a899`.
Fetcher + parser ONLY — no DB writes, no schema change. The columns
these fields need (trailer, tmdb_rating, vote counts, character
names, network, content rating, franchise/collection, episode
synopsis, release/first-aired dates) do not exist in the catalog;
the storage migration is a separate parent decision.

## What it parses (one fetch per title)

`fast_fetch.parse_multimovies_metadata(page_html, page_url)` +
`fast_fetch.fetch_multimovies_metadata(url)` (offline-test seam
`_get` mimicking `http_get`; None on non-200 / empty / error).
Field sources, verified firsthand on the real Elio movie page and
House of the Dragon series page (saved HTML, 2026-12-09):

- JSON-LD Movie/TVSeries: title, synopsis, genres, year + exact
  release date (`datePublished`), runtime (`duration`), TMDb rating
  + votes (`aggregateRating`), director when present. TYPE comes from
  `@type` — never the URL prefix (a series can live under `/movie/`).
- JSON-LD VideoObject: trailer YouTube id (`embedUrl`).
- `watchItem` JSON: internal id (`titleId`), poster/backdrop.
- Hero pills: IMDb rating + votes (`imdb-chip`, `(19.2K)` → 19200),
  content rating when present, runtime/quality fallbacks.
- Spec box: Runtime / Release Date / First Aired / Status /
  Available seasons / Available episodes ("Not specified" = absent).
- Cast grid: actor + CHARACTER name, `/person/` link, photo — the
  only source with roles (12 per page, capped at 20).
- `cinejoy-spec-network` anchors: network/OTT (`/provider/` links
  are title-specific; the nav uses `/genre/<network>`).
- Episode cards (`id="ep-item-<s>-<e>"`): per-episode title,
  runtime, synopsis, URL — read per-card so the inline player
  script (which also names these classes) is never mistaken for an
  episode. Real markup: the episode name is an `<a>` with a `title`
  attribute and the synopsis is a `<p>` (fixed during live-verify:
  the first draft assumed `<div>`s and got titles None).

## Corrections applied (double-verify, 2026-12-09)

- The Substitute S01 IS in merged (id 852334) — the "in NEITHER DB"
  gap claim was wrong; live-missing is real. (No code impact; noted
  here so the gap table is not re-cited wrong.)
- HTRAB (2026) IS on Multimovies (id 177571). Same note.
- NO tagline extraction: no tagline exists on the fresh pages (the
  Dhurandhar "Raw & Undekha" line is not on the page). The parser
  returns no `tagline` key; a test pins its absence.
- Franchises: the title page carries NO title-specific franchise
  marker — the `/collection/` links and `/genre/` slugs on the page
  are nav (identical 8 collections / 55 genre slugs on both sample
  pages). The parser matches only the title's OWN genres against the
  known franchise slugs from the checkup §1 filter list, so Elio and
  HOTD correctly report `[]`; franchise membership for a title must
  come from the `/collection/*` list pages, not this one-fetch
  parser. (This corrects the first-draft assumption that title-genre
  slugs would identify franchises.)

## Data-quality caveats (page is the source, not gospel)

- HOTD "First Aired Jun 22, 2026" / year 2026 is wrong on the page
  (real first air 2022) — the parser reports what the page says;
  cross-check against Cinemeta/TMDb before overwriting good data.
- HOTD carries no `aggregateRating`, so `tmdb_rating` is None there;
  IMDb 8.3 (6.1K) still parses.
- Elio/HOTD carry no director and no content-rating pill; both
  parse as None. No writer/creator anywhere on the page.

## Live proofs (2026-12-09, Mumbai VM)

- Parser on the saved real pages: Elio exact (title, 91792,
  movie, 2025, TMDb 6.9/430, IMDb 6.8/19200, trailer 2w_K3CB8PuE,
  release 2025-06-18, runtime 98, 1080p, 12 cast with roles);
  HOTD exact (15700, tv, 2026, IMDb 8.3/6100, trailer l9vfyN1LltY,
  first-aired Jun 22, 2026, TV Series, 3 seasons, 26 episodes,
  network Jio OTT, all 10 S1 episodes with title/runtime/synopsis/
  URL — E1 "The Heirs of the Dragon" 66m through E10 "The Black
  Queen" 59m).
- Live fetcher end to end from the VM (`http_get` direct, no
  Obscura needed): Elio fetched + parsed (91792, trailer
  2w_K3CB8PuE). (One SSH timeout on the first attempt — transient,
  retried once and succeeded.)

## Code

- `Fast_Fetch/fast_fetch.py`: `parse_multimovies_metadata()`,
  `fetch_multimovies_metadata()`, helpers
  `_multimovies_vote_count()`, `_multimovies_ld_blocks()`,
  `_multimovies_genre_slug()`, `_multimovies_director_name()`,
  constants `MULTIMOVIES_FRANCHISE_GENRE_SLUGS`,
  `MULTIMOVIES_CONTENT_RATINGS`. Reuses the existing
  `_iso8601_duration_minutes` / `_display_runtime_minutes`.
- `Fast_Fetch/test_multimovies_import.py`:
  `MultiMoviesMetadataTests` (7 new tests, synthetic fixtures
  modeled on the verified markup): Elio full fields, cast roles,
  HOTD fields + episodes, type-from-JSON-LD (not URL prefix),
  franchise-only-from-own-genres, vote suffixes, fetcher seam +
  failure Nones.

## Tests

- `python3 -S Fast_Fetch/test_multimovies_import.py`: 21 tests OK
  (14 before + 7 new).
- `python3 -S Fast_Fetch/test_docs_invariants.py`: OK (after the
  count claim update below).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated (+1 new session note).
- CONTINUITY.md was at 11,506 bytes (under the 12,000 budget), so no
  rotation was needed for this branch.
