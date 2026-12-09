# 2026-12-09 — Bollyflix3 download route → bfdl ?v=0 / ?v=1 (robots re-check Q6)

**Branch:** `fix/bollyflix3-download-bfdl` — **Base:** main `6496fba5`.

**Source:** robots re-check `~/workspace/robots-recheck-20261209.md` §2 F8 / §4 Q6,
lane-A §2 F3. Live evidence re-probed from the VM this session (read-only
curl) on a fresh title: `/movie/watch-scene-2026-tamil-hd` (200) links only
to `/download/watch-scene-2026-tamil-hd` (200, 87,978 B), which links to
`bfdl.link/download/watch-scene-2026-tamil-hd?v=0` AND `?v=1` — the
report's 2/2-title pattern reproduces on a third title.

**Built:**
- `Fast_Fetch/bollyflix3_download.py` (new): the handoff only — the bfdl
  bridge resolver (`importers.host_resolvers.unwrap_bfdl`) is untouched.
  `normalize_watch_slug` accepts a bare slug, `watch-…`, `/movie/…`,
  `/download/…` or a full URL; `download_page_url` builds
  `<base>/download/watch-<slug>` (base `https://bollyflix3.asia`, the live
  base — io.in is CF-blocked headlessly); `extract_bfdl_variant_urls`
  reads the `?v=0` / `?v=1` links in page order, deduped, other `?v=`
  values and hosts ignored; `fetch_bfdl_variants` fetches the download
  page with an injected fetch; `unwrap_bollyflix3_download` tries v0
  first, falls back to v1, returns the first `active` result (or the last
  result if neither is active, or an `unknown` result naming the download
  page when it carries no variant link). The unwrap callable is injected
  (defaults to `unwrap_bfdl`, imported lazily).
- `Fast_Fetch/test_bollyflix3_download.py` (new, 16 tests, offline): slug
  normalization, live-shape extraction (v0 then v1), dedupe/ignore rules,
  protocol-relative links, fetch of the download page, non-200/exception
  → no variants, v0-active wins without trying v1, v0-dead falls back to
  v1, both-dead returns the last result, no-variants returns `unknown`
  without calling unwrap.
- `.github/workflows/backend-ci.yml`: new 🧪 step for
  `test_bollyflix3_download.py` (the docs-invariants gate enforces every
  test module is registered or recorded as debt).

**Tests:** `python3 -S Fast_Fetch/test_bollyflix3_download.py` → 16 tests OK.
`python3 -S Fast_Fetch/test_docs_invariants.py` → 22 tests OK. CONTINUITY.md
11,539 B / 91 lines, count claim 349 (346 dated) matches the directory
listing firsthand.

**Not done / notes:** the domain registry still lists bollyflix's active
base as thebollyflix.io.in (CF-blocked); this module uses bollyflix3.asia
directly and does not touch the registry — a registry update is a separate
decision. No live unwrap run (offline unit proof + live page shape only);
the parent/merge coordinator fixes cross-branch CONTINUITY count drift at
merge time.
