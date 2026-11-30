# 2026-11-30 — Crack DropGalaxy + VikingFile (loop-crack-dropgalaxy-vikingfile)

Branch `loop-crack-dropgalaxy-vikingfile` from origin/main `cb0c7f8d`
(full `cb0c7f8d5ae203041ba121ff0bf21f044753e496`, T3 gate tip).
Probes live from the Oracle VM egress (direct + WARP `127.0.0.1:40000`,
`warp=on`), 05:28–05:50 PKT 30 Nov 2026. Read-only DB queries only;
nothing written to the live DB, no service touched, no deletion applied.

## DropGalaxy — PROVEN DEAD (soft-delete PREPPED, not applied)

Catalog: 42,346 `download_sources` rows (active 42,029 / expired 205 /
unverified 112) across dropgalaxy.vip 33,186 / dgdrive.site 9,043 /
dgdrive.xyz 109 / dropgalaxy.com 8. `cat_links`: 42,290 rows (active
1,869 / dead 341 / expired 313 / unchecked 39,767). `final_url` ==
`source_url` on every sampled row (no separate resolved URL exists).

Evidence, every route:
- `dropgalaxy.vip/<id>` — PARKED (AboveDomains for-sale page, hatch +
  WARP egress; Oracle TCP 443 to .vip times out outright).
- `dropgalaxy.com/<id>` — live site, dead files: 301 to
  `/disk/11-2026/<id>`, then 200 "File Not Found" on 21/21 valid
  12-char ids (newest 5, oldest 5, mid-range 8, cross-domain id, 2
  .com-native ids). Other ids 404 outright.
- `dropgalaxy.biz/<id>` — 404. `dgdrive.xyz/<id>` — TLS handshake
  reset by peer, direct and WARP.
- `dgdrive.site/<id>` — JS challenge ("Joklen" JWT `?ch=1&js=...`) →
  302 to `http://ww547.dgdrive.site/?tkn=<static>` → 401 Forbidden
  every time, both egresses; direct egress answers 429 instead. No
  file page reachable by any stdlib chain.
