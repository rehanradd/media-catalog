# Joya9tv unprobed hosts — gdxfiles + multicloudlinks /view/ resolvers (get-everything §2B items 10–11 / §6B item 21, 2026-12-09)

Branch `fix/joya9tv-unprobed-hosts`, from main `dbc8a899`. Traces
one live link per host headlessly from the VM (Joya9tv Bagheera 2024
1080p view pages) and builds the resolver for each shape that traces
cleanly. Own code written from the technique descriptions — no copied
code, no hardcoded host/token.

## Live traces (2026-12-09, Oracle VM, read-only)

- Joya9tv post → `/links/<code>/` → 301 →
  `joya9links.com/view/<id>` (mirror list, 4 mirrors per page:
  gdxfiles, gdflix, filepress, multicloudlinks). Sampled 4 view
  pages (3 qualities of Bagheera + Anbil Avan 2026): **no fpgo link
  on any of them** — see fpgo below.
- **gdxfiles** (`gdxfiles.com/file/5vaqxgro6pfr`): file page 200,
  title is the file name; Direct Download hop
  `/file/r2/<id>?hash=<32 hex>` → interstitial 200 →
  `/file/r2/<id>/download?hash=<same>` → 302 to an R2 presigned URL
  (`X-Amz-Expires=86400`, 24 h) → Range bytes=0-511 **206
  video/x-matroska, EBML magic, 5,791,284,010 B total**. The GoFile /
  PixelDrain mirrors and the Watch Online link on the same page are
  other resolvers' shapes (watch is JS-driven: "Start Streaming"
  href="#") and are not followed here.
- **multicloudlinks /view/** (`new3.multicloudlinks.com/view/v956jl`):
  the transport follows the 302 to
  `/view/<hash>?c=<id>&exp=<epoch>&token=<token>` (mirror list);
  Turbo Download mirror
  `dr1.multidownload.cyou/d/<id>?exp=<epoch>&token=<token>&eid=<id>`
  → 302 (same URL + `&action=download`) → Range bytes=0-511 **206
  video/matroska, EBML magic, 5,791,284,010 B**. The Instant Download
  mirror is an interstitial HTML page (4,077 B), not a file, and is
  skipped; the other mirrors (FilePress, PixelDrain, VikingFile,
  GDbazar) are named in the verdict note when the turbo link is
  absent, for the importer to route to their own resolvers. The
  `/player.php/?v=<id>` shape is a different resolver (already in
  `fast_fetch.unwrap_multicloudlinks`) and is explicitly not routed
  here.
- **fpgo.xyz — NO separate resolver (pending, browser B-8).**
  `https://fpgo.xyz/` answers **301 to `https://rt.filepress.lat/`**:
  fpgo is a FilePress alias, not a distinct file host. No fpgo link
  appeared on any of the 4 sampled view pages, so its per-link shape
  is unproven headlessly; if its links carry the 24-hex FilePress id
  shape they already resolve through the existing filepress
  unwrapper (host-agnostic id extraction). Reported pending, not
  claimed.

## Code

`Fast_Fetch/importers/host_resolvers.py`: `SERVICE_GDXFILES`,
`SERVICE_MULTICLOUDLINKS`; `_follow_redirect_chain(fetch, url,
max_hops=5)` — the redirect-following loop generalised out of
`_bfdl_follow` (now a thin wrapper; bfdl behaviour unchanged, its
tests still green) and shared by both new resolvers; `is_gdxfiles_file`,
`unwrap_gdxfiles` (file page → r2 hop → download hop → 302 → R2
presigned → `_finish_media`; expiry via `r2_presigned_expiry`,
quality from the file name); `is_multicloudlinks_view`,
`unwrap_multicloudlinks_view` (mirror-list page → turbo mirror →
302 → file; the href's `&amp;` entities are unescaped before the
fetch or the signature breaks; expiry via `expiry_from_url` on the
turbo link's `exp`; `signed_params` `["exp", "token"]`). Both wired
into `SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`.

## Tests

20 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestGdxfilesRecognition` ×2, `TestUnwrapGdxfiles` ×8,
`TestMulticloudlinksRecognition` ×2,
`TestUnwrapMulticloudlinksView` ×8 — full chains active, page
failure shapes, missing-link unknowns, no-redirect unknowns,
verify-off stops after the redirect chain, player.php refused,
dispatch routes by shape + service). One test caught a real bug
during writing: the live file name carries " 1080p.mkv" (space),
so the quality regex now accepts a space or dash separator.
Fixtures follow the live shapes with invented tokens/hashes/
signatures and dynamic expiries. Full suite: 372 tests OK.
`test_docs_invariants.py`: 22 tests OK.

## Live re-verification of the shipped code

The branch's `host_resolvers.py` run on the VM via its own
`resolve_url`: gdxfiles file URL → status `active`, 206
video/x-matroska, 5,791,284,010 B, quality `1080p`,
`expires_in` ~88,400 s; multicloudlinks /view/ URL → status
`active`, 206 video/matroska, 5,791,284,010 B,
`expires_in` ~28,800 s, `signed_params` `["exp", "token"]`.
Backend CI on the branch (run id in the parent report).

## Caveat

Single-title pattern (one file id + one view id of one post). The
resolvers' per-link Range probes are what guard generality. The
Joya9tv importer itself does not exist yet — these resolvers are
the per-link half; the scraper-fix coordinator owns the harvester.
