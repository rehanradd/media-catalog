# Phase C — gokuhd harvest prep (2026-12-10)

Lane: Phase C harvester (H1), gokuhd only. Branch `fix/phaseC-gokuhd`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full probe log: `~/workspace/phaseC-h1/` (probe_enum/census/dryrun +
followup/followup3/followup4 + reproof-out.txt).

## What the dry run proved (Frankfurt, 2026-12-10 01:23–01:40 UTC)

- WP-JSON 403 (confirms the flaky route — sitemap index is the correct
  enumeration route): 414 locs, 413 DETAIL match (1 dropped = homepage).
  Sync queues 413. Full crawl: 413 pages, 408 posts (129 movies, 279
  series), 838 releases, 40,390 sources, 5 failed rows, 0 parked, 533 s.
  ~99 sources/post. Sources by service: fastdl.beer 11,117; vcloud.my
  11,315; filebee.xyz 9,478; new26.gdtot.dad 4,511; dgdrive.pro 1,690;
  nexdrive 2,279. All 6 hosts present.
- Releases with size: 0/838. With IMDb: 0. With synopsis: 0. The post
  content DOES carry size text (`720p x264 [120MB/E]`) but it is
  per-episode while releases are season-wide, so no faithful single
  release size is stored — reported, not fixed.
- The 5 failures are all multi-season compilation posts (Ranma S1-3,
  Reincarnated Aristocrat S01-03, Mushoku Tensei S1-3, Hanaori-san,
  Trapped in a Dating Sim S1-2) — HTTP 200, "post carries no nexdrive
  bridge or known-host link". All 5 carried ONLY nexdrive.fit hrefs.
- Full-crawl adult census: 4 titles carry the site's `[18+]` marker and
  NONE is flagged by ADULT_RE (all "Uncensored" anime). 1 mainstream
  over-flag (`Days With My Stepsister` — `step`+`sister` tokens) — a
  pre-existing rule behaviour, reported only, not changed here.
- Held now (Mumbai, mode=ro): 0 posts. Everything the harvest queues is new.

## Code changes in this branch

1. `NEXDRIVE_RE` now matches `nexdrive.fit` as well as `nexdrive.beer` —
   the newer multi-season posts rotated to `.fit` (verified 10 Dec: all 5
   no-links failures carried 16/16/4/6 fit hrefs, 0 beer). The `.fit`
   hub 302s to the same genxfm path on `.beer`, so the existing hub
   parse works unchanged once the regex admits `.fit`.
2. Known-host matching is now by host-family label, not exact host —
   the live `.fit` hub links filebee.live ×5, filebee.top ×1, filebee.xyz
   ×4, so an exact-host list missed ~60% of filebee links. The service
   stored is still the full host.

## Live re-proof of the fixes (Frankfurt, fixed importer)

- Ranma S1-3 (was a no-links failure): 2 releases, 316 sources —
  nexdrive 16, fastdl.beer 72, filebee.xyz 60, filebee.top 2,
  filebee.live 10, vcloud.my 72, one.vegadrive.app 20, new27.gdtot.dad
  34, dgdrive.site 26, new28.gdtot.dad 4. Family matching also caught
  host variants the old list never named (dgdrive.site, new27/new28
  gdtot).

## Projected harvest (with this branch)

- Queued: 413 posts. Expected parsable ~413 (98.8% dry-run rate, 5
  failures fixed); expected new posts ~413 (held 0). Expected releases
  ~840 (2.03/post). Expected sources ~40,500+ (the 5 recovered posts
  add ~500; family matching adds the filebee.live/.top links the old
  code dropped on `.fit` hubs).

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage for the `[18+]` marker.** 4 titles carry it and
  ADULT_RE flags 0/4. Before these rows merge, verify that merge-time
  flag derivation (`is_adult_title()` / `audit_adult_flags.py`) catches
  the marker, or 4 adult-marked titles enter the catalog unflagged.
  Do not merge this branch's harvest until that check is done.
- nexdrive TLD rotation (.beer ↔ .fit): re-verify at harvest which TLD
  the newest posts use; a third TLD would need the same one-line regex
  addition.
- Sizes are not stored (per-episode `[120MB/E]` text only); IMDb ids and
  synopses are not published on gokuhd posts (0/408) — metadata stays
  thin unless an outside source enriches it at merge time.

## Tests

- `test_gokuhd_import.py`: 11 tests, all OK (3 new: `.fit` nexdrive
  links + filebee TLD variants + fetch with a `.fit` bridge).
- Neighbours OK: `test_ci_manifest.py` 10 OK, `test_docs_invariants.py` 22 OK.
