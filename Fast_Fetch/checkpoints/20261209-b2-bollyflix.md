# 2026-12-09 — B2 bollyflix importer fix (scraper-fix Phase B, rank 4)

Branch `fix/b2-bollyflix` from main `dbc8a899`. Backend CI on the exact tip
(run id in the lane report).

## What was wrong

The bollyflix importer in `import_wp_family.py` was WordPress-shaped for a
site that no longer is: its base `thebollyflix.gen.in` and the registry base
`thebollyflix.io.in` are both Cloudflare-403 dead, and the post pages link
only to `/download/<slug>`, which the importer never followed — so ZERO
bfdl bridge links were captured (the site's only download route), and the
catalog holds 0 bollyflix posts.

## What changed

- Base re-pointed to the live base `bollyflix3.asia` (Next.js, not WP):
  `SITES["bollyflix"]` drops the WP-JSON `rest` route; the registry entry
  follows (`active_base_url` → bollyflix3.asia, `api_type` nextjs_listing,
  `status` live, rotation history extended).
- Enumeration is now homepage pagination: new `_seed_listing_pages`
  walks `/?page=N` collecting `/movie/` links and stops after two
  consecutive pages add nothing new (no count up front; measured live
  2026-12-09 from Frankfurt: home 200, WP-JSON 404, sitemap 404,
  `/?page=151` exists).
- `parse_page` now keeps the `/download/<slug>` bridge (relative href,
  no quality label — the generic anchor pass drops it) as a download
  source; `crawl` resolves each bridge via new
  `_follow_bollyflix_downloads`, which captures EVERY
  `bfdl.link/download/<slug>?v=N` link on the download page (`?v=0` and
  `?v=1` when both are published; the count varies per post). A bridge
  whose download page fails keeps its bridge source; the post is not
  failed for it.

## Tests

6 new tests in `test_import_wp_family.py` (`BollyflixTests`): config is
Next.js (no `rest`), listing pages collect `/movie/` links across pages,
`parse_page` keeps the `/download/` bridge, the follow captures both
`?v=0` and `?v=1` bfdl links, a failing download page keeps the bridge,
`sync_catalog` seeds from listing pages. Full suite 61 OK (was 55).
Updated `test_resolved_config_moves_bollyflix_to_io_in` to the new base.

## What it does NOT capture

Per-quality sizes live on the `/download/` page, not the post — not
parsed yet (Phase C can add them). The bfdl URL itself is a bridge to a
6 h signed direct file; the file URL is minted at play time by the
bfdl resolver, not stored here. No live DB writes, no restarts, no merges
in this lane.
