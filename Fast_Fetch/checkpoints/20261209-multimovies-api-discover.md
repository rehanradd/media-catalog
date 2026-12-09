# MultiMovies /api/discover client (checkup §11 item 5, 2026-12-09)

Branch `fix/multimovies-api-discover`, from main `6496fba5`. Builds the
`/api/discover` client (homepage/trending feed with `views`; POST
`{mode, history}` for the personalized feed / suggestions / surprise).
Own code from the checkup's technique description — no copied code, no
hardcoded clearance or keys, no rotating hosts.

## What was already there vs the gap

`fast_fetch.fetch_multimovies_discover` already did a bare GET, but it
was broken live and incomplete:

- It used `DOMAINS["multimovies"]` = `multimovies.garden`, which 403s
  `/api/*` (re-probed live 2026-12-09: garden → 403,
  `m1.multimovies.bar` → 200). The client now resolves the origin via
  the registry's verified active base (`_multimovies_api_base()` →
  `https://m1.multimovies.bar`), falling back to that m1 host.
- GET-only: no POST, no modes, no history signals. New
  `discover_multimovies(mode, history)` POSTs JSON `{mode, history}` for
  `suggestions` / `surprise` and for a feed with history; a bare feed
  with no history stays a GET, exactly like the homepage. History items
  are cleaned to the site's shape
  (`{titleId, type, updatedAt, time, duration, progressKnown}`) and
  capped at 24.
- The envelope was dropped: the new client returns the full
  `{items, sections, reason, personalized, signal_count}` plus
  `rotating_feed` and `surprise_pick`. Items now carry `kind` and
  `audio` too, and posters/backdrops pass through the glued-URL fix.
- Surprise answers with a singular `{"item": {...}}`, not `items` —
  found on the fresh live probe (the checkup's §1 table lists only the
  `items` shape) and handled here as its own shape (`items: [item]`
  with `surprise_pick: True`). The double-verify confirmed the same
  shape fresh (pick: Lucifer, tv, 2016).
- The feed ROTATES across calls, but it is NOT fully non-deterministic:
  back-to-back GETs can return byte-identical JSON (2 of 3 in the
  double-verify, ~1 s apart — likely a short server-side cache). The
  client never caches locally, and the return flags
  `rotating_feed: True` so no caller treats one response as the
  canonical feed. DOUBLE-VERIFY CORRECTION (2026-12-09): the original
  "3 calls → 3 different sets" claim was wrong; the flag was renamed
  from `non_deterministic` to `rotating_feed` and the docstring now
  states the repeat behaviour.

Also added the shared `_multimovies_json_request()` POST helper (status,
body, content-type; HTTP errors returned, not raised; `_request` test
seam) plus `_fix_multimovies_poster()` for the sibling API clients to
reuse. NOTE (merge coordinator): the sibling branch
`fix/multimovies-api-search` adds this same helper block before
`search_multimovies` — dedupe to one copy at merge time.

## Live proofs (2026-12-09, Mumbai VM, new client code in /tmp)

- GET feed → 18 items, reason "Made for you", personalized False,
  signal_count 0 — exactly the checkup's empty-history shape; first item
  The Conjuring: Last Rites (Movie, views 157,007).
- Second GET feed → 18 items again (fresh fetch, no cache).
- POST surprise → `surprise_pick: True`, 1 item ("O'Romeo").
- POST suggestions with one history item (titleId 780) → 8 items,
  reason "Ideas for your next watch". DOUBLE-VERIFY CORRECTION: the
  checkup's "18–20 items" for suggestions was wrong — 8 is the live
  count, confirmed fresh by the double-verify too.
- `fetch_multimovies_discover()` wrapper → 18 rows.

## Code

- `Fast_Fetch/fast_fetch.py`: `MULTIMOVIES_API_BASE_FALLBACK`,
  `_multimovies_api_base()`, `_multimovies_json_request()`,
  `_fix_multimovies_poster()`, `MULTIMOVIES_DISCOVER_MODES`,
  `MULTIMOVIES_DISCOVER_MAX_HISTORY`,
  `_clean_multimovies_history_item()`,
  `_clean_multimovies_discover_item()`, `discover_multimovies()` (new),
  `fetch_multimovies_discover()` (rewritten as a back-compat wrapper
  returning the items list).
- `Fast_Fetch/test_multimovies_import.py`: `MultiMoviesDiscoverApiTests`
  (7 new tests, mocked HTTP, offline): bare feed is a GET with the full
  envelope, suggestions POSTs mode + cleaned history, history capped at
  24, surprise singular item normalized, unknown mode raises before any
  call, non-200/bad JSON → empty items, wrapper returns the items list
  with kind/audio.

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
