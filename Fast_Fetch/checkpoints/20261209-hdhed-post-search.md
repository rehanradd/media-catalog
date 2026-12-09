# hdhed POST search client (2026-12-09)

Branch `fix/hdhed-post-search`, from main `6496fba5`. Robots
re-check 2026-12-09 §2 F4 (Q9, P1): hdtvb's real site is hdhed.com
(DLE, not WordPress) — hdri.pro serves no robots/sitemap at any
standard path (homepage fallback), while hdhed.com has the real
robots.txt, a 5,909-URL sitemap, a working POST search, and RSS.

## Live proof (re-probed from the Mumbai VM this session)

- `POST /index.php` with `do=search&subaction=search&story=avengers`
  → **200, 166,988 B, 51 mentions of the query** — byte-identical
  size to the report's capture.
- The parser run against the fresh live capture returns exactly the
  **14 real result links** the report gives (movies + per-episode
  posts, 2012–2026). First parse attempt returned 18: the page's 4
  static pages (disclaimer, how-to-download, join-our-group,
  request-a-movie) also carry title text — they joined
  `STATIC_PAGES` (with rules/dmca/statistics) and the count is now
  exactly 14.
- GET form without `subaction=search` returns the shell with no
  results (confirmed in the lane-B4 capture) — the POST + subaction
  are the call shape.

## What shipped

New `Fast_Fetch/importers/import_hdhed.py` (search client only —
stages nothing, writes no database):

- `search_url()` — `POST /index.php` on canonical `https://hdhed.com`
  (`ALIAS_BASE_URL` records hdri.pro as the alias, never the base).
- `build_search_body(query)` — `do=search&subaction=search&story=<q>`,
  URL-encoded.
- `parse_search_results(html, base_url)` — `[{url, title, slug}]`
  from the figcaption anchors (the figure's poster anchor has no
  text and is skipped); static pages + off-site links dropped;
  duplicates collapse; relative hrefs join against the base.
- `search_hdhed(query, base_url, post, limit=50)` — fails closed on
  blank query / non-200 / empty body.
- Tiny CLI: `search <query> [--base-url ...] [--limit N]` prints JSON.

## Tests

11 new tests in `Fast_Fetch/importers/test_hdhed_import.py`
(fixture shaped on the live capture: thumb cards, empty figure
anchors, one per-episode post, one duplicate card, static + off-site
links): call shape, body encoding, figcaption extraction, empty
anchor skip + dedupe, static/off-site drop, relative join, POST
shape + limit, fail-closed. Full suite: **11 tests OK**. The module
is registered as a real CI step in `backend-ci.yml` (after
`importers/test_filmywap_import.py`).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated on rebase onto main
  `dbc8a899` (harpalgeo merged): +1 new session note.
- Rebase note: the CONTINUITY rotation conflict resolved by keeping
  main's rotation (harpalgeo had already rotated out the same three
  oldest pointer lines); no second rotation on this branch — the
  index stays under budget at 11,6xx bytes.