- CORRECTION to the 2026-11-28 item-8 verdict ("dropgalaxy ALIVE ...
  same file codes live on dropgalaxy.vip"): .vip is now parked and
  the files are dead on .com. The `20261128-dropgalaxy-remap.md`
  plan (remap 16,028 rows to .vip) is moot — do not run it.
- Probe hygiene: an early mid-range batch used `substr(source_url,24)`
  and probed 4 truncated 10-char ids (404s) — discarded as invalid;
  the 21/21 above are all full 12-char ids re-pulled as whole URLs.

Soft-delete prep (gate-time, backup first — NOT applied here):
- Rollback CSVs generated on the VM (read-only SELECTs, 05:49–05:50):
  `/tmp/dg-rollback-download_sources.csv` (42,347 lines = header +
  42,346 rows, 6,748,625 B) and `/tmp/dg-rollback-cat_links.csv`
  (42,291 lines = header + 42,290 rows, 7,423,617 B). Both counts
  reconcile exactly with the measured table counts. Regen (VM):
  `sqlite3 /home/ubuntu/radd-stream-data/merged_catalog_20261025.db`
  with `.mode csv` + `.headers on`, selecting the id/release/source
  columns for `service='dropgalaxy'` from both tables (full column
  lists in the export script `/tmp/dg_rollback_export.sh`).
- Statements (apply at gate time only, after a fresh backup):
  `UPDATE download_sources SET status='dead' WHERE service='dropgalaxy';`
  `UPDATE cat_links SET state='dead' WHERE service='dropgalaxy';`
  then verify `SELECT COUNT(*) ... WHERE service='dropgalaxy' AND
  status/state IN ('active','unchecked')` is 0 in BOTH tables, and
  re-check after the next sweep (a sweep can re-add rows).
- Rollback: re-apply the per-row prior `status`/`state` from the CSVs.

## VikingFile — BLOCKED (Turnstile-gated, files alive, NOT dead)

Catalog: 26,466 `download_sources` rows (active 2,935 / dead 11,880 /
expired 6 / unverified 11,645), all `vikingfile.com/f/<10-char hash>`.
`cat_links`: 25,544 rows (active 2,684 / dead 9,514 / expired 46 /
unchecked 13,300).

Evidence:
- `vikingfile.com/f/<hash>` 302s to `vik1ngf1le.online/f/<hash>`:
  200, real file page (title + size, e.g. "Har Maidan Fateh (2026)
  ... 480p HDTC x264.mkv", 421.14 MB, video.js player, no `<source>`).
- Mint = one POST (`custom-9XDwrIR.js` `cloudflareCallback`): POST the
  file page with `cf-turnstile-response=<token>` → JSON
  `{"link": <direct URL>}` (also set as `<video>` src). Token is
  validated server-side: fake token → 400 `{"error":"bad captcha"}`;
  empty/missing token → the HTML page re-served. No download API
  exists (`/api` is upload-only); `/fast-download/<name>` is an ad
  trap (meta-refresh to `fbetlixgee.eu`); the 653 KB inline script
  holds no URLs (obfuscated ads, not file data).
- Liveness oracle `POST /api/check-file` (`hash[]=<hash>`, ≤100/call)
  works unauthenticated: newest 5/5 hashes exist (real names/sizes),
  oldest 5/5 exist:false. Host lives; old files rot.
- Verdict: BLOCKED, not dead — deleting 26k rows over a captcha would
  destroy live files. Unblock: a browser lane (or the app's WebView)
  that solves Turnstile, POSTs the real token, and banks the minted
  link; `unwrap_vikingfile(..., turnstile_token=...)` already runs
  that chain + Range probe when a token is supplied.

## Code (this branch)

- `Fast_Fetch/importers/host_resolvers.py`: `SERVICE_DROPGALAXY` /
  `SERVICE_VIKINGFILE`; `dropgalaxy_parse_url` / `is_dropgalaxy_url`
  (4 catalog hosts + `/disk/<MM-YYYY>/<id>`); `unwrap_dropgalaxy`
  (probe only — rewrites onto live .com, "File Not Found"/404/410 =
  dead, 429/401/403 = blocked, never mints); `vikingfile_parse_url` /
  `is_vikingfile_page`; `vikingfile_check_file` (check-file API);
  `verify_vikingfile_live` (Mega-style liveness oracle, never a URL);
  `unwrap_vikingfile` (check-file first: exist:false = dead; live +
  no token = blocked + challenge_required; token = mint + Range probe).
- `Fast_Fetch/fast_fetch.py`: resolve-ladder branches for both
  services after the filepress branch; `embed_from_verdict` only
  serves `status == "active"`, so blocked/dead verdicts mint nothing.
- `Fast_Fetch/importers/test_host_resolvers.py`: 25 new offline tests
  (fake fetch; fixtures are the hosts' real answers). Full module:
  **348 tests, OK** (was 323). `fast_fetch.py` import-check OK.
- `Fast_Fetch/test_database.py`: `_FakeResolvers` gained the two new
  `SERVICE_*` constants + `unwrap_dropgalaxy` / `unwrap_vikingfile`
  stubs (defaults dead / blocked, matching production). REQUIRED: the
  first CI run failed on `test_database.py` (21 failures, all
  `test_resolve_live_source_*` with `stale_probe_failed`) because the
  ladder reads `hr.SERVICE_DROPGALAXY` before the branches the fake
  covers — a missing attribute aborts the whole dispatch (the fake's
  own comment at the `is_animahd_player` stub says so). Fixed in the
  follow-up commit; local `test_database.py` 245 tests OK after it.
- CI: Backend run 46331510560 on a961eaf4 FAILED (test_database.py,
  above); Android run 46331517444 on a961eaf4 SUCCESS. Backend
  re-dispatched on the fix tip (run ID in the follow-up commit note).
- No registry change: `host_registry` has no entry for either host,
  so `_rewrite_host` passes URLs through unchanged.
