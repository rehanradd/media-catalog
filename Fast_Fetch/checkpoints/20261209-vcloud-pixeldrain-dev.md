# vCloud pixeldrain.dev fix — re-crack report §15 (2026-12-09)

Branch `fix/vcloud-pixeldrain-dev`, from main `a9cc5fe9`. Follows the
§15 multi-sample re-test flip: vCloud is CRACKED/WORKING (was
"Cloudflare-blocked"), mechanism decoded — page JS holds a double-base64
token `var url = atob(atob('...'))`, decoding gives the token URL
`vcloud.my/<id>?token=<per-load>`, fetching it reveals FSL Server (R2),
PixelServer (Pixeldrain) and 10Gbps (HubCloud) links. No per-load token
values are copied anywhere — they expire; the host/pattern is the
durable fact.

## What already existed (no rebuild)

`unwrap_vcloud` (`Fast_Fetch/fast_fetch.py:4263`) already implements
the §15 shape: double-base64 decode, token-URL fetch, FSL R2
extraction (`r2.dev` + `r2.cloudflarestorage.com`), PixelDrain,
HubCloud 10Gbps — with a `_cy` intermediate-page fallback, `clearance`
threading, and WARP routing when `RADD_WARP_PROXY` is on. `linksddr`
(`import_9xmovies.py:138`) already does the CSRF POST §15.14 proves
headlessly (field name `_csrf_token_<40-hex>`, POST 200, 15 mirrors)
and already categorises the fresh hosts (megaup, multiup, voe,
vinovo, vikingfile). FilePress new4 API (`FILEPRESS_API_BASE`) is
already in `host_resolvers.py` — the rt path stays CF-blocked per §15.4
and the new4 API is the working route.

## The one gap (live-proven, then fixed)

Live probe from the Mumbai VM on the §15 480p sample
(`vcloud.my/aldwwumlfasadfo`): `unwrap_vcloud` returned 2 links —
FSL R2 (`pub-473152b005b04008bfed486a9106e129.r2.dev/...`, the SAME
public R2 as §15) + Google Direct CDN via the 10Gbps hop — both direct
and via WARP (port 40000 listening; `RADD_WARP_PROXY=1` same 2 links,
different per-load googleusercontent token). NO PixelDrain entry.
A second probe fetched the token page and grepped it:
`pixeldrain.dev/u/JcDHqknx` and `pixeldrain.dev/u/negn6f` are present
(JcDHqknx is the §15 480p PixelServer id) and `pixeldrain.com` is
ABSENT from the token page entirely. Cause: the PixelDrain extraction
regex in `unwrap_vcloud` was `pixeldrain\.com`-only, so both live
PixelServer links were dropped. `unwrap_pixeldrain` itself is
host-agnostic (extracts the id, rebuilds the `.com` api URL), and
`_hubcloud_pixel_url` is host-agnostic too — only the vCloud gate was
blind to `.dev`.

Fix (one line + comment): `pixeldrain\.com` →
`pixeldrain\.(?:com|dev)` in the token-page regex, written as a
triple-quoted raw string per `Fast_Fetch/AGENTS.md` §6 rule 5.

## Tests

- New `DatabaseSaveTests.test_unwrap_vcloud_captures_pixeldrain_dev`
  in `Fast_Fetch/test_database.py`: token page with the two live
  `.dev` ids → both resolve to
  `https://pixeldrain.com/api/file/<id>?download`, FSL R2 still
  present. The new test FAILS on the old regex (proven via
  `git stash` on `fast_fetch.py` only) — it is not vacuous.
- Local: the 3 vCloud tests in `test_database.py` OK;
  `test_host_clearance.py` 50 tests OK.
- Backend CI on the branch (run id in the parent report).

## Queue changes from §15 (no code, recorded here)

- upfiles / filelions / vidhidevip: DEPRIORITISED — 0/2 fresh
  protector unlocks, Dec 4 links dead (404). Do not build their
  resolvers; the Vidhide direct `/v/` path (deep-review §6 item 3)
  is BLOCKED on a fresh live link.
- MixDrop: host ALIVE (homepage loads); only the one tested file was
  deleted. `unwrap_mxdrop` stays; a deleted file is not a dead host.
- desicinemas: WORKING; all current posts use groundbanks.net
  (`cinemas.php`) only, NO Vidmoly on 3/3. groundbanks.net is a new
  watch host to rank once a trace shows what `cinemas.php` loads.
- moviezguru WORKING (3/3 other posts load); vegamovies WORKING at
  vegamoviez.cv. Registry notes only — the registry is not touched
  in this task.
- ToonWorld4All (5 domains, 000) + UploadHub (HTTP 000) are DEAD
  after 3+ samples. FilePress rt path, savefiles, moviesdrive,
  PlayMogo, HindiAnimesZone, animetoonhindi stay BLOCKED — no
  resolvers built for them. Buzzheavier download JS, Castle other
  episodes, MixDrop file links, linkskeep, lplaygo, vinovo stay OPEN
  (need a browser session). mobilejsr needs a rendered fetch
  (Obscura) — plain-urllib CSRF fails on its JS shell; the resolver
  change is a rendered-fetch seam, still owed.
