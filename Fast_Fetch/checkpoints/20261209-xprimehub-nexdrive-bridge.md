# xprimehub nexdrive bridge resolver — Lane B retry §5 item 7 (2026-12-09)

- **Branch:** `fix/xprimehub-nexdrive-bridge` (from main `6496fba5`)
- **Source of truth:** `~/workspace/lane-b-retry-20261209.md` §5 item 7, §1.3; lane file
  `~/workspace/lane-b-retry/xprimehub.md` §(b)–(d). Built from that evidence; no re-trace.
- **Owner rule (non-negotiable, scrape-only, NEVER publish):** xprimehub is 18+ by site
  authority (owner-approved 2026-11-08). Every row this importer writes carries
  `is_18_plus=1`, asserted in `import_xprimehub.py` AND by `fast_fetch.ADULT_SOURCE_SITES`.
  This change adds NO catalog write and NO publish/serve path — it only completes the
  bridge-host extraction inside the existing staging importer. Flagged rows must never
  appear on any public surface (no listing, no play; operator panel only, never bytes).

## What was already there (verified firsthand, not rebuilt)

`Fast_Fetch/import_xprimehub.py` already extracted the nexdrive bridge from the post,
fetched the bridge page, pulled the host anchors from its `<p>` blocks, and mapped
fastdl → `unwrap_fastdl`, vcloud → `unwrap_vcloud`, vegadrive → `unwrap_vegadrive`,
filebee → `unwrap_filepress`, everything else stored as-is with the domain as the
service. Proven against the LIVE bridge pages fetched read-only from the VM
(post 29146 newest `genxfm784776524822`, post 11835 oldest `genxfm784776351122`):
4/5 new hosts and 5/5 old hosts mapped before this change.

## The gap (one host, silently dropped)

`vglist.cv` was in `is_valid_download_link`'s exclusion list, so it never reached
the resolver — and on the live bridges it does not even sit in a download `<p>`
block (it is a "Please Bookmark Our Websites" div link), so the `<p>` scan could
never have seen it. The trace says: record it as a redirect, not a file.

## Change (`Fast_Fetch/import_xprimehub.py`)

1. `is_valid_download_link`: `vglist.cv` removed from the exclusion list, with a
   comment that it is a redirect recorded by `_resolve_nexdrive_anchors`, never
   resolved to a file. (The function is xprimehub-local — rogmovies/vegamovies
   carry their own copies, untouched.)
2. `_resolve_nexdrive_anchors`: new `vglist.` branch — `VgList [Redirect]`,
   service `vglist`, `final_url` = the vglist URL itself, `playback_type` `url`.
3. `extract_post_data_xprimehub`: after each bridge's releases are built, a
   post-pass scans the bridge HTML for a `vglist.*` href (the live out-of-`<p>`
   placement) and records it once on that bridge's first release; a variant
   that puts it inside a `<p>` is already caught by (1)+(2), and the service
   check keeps it from being recorded twice.
4. Module docstring point 3 notes the vglist-redirect rule.

Untouched on purpose: dgdrive.pro (DNS-dead) and new26.gdtot.dad (JS-driven) stay
recorded as-is (`playback_type` `url`), never resolved — exactly what the trace
says. vcloud/vegadrive/filepress need a browser click / are CF-blocked; they are
separate queue items (10/11/13), not this one.

## Live verification (VM curl, read-only, 2026-12-09 ~05:32 PKT)

- Post page `xprimehub.rest/street-fighter-parody-2026-english-adult-short-film-720p-download/`
  200, contains the `nexdrive.beer/genxfm784776524822/` bridge link.
- Bridge pages 200 (47,310 B new; 47,538 B old); all 5 host links in static HTML.
- After the fix, the extractor run against the live bridge HTML yields:
  new — fastdl (direct → googleusercontent), vcloud, vegadrive, filepress,
  vglist [Redirect]; old — fastdl, vcloud, filepress, gdtot (as-is), dgdrive
  (as-is), vglist [Redirect]. `is_18_plus` = 1 throughout.

## Tests (`Fast_Fetch/test_xprimehub_import.py`, 5 new, mocked fetches, offline)

`TestXprimeHubNexdriveBridge` — fixtures model the live bridge pages (new + old),
`fast_fetch.http_get` mocked (fastdl → embed HTML, everything else transport
failure); no live network in tests, no unbounded reads anywhere.
- `test_new_bridge_extracts_all_five_hosts` — services in order.
- `test_new_bridge_fastdl_resolves_to_googleusercontent` — final URL + `direct`.
- `test_new_bridge_vglist_is_a_redirect_not_a_file` — service/source_name/final
  URL/`url`, and the final URL is NOT the 1vegamovies redirect target.
- `test_old_bridge_records_dead_and_js_hosts_as_is` — dgdrive + gdtot recorded,
  vglist present as a redirect.
- `test_old_bridge_fastdl_old_embed_form_resolves` — `/embed?download=` (no `.php`)
  resolves the same way.

## Local test results

- `python3 -S Fast_Fetch/test_xprimehub_import.py` — 15 tests OK (10 existing + 5 new).
- `python3 -S Fast_Fetch/test_database.py` — 261 tests OK (skipped=1).
- `python3 -S Fast_Fetch/test_docs_invariants.py` — 22 tests OK.

## Push / CI

- Commit: `dfdeee18`. Pushed to `origin/fix/xprimehub-nexdrive-bridge`.
- Backend CI run 48198913296 (workflow_dispatch): **success**.
- Do NOT merge — parent merges.
