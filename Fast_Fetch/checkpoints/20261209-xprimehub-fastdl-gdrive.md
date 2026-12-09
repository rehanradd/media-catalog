# xprimehub fastdl → GDrive resolver — Lane B retry §5 item 8 (2026-12-09)

- **Branch:** `fix/xprimehub-fastdl-gdrive` (from main `6496fba5`)
- **Source of truth:** `~/workspace/lane-b-retry-20261209.md` §5 item 8, §1.3, §9; lane file
  `~/workspace/lane-b-retry/xprimehub.md` §(b) (fastdl entry), §(d) item 2. Built from
  that evidence; no re-trace.
- **Owner rule (non-negotiable, scrape-only, NEVER publish):** xprimehub is 18+ by site
  authority (owner-approved 2026-11-08). Every row this site produces carries
  `is_18_plus=1`, asserted in `import_xprimehub.py` AND by `fast_fetch.ADULT_SOURCE_SITES`.
  This change touches only the shared `unwrap_fastdl` embed parser and its tests — it
  adds NO catalog write and NO publish/serve path for this site. Flagged rows must
  never appear on any public surface (no listing, no play; operator panel only,
  never bytes).

## What was already there (verified firsthand, not rebuilt)

`fast_fetch.unwrap_fastdl` already resolved the live xprimehub embed shape:
`fastdl.beer/embed.php?download=<token>` (new) and `/embed?download=<token>` (old)
both answer a ~2.5 KB HTML page carrying
`var reurl = "https://fastdl.beer/dl.php?link=<googleusercontent URL>"`, which the
unwrapper extracts and returns with `is_temporary=1`. Proven against the LIVE
embed pages fetched read-only from the VM (new form + old form, both 200, both
the same `var reurl` shape) and by the importer probe: the fastdl source on both
sampled bridges resolved to a `video-downloads.googleusercontent.com` URL with
`playback_type` `direct`. The resolve path (`resolve_live_source`, fastdl branch)
already calls `unwrap_fastdl` and banks nothing durable for `is_temporary=1`.

## The gap (one embed variant, unhandled)

No fallback when the embed page carries the Google Drive URL bare — no `var
reurl` wrapper. The sibling `unwrap_gdflix` already scans for exactly that
bare-URL shape; `unwrap_fastdl` did not, so such a page fell through to
"return the embed URL unchanged" and the copy looked dead.

## Change (`Fast_Fetch/fast_fetch.py`, `unwrap_fastdl` only)

1. After the `var reurl` branch, a bare-URL scan for
   `https://video-downloads.googleusercontent.com/...` (same pattern
   `unwrap_gdflix` uses), returned with `is_temporary=1`.
2. Docstring now records the two live embed forms, the short-lived rule
   (resolve at play time, never store), and the §9 probe-safety rule: NEVER
   fetch a minted googleusercontent URL with `http_get` — the host ignores
   Range and answers 200 with the whole file. Verification of a minted URL
   goes through `current_hosts.probe_media` only, which Ranges bytes 0-511
   and caps the read at 512 KiB (the Stage-2 gate probe already does this;
   the §9 incident was the lane's own probe script doing an unbounded
   `resp.read()`, not production code).

Nothing else changed: no new gate, no new host, no publish path.

## Live verification (VM curl, read-only, 2026-12-09 ~05:32 PKT)

- Fresh mint: re-fetched the new-form embed page, extracted the
  googleusercontent URL, and HEAD-probed it at once (HEAD only — no body
  pulled): `HTTP/2 200`, `content-type: video/mp4`,
  `content-length: 961401927` (matches the post's stated size),
  `content-disposition: attachment; filename="...720p HDRip-VegaMoviez.TV.mp4"`.
- Old-form embed (`/embed?download=7MSakhwIr2dqp1UOp9cri0fif`, post 11835's
  bridge): 200, 2,555 B, same `var reurl` shape with a fresh token.
- The minted URL expires ~3 min after mint (lane §1.3) — hence
  `is_temporary=1` and re-mint at play time.

## Tests (`Fast_Fetch/test_database.py`, 3 new, mocked `http_get`, offline)

All in `DatabaseSaveTests`, next to the existing
`test_unwrap_fastdl_dead_page_uses_a_short_single_fetch`. Every test asserts
the mocked fetch ran exactly once — on the embed page only — so no test can
ever issue an unbounded read of a minted URL.
- `test_unwrap_fastdl_reurl_dlphp_link_returns_temporary_google_url` — the
  live `var reurl` + `dl.php?link=` shape → Google URL, `is_temp` 1.
- `test_unwrap_fastdl_old_embed_form_resolves_the_same_way` — `/embed?download=`
  (no `.php`) resolves identically.
- `test_unwrap_fastdl_bare_googleusercontent_fallback` — bare Google URL, no
  `var reurl` → Google URL, `is_temp` 1. **Regression-checked:** this test
  FAILS on the pre-change `unwrap_fastdl` (verified by stashing the
  `fast_fetch.py` change) and passes with it; the stash was popped and the
  change restored.

## Local test results

- `python3 -S Fast_Fetch/test_database.py` — 264 tests OK (skipped=1; 261 base + 3 new).
- `python3 -S Fast_Fetch/test_xprimehub_import.py` — 10 tests OK (unchanged on this branch).
- `python3 -S Fast_Fetch/test_docs_invariants.py` — 22 tests OK.

## Push / CI

- Commit: `d5ea0959`. Pushed to `origin/fix/xprimehub-fastdl-gdrive`.
- Backend CI run 48199946684 (workflow_dispatch): **success**.
- Do NOT merge — parent merges.
