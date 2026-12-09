# HubCDN l.php routes + club/wiki inventoryidea chain (2026-12-09)

Branch `fix/hubcdn-lphp-routes`, from main `6496fba5`. Items 2 + 22
of the exhaustive-trace HubCDN group (§4 HIGH 2, 22): the l.php
route-param map (hdtvb) and R2 rotation handling. Own code written
from the technique descriptions — no copied code, no hardcoded
clearance/keys, no hardcoded rotating host.

## What was already covered (verified, not rebuilt)

- **The l.php route map was already implemented generically.**
  `unwrap_hubcdn` hops each distinct `l.php` href once and judges
  the asset by the hop's `Location` (never the button label), so the
  four routes fall out of the existing loop: plain → Google Drive,
  `cf_route` → public R2, `go_route` → Gofile, `tg_route` →
  Telegram. `test_hubcdn_unwrap.py` (FanoutTests) and
  `test_current_hosts.py` (route-param fixtures) already pin it, and
  the proven-bucket set already holds the hdtvb cf_route bucket
  (`5703108c…`).
- **Live re-probe from the VM (hdtvb, How to Rob a Bank, 480p
  cloud page):** 4 distinct `l.php` hrefs, same `file=` + `token` +
  `id`, differing only by the route param. Hops with the cloud page
  as Referer: plain → 302 `video-downloads.googleusercontent.com`,
  `cf_route` → 302 `pub-5703108c…r2.dev`, `go_route` → 302
  `gofile.io/d/…`, `tg_route` → 302 `t.me/filesdll_bot`. All four
  qualities on the post follow the same map.

## The gap: the hubcdn.club/wiki front had no resolver at all

Lane E (§1.2, §6) traced the hdhub4u front, and it is a different
gateway shape, not a cloud page:

- hdhub4u Avengers post carries `hubcdn.club/file/<id>` — and NO
  `hubcdn.io/cloud/` link at all. `is_hubcdn_cloud_page` refused the
  host outright, so the chain was unwalkable.
- `hubcdn.club/file/<id>` 302s to `hubcdn.wiki/file/<id>` (200,
  2,349-byte "Redirecting .." shell). The shell holds
  `inventoryidea.com/?r=<seg1>/<seg2>` (4× in the page).
- Segments are URL-safe base64 (padding optional): seg1 decodes to
  `https://hubcdn.club/dl/`, seg2 to
  `link=https://pub-<bucket>.r2.dev/<hex>`. Range probe of the
  decoded file: **206, bytes 0–1023/765062164**, filename
  Avengers.Endgame — the 480p [730MB] button's file, live.
- The bucket ROTATES per file (this mint: `49bc80d5…`; the hdtvb
  cf_route mint the same day: `5703108c…`). No `pub-…r2.dev` host
  is hardcoded anywhere in the HubCDN path (grep): the only bucket
  literal in production code is the proven-set trust entry
  (`5703108c…`), which mints nothing — it only decides whether a
  minted URL may bank permanent. The new bucket is deliberately
  NOT added to the proven set: one Range probe proves readability
  now, not permanence, so its URLs bank temporary (re-resolved per
  press) until a lane measures it proven.

## Code

- `Fast_Fetch/host_classifier.py`: `is_hubcdn_file_page(url)` for
  `hubcdn.club` / `hubcdn.wiki` `/file/` pages (hubcdn.io/file/
  stays refused — the existing guard test still pins that);
  `hubcdn_inventoryidea_url(html)` — finds `?r=`, URL-safe
  base64-decodes both segments with a padding fix, extracts the
  `link=` value, returns it only when `hubcdn_asset_role` calls it
  a stream (public R2); `("hubcdn.club", …)` + `("hubcdn.wiki",
  …)` rows in `_HOST_TABLE` (bridge, strict dotted marker).
- `Fast_Fetch/fast_fetch.py`: `unwrap_hubcdn` accepts file-page
  inputs; a buttonless page tries the inventoryidea decode before
  the preparing/no-buttons verdicts (the decode is the mint — no
  l.php hop is spent). `is_bridge_url` treats every club/wiki URL
  as a bridge (a cached file-page final_url refreshes, never
  serves). The `resolve_live_source` hubcdn arm now also matches
  `hubcdn.club/file` / `hubcdn.wiki/file` in the source/cached URL.
- `Fast_Fetch/current_hosts.py`: `classify_backend` routes
  club/wiki `/file/` to `hubcdn` (so `resolve_copy` reaches the
  unwrap), and `_unwrap_hubcdn` decodes the shell to a single R2
  candidate (`mirrors: {"r2": …}`).
- `Fast_Fetch/backfill_hubcdn.py`: `BRIDGE_SELECT` and the
  `skipped_direct` count now cover the club/wiki file shapes too
  (the second query was still cloud-only — a club/file row was
  miscounted as already-cracked until it was fixed). The persist
  shape is unchanged: R2 only, permanent only on a proven bucket.

## Tests

- `test_hubcdn_unwrap.py`: 79 OK (was 65). Predicate tests (file
  page true on club/wiki, false on hubcdn.io/file, /dl/, lookalikes);
  `InventoryideaTests` (decode incl. padded segments, hostile
  non-R2 / R2-lookalike links refused, bad base64 / missing link=
  → None); unwrap end-to-end on club + wiki file pages (decode is
  the mint — zero hops), buttonless cloud page with `?r=`, file
  page without/with-hostile mint → `no_dl_trigger_buttons`;
  bridge recognition for club/wiki; the rotating bucket
  (`49bc80d5…`) parses but is NOT proven (tripwire: adding it to
  the proven set must come with a measurement note).
- `test_current_hosts.py`: 96 OK. File-page decode to an R2
  candidate (one fetch, no hops), hostile mint → unverified,
  `classify_backend` routes club/wiki file pages to `hubcdn`
  (and `/dl/`, bare host, lookalikes stay unknown),
  `resolve_copy` end to end on a file page.
- `test_backfill_hubcdn.py`: 11 OK. New row 12 (club/file bridge)
  is selected and cracked to a temporary R2 asset; report/apply
  counts updated (scanned 9, rewritten 4, skipped_direct 1).
- Also green on this branch: `test_database.py` 261 OK (skipped=1),
  `test_expiry_bank.py` 36 OK, `test_host_clearance.py` 50 OK,
  `test_retry_caps.py` 36 OK, `test_host_ranking.py` 32 OK,
  `test_docs_invariants.py` 22 OK (CONTINUITY.md 11,548 B / 91
  lines; count claim 349 / 346 dated matches the listing).

## Follow-up (not in this branch — flagging for the parent)

- **The hdhub4u importer does not file club/file links.**
  `fast_fetch.py`'s HDHub4u parser only extracts
  `hubcdn.io/cloud/` links, but current hdhub4u posts carry
  `hubcdn.club/file/` links (0 cloud links on the Avengers post).
  Until the parser learns the club/file shape, no new hdhub4u
  hubcdn rows are filed and the backfill's new arms match nothing
  live. The resolver + dispatch + backfill in this branch are the
  prerequisite; the importer regex is a separate small item.
- `resolve_copy`'s R2 `temporary` flag still encodes the
  pre-per-bucket rule for the cloud path (pinned by an existing
  test comment as owed API-lane follow-up) — not changed here.
