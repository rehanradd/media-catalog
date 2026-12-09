# ModPro/LeechPro archives bridge resolver — get-everything §2B items 1–2 (2026-12-09)

Branch `fix/modpro-leechpro-archives`, from main `dbc8a899`. Builds
get-everything queue items 12 (links.modpro.blog + leechpro.blog).
Own code from the report's call shape + live page shapes — no copied
code, no hardcoded tokens, no rotating hosts.

## Live proofs (2026-12-09, Mumbai VM curl + Obscura --stealth)

- MoviesMod post "How to Rob a Bank (2026)" (from llms.txt) → 200,
  carries **4** `links.modpro.blog/archives/<id>` links (161521–
  161524, one per quality). TopMovies/MoviesLeech post "Vakeel Saab"
  → 200, carries **3** `leechpro.blog/archives/<id>` links
  (7994–7996). Same bridge family (sister sites, same theme, same
  shortener), one resolver covers both.
- Archives page 161521 → 200, 42,625 B: **3**
  `en.thenaukriadda.in/?sid=<double-base64>` links — 2 server links
  titled "✔ Fast Google Drive Links (No Login Required)" / "(No
  Need to Login)" + 1 report-broken link. All 4 archives pages on
  that post carry the same 3 links.
- 5 older MoviesMod posts (sitemap samples 5/50/200/500/900):
  every archives page carries **1 urlflix + 1 gdrivepro + 1–3
  thenaukriadda** links. urlflix shape `urlflix.xyz/gets/<code>`;
  gdrivepro shape `gdrivepro.xyz/r.php?id=<base64>` (post5 also
  `ro.php?id=`).
- Ad-network script URLs on the archives page (pubonrace,
  adsboosters, llvpn) are never anchors, so anchor-only extraction
  skips them; same-host / wp-json / feed links are excluded too.

## Code

`Fast_Fetch/fast_fetch.py` (after `unwrap_linkszilla`):
`extract_modpro_archives_urls(html)` — post page → archives URLs,
deduped in first-seen order; `extract_archives_outbound_links(html)`
— archives page → `[{url, service, title}]` for the known next-hop
families (thenaukriadda / urlflix / gdrivepro) only;
`unwrap_modpro_archives(url, _fetch=None)` — fetch + extract → one
dict per next hop (`source_name` / `service` / `resource_id` /
`source_url` / `final_url` / `is_temporary`), falling back to the
single ModPro bridge row (the linkszilla shape) on non-200, fetch
error, or no next-hop link. The next hops are returned as links,
not followed — each hop has its own resolver.

## Tests

13 new tests in `Fast_Fetch/test_modpro_archives.py` (live-shaped
fixtures with fake tokens; offline via the `_fetch` seam):
post-page extraction on both hosts + dedupe, hub/internal links
ignored, fresh-page 3× thenaukriadda with titles, old-page mixed
next hops, ad/internal skipping, unwrap returns next hops with
resource ids, non-200 / exception / empty → bridge row, leechpro
same shape. Full suite: 13 OK. Registered in
`.github/workflows/backend-ci.yml` after `test_vidmoly_unwrap.py`.

## Caveats

- The thenaukriadda and gdrivepro next hops are BLOCKED live (see
  the parent report — items 13/15): thenaukriadda's POST answers
  the jobs homepage on every variant tried, and gdrivepro.xyz is a
  parked "domain for sale" page whose first-visit JS lands in a
  lakberendezom ad loop. This resolver exposes the links; it does
  not claim they resolve.
- No importer wires this in yet: the MoviesMod/TopMovies importer
  (scraper-fix coordinator's work) calls `unwrap_modpro_archives`
  the way `extract_post_data_ssrmovies` calls
  `unwrap_linkszilla`. No `resolve_live_source` dispatch — an
  archives page expands to shorteners, not files, so press-time
  dispatch belongs to the downstream resolvers (urlflix's branch
  lands separately).
