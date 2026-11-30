# Crack-or-delete: generic XFS, gdtot, photojin.study — 2026-11-30

Branch: `loop-crack-xfs-gdtot-photojin` (base `cb0c7f8d`).
All live probes from the Oracle VM (`ubuntu@raddstream.duckdns.org`),
DB `/home/ubuntu/radd-stream-data/merged_catalog_20261025.db`,
read-only queries only. No deletion applied; no live tree touched.

## Live row counts (measured 2026-11-30 ~05:30–06:00 PKT)

Service is the host key (census method). `dl` rows split by URL domain.

| Host | DS total | DS live | CAT total | CAT live |
|---|---|---|---|---|
| uploadflix (`uploadflix` svc) | 15,002 (active 3,244, unverified 11,757, expired 1) | 3,244 | 14,450 (active 779, unchecked 13,622, dead 36, expired 13) | 779 |
| `dl` svc, 1uploadflix.net | 52,611 active DS | 52,611 | 46,770 active CAT | 46,770 |
| `dl` svc, dl.uploadflix.com | 223 active DS | 223 | — | — |
| `dl` svc, dl.indishare.cc | 3,330 (all active) | 3,330 | 3,329 rows, 26 active | 26 |
| `dl` svc, dl.bdupload.in | 1,912 (all active) | 1,912 | 1,912 rows, 9 active | 9 |
| gdtot | 78,353 (active 4,340, dead 73,815, expired 179, unverified 19) | 4,340 | 77,538 (active 2,798, dead 74,408, expired 332, unchecked 0) | 2,798 |
| gdflix (sibling, for reference) | — (active 13,051) | 13,051 | — (active 892) | 892 |
| photojin | 7,041 (all `unverified`, 0 active) | 0 active / 7,041 unverified | 0 | 0 |

Notes on the task's counts: the task's "~290k XFS" and "12,680 photojin"
do not reproduce as single live counts. Measured XFS-family total
(services dl/dl1/dl9/fs/uploadflix/indishare/bdupload, both tables,
all statuses) is ~96,505 DS + ~87,104 CAT ≈ 184k rows (approximate:
the dl1/dl9/fs CAT scan (`/tmp/cat-dl19fs.txt` on the VM) resolved
after the first draft — desiupload CAT 35,300 rows, jiocloud CAT
3,866 rows, CAT by service dl1 3,683 / dl9 9,497 / fs 1,593; the
URL-based desiupload/jiocloud totals span services beyond dl1/dl9/fs,
so the ~184k family total is not recomputed from them). Photojin is
7,041 DS rows + 0 CAT rows + 20,172 `releases` rows still carrying a
photojin `intermediate_url` pointer (`SELECT COUNT(*) FROM releases
WHERE intermediate_url LIKE '%photojin%'` = 20,172). The 12,680
figure matches no single live count; the operative residual is the
7,041 unverified DS rows.

## 1. Generic XFS — uploadflix CRACKED (live); all sibling families PROVEN-DEAD

The "generic XFS" population is the `dl`/`dl1`/`dl9`/`fs` service
family plus `uploadflix`/`indishare`/`bdupload` services. Full domain
census of live DS rows (2026-11-30): uploadflix domains are the only
live ones; every sibling domain is dead (details §2–§3).

### 1a. uploadflix — CRACKED (pre-existing resolver, live-verified)

The generic XFS doFree resolver already exists
(`Fast_Fetch/importers/host_resolvers.py::unwrap_uploadflix`,
Session 104b) and is wired in the serve path
(`fast_fetch.py` uploadflix branch matches service `uploadflix` or
`uploadflix` in the URL, so `dl`-service uploadflix rows route too).

Live verification 2026-11-30 (repo resolver, Oracle VM, WARP egress,
`RADD_WARP_PROXY=1`, Range probe is the gate evidence):

- `https://1uploadflix.net/mayxrkcx4oh5` → active, HTTP 206,
  `application/octet-stream`, 2,916,424,475 B, matroska container,
  final `https://cloud.uploadflix.net:8080/d/...`
- `https://1uploadflix.net/lkufg7st6exm` → active, HTTP 206,
  1,455,788,516 B, matroska, `https://web.uploadflix.net:8080/d/...`
- `https://1uploadflix.net/2vvslmc05n1d` → active, HTTP 206,
  1,806,432,032 B, matroska, `https://global.uploadflix.net:8080/d/...`

3/3 live. No new resolver needed for uploadflix itself.

## 2. indishare family — PROVEN-DEAD (every domain)

- `dl.indishare.cc` (3,330 DS-active): HTTPS 443 TLS reset, direct
  AND WARP; HTTP/80 nginx 404 for 2 ids. Root + `indishare.cc`
  apex: parked-domain page (4,730 B, referrer-attribution
  parking template). Same id on the apex → 404.
- `www.indishare.org` (707 DS): resolves to 185.53.179.113
  (parking range); HTTPS times out direct + WARP + hatch egress,
  HTTP/80 empty reply (3 failure modes, 2 egresses).
