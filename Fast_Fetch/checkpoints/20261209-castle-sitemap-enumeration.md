# castle sitemap enumeration — robots re-check §2 F12 (2026-12-09)

Branch `fix/castle-sitemap-enumeration`, from main `6496fba5`. Builds
robots re-check queue item Q11: the castle (bulwik.com) sitemap
enumerates series + movies. Own code from the report's call shape — no
copied code. Movies already had a sync path; the gap was series.

## Live proofs (2026-12-09, VM curl, browser UA)

- `GET https://www.bulwik.com/sitemap.xml` → 200, 27,209 B, **204
  `<loc>`** (index: /sitemap/0–2, /genre/sitemap.xml, 100 ×
  /movies/sitemap/N.xml, 100 × /series/sitemap/N.xml).
- `GET /series/sitemap/11.xml` → 200, 19,988 B, **100 locs**,
  pattern `/series/<slug>-season-N/<19-digit-id>`; `/movies/sitemap/12.xml`
  → 200, 18,859 B, **100 locs**, pattern `/movie/<slug>/<19-digit-id>`.
- CORRECTION to the report's estimate: "~1,000 series + ~1,100 movies"
  sampled only the first files and undercounts — the index lists 100
  files per kind and files 11/12 are full, so ~10,000 each, as the
  importer's own docstring already said. No docstring change needed
  beyond a re-check confirmation note.
- 0 episode URLs in the series sitemap (report §2 F12 stands): episode
  URLs remain JS-only on the series page. Nothing here enumerates
  episodes.

## Code

`Fast_Fetch/importers/import_castle.py`: `parse_sitemap_index(xml)` →
child locs grouped {series, movies, other}; `enumerate_sitemap_urls(fetch,
base, kind, limit, delay)` — walks `/<kind>/sitemap/N.xml` in order
(same stop-at-first-empty discipline as sync), returns (locs,
files_visited), sanitizes locs (zero-width space) and keeps only the
kind's marker; `sync_series_index()` inventories series season-page
locs in sitemap_cache as discovery-only rows (raw_json kind="series",
scraped=0, ON CONFLICT DO NOTHING) — it creates NO posts/releases/
sources, so `verify_db` is untouched, and a future series resolver can
pick the inventory up. Series staging stays deliberately unbuilt: a
season page carries no per-episode stream (the one signed .m3u8 is the
trailer; episode play is an encrypted handoff), so staging one would
violate the verify gate. `enumerate_catalog()` fetches the index for
child counts, walks both kinds, stores the series index; movies are
counted, not stored (sync() already stages them). New `enumerate`
CLI subcommand (`--no-store` reports counts only).

## Tests

7 new tests in `Fast_Fetch/importers/test_castle_import.py`
(`TestCastleSitemapEnumeration` — index grouping, series walk order +
lastmod + movie-loc dropped, stop at first empty file, movies walk
keeps only /movie/ locs, series index stores discovery rows only with
kind="series" and 0 posts/releases, idempotent re-run, enumerate_catalog
reports both kinds and stores series only). Fixtures are short excerpts
shaped from the live lane-B raw captures (castle_series1.xml,
castle_movies1.xml, castle_sitemap_full.xml). Full suite: 26 tests OK
(19 existing + 7 new).

## Caveat

Counts are the live index/file counts at probe time. Backend CI on the
branch (run id in the parent report).
