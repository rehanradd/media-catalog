# Phase C filmyhit — endpoint numeric-id fix + dry-run (2026-12-10)

Branch `fix/phaseC-filmyhit-endpoint-ids`, base main `c618b3ae`. Two
commits: the endpoint fix, then the CONTINUITY count bump below. Final tip
+ CI run: see the Phase C report
(`~/workspace/scraper-fix-backfill/phaseC-filmyhit-20261210.md`).

## Fix (probed live from Frankfurt, 2026-12-10)

B1 stored the gated endpoints with the `/d/` path segments verbatim
(`movie=movie-3943&file=file-6417`), but the site takes the NUMERIC ids
only: the prefixed form 404s (`#EXTM3U # unavailable`), the numeric form
(`movie=3943&file=6417&server=26516`) returns a real 39,629 B VOD playlist.
`endpoint_sources()` now strips the `movie-`/`file-` prefixes
(`_endpoint_id()`); the `start-download.php` POST-route note uses the same
numeric form. 1 new test (real href shape) + annotate-test assertions;
35 tests green locally (was 34). Workflow comment count 32 → 35.

## Media backend (re-checked 2026-12-10, Frankfurt)

Still 502: `.ts` segments 0/1, `watch-stream.php` (numeric), one
`watch-hls-segment.php` shape. Playlist regenerates 200. `download.php`
301 → `/d/` page, `start-download.php` GET 405 — both as B1 recorded.
No playback built on it. Metadata + links only.

## Dry-run (Frankfurt scratch DB `/tmp/fh-dryrun.db`, deleted after)

- Sitemap live: 22,547 locs = 18,282 detail + 2,416 `?page=` + 1,824
  `/cat/` + 25 static/genre. Newest lastmod 2026-11-03 (sitemap lags).
- Sync queued 18,282 detail URLs. Bounded crawl (limit 50, 4 workers):
  50 pages → 50 posts, 67 releases, 268 sources, 0 failed, 0 parked,
  0 bridge errors, 10 s. 1 server per release; sources split evenly
  across the 4 services (67 each). 0 prefixed-form URLs stored.
- Sample metadata: synopsis 50/50, cast 49/50, genres 49/50, poster
  50/50, year 50/50, duration 45/50, imdb_id 42/50, 18+ 0/50.
  Quality NULL on 44/67 releases (66%); size on 67/67.
- Held (Mumbai, mode=ro): 935 posts, 1,190 releases, 5,047 sources
  (5,039 filmyhit-server; zero gated-endpoint sources), imdb on 364/935.
  All 935 held URLs are in the sitemap; 0 held outside it.
- Expected full harvest: 17,347 new posts, ~23,245 new releases,
  ~92,980 new sources; upsert on 935 held posts adds ~3,570 gated
  endpoint sources + imdb fill (~420 posts). Full crawl ≈ 1 h at the
  measured 5 posts/s. Full report:
  `~/workspace/scraper-fix-backfill/phaseC-filmyhit-20261210.md`.
