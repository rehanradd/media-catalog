# MultiMovies /api/history_art + /api/comments.php clients (checkup §11 item 9, 2026-12-09)

Branch `fix/multimovies-api-history-comments`, from main `dbc8a899`.
Read-only clients. Item 9 VERIFIED by the double-verify — no
corrections.

## What was built

- `fast_fetch.fetch_multimovies_history_art(items)` — POST
  `/api/history_art` JSON `{"items": [{titleId, season, episode}]}`
  (max 12 sent; items without a usable `titleId` skipped; empty
  input makes no call). Returns `{"items": [{titleId, backdrop}]}`
  with the w780 TMDb art URL (None when the title has none). A
  non-200, bad JSON or transport failure answers the empty shape.
  POST-only, verified live: a GET answers 405.
- `fast_fetch.fetch_multimovies_comments(title_id, limit=12,
  offset=0)` — GET `/api/comments.php?title_id=<id>&limit=<n>&
  offset=<n>`. Returns `{"enabled", "comments", "total",
  "csrf_token", "moderation"}`; comment dicts pass through as the
  API returns them (the verified live sample had zero comments, so
  no comment shape is assumed). Failures answer the empty shape.
  READ-ONLY by design: the POST comment endpoint exists, but this
  client never submits comments.
- Shared helpers `_multimovies_api_base()` (registry live base,
  m1 fallback — never the garden base, which 403s /api/*) and
  `_multimovies_json_request()` (POST/GET JSON, HTTP errors returned
  not raised, test seam `_request`). NOTE for the merge
  coordinator: these helpers are duplicated on
  fix/multimovies-api-search (item 4) and
  fix/multimovies-api-discover (item 5) — keep one copy at merge.

## Live proofs (2026-12-09, Mumbai VM)

- `fetch_multimovies_history_art([{"titleId": 780, "season": 1,
  "episode": 1}])` → `{"items": [{"titleId": 780, "backdrop":
  "https://image.tmdb.org/t/p/w780/enNubozHn9pXi0ycTVYUWfpHZm.jpg"}]}`.
- GET `/api/history_art` → 405 (POST-only confirmed).
- `fetch_multimovies_comments(177571, limit=12, offset=0)` →
  `{enabled: true, comments: [], total: 0, moderation: true}` with a
  fresh `csrf_token` per call; same shape at offset 12.

## Code

- `Fast_Fetch/fast_fetch.py`: `fetch_multimovies_history_art()`,
  `fetch_multimovies_comments()`, `_multimovies_api_base()`,
  `_multimovies_json_request()`, `MULTIMOVIES_API_BASE_FALLBACK`.
- `Fast_Fetch/test_multimovies_import.py`:
  `MultiMoviesHistoryCommentsTests` (7 new tests, mocked HTTP,
  offline): history_art POST shape + 12-cap + titleId skipping +
  empty-input no-call + failure empties (0/405/500); comments GET
  envelope + query params + empty live shape + failure empty.

## Tests

- `python3 -S Fast_Fetch/test_multimovies_import.py`: 21 tests OK
  (14 before + 7 new).
- `python3 -S Fast_Fetch/test_docs_invariants.py`: OK (after the
  count claim update below).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated (+1 new session note).
- CONTINUITY.md was at 11,506 bytes (under the 12,000 budget), so no
  rotation was needed for this branch.