- `dl6.indishare.info` (6,939 DS, unverified) and
  `dl9.indishare.info` (9,187 DS-active): host alive, but 4/4
  sampled ids answer HTTP 403 "File Not Found — Indishare".
- `files.indi-share.com` (329 DS): HTTP 403 (registry said
  dl6 → files.indi-share.com; the target 403s too).
- `dl1.indishare.in` (2,066 DS-active): HTTPS reset; HTTP/80
  answers 200 with 45 B `<error>Request could not be processed
  </error>` for 2 ids.
- `www.indishare.me` (8 DS): HTTP 200 JS-challenge page
  ("Loading..." + JWT `?ch=1&js=...`), no file page — bot-check,
  not a file. Thin spot (8 rows): a device-browser check could
  confirm, but every sibling domain is dead and the challenge
  is the host's bot filter, not a file.
- CAT (URL-based): 15,604 rows (active 84, dead 403, expired 22,
  unchecked 15,095) across services dl/dl1/dl9/indishare.

## 3. bdupload family + desiupload + jiocloud — PROVEN-DEAD

- `dl.bdupload.in` (1,912 DS-active): subdomain does NOT resolve
  from the VM; HTTPS "Could not resolve host", WARP CONNECT aborted.
- `bdupload.in` apex: HTTP 200, 30,768 B — a torrent-search site
  ("Search torrents on dozens of torrent sites"), not the file
  host. Domain repurposed.
- `bdupload.asia` (638 DS-active): resolves to parking IP
  103.224.182.253 (same /24 as parked gdtot.eu); port 80 serves
  the AboveDomains "This domain may be for sale" page.
- `bdupload.info` (1 DS): same for-sale template (6,990 B).
- `fs.bdupload.pw` (1,593 DS-active): loads the AboveDomains
  forsale.min.js — parked.
- `dl1.desiupload.to` (1,620 DS-active): resolves to
  203.161.32.252 / 104.219.250.37 — the SAME IPs as parked
  dl.indishare.cc; HTTPS TLS reset + HTTP/80 nginx 404, 2/2 ids.
- `dl1.jiocloud.one` (3 DS, direct `http://.../2:/...mkv` file
  links): empty reply from server. Dead.
- CAT (URL-based): bdupload 4,144 rows (active 43, dead 23,
  expired 4, unchecked 4,074) across services bdupload/dl/fs;
  desiupload CAT 35,300 rows (active 81, dead 4,044, expired
  17,189, unchecked 13,986); jiocloud CAT 3,866 rows (active
  1,407, dead 24, expired 268, unchecked 2,167).

## 4. gdtot — PROVEN-DEAD (parked old domains, sourceless successor)

Old domains (oldest live rows):

- `new.gdtot.pm/file/1120287057`: HTTP 200, 6,990 B — "This domain
  is for sale" parking page.
- `new.gdtot.in/file/833324076`: HTTP 200, 975 B — AboveDomains
  "This domain may be for sale".
- `new.gdtot.eu/file/1038022672`: HTTP 302 → `ww16.gdtot.eu`
  (parking pattern), then TLS reset on follow.
- `gdtot.com` / `new.gdtot.com`: TLS reset (SSL_ERROR_SYSCALL),
  direct and WARP.

Current-family domains (newest live rows):

- `new26.gdtot.dad` / `new6.gdtot.dad`: resolve to parking IPs
  103.224.182.250 / .253 (same /24 as parked `.eu`); 443 reset
  direct + WARP + hatch egress (25 s timeout); port 80 serves a
  provider "Error. Page cannot be displayed" page.

Successor (found via web search; same file ids):

- `gdtot.vip` (created 2026-05-27, Cloudflare, ~4.6K visitors/day):
  file pages load HTTP 200 with real metadata, e.g.
  `https://gdtot.vip/file/51638345850` → title "GDToT
  Hindi.English.Esub.Vegamovies.to.mkv", size 321,308,371.
  The page is JS-gated: a 15 s countdown, then
  `fetch('/dl.php?code=<id>&prepare=1&hash=<random>&cfs=<random>')`
  with `credentials: 'same-origin'`, JSON `{url|direct_url|
  download_url}`.
- BUT the backend answers `{"ok":false,"error":"Download source
  not found"}` HTTP 404 for 10/10 sampled codes spanning
  newest→oldest rows (51638345850, 410069931, 347879141,
  6567559084, 3094558646, 952619077, 370825347, 99702115731,
  833324076, + the first probe), across all `/dl.php` param
  variants (bare code, +prepare, +hash/cfs). The records exist
  (pages render with title/size) but no download source is
  attached to any of them. The sweep had already marked
  73,815 / 78,353 DS gdtot rows dead.
- Caveat noted: the page offers Login/Register; anonymous
  downloads returning "source not found" is the server's answer
  to the exact flow the page's own button uses, and 10/10
  uniformity across all row vintages is host-level evidence, not
  one dead link. A device-browser click is a cheap optional
  confirmation before the gate applies the delete — it cannot
  change the server's stored-source answer for these codes.

Scope: DS 4,340 active + 19 unverified + 179 expired = 4,538 rows;
CAT 2,798 active + 0 unchecked + 332 expired = 3,130 target rows
(74,408 already dead).

