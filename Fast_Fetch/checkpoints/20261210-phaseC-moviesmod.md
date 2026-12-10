# 2026-12-10 — Phase C moviesmod harvester fixes (H2-REDO)

**Branch:** `fix/phaseC-moviesmod` — **Base:** main `c618b3ae`.

**Source:** Phase C lane H2 enumeration + route proof
(`~/workspace/scraper-fix-backfill/phaseC-h2-20261210.md` §§1–6): moviesmod
21,816 queued posts (0 already held in the live catalog), route proof
22/30 modpro bridges, sitemap current (newest posts Dec 2026). Projected
harvest ~52,000 releases / ~640,000 sources without the series fix,
~65,000 / ~800,000 with it.

**Built (`Fast_Fetch/importers/import_moviesmod.py`):**
- DETAIL_RE accepts any single-segment slug (was `download-` only): the
  full-sitemap census showed the old pattern dropped 48 real posts —
  typo prefixes (`dowload-`/`downlaod-`/`dowanload-`/`ownload-`/`wnload-`/
  `downloadthe-`/`mdownload-`/`2gbdownload-`/`hda-download-`), no-prefix
  slugs (`cobweb-2023-…`, `belgravia-…`, `dont-lets-go-…`), and 2x
  `18-download-`. `__trashed-`, the homepage and multi-segment paths
  (`/tags/…`) stay dropped. Live sync now queues 21,862 (21,865 locs −
  homepage − 2 trashed), +46 vs the old pattern.
- Series posts use `episodes.modpro.blog` hubs, not `links.modpro.blog`
  (4,433 of 21,816 queued posts, 20.3%, yielded 0 releases before):
  new `episodes_links()` + `episodes_hub_links()` follow both hub kinds
  — one "Episode Links" hub + one "Batch/Zip File" hub per quality. An
  episode hub lists one thenaukriadda link per episode ("Episode N",
  each a distinct sid) plus "All Episodes Batch"; a batch hub adds
  "Fast Server 1/2 (G-Drive)" thenaukriadda buttons; the "our comment
  section" link is the modpro hub's own sid and is skipped. `build_record`
  emits one release per episode plus one batch release per hub (batch
  size falls back to the title sizes — the hub label reads `720p 10bit
  [300MB]`, which TITLE_SIZE_RE does not match). Hub shape proven live
  from Frankfurt on the Diagnosis S1 post (4 hubs) before coding.
- `_hub_get()`: hub fetches retry a 429 twice (5 s / 15 s backoff,
  Retry-After wins when present, capped at 120 s). Measured in the
  dry-run sample: at 4 workers / 0.4 s delay the modpro hubs 429'd 117
  of 138 fetches, thinning releases to the bridge alone and zeroing
  series posts; the limit clears within seconds once the burst stops.
  After the fix the sample banks 28.6 sources/post with 5/385 releases
  still 429'd. No Retry-After header is sent on the 429s (measured).
- `_pace_hub()`: a second measurement (40 hub fetches at 1/s, crawl
  stopped) shows the bucket holds ~6 requests per ~10 s window (first
  429 on #6, Retry-After 1–10 s) — the 8-worker crawl bursts 24 hub
  requests in ~1 s, so it 429s constantly and crawls at ~4 posts/min
  (~90 h for the full 21,862). Hub attempts are now paced globally
  (lock + last-attempt timestamp, min 1.7 s between attempts across all
  threads, ~0.6 hub req/s, just under the bucket refill), keeping the
  429 retry as a safety net. Expected rate ~12 posts/min (~30 h ETA
  for the full crawl from Frankfurt's single egress IP; a second egress
  would be needed to beat it — parent decision, not taken here).
- Adult flag unchanged: no rule touched. Sample title-level count: 0/49
  `is_18_plus=1` (full-crawl count owed from the full dry run).

**Tests:** `python3 -S Fast_Fetch/importers/test_moviesmod_import.py` →
28 tests OK (16 existing + 12 new: wide-sitemap census, typo/`18-`
slug_from, episodes kinds/qualities, hub parsing incl. the skipped
comment link, series build_record, full fetch_record chain for a series
post, hub-429 retry incl. Retry-After, hub pacing).
`python3 -S Fast_Fetch/test_docs_invariants.py` → 22 tests OK.

**Dry-run (Frankfurt, scratch DB `/home/ubuntu/moviesmod-dryrun.db`,
branch code, no live/merged DB writes):** sync queues 21,862;
`--limit 50 --workers 4 --delay 0.4` → 49 posts (41 movies, 8 series),
385 releases (7.86/post), 1,401 sources (28.6/post, 3.64/release),
232 episode releases + 33 batch releases (fix 2 live), 1 retryable
(`dowload-my-wife-is-a-gangster-2`, a 2003 DVDRip with no quality token
anywhere — bridge kept, release skipped by design, no fabricated
quality). Services: thenaukriadda 641, modpro 385, urlflix file links
~280 across 20+ hosts, gdrivepro 48 (dead). Full crawl
(`--workers 8 --delay 0.4`) first ran unpaced, stopped at 116 posts
(1 parked: the no-quality DVDRip above, after 3 attempts), and was
restarted detached with the pacer (PID 280910 on Frankfurt, log
`/home/ubuntu/moviesmod-fullcrawl2.log`); final counts owed from it —
ETA ~30 h at the measured hub rate, so the full-crawl numbers will land
after this lane. Sample-based full-crawl projection: ~65,000 releases
(7.86/post is series-inflated; movies-only ~3.3/post) / ~625,000
sources at 28.6/post.

**Not done / notes:** thenaukriadda final hop stays unverified
(browser/JS — known, stored as an unverified bridge, no invented final
URL); gdrivepro stays `dead`; merge-time adult-flag derivation over the
full dry-run output still owed before any harvest merge; no
CONTINUITY.md log entry on this lane (parent owns the merge-time
recount — only the tested session-file count claim was bumped 450→451).
