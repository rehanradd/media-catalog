# Phase C — desiserials harvest prep (2026-12-10)

Lane: Phase C harvester, desiserials only. Branch `fix/phaseC-desiserials`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-H3-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 01:25–01:45 UTC)

- Enumeration live: WP-JSON `X-WP-Total: 4755` (was 4,727 on 9 Dec — daily
  episode posts), 48 pages (47 x 100 + 55). Full sync queued **4,755
  episodes**. Queue spans 2026-06-01 → 2026-12-09 (the site keeps ~6 months).
- Crawl 100 (alphabetical order — the importer's `PENDING_SELECT` orders by
  `loc`, not by date): **97 episodes OK, 3 failed, 0 declined; 134 sources**
  (1.38/episode). Services in the sample: vkspeed 54, vkprime 50, upbolt 30.
  2 series rows for the 97 episodes (daily episodes of the same serials).
- **The 3 failures are all one cause: `vkspeed7.com`.** Anupama 11th June
  2026 Full Episode 2038, Aarti Anjali Awasthi 2nd + 3rd June 2026 Full
  Episode 332 return HTTP 200 with exactly one iframe —
  `//vkspeed7.com/embed-<id>.html` — which the allow-list rejected (it
  required the bare stem `vkspeed.com`). Those episodes carry ONLY that
  iframe (no vkprime), so without the fix they are total losses, not
  partial ones.
- Host rotation, measured on a stratified 60-page sample (newest 20, middle
  20, oldest 20) plus a 50-page quartile probe:
  - Dec 2026: upbolt + vkspeed.com (10 upbolt, 1 vkspeed in the newest 10)
  - Oct 2026: upbolt + vkspeed.com (10 + 10)
  - Sep 2026: vkspeed.com + vkprime.com (10 + 10)
  - Jul 2026: **vkspeed7.com** + vkprime.com (10 + 10)
  - Jun 2026: **vkspeed7.com** + vkprime.com (10 + 7; 3 pages vkspeed7-only)
  The mirror switched from vkspeed7 to vkspeed.com between late July and
  early September 2026. Estimated vkspeed7 cohort: the Jun 1 – ~mid-Aug
  posts, roughly 1,500–1,900 of the 4,755 episodes; ~30% of that cohort is
  vkspeed7-only (fails entirely pre-fix), the rest loses 1 of its 2 sources.
- Player set varies per episode as documented (upbolt AND vkspeed AND
  vkprime when present; the B2 three-player regression tests still hold).
  The upbolt m3u8 itself remains resolver-side, not this importer's job.

## Code changes in this branch

1. `PLAYER_HOST_RE`: `vkspeed` → `vkspeed\d*`, `vkprime` → `vkprime\d*` —
   the site rotates numbered mirrors; the bare stem silently dropped a
   whole cohort.
2. `ALLOWED_SOURCE_HOST_RE`: same numbered-stem allowance.
3. `service_for_host()`: numbered mirrors normalize to their stem
   (`vkspeed7.com` → `vkspeed`, not a fourth service splitting the counts).
4. Docstring: counts 4,755 (X-WP-Total re-measured 2026-12-10), queue span,
   vkspeed7 note.

**Tests (local, HATCH):** `test_desiserials_import.py` **65 tests OK** (was
61, +4: numbered-mirror capture + service, both-mirrors survive, service
normalization, allow-list accepts numbered mirrors / refuses a lookalike
subdomain). Neighbours OK: `test_docs_invariants.py` (22 tests — required
the CONTINUITY.md session-file bump 450 → 451 for this checkpoint).

## Post-fix verification (Frankfurt, fixed module, live pages)

- All 3 failed episodes now parse, 1 vkspeed source each (their only
  player): Anupama 11th June 2026, Aarti Anjali Awasthi 2nd + 3rd June 2026.
- Quartile spot check: Vashikaranam 2nd June 2026 → vkspeed
  (`embed-jddw8ohwf0tt`); Kaun Banega Crorepati 18 10th Dec 2026 →
  upbolt (`emb-8rcp3ittr9qs`).

## Projected harvest (with this branch)

- Queued: 4,755 episodes. Held now (Mumbai, mode=ro): **30 posts / 182
  releases — all category pages, ZERO episode posts**. This is a fresh
  enumeration, not a refresh: **all 4,755 episode posts are new**.
- Expected parsable ~4,740 (99.7% post-fix; only transport/empty pages
  fail). Releases = parsable count (1 per episode).
- Sources: quartile-measured ~1.76 iframes/page → ~8,300 sources
  (vkspeed + vkprime + upbolt; the pre-fix crawl rate 1.38/episode is the
  floor — it was measured before the vkspeed7 recovery). Range 6,600–8,400;
  re-count at harvest time from the staging DB.

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage: nothing to catch.** 0 `(18+)` / `(18＋)` markers
  and 0 adult-word titles in all 4,755 titles; `MATURE_TOKEN_RE` flags 0
  and merge-time `is_adult_title()` flags 0. The mp4moviez full-width trap
  does not reproduce here (Indian daily serials carry no adult markers).
  No flag rule was changed.
- Harvest run itself is NOT done — dry-run-only by task order. The real run
  is `sync` (queue 4,755) + `crawl` (staging DB `desiserials.db`) +
  `export_staging` + merge, on Frankfurt, with the Phase C §3 hard stops.
  Note for the harvest: `PENDING_SELECT` orders by `loc` (alphabetical),
  not by date — the crawl will work through titles A→Z, not newest-first.

## What was NOT done

- No live DB writes, no API/panel restarts, no merges, no `/opt/radd-stream`
  contact, no Frankfurt checker contact, no JAV work. No resolver files
  touched. No upbolt m3u8 extraction (resolver-side, unchanged).
- No adult-flag rule changed.
