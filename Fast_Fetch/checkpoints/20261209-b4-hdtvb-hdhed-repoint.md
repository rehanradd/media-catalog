# HDTVB re-point to hdhed.com (B4, rank 9)

**Date:** 2026-12-09 · **Branch:** `fix/b4-hdtvb-hdhed-repoint` · **Base:** main `dbc8a899`
**Status:** built, tested, pushed; awaiting parent merge.

## What was broken

`import_hdtvb.py` pointed at `hdri.pro`, which serves no sitemap at any
standard path — the importer yielded ~0 and the live harvest was dead.
The real site is **`hdhed.com`** (DLE, not WordPress), verified live from
Frankfurt this round: `/sitemap.xml` 200, 1,018,207 B, exactly **5,909
`<loc>` entries**; `/robots.txt` 200 with DLE fingerprints (`/engine/go.php`,
`/?do=*`, `/go/*`); POST search 200 with real result links; `/rss.xml` 200,
valid RSS 2.0 with 10 `<item turbo="true">` entries.

## What shipped

- `DEFAULT_BASE_URL` `hdri.pro` → **`https://hdhed.com`**; registry `hdtvb`
  `active_base_url` → hdhed.com (mirrors keep hdri.pro first in line),
  rotation history closed for hdri.pro (2026-12-01 → 2026-12-09) and opened
  for hdhed.com.
- **DLE POST search**: `HDTVBClient.post_text()` + `search_hdhed()` —
  `POST /index.php` with `do=search&subaction=search&story=<q>`; fails
  closed on blank query / non-200 / empty body. `parse_hdhed_search_results`
  reads the `<figcaption><a><p>Title</p></a></figcaption>` cards (the
  figure's poster anchor has no text and is skipped by shape), dedupes,
  drops the static pages (disclaimer / how-to-download / join-our-group /
  request-a-movie / rules / dmca / statistics). CLI: `--sync-search QUERY`.
- **RSS**: `parse_hdhed_rss` reads `<item turbo="true">` (a bare `<item>`
  regex misses every entry) with `<link>` + `<pubDate>`. CLI: `--sync-rss`.
- **Shared queue**: `_store_discovered_urls` — sitemap, search and RSS all
  upsert into `sitemap_cache` the same way (`sync_sitemap_to_db` refactored
  onto it, behaviour unchanged).
- **Plain l.php route**: `resolve_hubcdn_direct` now follows the first
  UNLABELLED plain `/l.php` link (its 302 Location is the real file — the
  trace proved every button shares one l.php URL and the host is picked
  server-side by token) and records `direct_lphp`; `go_route` / `tg_route`
  links are kept as gateways, never dropped. Label-matched mirrors are
  never followed (their host is named). Pure splitter
  `extract_hubcdn_lphp_links` for the offline tests; the extractor emits
  `direct_lphp` / `plain_lphp` / `go_route` / `tg_route` sources alongside
  the existing R2 + mirror sources.

## NOT built (explicitly out of scope)

The standalone search client on the sibling branch
`fix/hdhed-post-search` (`Fast_Fetch/importers/import_hdhed.py`, Backend
CI run 48212440334 success on tip 9efc3ab0) is NOT imported here — it is
unmerged, so this branch vendors its own small search client instead of
depending on it. The merger may fold the two together; the parsers agree
on the figcaption shape and the static-page set.

## Live re-proof (Frankfurt, read-only, 2026-12-09 ~07:44 PKT)

- `POST /index.php` `story=toy` → **200, 178,979 B, 22 figcaption
  results** (Toy Story 1–5, Sattam En Kaiyil, Chainsaw Man, …), all real
  post links — the parser returns all 22 from the live capture.
- `GET /rss.xml` → **200, 6,230 B, 10 items** (How to Rob a Bank, Sahan,
  In a Holidaze, …) with `<pubDate>` — the parser returns all 10.
- `GET /sitemap.xml` → **200, exactly 5,909 `<loc>`** (re-verified this
  round; the blocked lane's count stands).
- HATCH egress to hdhed.com returns HTTP 0 (connection error) for
  sitemap, search and RSS alike — the live end-to-end sync run must happen
  on Frankfurt (or the VM), not from HATCH. Offline suite is green; the
  Frankfurt `--sync-sitemap/--sync-search/--sync-rss` run is owed after
  the push and is recorded in the lane file, not claimed here.

## Tests

`python3 -S Fast_Fetch/test_hdtvb_import.py` — **21 tests OK** (was 15):
`test_default_base_url_is_hdhed` (renamed from `_is_hdri`), plus 6 new
in `HdhedSearchRssTests`: search parse (dedupes + drops the static
Disclaimer card), search fail-closed, RSS turbo-item parse, l.php route
split, DLE POST body shape + fail-closed, and a stubbed-client
sync-search + sync-rss queue into a temp staging DB (4 rows, all
scraped=0). `test_docs_invariants.py`: **22 tests OK**.

## Backend CI — first run FAILED, fixed, re-dispatched

- Run **48216591172** on tip `7ceabadf`: **failure**. The offline-suites job
  failed with exactly 2 failures, both in `test_domain_resolver.py` (103
  tests), both pinning the OLD base: `HdtvbRemap20261130Tests.
  test_shipped_hdtvb_entry_points_at_hdri_pro` and `RegistryTests.
  test_shipped_registry_is_v2_with_all_33_sites` asserted
  `active_base_url == "https://hdri.pro"`. Real failure caused by this
  branch's registry change — not a flake, not a shared failure (the 07:44
  safety check's three other offline-suite failures are on other branches).
  The local run had only covered `test_hdtvb_import.py` + docs invariants,
  which is why it was missed: **a registry change must also run
  `test_domain_resolver.py` locally.**
- Fix (second commit on this branch): both pinned expectations updated to
  `https://hdhed.com`; the remap test renamed to
  `test_shipped_hdtvb_entry_points_at_hdhed_com`, hdri.pro's rotation now
  asserted CLOSED (2026-12-01 → 2026-12-09) and hdhed.com OPEN from
  2026-12-09. Local after the fix: `test_domain_resolver.py` **103 OK**,
  `test_hdtvb_import.py` **21 OK**, `test_docs_invariants.py` **22 OK**.
- Re-dispatched after the fix: run **48219297970** on tip `1a6b878c`:
  **success**. Branch done.

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated: +1 new session note.
- No CONTINUITY rotation: the index is 11,506 B / 91 lines, under the
  12,000 B / 120-line ceilings.
