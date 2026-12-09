# pmfiles + VidCloud/md2stream resolvers — pagalmovies (trace §5 / lane-H §3)

**Date:** 2026-12-09 · **Branch:** `fix/pmfiles-vidcloud-resolvers` · **Status:** built, tested, pushed; awaiting parent merge.

## What was built

New standalone resolver module `Fast_Fetch/importers/unwrap_pagalmovies.py`
(447 lines) + offline tests `Fast_Fetch/importers/test_unwrap_pagalmovies.py`
(320 lines, 12 tests). It resolves a stored pagalmovies `/file/`, `/server/`
or `/download/` URL to direct media via the site's TWO live routes, kept
both, ranked by measured resolve speed:

- **Route A — pmfiles:** post → `/file/<id>/<slug>.mp4.html` → `/server/<id>/<slug>.html`
  → `GET /download/<id>` **with `Referer` = server page + session cookies**
  → 302 → `flash.pmfiles.vip/files/<id>/<filename>.mp4` → Range 206 video/mp4.
  Without an on-site Referer the endpoint 302s back to the homepage — the
  resolver returns `[]` on that bounce, never the homepage URL.
- **Route B — VidCloud/md2stream:** `/download/<id>/vidcloud` → 302 →
  `one.vidcloud.casa/s/<code>` → "Watch Online" (`/d/<code>/watch_online`)
  → `__vega_bridge/link/<token>` → `w1.md2stream.site/online.php?file=…`
  → `nf/index.php?videoUrl=<R2 URL>` — the `videoUrl` param IS the file
  (public Cloudflare R2, Range 206 video/mp4).

Both routes return rows in the `unwrap_mobilejsr` shape
(`service`, `resource_id`, `source_url`, `final_url`, `is_temporary = 1`);
`unwrap_pagalmovies()` returns both rows, fastest first. Any failure (dead
id, homepage bounce, non-media final, network error) returns `[]` — never a
bridge URL dressed up as media.

## Rules baked in (each measured, not assumed)

1. **No final host is hardcoded.** The pmfiles host comes from the
   `/download/` Location header, the VidCloud host from the `/vidcloud`
   Location, the md2stream host from the bridge redirect, and the R2 pub
   host from the `videoUrl` param — every one rotates (the R2 pub host
   differs per file).
2. The signed/minted URL is a result of this call, never stored durably:
   both rows are `is_temporary = 1`; resolve at play time.
3. The two routes serve slightly different encodes of the same title
   (188,636,572 B vs 188,638,239 B for file 22351) — both are kept.

## Live re-proof (VM, read-only, 2026-12-09 ~06:10 PKT)

- `/file/22351/…` 200, `/server/22351/…` 200 (cookie jar seeded).
- `/download/22351` with no Referer → 302 to the homepage (gate confirmed);
  with `Referer: <server page>` → **302 → `flash.pmfiles.vip/files/22351/Cylender%20BTS%202026%20MoodX%20Original%20Hindi%20Short%20Film%20480p%20HDRip.mp4`**.
- Range `0-1023` on that pmfiles URL → **206 video/mp4, bytes 0-1023/188636572** — exactly the trace figure.
- `/download/22351/vidcloud` with Referer → **302 → `one.vidcloud.casa/s/tC2gKD3o`**, page 200.
  The bridge → md2stream → R2 tail was NOT re-driven live by hand in this
  session (it needs the page-parse step, which curl -L cannot do); it is
  covered end-to-end by the offline canned chain, and the trace verified
  the R2 final Range 206 video/mp4, 188,638,239 B, earlier today.

## Tests

`python3 -S Fast_Fetch/importers/test_unwrap_pagalmovies.py` — **12 tests OK**
(1.1 s). Canned chains on a loopback `ThreadingHTTPServer`, no live network:
both routes from a `/file/` URL, both from a bare `/download/<id>` URL
(resolver fetches `/server/<id>/` itself for the Referer), VidCloud from a
`/download/<id>/vidcloud` URL, dead-site → `[]`, garbage input → `[]`,
no-Referer homepage bounce proven + never returned, R2 host proven to come
from the `videoUrl` param (canned videoUrl points at loopback and the
resolver still returns it).
`python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.

## Not done here (follow-up, for the parent)

The module is standalone, like `unwrap_mp4moviez.py` was before its
2026-11-23 wiring: nothing in `fast_fetch.py`'s resolve dispatch or in
`importers/host_resolvers.py`'s `RESOLVER_BY_SERVICE` calls it yet. Wiring
it into the dispatch (modelled on the `mp4moviez` branch) is a separate
integration step; the resolver itself is complete and proven.

## Docs / counts

- Session file: this file. Count claim updated 348→349 / 345→346 dated.
- `CONTINUITY.md` rotation: the three oldest pointer lines (2026-12-06
  Phase 0 gates, 2026-12-06 Verified-only download prepare, 2026-12-05
  oldest rotation pointers) rotated out verbatim into the existing shared
  file `checkpoints/20261209-continuity-rotation-oldest-pointers.md` (no
  second rotation file created); index stays under the 12,000-byte budget.
- `python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.