## 5. Soft-delete prep (NOT applied — gate-owned)

Statements + rollback-CSV plan live in
`gdtot-indishare-bdupload-soft-delete-prep.sql` (same directory).
Rules:

- Scope by URL domain/host, never by bare service: `dl`/`dl1`/
  `dl9`/`fs` hold live uploadflix rows that must survive, and the
  dead families span services (`indishare` URLs sit under
  dl/dl1/dl9/indishare; `bdupload` URLs under bdupload/dl/fs).
  Predicates (DS `source_url`, CAT `url`):
  - gdtot: `service = 'gdtot'`.
  - indishare: `LIKE '%indishare%' OR LIKE '%indi-share%'`
    (the hyphenated `files.indi-share.com` does NOT match
    `%indishare%`, so both spellings are needed; covers
    dl.indishare.cc, www.indishare.org, dl6.indishare.info,
    files.indi-share.com, dl1.indishare.in, dl9.indishare.info,
    www.indishare.me).
  - bdupload: `LIKE '%bdupload%'` (dl.bdupload.in, bdupload.in,
    bdupload.asia, bdupload.info, fs.bdupload.pw).
  - desiupload: `LIKE '%desiupload%'`. jiocloud: `LIKE '%jiocloud%'`.
- Target statuses only: DS `status IN ('active','unverified',
  'expired')` (already-`dead` rows need no change); CAT `state IN
  ('active','unchecked','expired')`. Measured targets:
  - DS: gdtot 4,538; indishare 22,251 (dl 3,330 + indishare-svc
    7,668 + dl1.in 2,066 + dl9 9,187); bdupload 4,144 (dl 1,912 +
    bdupload-svc 639 + fs 1,593); desiupload 1,620; jiocloud 3.
    DS total 32,556.
  - CAT: gdtot 3,130 (active 2,798 + expired 332); indishare
    15,179 (active 84 + unchecked 15,095); bdupload 4,117
    (active 43 + unchecked 4,074); desiupload 31,256 (active 81
    + unchecked 13,986 + expired 17,189); jiocloud 3,842
    (active 1,407 + unchecked 2,167 + expired 268).
    CAT total 57,524. (Note: jiocloud CAT dwarfs its DS — 3,866
    CAT rows vs 3 DS rows; CAT holds ledger links DS never got.)
  - Recompute ALL counts at gate time from a fresh dump; a
    mismatch vs the rollback CSV row counts is a STOP.
- Gate applies only after a backup, with a rollback CSV (row ids +
  prior status/state) dumped BEFORE the update, in both tables,
  and re-verifies 0 live rows for the dead families afterwards.
  A later sweep must be watched for re-added rows.
- Control group that must be UNCHANGED: uploadflix rows
  (`source_url LIKE '%uploadflix%'`, DS active 58,089+3,244).

## 6. photojin.study — CRACKED (resolver built, tests added)

- `photojin.study/download/<id>` 301s to `photojin.garden`
  (domain rotated study → garden); the `/action` API host is
  the final origin.
- Full chain verified live from the Oracle VM (WARP egress),
  2026-11-30: landing 200 → form POST (access_token) 200 →
  `/action` POST `{"type":"DOWNLOAD_GENERATE","payload":
  {"uid","access_token"}}` → 200 JSON with `download_url`
  `https://lh3.googleusercontent.com/pw/AP1GczOZ...` → Range
  probe HTTP 200, `video/mkv`, 538,146,123 B (~513 MB).
- The old `import_bolly4u.unwrap_photojin` posted `/action` to the
  INPUT origin (`photojin.study`), which 301s to
  `photojin.buzz/action` and 404s. Fixed in this branch: it posts
  to the generate page's own origin (garden). New serve-path
  resolver `host_resolvers.unwrap_photojin` + `SERVICE_PHOTOJIN`
  + `fast_fetch.py` dispatch branch + `photojin.study` →
  `photojin.garden` host-registry entry, so the 7,041 unverified
  DS rows resolve on press instead of falling through to `unknown`.
- No countdown is enforced server-side (form POST works
  immediately); the per-load uid/token rotate, so the Google URL
  is a result, never stored durably.

## 7. Local tests (2026-11-30, hatch, stdlib only)

- `test_host_resolvers` 333/333 (incl. 8 new `TestUnwrapPhotojin`)
- `test_host_registry` 44/44 (seed counts incl. photojin entry)
- `test_bolly4u_import` 17/17 (incl. strengthened garden-origin assert)
- `test_database` 245/245 (1 skipped)
- `test_docs_invariants` 22/22 (CONTINUITY rotation + count claim)
- Lesson: the new dispatch branch reads `hr.SERVICE_PHOTOJIN`,
  which `test_database._FakeResolvers` lacked — 29 routing tests
  failed (`stale_probe_failed` fall-through) until the fake
  mirrored the real module (constant + `unwrap_photojin` stub).
  Any future resolver must update the fake in the same commit.
- No deletion applied. No live DB written. No gate, no merge —
  CI + gate are the parent's call from here.
