# fastxmp4 resolver — mp4moviez domain rotation (trace §4 / lane-H §2)

**Date:** 2026-12-09 · **Branch:** `fix/fastxmp4-resolver` · **Status:** built, tested, pushed; awaiting parent merge.

## What was already there

`Fast_Fetch/importers/unwrap_mp4moviez.py` (2026-11-23) already implements
the fastxmp4 resolve: stored `dl.php?id=<n>&q=<q>&title=<slug>` → 301 →
302 → `dlN.fastxmp4.com/download/<n>/…--<q>p-[Orgmovies].mp4?e=..&st=..`
→ 200 video/mp4, one-byte read, `is_temporary = 1`. It is wired into
`fast_fetch.py`'s resolve dispatch (the `mp4moviez` branch) and covered by
`Fast_Fetch/importers/test_unwrap_mp4moviez.py`. No new resolver module was
needed — the gap was the host allowlist.

## The bug: the allowlist rejected every stored row

`DL_HOSTS` accepted only `.computer` / `mp4moviez11.com`. The trace
(lane-H §2) proves the stored host for all 53,096 rows is
`www.mp4moviez.deal` and the live host is now `www.mp4moviez11.mobi`
(`.deal` 301s to `.mobi`), with `mp4moviez11.org` as a known mirror — so
`parse_dl_url` returned `None` for every stored URL and the dispatch
branch answered `[]` for the whole site. The old test suite even pinned
the wrong behaviour (`test_wrong_host_path_and_garbage_rejected` asserted
`.deal` is rejected).

## Fix

- `DL_HOSTS` now accepts `.deal`, `mp4moviez11.mobi`, `mp4moviez11.org`
  (+ `www.` variants) alongside the 2026-11-23 hosts. Rotation is still
  handled by following the 301, never by rewriting the stored URL.
- Docstring updated: the 2026-12-09 re-proof chain (`.deal` → `.mobi` →
  `dl2.fastxmp4.com`) recorded next to the 2026-11-23 chain.
- Tests: `.deal` rejection flipped to acceptance
  (`test_stored_deal_host_accepted`), new
  `test_live_mobi_host_and_org_mirror_accepted`. 13 tests, all green
  (`python3 -S Fast_Fetch/importers/test_unwrap_mp4moviez.py`).
- No 1080p route built: `links4mad` is DNS-dead (trace §1.1.3, lane-H
  B2) — the resolver covers q=240/360/480/720 only, as the trace says.

## Live re-proof (VM, read-only, 2026-12-09 ~04:50 PKT)

- `curl -L https://www.mp4moviez.deal/dl.php?id=60944&q=480…` →
  `200 https://dl2.fastxmp4.com/download/60944/Marshals-(2026)-Season-2-(Episode-2)-Hindi-Dubbed-TV-Series--480p-[Orgmovies].mp4?st=…&e=1796859840`
  (fresh short-lived `st`/`e`, re-mint per play as documented).
- Trace's Range evidence stands: 480p 132,889,794 B, 720p 535,058,426 B,
  both Range 206 video/mp4.

## Docs / counts

- Session file: this file. Count claim updated 348→349 / 345→346 dated.
- `CONTINUITY.md` rotation: the three oldest pointer lines (2026-12-06
  Phase 0 gates, 2026-12-06 Verified-only download prepare, 2026-12-05
  oldest rotation pointers) rotated out verbatim into the existing shared
  file `checkpoints/20261209-continuity-rotation-oldest-pointers.md` (no
  second rotation file created); index stays under the 12,000-byte budget.
- `python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.
