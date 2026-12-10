# Phase C — moviezwap harvest prep (2026-12-10)

Lane: Phase C harvester, moviezwap only. Branch `fix/phaseC-moviezwap`,
from main `c618b3ae`. DRY-RUN ONLY — no DB writes, no restarts, no merges.
Full report: `~/workspace/scraper-fix-backfill/phaseC-moviezwap-20261210.md`.

## What the dry run proved (Frankfurt, 2026-12-10 06:23–06:40 UTC)

- Sitemap `/sitemap.xml` live: 500 locs, 352 detail posts
  (`/movie/<slug>.html`) — was 369 on 2026-12-09; the sitemap shrank by 17.
  No non-ASCII locs (0/352).
- Chain works end to end (the only direct-file host in this batch):
  post -> `/dwload.php?file=<id>` (200 HTML, carries a
  `/download.php?file=<id>` link) -> `/download.php?file=<id>` (200 HTML,
  carries the direct `.mp4` on `<sub>.moviezzwaphd.xyz`, e.g. `10g3`, with
  signed query params `e` + `st`). Param NAMES only are recorded here; the
  signed values are never stored or printed. The importer stores only the
  dwload pattern (file id + quality) — resolution happens at play time.
- Random 56-post stratified sample: 55 OK, 1 no-links (1.8%);
  134 releases / 134 sources (2.44/post). Languages: Telugu 32, Tamil 21,
  English 1 — Tamil + Telugu coverage as briefed.
- Held now (Mumbai live catalog, `mode=ro`): 0 posts — moviezwap was never
  harvested, so all 352 queued posts are new.

## Code changes in this branch

1. Metadata block parsed: `Genre :` / `Audio :` / `Quality :` / `Starring :` /
   `Runtime :` / `Desc/Plot :` / `Format :` -> genres / languages /
   cast_names / duration / synopsis (the importer previously dropped all of
   it). Live-verified: 1134 (2024) yields cast Krishna Madupu, Phani Sharma,
   Gangadhar Reddy; genres Crime, Thriller; runtime 1hr 43min; synopsis from
   Desc/Plot.
2. Season spelling `SE01 Eps (01 to 08)` (17/352 posts) parsed to season 1,
   episode 1 (first of the range) + `media_type="series"`.

## Merge-time verification owed (NOT fixed here)

- Signed-URL expiry: the `.mp4` mint carries `e` + `st` params; the expiry
  window was NOT measured (no full download was run — the values are never
  printed). The play-time resolver must re-mint per play and must never
  bank the signed URL; measure the `e` window when the resolver is built.
- The 1 no-links sample post (1.8%) is unrecovered via this route; re-check
  at harvest time whether it is an emptied post or a parser gap.
- Sitemap churn: 369 -> 352 detail posts in one day. Re-count at harvest
  time; posts that left the sitemap are not enumerated by this route.

## Projected harvest (with this branch)

- Queued: 352 posts, all new. Expected parsable ~346 (98.2% sample rate);
  expected releases/sources ~844 each (one dwload source per release).
  No signed URL is stored anywhere in these numbers.

## Tests

- `test_moviezwap_import.py`: 8 tests, all OK (6 + 2 new: metadata block;
  SE01 episode-range series title).
- Live-verified on Frankfurt: 1134 metadata exact; Dead End Job SE01 ->
  series, S01E01, cast Lee Jae-wook / Go Min-si / Kim Min-ha.
