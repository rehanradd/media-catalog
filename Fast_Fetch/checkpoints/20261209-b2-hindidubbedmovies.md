# B2 hindidubbedmovies — 2026-12-09

Phase B lane B2, branch `fix/b2-hindidubbedmovies`. The importer banked
only the trembed iframe itself; the player it embeds was never followed,
so 1,963 movies + 221 series sat at 0 playable sources in the catalog.

## What changed

- `_hdm_follow_trembed` follows each `?trembed=` iframe one hop to the
  inner player iframe it embeds (vidsrcme.su on the Maidaan sample — the
  inner player varies per title, so whatever the trembed page embeds is
  captured, nothing hardcoded). Trailers and ad hosts are dropped.
- Series chain: a series page links `/season/<slug>-N/` pages, each links
  `/episode/.../` pages, each episode page carries its own trembed chain
  (capped at 10 seasons / 200 episodes). Episode numbers come from the
  episode URL slug.
- `_attach_hdm_players` adds each followed player as an iframe source: a
  movie player joins the release that already holds the trembed iframe
  (bridge kept beside the player); an episode player gets its own
  release so its episode number is kept. Deduped across the whole post —
  a rescued post followed by the crawl attach cannot double-bank.
- `crawl()` runs the follow after `parse_page` for this site only, and
  rescues a series page that `parse_page` declines (no server-rendered
  source) by building the post from the page metadata + followed players
  (`_hdm_post_from_players`). A failed hop is skipped, never fatal.
- `crawl()` gained an injectable `fetcher` (page fetch + follow), used by
  the tests; production passes none and uses `http_get`.

## Tests

`test_import_wp_family.py`: 62 OK (was 55 on this base). New: trembed
follow returns the inner player, series chain yields per-episode
players, dead hop skipped, movie player joins the trembed release,
episode players get their own releases, crawl follows trembed for a
movie (3 sources incl. vidsrc), crawl rescues a series page (2 releases,
2 sources, 0 not-indexable). `test_docs_invariants.py`: 22 OK.

## Not captured

- The inner player is stored unverified (no probe in this importer).
- A series page whose season/episode links are rendered by script rather
  than server HTML is not followed (only server-rendered links are).
- Episode pages were not fetched live during implementation (Frankfurt
  probe covered the movie hop only); the chain shape follows the audit's
  measured links and the code is defensive per hop.
