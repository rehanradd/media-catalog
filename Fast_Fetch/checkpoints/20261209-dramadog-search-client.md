# Dramadog /search as CF-free search/enumeration (2026-12-09)

Branch `fix/dramadog-search-client`, from main `6496fba5`. Robots
re-check 2026-12-09 §2 F7 (Q3, P1): `GET /search?q=<term>` passes
Cloudflare with a plain browser-UA curl, while `/api/eps` needs a
CF-passing fetcher — so title search + enumeration work without
Obscura.

## Live proof (re-probed from the Mumbai VM this session)

- `/search?q=test` → **200, 19,569 B**, title `"test" — Search |
  DramaDog`, 12 unique `/drama/<slug>` links (report said 10 — same
  order of magnitude, top ~10 per query).
- Result shape (live): `<a href="/drama/<slug>">` holding a poster
  `<div>` and `<h3 class="card-title">Title</h3>`.
- Pagination untested — noted here and in the code; the client caps
  at `limit` (default 10) and does not assume a next page exists.

## What shipped

`Fast_Fetch/importers/import_dramadog.py` (addition only):

- `parse_search_results(html, base_url)` — `[{slug, title, url}]`
  from a search page: the card title from the `<h3>`, falling back
  to stripped anchor text, then to the slug; duplicates collapse in
  first-seen order; non-drama links ignored.
- `search_dramas(query, base_url, fetch, limit=10)` — builds
  `/search?q=<urlencoded query>`, fetches with the plain browser UA,
  parses, caps at `limit`. Fails closed: blank query, non-200, or
  empty body returns `[]`.

## Tests

7 new tests in `TestSearchClient`
(`Fast_Fetch/importers/test_dramadog_import.py`): slug/title/URL
extraction from a fixture shaped on the live page; dedupe +
non-drama links ignored; title fallback to slug; empty HTML;
encoded query URL (`dna test` → `q=dna+test`) + limit; fail-closed
on 404/empty/403 and blank queries. Full suite: **37 tests OK**
(was 30).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated on rebase onto main
  `dbc8a899` (harpalgeo merged): +1 new session note.
- Rebase note: the CONTINUITY rotation conflict resolved by keeping
  main's rotation (harpalgeo had already rotated out the same three
  oldest pointer lines); no second rotation on this branch — the
  index stays under budget at 11,6xx bytes.

## CI fix (2026-12-09, after Backend CI failure on this tip)

- Run 48213806746 (dispatch 02:31Z): 1 failure in test_api_v2.py —
  test_merged_ladder_promotes_an_unfailed_copy_over_a_cache_failed_winner:
  backup_handles vs dead_handles differed by 2 handles each side.
  ROOT CAUSE: the test compared raw v2 expiring tokens minted at two
  different moments — mint_token embeds the expiry second, so mintings
  straddling a second boundary differ. A time-boundary flake in the
  test, not a product bug (the ladder demotion itself is correct).
  Evidence: re-run 48215927275 on the same tip PASSED; local single +
  full suite (195 tests) pass.
- Fix (test-only): compare the link ids the handles address
  (redact.parse_token) instead of the raw tokens. No product code changed.
- Local after fix: test_api_v2.py 195 OK, test_docs_invariants.py OK.
