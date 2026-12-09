# mzgserver bridge: .sbs host + vikingfile mirror (exhaustive trace §4.14)

Date: 2026-12-09 (05:24 PKT) · Branch: `fix/mzgserver-bridge` · Base: main `6496fba5`

## What the trace proved (live, VM probe 04:50 PKT, read-only)

- Live moviezguru posts link `mzgserver.sbs/file/<10-char code>` (the old
  vCloud / greenmotors bridges are gone from 0/4 live posts).
- `GET https://mzgserver.sbs/file/7TADevk9dFnb0uh` → 200, final URL
  `https://mzgserver.sbs/download/?id=53ef716a69c49edc77411b4d756cebb1`;
  the page carries a `/dl/<hex32>` href and ONE `vikingfile.com/f/G4WM5Yeow2`
  link.
- `GET https://mzgserver.sbs/dl/<hex32>` (fresh cookie jar, no session) →
  200, final `https://drive.usercontent.google.com/download?id=17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ&export=download`
  — the /dl/ → Google Drive route works on .sbs (contrary to lane D's
  HEAD → 404 note; a GET follows it to Drive).

## What was wrong in the code

`MoviezGuruClient.unwrap_mzgserver` (`Fast_Fetch/import_moviezguru.py`)
already implemented the right chain — file page → `/dl/<token>` → Drive
id — but it hardcoded the /dl/ base as `https://mzgserver.shop/dl/{token}`.
The live bridge is `.sbs`, so every live unwrap built a URL on a dead
front and returned nothing; `scrape_post_item` then fell back to storing
the raw gateway URL as an unresolved `mzgserver` row (Zero Data Loss
fallback). The vikingfile link on the download page was never extracted.

## Changes

- `Fast_Fetch/import_moviezguru.py`:
  - The `/dl/` base is derived from the fetched file page's final URL host
    (`urlsplit(final_url).hostname`, falling back to the input URL's host),
    never hardcoded — .sbs live, .shop still works if it ever returns.
  - The "other direct mirror" branch now compares the redirect's hostname
    against the derived bridge host instead of the literal `mzgserver.shop`.
  - The download page's single `vikingfile.com/f/<id>` link is extracted
    and appended as an extra source row (service `vikingfile`, name
    "📦 VikingFile Mirror"). The resolver stops at that link: VikingFile's
    own download is Turnstile-gated and not headless. The row is kept even
    when the /dl/ → Drive route also succeeds (Drive first, vikingfile
    last); when there is no /dl/ href it is the only resolved source.
  - Module + method docstrings say "mzgserver bridge" instead of
    "mzgserver.shop".
- `Fast_Fetch/test_moviezguru.py`: new `TestUnwrapMzgserver` (4 tests,
  subclassed client with scripted `get_text`, no network):
  - .sbs chain → 2 google_drive rows + vikingfile row; asserts the /dl/
    request went to `.sbs` and never to `.shop`.
  - .shop front still resolves when it is the live host.
  - vikingfile-only page → exactly the vikingfile row.
  - page with neither link → `[]` (gateway fallback upstream).

## Tests

- `test_moviezguru.py`: 13 tests OK (9 existing + 4 new).
- `test_docs_invariants.py`: OK (after the session-log bookkeeping below).

## Notes for the merger

- No registry change: mzgserver is not a registry host; the TLD is derived
  per fetch, so the next rotation needs no code change.
- The parse regex (`mzgserver\.[a-z]+/file/`) was already TLD-generic.
- VikingFile rows are Turnstile-gated at download time; they are source
  rows for the panel/future unwrappers, not playable links today.
