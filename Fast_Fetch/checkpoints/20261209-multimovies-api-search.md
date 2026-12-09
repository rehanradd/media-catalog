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

## Fix: browse 304 flake — art-handle re-mint moves the ETag (2026-12-09)

Backend CI 48204413129 failed on exactly 1 test out of 195:
`V2CachingTests.test_if_none_match_answers_304_with_validators_and_no_body`
(`test_api_v2.py:4032`), `200 != 304` on `/api/v2/browse`. The previous
run on this branch (48202524755) was green.

### Root cause (proven firsthand, NOT the poster change)

The correcting commit `ab5cfe78` changed docstrings only in
`fast_fetch.py` — it cannot move a validator. The real cause is
pre-existing on main: a browse body is time-varying. Every item's
`poster.src` is an art handle minted by `redact.mint_token`, which
embeds `expires_at = int(time.time() + 86400)` at second granularity,
so a body rebuilt a second later carries different bytes for the same
artwork. `_send_ok_layer2` hashed the exact body bytes for the weak
ETag, so a conditional GET straddling a second boundary answered 200
with a full page. Reproduced locally (200 != 304 once, then 3 passes),
and proven with two GETs 1.5 s apart: bodies differed ONLY in
`poster.src` tokens (5 items). `send_detail` never shows this — it
memoizes (body, etag) per (db, path, seed, rev) — but `send_layer2`
(browse/search/suggest) rebuilds every time. The feed route already
solved the identical problem with a stable seed
(`feed_playlist_seed`); browse follows the same principle.

### Fix

`Fast_Fetch/api_v2.py`: `_send_ok_layer2` now hashes the body through
`_etag_body()`, which blanks art-handle tokens
(`/api/v1/art?id=<token>` → `/api/v1/art?id=`) before the sha1. The
validator is weak (`W/"..."`, byte-equivalence not promised), so this
is correct: the token's target id is already in the body as the work
id, and only the expiry instant is noise. The revision vector still
moves the validator whenever the catalog moves, and any semantic body
change (order, rating, availability, page) still changes the hash.
No token semantics changed anywhere else (stream/download handle
expiry stays exact); no test was weakened or deleted.

### Regression test

`Fast_Fetch/test_api_v2.py`: new
`V2CachingTests.test_browse_etag_survives_art_handle_remint` — first
GET, then a second GET with `redact.mint_token` patched to mint 2 s
later, asserting 304 + same ETag + empty body (same pattern as the
existing feed test). Verified it FAILS on the pre-fix `api_v2.py`
and PASSES with the fix.

### Tests

- `python3 -S Fast_Fetch/test_api_v2.py`: 196 tests OK (195 + 1 new).
- `python3 -S Fast_Fetch/test_multimovies_import.py`: 21 OK.
- `python3 -S Fast_Fetch/test_docs_invariants.py`: OK.
