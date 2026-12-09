# MultiMovies /api/search client (checkup §11 item 4, 2026-12-09)

Branch `fix/multimovies-api-search`, from main `6496fba5`. Builds the
`/api/search` client that replaces search scraping. Own code from the
checkup's technique description — no copied code, no hardcoded clearance
or keys, no rotating hosts.

## What was already there vs the gap

`fast_fetch.search_multimovies` already called `/api/search`, but it was
broken live in three ways plus two missing pieces:

- It used `DOMAINS["multimovies"]` = `multimovies.garden`, which 403s
  `/api/*` (re-probed live 2026-12-09: garden → 403, `m1.multimovies.bar`
  → 200). The client now resolves the origin via the registry's verified
  active base (`_multimovies_api_base()` → `https://m1.multimovies.bar`,
  verified 2026-12-08), falling back to that m1 host.
- No minimum-length guard: the live API returns empty arrays for 1-char
  queries, so the client short-circuits under 2 chars without a call.
- The concatenated-poster-URL data bug reported in the checkup was
  passed through raw. New `_fix_multimovies_poster()` splits a glued
  value on `https://` and keeps the complete tail URL (the head ends
  mid-path, e.g. `…/t/p/w185` with no filename). DOUBLE-VERIFY
  CORRECTION (2026-12-09): the bug was NOT reproduced in 5 fresh
  samples — the split is kept ONLY as a defensive measure, nothing
  relies on the bug existing, and no test embeds it as a live fact.
- People results were dropped entirely. New `search_multimovies_api()`
  returns the full payload `{movies, tv_shows, people, results, total}`;
  the legacy `search_multimovies()` wrapper keeps its list shape and now
  appends people too (`type == "person"`, `title` + `name`, `role`,
  `image`/`poster`, `url`).
- A missing `total` key (live: no-`q` / 1-char calls return no `total`)
  is recomputed as len(results) + len(people). The site's `limit=6` is
  now sent, matching the site's own call.

Also added the shared `_multimovies_json_request()` POST/GET helper
(status, body, content-type; HTTP errors returned, not raised; transport
failure = status 0; `_request` test seam mirroring
`_filemoon_api_request`) for the sibling API clients (discover,
history_art, comments) to reuse.

## Live proofs (2026-12-09, Mumbai VM, new client code in /tmp)

- `search_multimovies("dark")` → 15 rows: 6 movies + 6 TV + 3 people,
  matching the checkup's `total 15`; first rows Fifty Shades Darker
  (2017, 6.5), The Dark Knight (2008, 8.5), Dark Knight Rises (2012,
  7.8). People include Darko Perić (id 605, Acting,
  `/person/605-darko-peri`).
- `search_multimovies("a")` → 0 rows, no API call.
- `search_multimovies_api("bank")` → total 13, 6 movies / 3 TV /
  4 people — exactly the checkup's sample.
- `_fix_multimovies_poster()` on the live glued shape returns the
  `…/t/p/original/…` tail (synthetic check of the defensive split).

## Double-verify correction (2026-12-09, after the first push)

The double-verify (145 claims) found the concatenated-poster bug NOT
reproduced in 5 fresh samples. Correcting commit on this branch: the
split handling stays as a defensive-only measure; the Venom glued-poster
entry was removed from the shared test fixture, the helper test is
relabeled defensive-only on a synthetic input, and no test requires the
bug to exist live. Item 4 itself is VERIFIED, no other change.

## Code

- `Fast_Fetch/fast_fetch.py`: `MULTIMOVIES_API_BASE_FALLBACK`,
  `MULTIMOVIES_SEARCH_MIN_CHARS`, `_multimovies_api_base()`,
  `_multimovies_json_request()`, `_fix_multimovies_poster()`,
  `_clean_multimovies_search_item()`, `_clean_multimovies_person()`,
  `search_multimovies_api()` (new), `search_multimovies()` (rewritten as
  a back-compat wrapper; same `(query, limit)` signature, same CLI
  call sites).
- `Fast_Fetch/test_multimovies_import.py`: `MultiMoviesSearchApiTests`
  (7 new tests, mocked HTTP, offline): short query never calls the API,
  full payload keeps categories/people/total, missing total recomputed,
  glued-poster split (defensive-only, synthetic input — the bug was not
  reproduced in 5 fresh double-verify samples), wrapper merges without duplicates, non-200/bad
  JSON → empty, API base is the live m1 host, not garden.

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
