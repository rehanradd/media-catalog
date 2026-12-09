# Protector CSRF unlocks: mobilejsr.me + linkskeep (exhaustive trace §4.3)

Date: 2026-12-09 (04:42–05:00 PKT) · Branch: `fix/protector-csrf-unlocks` · Base: main `6496fba5`

## What the trace proved (live, VM probe 04:50 PKT, read-only)

- **mobilejsr**: the old verdict ("needs JS rendering", prior §15) is overturned.
  `GET https://mobilejsr.me/view/ZKAYys5rNC` (10xflix Gana 1080p) → 200,
  64-hex `_csrf` in the form → `POST {_csrf}` → 200, mirror list, no captcha.
  Mirrors: 1fichier ×2, uploadflix, frdl.io, hubcloud, hubdrive, megaup,
  multiup, new4.filepress, streamtape, vikingfile, voe.sx.
  **mobilejsr.com is not dead — it 301s host-only to mobilejsr.me** (same
  path, same view id). The 2026-11-18 audit verdict ("dead, no successor")
  was true for the .com front's independence, not for the service: the
  successor is .me, and the POST unlock works on it.
- **linkskeep**: same shape, same site-wide token as linksddr
  (`_csrf_token_645a83a41868941e4692aa31e7235f2`). Bolly4u Drishyam post →
  `new2.linkskeep.lat/view/p-0DQGO9x7` → GET 200 (view id rotates per load
  to `.../view/3sWX0M57BSXx57apfcNQ`) → POST → 200, mirrors:
  new3.drivehub.dad, new3.multicloudlinks.com, new4.movcloud.click,
  photojin.garden, sharedrive.0sh.site.

## What was wrong in the code

1. `unwrap_mobilejsr` (fast_fetch.py) already implemented the CSRF POST
   unlock — but the `_host_is_dead` short-circuit at its top fired for
   every stored `mobilejsr.com` URL, so it never fetched. The short-circuit
   itself is correct for genuinely dead hosts; the registry entry was stale.
2. The four post-page extractors only matched `mobilejsr.com/view/` —
   live posts (7starhd + 10xflix, Dec 2026) link `mobilejsr.me/view/`, so
   no live link was even extracted.
3. `unwrap_mobilejsr` sent a hardcoded `Origin: https://mobilejsr.com`;
   the bridge now serves from .me.
4. `unwrap_linkskeep` (import_bolly4u.py) already implemented the POST —
   but its mirror loop silently dropped `movcloud` links, losing the
   fresh-post G-Drive bridge (cm7's successor front), and its Origin was
   hardcoded to one front (`new2.linkskeep.lat`).

## Changes

- `Fast_Fetch/host_registry.json`: `mobilejsr.com` → status `active`,
  `current_domain` `mobilejsr.me`, evidence `root-check`, verified
  2026-12-08T23:50:00Z by `trace-20261209-live-probe`, rotation history
  appended, `known_mirrors` `["https://mobilejsr.me"]`. Stored .com URLs
  now rewrite host-only to .me at serve time (`rewrite_url`); `is_dead_host`
  is False. `dead_rows` 1961 kept as history.
- `Fast_Fetch/fast_fetch.py`: `DEFAULT_DOMAINS["mobilejsr"]` →
  `https://mobilejsr.me`; `unwrap_mobilejsr` derives Origin from the URL's
  own host; 7starhd + 10xflix extractors accept `mobilejsr.(com|me)/view/`.
- `Fast_Fetch/bridge_tracer.py`: `mobilejsr_view` / `mobilejsr_embed`
  patterns accept `(com|me)`.
- `Fast_Fetch/import_7starhd.py`, `Fast_Fetch/import_10xflix.py`: release
  parsers accept `mobilejsr.(com|me)/view/`.
- `Fast_Fetch/import_bolly4u.py`: `unwrap_linkskeep` adds a `movcloud`
  mirror branch (service `movcloud`) and derives Origin from the landing
  page's host.

## Tests (all mocked/offline, no live network)

- `test_7starhd_import.py`: new `test_mobilejsr_me_csrf_post_unlocks_mirrors`
  (fake opener serves the CSRF page then the mirror page; asserts the
  6-service fan-out, the .me Origin on GET, the `_csrf` token on POST);
  `test_mobilejsr_dead_host_returns_bridge_row` replaced by
  `test_mobilejsr_short_circuit_when_registry_marks_host_dead` (stub
  registry — the short-circuit is a registry fact, not a .com fact);
  new `test_parse_release_links_accepts_mobilejsr_me`. 12 tests OK.
- `test_10xflix_import.py`: new
  `test_parse_10xflix_releases_accepts_mobilejsr_me`. 13 tests OK.
- `test_bolly4u_import.py`: new `test_unwrap_linkskeep_mock` (rotated
  landing URL, token in POST body, .lat Origin, movcloud in the fan-out).
  18 tests OK.
- `test_host_registry.py`: `test_dead_hosts_recorded_not_rewritten` now
  pins uploadhub.dad only; new `test_mobilejsr_moved_to_me` (not dead,
  current domain .me, rewrite maps); seed counts updated to the new truth
  (live_domains 41, audit-dead 3, root-check 1, active rows 1,533,129);
  `test_mobilejsr_unwrap_short_circuits` replaced by a rewrite assertion
  (the unwrap behaviour is covered in test_7starhd_import.py). 45 tests OK.
- Also green: `test_database.py` OK (skipped=1), `test_host_classifier.py`
  OK, `test_serve_verify.py` OK, `test_sitemap_parse.py` OK,
  `test_tiers.py` OK, `test_site_scout.py` OK, `test_ssrmovies_import.py`
  OK, `test_docs_invariants.py` OK.

## Notes for the merger

- The registry edit is the load-bearing change: 110,092 stored mobilejsr
  rows flip from dead to the .me front via the serve-time rewrite.
- Streamtape mirrors inside protector unlocks are often dead within days
  of upload (Gana 0/3 live in the trace) — the resolver returns them, the
  Stage-2 gate probe still has to pass a mirror before anything is served.
- `linkskeep` half was already implemented; this branch only adds the
  movcloud mirror + host-derived Origin. `unwrap_linksddr` needed no
  change (it already handles the shared `_csrf_token_*` shape).
