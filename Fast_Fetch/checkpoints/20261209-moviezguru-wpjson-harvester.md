# 2026-12-09 — moviezguru WP-JSON harvester: discovery + bridge in one call (robots re-check Q7)

**Branch:** `fix/moviezguru-wpjson-harvester` — **Base:** main `6496fba5`.

**Source:** robots re-check `~/workspace/robots-recheck-20261209.md` §2 F5 / §4 Q7,
lane-B §2. Live evidence re-probed from the VM this session (read-only curl):
`GET /wp-json/wp/v2/posts?per_page=1` → 200, `X-WP-Total: 3,460`, newest
post 34663 (2026-12-05); 5/5 sampled posts carry mzgserver bridge links in
`content.rendered`. This corrects the earlier blanket claim that
content.rendered never holds the link — it does for this site.

**Built:**
- `Fast_Fetch/import_moviezguru.py`: `fetch_wpjson_page(client, page,
  per_page=100, search=None, slug=None)` → `(posts, x_wp_total,
  x_wp_totalpages)`, non-200 → `([], 0, 0)`; `iter_wpjson_posts(...)`
  generator across pages, stopping on an empty/non-200 page or
  `max_pages`; `harvest_bridges_from_post(post)` → one dict per release
  (`post_id, slug, title, date, bridge_url, quality, size_bytes, label`)
  via the existing `parse_moviezguru_content`; `harvest_bridges(...)`
  flattens the walk. `sync_api_catalog` gains optional `search`/`slug`
  params (appended to the `_embed=1` URL); CLI gains `--search`, `--slug`
  and `--harvest-bridges` (prints `post_id slug quality bridge_url` per
  bridge, no DB write, no unwrap). The file itself stays behind the
  mzgserver → vikingfile bridge — the harvester yields bridge links and
  hands them to that resolver (fix/mzgserver-bridge); it unwraps nothing.
- `Fast_Fetch/test_moviezguru.py`: new `TestMoviezguruWpjsonHarvester`
  (7 tests, fixtures modeled on live post 34663 with its real bridge
  codes `a4t0wwjvpo9VSgt` / `ig5rSjMRKDzIkvf` / `vupLz47zdGtHbcJ`):
  3 bridges with qualities + sizes from the live-shape post, no-bridge
  post → `[]`, page fetch builds the URL and reads the totals, slug
  filter + non-200, pagination across 2 pages stopping on the 400,
  end-to-end harvest offline, sync accepts search + slug (keeps
  `_embed=1`).

**Tests:** `python3 -S Fast_Fetch/test_moviezguru.py` → 16 tests OK (9
existing + 7 new). `python3 -S Fast_Fetch/test_docs_invariants.py` → 22
tests OK. CONTINUITY.md under 12,000 B, count claim 349 (346 dated)
matches the directory listing firsthand.

**Test-fix note:** the first version of the new tests had 2 errors + 2
failures — `self.LIVE_POST` inside the stub clients (no such attribute;
fixed to the class attribute) and the pagination stub matching
`"page=2" in url` against `per_page=2` (infinite page-2 loop, fixed to
parse the `page=` query param). All green after the fix; the earlier
121 s suite time was that loop, the fixed suite runs in 0.04 s.

**Not done / notes:** no live harvest run (offline unit proof + live
WP-JSON shape only); the mzgserver-bridge resolver itself belongs to
fix/mzgserver-bridge and is untouched here; the parent/merge coordinator
fixes cross-branch CONTINUITY count drift at merge time.
