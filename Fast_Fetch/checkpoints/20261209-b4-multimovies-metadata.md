# 2026-12-09 — B4 multimovies: ratingCount + cast roles + episode title/synopsis (rank 12)

Branch: `fix/b4-multimovies-metadata` (from main `78f2dd1d`). Phase B lane B4, rank 12.

## Scope — only what was still missing on main

Already built on sibling branches (do NOT rebuild): trailer capture
(`fix/multimovies-hubcloud-downloads`), vsembed resolver, Vidara resolver
(`current_hosts.py::_modiplay_vidara`), `/api/search` + `/api/discover`
clients, `/download/` parser, watchConfig parse (+TMDb/IMDb ids), sitemap
full-pull, hubcloud downloads. This branch adds exactly three gaps in
`fast_fetch.extract_post_data_multimovies`:

1. **aggregateRating.ratingCount** (vote count) → `raw_meta`
   (`ratingValue` was already captured; Sinners: 7.5 / 1347).
2. **Cast character names** — each `cinejoy-cast-name` paired with its
   sibling `cinejoy-cast-role` → `raw_meta["cast_roles"]`
   (`[{name, character}]`, cap 20, same cap as `cast_names`). Cards
   without a role keep their name in `cast_names` only; roles never leak
   into `cast_names`.
3. **Per-episode title + synopsis** — the episode page's TVEpisode JSON-LD
   (`name` after `SxxEyy:`, `description`, `episodeNumber`) → each
   episode release gains `episode_title` + `episode_synopsis`.
   **Runtime is NOT on the episode page and is never invented** (no
   `duration`/`runtime` key on episode releases).

`raw_meta` stays additive: only keys that exist are written, so a page
without them keeps the old shape (or `None`).

## Deliberately NOT captured

- **Network/OTT + franchise/collections**: NOT on the title page as
  structured per-title data. The "collection"/"network" hits are
  site-wide nav (genre links incl. Marvel Collection, Cartoon Network).
  TMDb/Cinemeta would be the source — out of scope, not faked.
- **Trailer**: already built on the hubcloud-downloads branch.
- No live DB schema change, no live backfill — fetcher/parser only.

## Tests (`Fast_Fetch/test_multimovies_import.py`, 14 → 17)

- Updated the two existing raw_meta assertions (12th Fail fixture) to the
  new shape: `{"quality": "1080p", "rating_count": 4, "cast_roles":
  [Vikrant Massey → Manoj Kumar Sharma, Medha Shankr → Shraddha Joshi]}`.
- New `MultiMoviesB4MetadataTests` (3 tests): Sinners-shaped
  ratingCount/cast-roles in raw_meta; an episode crawl with a stubbed
  BB S1E1 page → `episode_title` "Pilot" + synopsis, no runtime key;
  an episode page without JSON-LD → both `None`.

Local: `test_multimovies_import.py` **17 OK**, `test_docs_invariants.py` **22 OK**.

## Backend CI

Push-triggered run **48222369766** on tip `2f7f32e1`: **success**.

## Live verification (new code on the live-captured page bytes)

- Sinners (`/movie/sinners-85161`, 154,605 B): rating 7.5,
  `rating_count` 1347, **12 cast roles** (Smoke / Stack, Mary, Sammie
  Moore, Remmick, Annie, Pearline, Cornbread, Delta Slim, Grace Chow,
  Bo Chow, Joan, Bert).
- Breaking Bad root + S1E1 page: `rating_count` 19090, 8 cast roles
  (Walter White, Jesse Pinkman, Skyler White, …); episode release
  `episode_title` "Pilot" with the right synopsis head.
