# Enumeration supplements: sitemap / llms.txt / RSS parsers (2026-12-09)

Branch `fix/enumeration-supplements`, from main `dbc8a899`. Robots
re-check item Q14 (P2), evidence §2 F13 + §1 tables. Pure parsers —
no fetching, no staging, no DB writes; every parser fails closed
(unparsable/empty input → []) and is namespace-tolerant.

## What shipped

New module `Fast_Fetch/importers/import_enumeration.py`:

- `parse_sitemap_index` — child-sitemap `<loc>`s out of a
  `<sitemapindex>`. 10xflix `/m/wp-sitemap.xml` (index of 10 post
  sitemaps + page/category/tag/users) and bolly4u `/sitemap.xml`
  (google-sitemap-generator index; `post-sitemap.xml`,
  `post-sitemap2.xml` …).
- `parse_sitemap_urls` — post `<loc>`s out of a `<urlset>` (the
  child sitemaps above, and the ssrmovies `sitemap_index.xml`
  children). An index document passed by mistake returns [].
- `parse_llms_txt` — `[{title, url}]` from an llms.txt: markdown
  links (`- [title](url)`, ssrmovies AIOSEO post list) and bare
  URLs (`- New arrivals: https://dramadog.app/new`, dramadog
  browse structure). Template placeholders (`/drama/<slug>`) are
  skipped, duplicates collapse.
- `parse_rss_items` — `[{title, url, guid, pub_date}]` from RSS 2.0
  (hdhed `/rss.xml`, DLE, 10 `<item turbo="true">` items).
- Entry-point constants record the live quirks: bolly4u's index is
  `sitemap.xml`, NOT `sitemap_index.xml` (404 HTML page);
  ssrmovies' `sitemap.xml` serves homepage HTML — use
  `sitemap_index.xml`; `/recommended/` is a dead 404 (stale robots
  entry). Tiny CLI (`sitemap-index | sitemap-urls | llms | rss`)
  for one-off checks.

## Verification against the real live captures (offline, no network)

Parsers run over the re-check's raw capture files:

- 10xflix index → 14 entries (10 post sitemaps + page/category/
  tag/users) — matches the report.
- bolly4u index → 40 `<loc>` — matches the report exactly.
- ssrmovies llms.txt → 80 entries — matches the report's "80
  counted".
- dramadog llms.txt → 34 browse links (the `<slug>` placeholder
  line skipped).
- hdhed RSS → 10 items — matches the report.

## Tests

17 new tests in `Fast_Fetch/importers/test_enumeration_import.py`
(fixtures are small excerpts shaped on the live captures): index
lists for both sites + dedup + fail-closed; child-sitemap URLs +
index-rejection; both llms.txt shapes + dedup + placeholder skip;
RSS items + link-less skip + fail-closed; entry-point constants
(the two quirks above) + https. Full suite: **17 tests OK**.
Registered as a real CI step in `.github/workflows/backend-ci.yml`
(alphabetical spot, after `test_dramacool_import.py`).

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated: +1 new session note.
- No CONTINUITY rotation on this branch: main's rotation already
  covers the oldest pointers and the index stays under budget
  (~11,620 bytes after the pointer line).
