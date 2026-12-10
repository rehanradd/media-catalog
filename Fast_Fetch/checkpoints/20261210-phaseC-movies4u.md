# Phase C — movies4u harvest prep (2026-12-10)

Lane: Phase C harvester (H1), movies4u only. Branch `fix/phaseC-movies4u`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full probe log: `~/workspace/phaseC-h1/` (probe_enum/census/dryrun +
followup/followup2/followup3/followup4/followup5 + reproof-out.txt).

## What the dry run proved (Frankfurt, 2026-12-10 01:23–01:40 UTC)

- WP-JSON live: `X-WP-Total: 10,999` (registry said 10,993, +6). Sitemap
  11,000 locs, 10,989 DETAIL match. Sync queues 10,989 with the old code.
- Random 200-post sample crawl: 198 OK (165 movies, 33 series), 2 no-links,
  658 releases / 658 sources (3.32/post), 38 s. All sources service=mdrive
  (bridge only); ziobox sources = 0; releases with size = 0/658; IMDb 3/198;
  synopsis 198/198. Releases/post up to 18.
- The 2 no-links failures are genuinely linkless episode-added posts
  (Tracker S03E07-added, Creep Tapes S02E04-added — HTTP 200, no mdrive
  bridge in content). Not a code gap.
- Full-title census (10,999 titles): 19 carry the site's `[18+]` marker
  and NONE is flagged by ADULT_RE (it has no 18+ token). 157 titles carry
  `UnCut` — correctly NOT flagged per the repo adult law. ADULT_RE also
  over-flags mainstream titles (`xXx` franchise, Hardcore Henry) — a
  pre-existing rule behaviour, reported only, not changed here.
- Held now (Mumbai, mode=ro): 0 posts. Everything the harvest queues is new.

## Code changes in this branch

1. `DETAIL_RE` slug charset now allows `%XX` octets — the old charset
   dropped 5 real posts with percent-encoded slugs (2 Hindi-dubbed Chinese
   dramas, 1 `%c2%bd` = ½ char, 2 Hindi-dubbed UNRATED English movies).
   First-char class still excludes `_`, so the 5 `__trashed-*` posts stay
   dropped. `rest_url()` uses `quote(slug, safe="%")` so encoded slugs
   pass through verbatim (without it `%` → `%25` and WP-JSON answers
   rest-empty). Sync queues with fix: 10,994 (10,999 − 5 trashed).
2. `hub_host_links()` — the mdrive hub ROTATED back to direct host links
   (verified 10 Dec, 5 live hubs: mdisk/85376, 85379, 112011, 112016, 43698):
   vcloud.my, filebee.live, fastdl.beer, hubcloud.mov, gdflix.vip,
   one.vegadrive.app; 1–3 links per host family per hub; ZERO ziobox on
   every sampled hub (9 Dec it was ziobox-only — the hub flips shapes).
   Matching is by host-family label, not exact host, so TLD/subdomain
   rotation (filebee.live/.top/.xyz, one.vegadrive.app) does not miss
   links. Host links are stored as sources on the release alongside the
   mdrive bridge; ziobox is still captured when present. `MDRIVE_NOTE`
   records both corrections.
3. `size_bytes` is now stored: the batch size sits in the post text before
   the bridge anchor (`720p WEB-DL x264 [3.6GB]`); the last size in the
   500-char window is the bridge's. Was hardcoded `None`.

## Live re-proof of the fixes (Frankfurt, fixed importer)

- Post behind hub 85376 (23:23 S1): 2 releases, 6 sources (was 2, bridge
  only) — mdrive 2, vcloud.my 2, filebee.live 2; sizes 3.6 GB / 7.5 GB.
- Post behind hub 112016 (12-12-12 S01E1-2): 2 releases, 26 sources
  (was 2) — mdrive 2 + 24 host links across 6 families; sizes 450 MB.
- The 3 percent-encoded sample posts parse with the fix (Always Home,
  You Are My Secret, The First 9½ Weeks — 1 release / 1 source each).

## Projected harvest (with this branch)

- Queued: 10,994 posts. Expected parsable ~10,884 (99% sample rate);
  expected new posts ~10,884 (held 0). Expected releases ~36,100
  (3.32/post). Expected sources: ≥36,100 bridge-only, realistically
  ~3–5× that with hub hosts (2 live hubs measured 2 and 12 host links
  per release — the harvest re-run measures the true rate).
  Expected no-links failures ~110 (1% linkless episode-added posts).

## Merge-time verification owed (NOT fixed here)

- **Adult-flag coverage for the `[18+]` marker.** 19 titles carry it and
  ADULT_RE flags 0/19. Before these rows merge, verify that merge-time
  flag derivation (`is_adult_title()` / `audit_adult_flags.py`) catches
  the marker, or 19 adult-marked titles enter the catalog unflagged.
  Do not merge this branch's harvest until that check is done.
- Hub shape flips (ziobox-only 9 Dec → direct-host 10 Dec). The harvest
  re-run must confirm which shape is live that day; both are captured,
  but a third shape would silently store bridge-only sources.
- Host links (filebee/vcloud/fastdl/…) may carry per-link expiry; the
  link checker ranks them at harvest time — no expiry rule is claimed
  here.

## Tests

- `test_movies4u_import.py`: 18 tests, all OK (5 new: hub direct-host
  extraction + filebee TLD variants + size-from-context + build record
  with host links + fetch with direct-host hub).
- Neighbours OK: `test_ci_manifest.py` 10 OK, `test_docs_invariants.py` 22 OK.
