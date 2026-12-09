# animeworld WP-JSON / llms.txt guide-only harvest — robots re-check §2 F13 (2026-12-09)

Branch `fix/animeworld-wpjson-guide`, from main `6496fba5`. Builds
robots re-check queue item Q12: the animeworld harvester for
titles/metadata only. Own code from the report's call shape — no copied
code.

## Live proofs (2026-12-09, VM curl, browser UA)

- `GET https://animeworld.live/wp-json/wp/v2/posts?per_page=1` → 200,
  `X-WP-Total: 895` (newest id 2042, 2026-12-07, guide content).
  Filtered `?categories=1,2,3,5&per_page=1` → `X-WP-Total: 550`
  (unchanged from Nov 23 — the config comment's 550 is current; only
  the unfiltered total moved 820 → 895).
- `GET https://animeworld.live/llms.txt` → 200, 232,178 B, **905
  `- [title](url)` lines: 895 in the `## Posts` section + 10 in the
  `## Pages` section** — the 895 posts match the WP-JSON total exactly.

## Code

`Fast_Fetch/importers/import_wp_family.py`: the WP-JSON enumeration
already existed (`rest` + `rest_categories=1,2,3,5`, sync_catalog) —
what was missing was the llms.txt route plus the guide-only record.
`parse_llms_txt(text)` → {"posts", "pages"} from the `## Posts` /
`## Pages` sections (`- [title](url): synopsis`, entities unescaped,
malformed lines dropped); `sync_llms(site, db_path, ...)` fetches the
configured llms URL and seeds Posts-section locs into sitemap_cache
with raw_json {"title", "synopsis", "source": "llms.txt"} (title/
metadata harvest needs no page fetch); Pages are counted, never
seeded; non-200 or unconfigured returns 0. Animeworld config gains
`"guide_only": True` + `"llms": "https://animeworld.live/llms.txt"`;
`_resolved_config` rewrites the llms URL on a base move, like rest.
New `llms` CLI command. GUIDE-ONLY is the point: no downloads exist
on this site (the crawl declines every page as no-playable-object —
proven 34/34 in Nov 23), so this seeds locs and never a download
path. Docstring count refreshed 820 → 895.

## Tests

8 new tests in `Fast_Fetch/importers/test_import_wp_family.py`
(`TestLlmsTxt` ×6 + guide-only config ×1 + resolved-config llms
rewrite ×1 — parse split + malformed dropped, sync seeds posts only
with raw_json title/synopsis, idempotent, non-200 zero, unconfigured
zero). Fixture is a short excerpt shaped from the live dump. Full
suite: 63 tests OK (55 existing + 8 new).

## Caveat

The 895/905 counts are the live totals at probe time. Backend CI on
the branch (run id in the parent report).
