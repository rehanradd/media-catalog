# mzgserver /dl/ → Google Drive confirm+uuid (re-verify §5 item 1)

Date: 2026-12-09 (06:30 PKT) · Branch: `fix/mzgserver-dl-drive` · Base: main `6496fba5`
· Stacked on: `fix/mzgserver-bridge` commit `9a28bc9e` (cherry-picked here as
`d5ea9c82` — same content; the parent merges the bridge branch separately)

## What the re-verify proved (live, VM probe 06:12–06:20 PKT, read-only)

- Fresh moviezguru post (Maatrubhumi 480p, code `a4t0wwjvpo9VSgt`) →
  `/file/` 200 → `/download/?id=e3e50abb91591203d3c5163f79b2c70f` →
  `/dl/<hex32>` 200 → `drive.usercontent.google.com/download?id=164q2ZjdaH7i-zCd1RD0bn74gji9sKW34&export=download`.
- That usercontent URL answers the virus-scan warning page (200 text/html,
  2,518 B), NOT the file. The page's `download-form` carries hidden
  `confirm=t` + `uuid=a9b5634b-…`; the confirmed URL serves the file.
- Capped Range GET (read ≤ 2,048 B) on the confirmed URL → **206,
  application/octet-stream, Content-Length 1024, first bytes `1A 45 DF A3`
  (EBML/Matroska magic)**. The confirmed URL honours Range; the plain
  usercontent URL does not reliably (see the 940 MB accidental read in the
  report §7 — never Range-probe a googleusercontent URL expecting a partial
  response, and never read one unbounded).
- HEAD on the confirmed URL is useless (200 text/html, length 0) — the
  file check is the capped Range GET, not HEAD.

## What was wrong in the code

`MoviezGuruClient.unwrap_mzgserver` (after the bridge fix) returned the
plain usercontent URL as the first google_drive row. That URL serves the
warning page, so a player following it gets HTML, not the Matroska file.
The confirm+uuid step — the part Lane D verified as the real file — was
missing.

## Changes

- `Fast_Fetch/import_moviezguru.py`:
  - New `MoviezGuruClient.get_text_capped(..., cap=65536)`: GET returning at
    most `cap` bytes. The warning page is ~2.5 KB, so the cap always holds
    the whole form and can never swallow a file body. googleusercontent
    URLs are fetched ONLY through this method.
  - New `MoviezGuruClient._drive_confirmed_url(gdrive_id, referer)`:
    fetches the usercontent URL capped, requires `text/html`, extracts the
    `confirm` + `uuid` hidden inputs (either attribute order) from the
    download form, returns the confirmed download URL. Returns None when
    the answer is not HTML (small file served directly) or the form lacks
    either input — the caller then keeps the plain URL.
  - New module helper `_hidden_input(html, name)`.
  - `unwrap_mzgserver`: the first google_drive row now carries the
    confirmed URL when one resolves; the `drive.google.com/uc` row stays
    as the fallback. The uuid is per-request, so the URL is minted per
    play and never banked beyond the row.
- `Fast_Fetch/test_moviezguru.py`: the shared `TestUnwrapMzgserver`
  fake client now also stubs `get_text_capped` (default: non-HTML direct
  file, so the bridge tests keep expecting plain URLs, offline); new
  `TestUnwrapMzgserverDlDrive` (4 tests): confirmed URL is the first row
  (+uuid/confirm exact), the warning fetch is capped (≤ 65,536 B) and
  never goes through unbounded `get_text`, non-HTML answer keeps the
  plain URL, warning without uuid falls back, hidden-input order tolerated.

## Tests

- `test_moviezguru.py`: 17 tests OK (13 bridge + 4 new).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- This branch CONTAINS the bridge commit's changes (cherry-pick `d5ea9c82`
  = `9a28bc9e` content). Merging `fix/mzgserver-bridge` first makes this
  branch's first commit a no-op duplicate; merging this branch first
  subsumes the bridge work. Either order lands the same tree.
- No registry change: mzgserver is not a registry host; the /dl/ base is
  derived per fetch and the Drive confirm is resolved per play.
- The `/wk/` Workers route is NOT built here: it 500s (`error code: 1101`)
  headlessly at probe time (Lane D §2a). Only the /dl/ → Drive route ships.
- Dooplay (item 6) is BLOCKED, not built: see the parent report — the Lane B
  post 99337 is 404, Gunmaaster search returns 0 posts, 20 current moviehax
  posts carry zero player-option markup, and admin-ajax returns
  `{"embed_url":"","type":false}` for nume 1–3 on current posts.
