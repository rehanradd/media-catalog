# Session log — mdrive.sbs mdisk bridge resolver (get-everything §2B item 16)

**Date:** 2026-12-09 · **Branch:** `fix/mdrive-mdisk-bridge` · **Base:** main `dbc8a899`
**Source:** `~/workspace/everything-we-dont-have-20261209.md` §2B item 6 + Lane A §1
(Movies4U) — built from the report's evidence, no re-trace.

## What was built

`Fast_Fetch/fast_fetch.py` — shared NexDrive-family fan-out + mdrive entry point
(inserted after `unwrap_greenmotors`, same list-of-sources shape):

- `extract_bridge_mirror_anchors(html, bridge_host)` — plain `<a href>`
  mirrors in page order, deduplicated, bridge self-links + social/login
  noise dropped, anchor text tag-stripped as the label.
- `resolve_nexdrive_family_anchors(anchor_list, timeout)` — the fan-out
  `import_xprimehub._resolve_nexdrive_anchors` uses for nexdrive.beer,
  extended with the hosts mdrive / vega-city / joya9links pages actually
  list (hubcloud, gdflix, pixeldrain, multicloudlinks). FastDL-family
  embeds are recognised by shape (`/embed.php?download=`), not hostname,
  so the zee-dl.lol twin on vega-city pages takes the same path as
  fastdl.beer. Unknown hosts are recorded as-is (domain as service);
  vglist.cv is recorded as a redirect, never a file (xprimehub Lane B
  retry §1.3). Nothing is ever dropped and nothing raises on a dead page.
- `_unwrap_nexdrive_family_page(page_url, service, timeout)` — GET the
  bridge page via `http_get`, extract, fan out; dead/empty page answers
  with the bridge itself as a single fallback source.
- `unwrap_mdrive(mdisk_url, timeout)` — the Movies4U bridge entry point.

`Fast_Fetch/fast_fetch.py` `_BRIDGE_HOST_MARKERS` += `mdrive`, `dotflix`
(dotflix = EonMovies share host: no headless resolver — Turnstile-gated
mint, item 18 BLOCKED — but a stored share URL is still a landing page,
never a stream). `Fast_Fetch/host_classifier.py` `_HOST_TABLE` +=
`mdrive` + `dotflix` (both CATEGORY_BRIDGE).

`Fast_Fetch/test_nexdrive_family_bridges.py` — 10 offline tests (mocked
`http_get` + mocked downstream unwrappers; synthetic fixtures in the
live page shapes, never the recorded pages). Also covers the vega-city
fastdl-shape twin + vglist redirect and the joya9links view-page fan-out
(their entry points land on their own branches, which reuse this file's
helper — see note below). Added to `.github/workflows/backend-ci.yml`
next to `test_multiup_unwrap.py`.

## Live proof (Oracle VM egress, read-only, 9 Dec 2026)

- Movies4U post (Bigg Boss S20E01) → `mdrive.sbs/mdisk/103727` → 200,
  175,795 B. `extract_bridge_mirror_anchors` on the live HTML returns
  **281 anchors**: 60 hubcloud.mov + 60 gdflix.vip + 41 filebee.live +
  40 fastdl.beer + 40 vcloud.my + 40 one.vegadrive.app — exactly the
  report's counts. One downstream unwrap per host: fastdl →
  `video-downloads.googleusercontent.com/...` direct URL (`is_temporary`
  1); vegadrive → constructed `/d/<id>/skyd` URL; filepress / hubcloud /
  gdflix / vcloud returned their landing pages on this sample (the
  existing unwrappers' fallback behaviour — vcloud's token page needs
  the WARP path; nothing dropped, nothing raised).
- HATCH egress cannot reach mdrive.sbs at all (SSL wrong-version /
  curl 000) — live proof ran from the VM copy at `/tmp/ff-verify`
  (worktree Fast_Fetch copied there, live tree untouched).
- A full `unwrap_mdrive` over all 281 mirrors was NOT run live: ~200
  downstream fetches would take several minutes. The bounded proof above
  (page + extraction + one unwrap per host) is the evidence; the full
  fan-out is covered offline by the 10 mocked tests.

## Tests (local, this branch)

- `test_nexdrive_family_bridges.py`: 10 tests OK.
- `test_host_classifier.py`: 85 tests OK.
- `test_fast_fetch.py`: 46 tests OK.
- `test_greenmotors_multicloud.py`: 7 tests OK.
- `test_database.py`: 261 tests OK (skipped=1).
- `test_docs_invariants.py`: 22 tests OK (re-run after the docs edits below).

## Docs

- Session file: `Fast_Fetch/checkpoints/20261209-mdrive-mdisk-bridge.md`
  (this file); newest-first entry in `Fast_Fetch/checkpoints/README.md`.
- `Fast_Fetch/CONTINUITY.md` count claim updated 349 → 350 (346 → 347
  dated); the 3 oldest pointer lines rotated out verbatim into the
  existing shared rotation file
  `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (CONTINUITY.md was at 11,506 B; the new entry would have pushed it
  over its 12,000-byte budget). Count recounted firsthand with
  `ls Fast_Fetch/checkpoints/*.md | grep -v README.md | wc -l`.

## Cross-branch note (for the merge coordinator)

The shared helper (`extract_bridge_mirror_anchors`,
`resolve_nexdrive_family_anchors`, `_unwrap_nexdrive_family_page`) is
duplicated VERBATIM in the sibling branches
`fix/vegacity-genxfm-bridge` and `fix/joya9links-view-mirrors` (each
branched from main before this branch merged, so each had to be
self-contained for its own CI). On merge, keep ONE copy — the three
copies are byte-identical, so the second and third merges should take
the already-merged copy and only add their entry-point function
(`unwrap_vegacity` / `unwrap_joya9links`) + their marker/classifier
rows + their tests in `test_nexdrive_family_bridges.py`.

## Not in scope

- The Movies4U importer itself (scraper-fix coordinator's queue) — this
  branch only adds the resolver the importer will call.
- Item 18 (dotflix worker) is BLOCKED, not built: the live chain is
  EonMovies `/dl/<id>` → 302 → `/links/<code>` → DOTFLIX button →
  `/dl/<id2>` → 302 → `dt.dotflix.website/share/<code>` → 301 →
  `dt2.dotflix.website/share/<code>` (Next.js app); the mint is POST
  `/api/extract-download` `{sharingCode}` which answers 403
  "Complete the security verification on the share page" without a
  prior Turnstile solve (`window.turnstile.render`, action
  `share_download` → POST `/api/share-verification`). No
  `/api/generate-link` worker exists live — the report's worker path
  does not reproduce. Browser-only; reported to the parent, no branch.
