# Session log — joya9links.com view mirror-list resolver (get-everything §2B item 19)

**Date:** 2026-12-09 · **Branch:** `fix/joya9links-view-mirrors` · **Base:** main `dbc8a899`
**Source:** `~/workspace/everything-we-dont-have-20261209.md` §2B item 9 + Lane A §3
(Joya9tv) — built from the report's evidence, no re-trace.

## What was built

`Fast_Fetch/fast_fetch.py` — `unwrap_joya9links(links_url, timeout)` plus
the shared NexDrive-family fan-out it rides on (inserted after
`unwrap_greenmotors`, same list-of-sources shape as `unwrap_greenmotors`):

- `extract_bridge_mirror_anchors(html, bridge_host)` — plain `<a href>`
  mirrors in page order, deduplicated, bridge self-links + social/login
  noise dropped, anchor text tag-stripped as the label (on view pages
  the anchor text IS the URL — no quality headings exist there).
- `resolve_nexdrive_family_anchors(anchor_list, timeout)` — known final
  hosts unwrapped with the existing resolvers (fastdl / vcloud /
  vegadrive / filepress / hubcloud / gdflix / pixeldrain /
  multicloudlinks), unknown hosts recorded as-is (domain as service),
  vglist.cv recorded as a redirect, never a file (xprimehub Lane B
  retry §1.3).
- `_unwrap_nexdrive_family_page(page_url, service, timeout)` — GET the
  bridge page via `http_get` (which follows the 301), extract, fan out;
  dead/empty page answers with the bridge itself as a single fallback.
- `unwrap_joya9links` is a one-line entry point over that helper with
  service `"joya9links"`; the caller passes the post's `/links/<id>/`
  URL and the 301 to `/view/<id>` is followed inside.

`Fast_Fetch/fast_fetch.py`: `_BRIDGE_HOST_MARKERS` += `joya9links`, and
`is_bridge_url` gains a path rule — Joya9tv's same-domain
`/links/<id>/` is a 301 to the view page, not a file, so a stored one
must be refreshed, never served as a stream.
`Fast_Fetch/host_classifier.py` `_HOST_TABLE` += `joya9links`
(CATEGORY_BRIDGE).

`Fast_Fetch/test_nexdrive_family_bridges.py` — the shared suite (10
tests, mocked `http_get` + mocked downstream unwrappers; synthetic
fixtures in the live page shapes). This branch's version tests the
joya9links entry point (redirect followed + fan-out, dead/empty-page
fallbacks, `is_bridge_url` for both the /view/ and /links/ URLs); the
mdrive/vegacity entry-point tests live on their branches. Added to
`.github/workflows/backend-ci.yml` next to `test_multiup_unwrap.py`
(same hunk as the sibling branches).

## Live proof (Oracle VM egress, read-only, 9 Dec 2026)

- Joya9tv post (Anbil Avan 2026) carries three `/links/<id>/` links
  (one per quality). `GET /links/lk8erbamt8/` → 301 →
  `https://joya9links.com/view/X3wJBCWx` → 200, 20,182 B.
  `extract_bridge_mirror_anchors` on the live view HTML returns **4
  anchors**: gdxfiles.com, gdflix.vip, new4.filepress.lat,
  new3.multicloudlinks.com — the report's set for this view id (other
  view pages list ~350 mirrors across qualities; this one lists 4).
  One downstream unwrap per host: gdflix / filepress passthrough (the
  existing unwrappers' fallback behaviour); multicloudlinks `/view/`
  returns None — correctly, since the /view/ page is not a
  `player.php` page carrying `streamSrc`, so the fan-out records it
  as-is rather than dropping it. gdxfiles has no resolver: as-is.
- HATCH egress cannot reach joya9links.com directly (same SSL
  interception as mdrive/vega-city) — live proof ran from the VM copy
  at `/tmp/ff-verify` (worktree Fast_Fetch copied there, live tree
  untouched).

## Tests (local, this branch)

- `test_nexdrive_family_bridges.py`: 10 tests OK.
- `test_host_classifier.py`: 85 tests OK.
- `test_fast_fetch.py`: 46 tests OK.
- `test_greenmotors_multicloud.py`: 7 tests OK.
- `test_database.py`: 261 tests OK (skipped=1).
- `test_docs_invariants.py`: 22 tests OK (re-run after the docs edits below).

## Docs

- Session file: `Fast_Fetch/checkpoints/20261209-joya9links-view-mirrors.md`
  (this file); newest-first entry in `Fast_Fetch/checkpoints/README.md`.
- `Fast_Fetch/CONTINUITY.md` count claim updated 351 → 352 (348 → 349
  dated); the 3 oldest pointer lines rotated out verbatim into the
  existing shared rotation file
  `Fast_Fetch/checkpoints/20261209-continuity-rotation-oldest-pointers.md`
  (CONTINUITY.md was at 11,506 B on this base; the new entry would have
  pushed it over its 12,000-byte budget). Count recounted firsthand with
  `ls Fast_Fetch/checkpoints/*.md | grep -v README.md | wc -l`.

## Cross-branch note (for the merge coordinator)

The shared helper (`extract_bridge_mirror_anchors`,
`resolve_nexdrive_family_anchors`, `_unwrap_nexdrive_family_page`) in
this branch is BYTE-IDENTICAL to the copies on
`fix/mdrive-mdisk-bridge` and `fix/vegacity-genxfm-bridge` (verified
with `diff` after transplanting it from the mdrive branch's
`fast_fetch.py`). On merge, keep ONE copy — the second and third
merges should take the already-merged copy and only add their
entry-point function (`unwrap_joya9links` here) + their
marker/classifier rows + the `is_bridge_url` /links/ path rule + their
tests in `test_nexdrive_family_bridges.py`. Which branch merges first
decides which copy survives; the code is the same either way.

## Not in scope

- The Joya9tv importer itself (scraper-fix coordinator's queue) — this
  branch only adds the resolver the importer will call. Harvest
  mainstream titles only; never publish the adult titles (standing
  rule — Joya9tv is adult-mixed).
- gdxfiles.com / multicloudlinks.com / fpgo.xyz final-host page shapes
  are still unprobed (report §6B item 21, browser assignment B-8) —
  they are recorded as-is here until traced.
- Item 18 (dotflix worker) is BLOCKED, not built — see the mdrive
  branch's session log for the fresh probe evidence (Turnstile-gated
  `/api/extract-download`, no live `/api/generate-link` worker).
