# MultiMovies sitemap full-pull: episodes + lastmod incremental (checkup §11 item 6, 2026-12-09)

Branch `fix/multimovies-sitemap-fullpull`, from main `6496fba5`.
Extends the sitemap full-pull (10,721 titles + 63,913 episodes,
lastmod fresh) to episodes + lastmod-driven incremental pulls. Own code
from the checkup's technique description — no copied code, no hardcoded
clearance or keys, no rotating hosts. Item 6 VERIFIED exact by the
double-verify (2026-12-09): 10,721 titles, 63,913 episodes, lastmod
2026-12-08 — no corrections.

## What was already there vs the gap

`import_multimovies.fetch_sitemap_inventory` already pulled title AND
episode URLs, and `discover_sitemaps` already grouped episodes by
series root — but the gap was the lastmod: `_locs` dropped it, and
`_cache_urls` stored `lastmod=None` for every URL, so the cache could
never tell a changed page from an unchanged one. The import's skip
logic was "scraped once, never again" (unless `--refresh`), with no
incremental path at all. Built ONLY the gap:

- `_sitemap_entries(xml)` → `(loc, lastmod)` pairs per sitemap
  document (namespace prefixes, entities, missing lastmod → None).
- `fetch_sitemap_entries(client)` → `(title_entries, episode_entries)`;
  `fetch_sitemap_inventory` is now a thin URL-only wrapper over it
  (same return contract — `scrape_multimovies_full.py` and the old
  tests keep working).
- `discover_sitemap_entries(client)` → entries + episodes grouped by
  root; `discover_sitemaps` stays the URL-only wrapper.
- `_cache_urls` now accepts `(url, lastmod)` entries as well as plain
  URLs (plain-URL callers never wipe a recorded lastmod — the upsert
  keeps the cached value when the new one is None).
- `_cache_lastmods()` reads the cached lastmod per loc.
- `select_changed_entries(cached, entries)` (pure): unseen → changed;
  seen with a strictly newer sitemap lastmod → changed; same/older/no
  lastmod → skipped.
- `changed_roots(client, cached=None)` → changed titles, changed
  episodes, and the roots to reprocess (a changed episode pulls in its
  series root, since the root page carries the episode list).
- `run_import --incremental`: reads cached lastmods BEFORE recording
  the fresh ones, then restricts roots to new/newer entries
  (`--only-root` is explicit and wins). `--incremental` + `--dry-run`
  is refused (incremental needs the cache database).

## Live proofs (2026-12-09, Mumbai VM, new code in /tmp)

- `fetch_sitemap_entries` live: 2 title maps / **10,721 titles**; 7
  episode maps / **63,913 episodes** — exact checkup counts.
  Sample: `movie/pathaan-5` lastmod 2024-09-23; first episode
  `series/my-dress-up-darling-18/season/1/episode/1` lastmod
  2025-04-25. Lastmod present on all 10,721 titles + 63,913 episodes.
- `changed_roots` with a cache built from the live entries → 0 roots.
- Same cache with one title rolled back to 2020-01-01 + one episode
  removed → 1 changed title + 1 changed episode → 1 root (the series
  root, correctly deduped — both changes belonged to the same series).

## Code

- `Fast_Fetch/import_multimovies.py`: `_sitemap_entries()`,
  `select_changed_entries()`, `fetch_sitemap_entries()`,
  `fetch_sitemap_inventory()` (wrapper),
  `discover_sitemap_entries()`, `discover_sitemaps()` (wrapper),
  `changed_roots()`, `_cache_urls()` (entries + plain URLs),
  `_cache_lastmods()`, `run_import --incremental`, `parse_args
  --incremental` (+ `--dry-run` conflict refusal).
- `Fast_Fetch/test_multimovies_import.py`:
  `MultiMoviesSitemapIncrementalTests` (7 new tests, mocked HTTP +
  temp DB, offline): entry parsing (namespaces/entities/missing
  lastmod), entries fetch skipping `sitemap-pages.xml`, inventory
  back-compat, changed-selection (new/newer/same/stale/no-lastmod),
  lastmod cache round-trip + plain-URL preservation, changed-roots
  with episode→root pull-in, `--incremental`/`--dry-run` conflict.

## Tests

- `python3 -S Fast_Fetch/test_multimovies_import.py`: 21 tests OK
  (14 before + 7 new).
- `python3 -S Fast_Fetch/test_docs_invariants.py`: OK (after the count
  claim update below).

## Session bookkeeping

- Count claim updated 348→349 / 345→346 dated (+1 new session note).
- CONTINUITY.md rotation: the three oldest rotation pointers rotated
  out verbatim into
  `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (CONTINUITY.md was at 11,931 of 12,000 bytes).
