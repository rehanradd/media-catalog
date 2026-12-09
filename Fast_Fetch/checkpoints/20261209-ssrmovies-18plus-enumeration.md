# ssrmovies 18+ category enumeration — robots re-check §2 F10 (2026-12-09)

Branch `fix/ssrmovies-18plus-enumeration`, from main `6496fba5`. Builds
robots re-check queue item Q5: the ssrmovies 18+ Movies category (WP id
116, 86 posts) is enumerated via `?categories=116`, scrape-only, never
publish. Own code from the report's call shape — no copied code.

## Live proofs (2026-12-09, VM curl, browser UA)

- `GET https://site6.ssrmovies.page/wp-json/wp/v2/posts?categories=116&per_page=1`
  → 200, `X-WP-Total: 86`. First post categories `[116, 7]`, link
  `.../scandalous-emanuelle-1986-unrated-dual-audio-hindi-org-720p-480p-bluray-x264-esubs/`.
- Domain move (not in the report): `new1.ssrmovies.page` and
  `site4.ssrmovies.page` both 301 to `site6.ssrmovies.page` now (the
  report probed site4; the llms.txt already used site6 alias URLs).
  urllib follows the 301, so the importer still fetches; the registry
  still names site4 as active and is left for the domain-tracking lane.
  `DEFAULT_BASE_URL` (new1) is unchanged — the canary test pins it.

## Code

`Fast_Fetch/import_ssrmovies.py`: `ADULT_CATEGORY_ID = 116` /
`ADULT_CATEGORY_NAME = "18+ Movies"`; `is_adult_category_post(rest_post)`
— True on the `categories` id list (primary) or the embedded `wp:term`
category name (fallback); `sync_api_to_db(..., categories=None)` gains
the optional `?categories=` filter; `sync_18plus_to_db()` wraps it with
116; `--sync-18plus` CLI flag. Extraction sets `is_18_plus: 1` from
category membership (`extract_post_data_ssrmovies_enhanced`) — the same
adult-gate pattern the importer already uses: the flag is set at
extraction time, `save_scraped_data` preserves a 1 (it ORs the passed
flag with `is_adult_title`), and every public surface denies flagged
rows. No publish/serve path is added for this category. The general
sync is unchanged and sends no `categories=` param.

## Tests

7 new tests in `Fast_Fetch/test_ssrmovies_import.py`
(`TestSSRMovies18PlusCategory` — category-116 post flagged, non-adult
post unflagged, helper by id + by embedded name + tag-name does not
flag, sync requests `categories=116` and stores raw_json, sync
idempotent, general sync sends no filter, worker flags the staging row
`is_18_plus=1` from raw_json without a page fetch). Full suite: 20
tests OK (13 existing + 7 new).

## Caveat

The 86-post count is the live `X-WP-Total` at probe time; the category
grows as the site posts. Backend CI on the branch (run id in the parent
report).
