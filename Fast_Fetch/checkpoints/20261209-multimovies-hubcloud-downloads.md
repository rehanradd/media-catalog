# multimovies hubcloud.ist /download/ mirrors + trailers — trace §1.2.30 / §2 / lane-F (2026-12-09)

Branch `fix/multimovies-hubcloud-downloads`, from main `6496fba5`.

## What was already there

- `import_multimovies.py` already had `download_page_urls` (any
  same-host `/download/` href), `parse_download_mirrors` (reads
  `dl-mirror-btn` anchors, groups by quality) and
  `_add_download_releases` (movies + per-episode). The /download/
  URL shapes (`?s=<s>&e=<e>`, `?s=<s>&zip=1`) were already collected.
- `unwrap_hubcloud` already covered hubcloud.ist
  (`HUBCLOUD_HOST_RE` matches any TLD; the code even hardcodes
  `https://hubcloud.ist/drive/<id>` as the gamerxyt Referer). It had
  NO tests — now it does.

## What this branch adds

- `Fast_Fetch/import_multimovies.py`: `parse_download_mirrors`
  normalises every hubcloud.* hostname to the canonical service
  `"hubcloud"`. Before, the service was derived from the hostname
  (`hubcloud.ist` -> `"hubcloud-ist"`), and fast_fetch dispatches
  `"hubcloud"` / `"hubcloud_10g"` only — a `"hubcloud-ist"` row
  would never route to `unwrap_hubcloud`.
- `Fast_Fetch/host_classifier.py`: `"hubcloud-ist"` added to
  `_SERVICE_TABLE` as `(CATEGORY_BRIDGE, "hubcloud")`, so legacy
  rows stamped before the normalisation still route.
- `Fast_Fetch/fast_fetch.py`: `extract_trailer_id(page_html)` +
  `_multimovies_raw_meta` — the YouTube id printed in the page HTML
  lands in `raw_meta` as `{"trailer": {"youtube_id": ...}}`. It is a
  trailer record only: no release, no source row, nothing playable.
  `raw_meta` is unchanged when the page names no trailer (the 12th
  Fail fixture still asserts exactly `{"quality": "1080p"}`).
- Tests: 5 new in `test_multimovies_import.py` (episode + season-zip
  /download/ discovery, hubcloud service normalisation, empty
  download page -> no releases, trailer in raw_meta + not in
  releases, trailer-id shapes incl. a 9-char non-match); 5 new in
  `test_host_resolvers.py` (`TestUnwrapHubcloud`, hubcloud.ist drive
  -> gamerxyt -> FSL -> 206 active); 1 new in
  `test_host_classifier.py` (hubcloud-ist label fallback).
  Suites: test_multimovies_import 19 OK, test_host_resolvers 352 OK,
  test_host_classifier 86 OK, test_docs_invariants 22 OK.

## Live proofs (2026-12-09, Mumbai VM)

- `/download/friends-sex-and-games?s=1&e=1` 200, 128,786 B; 5
  distinct hubcloud.ist drive links, 7 `dl-mirror-btn` anchors —
  the trace's 5x HubCloud (Direct), re-confirmed.
- `/download/how-to-rob-a-bank` (movie) 200, 124,030 B; contains
  "No download mirrors found" — the empty state is honoured as
  no-link, nothing fabricated.

## Open / not done here

- The double-verify coordinator (dispatched 06:04 PKT 9 Dec) is
  re-checking a /download/ discrepancy: a browser run found
  `/download/dhurandhar-the-revenge-152000` WORKING with 21 host
  buttons, while the deep-dive said /download/ is 404. My fresh
  probe is consistent with the trace (episode page has mirrors,
  movie page is empty-but-200, not 404) — the dhurandhar URL itself
  is theirs to settle, not this branch's.
- Trailer ids are YouTube ids in raw_meta; no trailer playback is
  wired (the app does not play raw_meta trailers today).
