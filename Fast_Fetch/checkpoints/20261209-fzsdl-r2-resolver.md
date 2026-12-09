# fzsdl.xyz -> R2 + fffast -> Google Drive resolvers — filmyzilla (trace §7 / lane-F §1.3)

**Date:** 2026-12-09 · **Branch:** `fix/fzsdl-r2-resolver` · **Status:** built, tested, pushed; awaiting parent merge.

## What was built

New standalone resolver module `Fast_Fetch/importers/unwrap_fzsdl.py`
+ offline tests `Fast_Fetch/importers/test_unwrap_fzsdl.py` (14 tests).
It resolves a filmyzilla (mfilmyzilla template) fzsdl cloud link — or a
post URL carrying them — to direct media via the cloud page's TWO
headless routes:

- **Route A — Cloud Direct (R2):** cloud page → anchor labelled
  "Cloud Direct" → `https://pub-<id>.r2.dev/<path>/<file>.mkv?expired=…&userid=…&vaid=…`
  (public Cloudflare R2, Range 206 video/x-matroska).
- **Route B — Direct Download (fffast → Google Drive):** cloud page →
  anchor labelled "Direct Download (10Gbps)" →
  `fffast.filesdl.in/zdownload.php?id=…&token=…` —301→
  `video-downloads.googleusercontent.com/…` (Google Drive direct file;
  the 301 IS the file; the target ignores Range and answers 200
  video/mkv, probe reads one byte).
- **Post URL:** an mfilmyzilla post URL resolves via its cloud anchors
  (`<div class="dlink dl">`, label `Download 440Mb {480p-HEVC}`) — one
  row per anchor, the faster of its two routes, capped at 8 anchors.
  A post with no fzsdl anchors is [].

A cloud URL returns both rows, fastest first (like the pagalmovies
twin routes). Rows are in the `unwrap_mobilejsr` shape (route A
`service: fzsdl`, route B `service: gdrive`, `is_temporary = 1`). Any
failure (dead cloud id, dead mirror, non-Google landing on the fffast
hop, non-media final, network error) returns `[]` — never a cloud-page
URL dressed up as media.

## Rules baked in (each measured, not assumed)

1. **No final host is hardcoded.** The R2 pub host comes from the cloud
   page's own "Cloud Direct" href, live, per file — the current host
   (pub-35244532857443728bcd0ba8811fde5e.r2.dev) rotates. The
   googleusercontent host comes from the fffast 301. Mirrors are matched
   on the anchor's own label text, never on URL shape (a shape match
   would pin yesterday's R2 host).
2. The R2 URL carries `?expired=` — re-mint per play; both rows are
   `is_temporary = 1`.
3. The other six cloud mirrors are skipped on purpose: HubCloud/GDFlix
   already have project resolvers, Drivenext is a gated file page, the
   rest were not traced to a file.

## NOT built (explicitly out of scope)

The filmyzilla95 `/verified/` route (trace §1.1.7, lane-F §1.2): plain
curl now 403s on the `/dl/` hop, so it needs a JS-rendered fetch — a
browser, not this headless resolver. The task order says do not build
it; noted here so nobody re-adds it as a "missing" route.

## Live re-proof (VM, read-only, 2026-12-09 ~06:35 PKT)

- `fzsdl.xyz/cloud/7OMzuVp1qE` → 200 (11,578 B); page carries both
  mirror hrefs (R2 + fffast) and the HubCloud decoy (ignored).
- Cloud Direct R2 URL (from the live href) → Range `0-1023` → **206
  video/x-matroska, bytes 0-1023/463874399** — exactly the trace figure.
- fffast zdownload URL (from the live href) → **301 →
  `video-downloads.googleusercontent.com/…`**; Range probe on the
  target → **200 video/mkv, content-length 463874399** (same file).
- mfilmyzilla post `…/how-to-rob-a-bank-2026-hindi-english-dual-audio-hollywood-movie-hd-esub.html`
  → 200, 4 cloud anchors (7OMzuVp1qE 480p-HEVC, taIE1tHa1a 720p-HEVC,
  oX7npRnJc4 720p-HD, 4FzoMezWmT 1080p-HD) with matching labels.

## Tests

`python3 -S Fast_Fetch/importers/test_unwrap_fzsdl.py` — **14 tests OK**.
Canned chains on a loopback `ThreadingHTTPServer`, no live network:
cloud URL resolves both routes fastest first; R2 row proven to come
from the cloud page's href (canned href points at loopback); fffast
row lands on Google Drive; fffast URL direct; bare R2 URL needs an
r2.dev host (loopback refused); post URL resolves one row per quality
with the {tag} in the source name; post without anchors → []; dead
site → []; garbage → []. One real bug caught by the tests and fixed in
the module: the host-shape fall-through in `parse_fzsdl_url` (a host in
two sets returned None instead of trying the next shape) — the same
bug the mfdl tests had caught an hour earlier, plus an fffast host set
that had no module-level constant for the test double to join.
`python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.

## Not done here (follow-up, for the parent)

The module is standalone, like `unwrap_mp4moviez.py` was before its
2026-11-23 wiring: nothing in `fast_fetch.py`'s resolve dispatch or in
`importers/host_resolvers.py`'s `RESOLVER_BY_SERVICE` calls it yet.
Wiring it into the dispatch is a separate integration step; the
resolver itself is complete and proven. Same follow-up already noted
for the pmfiles and mfdl branches.

## Docs / counts

- Session file: this file. Count claim updated 348→349 / 345→346 dated.
- `CONTINUITY.md` rotation: the three oldest pointer lines (2026-12-06
  Phase 0 gates, 2026-12-06 Verified-only download prepare, 2026-12-05
  oldest rotation pointers) rotated out verbatim into the existing shared
  file `checkpoints/20261209-continuity-rotation-oldest-pointers.md` (no
  second rotation file created); index stays under the 12,000-byte budget.
- `python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.
