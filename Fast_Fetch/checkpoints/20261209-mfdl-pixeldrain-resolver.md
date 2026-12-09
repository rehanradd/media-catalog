# mfdl.store -> Pixeldrain resolver — moviesflix (trace §6 / lane-H §4)

**Date:** 2026-12-09 · **Branch:** `fix/mfdl-pixeldrain-resolver` · **Status:** built, tested, pushed; awaiting parent merge.

## What was built

New standalone resolver module `Fast_Fetch/importers/unwrap_mfdl.py`
+ offline tests `Fast_Fetch/importers/test_unwrap_mfdl.py` (16 tests).
It resolves a stored moviesflix mfdl.store link (or a moviesflix post
URL) to a direct Pixeldrain file:

- **Download page:** `mfdl.store/download/<slug>?v=<N>` (movie variant)
  or `?ep=S01E01` (series episode) — Next.js RSC page listing quality
  buttons (`?v=0..4` → 480P / 720P / 720P HEVC / 1080P / 1080P) and, per
  variant, "PixelServer" links `/go/<base64>.<signature>`.
- **Token:** `/go/<token>` —302→ `pixeldrain.dev/u/<id>`; the token's
  base64 decodes to `<slug>:<variant>:0`, so a stored `?v=<N>` resolves
  exactly its own variant. Tokens are followed as minted, never
  constructed (only decoded to read the variant index).
- **File:** `pixeldrain.dev/api/file/<id>` — public Pixeldrain API
  pattern, no key — Range-probed for one byte.
- **Post URL:** a moviesflix post URL resolves via its mfdl anchors
  (one row per anchor, first probed variant only, capped at 12 anchors).
  **"Not added yet" posts return []**: verified live on A Talent for
  Murder 2026 (and 4 more in the trace) — the post carries the marker
  text and ZERO mfdl anchors, so the resolver returns no-link instead
  of a dead link.
- **Series:** `?ep=` links parsed per episode/range (S01E01, S01E01-09,
  S01E06, S01E10-14, …); a `?ep=` download page resolves all its
  quality variants, one row per probed variant.

Rows are in the `unwrap_mobilejsr` shape (`service: pixeldrain`,
`resource_id`: Pixeldrain id, `is_temporary = 1`). Any failure (dead
slug, dead token, non-Pixeldrain /go/ landing, non-media final,
network error) returns `[]` — never a gateway URL dressed up as media.

## Rules baked in (each measured, not assumed)

1. **No final host is hardcoded.** The Pixeldrain host comes from the
   /go/ hop's Location header (pixeldrain.dev today) and the api/file
   URL is built on that host — never rewritten to .com.
2. The uplcm pop-under and the abscloud script are skipped entirely —
   the hrefs are clean.
3. Quality labels are best-effort pairing (buttons section precedes the
   first /go/ token, in variant order); a page without readable labels
   still resolves, with quality None.

## Live re-proof (VM, read-only, 2026-12-09 ~06:25 PKT)

- `mfdl.store/download/kurukshetra-season-1-2025?v=0` → 200 (46,252 B),
  5 deduped /go/ tokens (variants 0–4), quality buttons in order.
- `/go/a3VydWtzaGV0cmEtc2Vhc29uLTEtMjAyNTowOjA.X2y3C4EQsDRi` → **302 →
  `pixeldrain.dev/u/xYeokmT3`**.
- Range `0-1023` on `pixeldrain.dev/api/file/xYeokmT3` → **206
  video/x-matroska, bytes 0-1023/501339093** — exactly the trace figure.
- Series post `moviesflix11.com/movie/kurukshetra-season-1-2025-hindi-web-dl-300mb-480p-720p-1080p`
  → 200, mfdl anchors `?ep=S01E01`, `?ep=S01E01-09`, `?ep=S01E06`,
  `?ep=S01E10-14`, `?ep=S01E10-18`, `?ep=S01E15-18`; the `?ep=S01E01`
  mfdl page carries the same 5 /go/ tokens.
- "Not added yet" post `…/movie/a-talent-for-murder-2026-english-hd-300mb-480p-720p-1080p`
  → 200, marker text present, **0 mfdl anchors**.

## Tests

`python3 -S Fast_Fetch/importers/test_unwrap_mfdl.py` — **16 tests OK**.
Canned chains on a loopback `ThreadingHTTPServer`, no live network:
?v= selects exactly its variant (quality label in source_name);
?ep= and bare download URLs resolve all 5 variants; /go/ direct;
Pixeldrain /u/ direct; Pixeldrain host proven to come from the /go/
Location (canned Location points at loopback); post URL resolves its
episode anchors (2 rows); "not added yet" post → []; dead site → [];
garbage → []. Two real bugs caught by the tests and fixed in the module:
the host-shape fall-through in `parse_mfdl_url` (a host in two sets
returned None instead of trying the next shape) and the post-anchor
regex, which pinned mfdl.store and missed same-host test doubles —
anchors are now matched generically and validated by the parser.
`python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.

## Not done here (follow-up, for the parent)

The module is standalone, like `unwrap_mp4moviez.py` was before its
2026-11-23 wiring: nothing in `fast_fetch.py`'s resolve dispatch or in
`importers/host_resolvers.py`'s `RESOLVER_BY_SERVICE` calls it yet.
Wiring it into the dispatch (modelled on the `mp4moviez` branch, or via
the host_resolvers registry) is a separate integration step; the
resolver itself is complete and proven. Same follow-up already noted
for the pmfiles branch.

## Docs / counts

- Session file: this file. Count claim updated 348→349 / 345→346 dated.
- `CONTINUITY.md` rotation: the three oldest pointer lines (2026-12-06
  Phase 0 gates, 2026-12-06 Verified-only download prepare, 2026-12-05
  oldest rotation pointers) rotated out verbatim into the existing shared
  file `checkpoints/20261209-continuity-rotation-oldest-pointers.md` (no
  second rotation file created); index stays under the 12,000-byte budget.
- `python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK.
