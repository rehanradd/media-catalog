# Multimovies watchConfig parse (2026-12-09)

Branch: `fix/multimovies-watchconfig-parse`. Base: main `6496fba5`.

## What was already there vs the gap (verified first, per the task)

- `Fast_Fetch/import_multimovies.py:197` already had a `watchConfig`
  regex and `parse_watch_servers` returned the raw server dicts — but it
  dropped `titleId`, `season`, `episode`, and the TMDb/IMDb ids.
- `Fast_Fetch/fast_fetch.py` `extract_post_data_multimovies` already
  extracted TMDb/IMDb from server URLs — but its TMDb regex missed
  Cineverse's `?id=` form. Proven locally against all 7 live §2.2
  URLs: Cineverse movie + TV both MISS (Cineverse is the first/default
  server, so the id was only recovered from a later server's URL).
- Live page re-fetched from the VM 2026-12-09: `watchConfig`
  titleId 177571, 7 servers identical to the checkup §2.2.

## What was built (only the gap)

- `import_multimovies.parse_watch_config(page_html)` → `{"title_id",
  "season", "episode", "servers", "tmdb_id", "imdb_id"}`. IDs come
  from `_server_ids_from_url`, which handles all three URL shapes:
  Cineverse `?id=<tmdb>`, `/movie/<tmdb>` or `/tv/<tmdb>/…` paths
  (Vidrift, Nexus, Vidbolt, GD mirror TV), and `/movie/<imdb>` or
  `/watch/<imdb>` (GD mirror movie, HubCloud, VIDOUT). Missing or
  broken config returns empty values, never an exception.
- `parse_watch_servers` now delegates to `parse_watch_config`
  (same return value as before).
- `fast_fetch.py`: TMDb `?id=` query-param fallback after the path
  regex, with a comment naming the miss.
- Episode pages: their server URLs carry the TMDB TV id in every
  shape but no IMDb id anywhere — the parse reports that honestly
  (`imdb_id` None), tested.

## Tests

6 new tests in `Fast_Fetch/test_multimovies_import.py`
(`TestWatchConfigParse`): movie 7-server fixture (titleId 177571,
tmdb 1437511, imdb tt35866986), episode fixture (tmdb TV 303552,
imdb None), all-three-shapes id table, `parse_watch_servers`
compat, missing/broken config, Cineverse-only page still yields
tmdb_id via `extract_post_data_multimovies` (fails on the old regex).
Suite: **20 tests OK**. `test_docs_invariants.py`: OK.

## CI

Backend CI (workflow 398476976) run: in the parent report (same
pattern as the MediaFire lane's session log).
