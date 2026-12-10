# Phase C — kuttymovies harvest prep (2026-12-10)

Lane: Phase C harvester (H1), kuttymovies only. Branch `fix/phaseC-kuttymovies`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full probe log: `~/workspace/phaseC-h1/` (probe_enum/census/dryrun +
followup3/followup4/unlock-diag + reproof-out.txt).

## What the dry run proved (Frankfurt, 2026-12-10 01:23–01:40 UTC)

- WP-JSON live: `X-WP-Total: 1,827` (registry said 1,808, +19). Sitemaps
  1,001 + 827 = 1,828 locs, 1,827 DETAIL match (1 dropped = homepage).
  Sync queues 1,827.
- Random 200-post sample crawl: 200/200 pages, 200 posts (105 movies,
  95 series), 576 releases, 576 sources, 0 failed, 306 s. 2.88
  releases/post. All sources service=linkshub (1 bridge per release).
  Releases with size: 576/576 (real sizes, e.g. 1,073,741,824 = 1 GB).
  With IMDb: 0. With synopsis: 94/200.
- **The linkshub unlock returned 0 servers on all 200 sampled bridges
  during the crawl** — every release raw_meta says `bridge_gate:
  "followed headlessly: url.php -> continue.php -> no servers"`,
  `unlocked_servers: []`; 0 releases mention megaup. The cause was NOT
  the site being uncooperative: the continue.php page quotes its hrefs
  with SINGLE quotes and the importer's `ANCHOR_RE` required double
  quotes, so `_linkshub_servers_from_html` matched 0 of 13–15 anchors.
  Proved live: the importer's own `unlock_linkshub()` returned [] on 3
  bridge ids while a raw fetch of the same bridge (4bfecdf) showed 13
  server anchors; a quote-count on continue.php?id=840 showed 15
  single-quoted hrefs vs 1 double-quoted.
- Full-title census (1,827 titles): 0 adult markers; ADULT_RE hits 6
  (xXx franchise, Hardcore Henry, Sex-titled mainstream films — the same
  mainstream over-flag pattern as the other sites, reported only).
  21 `UnCut` titles correctly not flagged.
- Held now (Mumbai, mode=ro): 38 posts. Sample overlap: 2 of the 200
  sampled posts are held, 198 new — new ≈ 1,789 of 1,827.

## Code changes in this branch

1. `ANCHOR_RE` now accepts both quote styles (`href=(?P<q>["'])
   (?P<href>[^"']+)(?P=q)`) — it is used only by
   `_linkshub_servers_from_html`, so the change touches the unlock path
   and nothing else. Ad-host filtering (abscloud, araplhn, linkshub
   itself) is unchanged.

## Live re-proof of the fix (Frankfurt, fixed importer)

- `unlock_linkshub("4bfecdf")` returns **13 servers** (was 0): 12 hosts —
  clicknupload.cam, dsvplay.com, frdl.io, gofile.io, luluvdo.com,
  megaup.net, mixdrop.top, send.now, streamtape.to, vikingfile.com,
  vinovo.to, voe.sx. That is MORE than the registry's 9-server list
  (clicknupload, dsvplay, gofile, streamtape were not in it).

## Projected harvest (with this branch)

- Queued: 1,827 posts. Expected parsable ~1,827 (100% sample rate);
  expected new posts ~1,789 (held 38). Expected releases ~5,260
  (2.88/post). Expected sources: ~5,260 bridge-only, ~50,000+ with the
  unlock working (~9–13 server sources per release).

## Merge-time verification owed (NOT fixed here)

- **Re-verify the unlock at harvest.** The crawl-window failure was a
  code bug (now fixed), but the site's gate is a live third party: if
  linkshub changes its markup again, the harvest stores bridge-only
  sources and a re-run picks the servers up. A harvest that stores 0
  unlocked servers on the first 50 bridges must stop and re-check the
  markup before continuing.
- megaup direct-mkv needs a fresh-hop recheck at play time (the unlock
  returns megaup links; their freshness is the link checker's job, not
  the importer's).
- IMDb ids are not published on kuttymovies posts (0/200) and synopses
  cover only 94/200 — metadata stays thin unless enriched at merge time.

## Tests

- `test_kuttymovies_import.py`: 55 tests, all OK (2 new: continue.php
  single-quoted anchors return 10 servers with ads excluded + ANCHOR_RE
  matches both quote styles).
- Neighbours OK: `test_ci_manifest.py` 10 OK, `test_docs_invariants.py` 22 OK.
