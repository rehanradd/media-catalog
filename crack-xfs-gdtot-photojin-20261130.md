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
| `dl` svc, dl.indishare.cc | 3,330 (all active) | 3,330 | 26 active (total pending) | 26 |
| `dl` svc, dl.bdupload.in | 1,912 (all active) | 1,912 | 9 active (total pending) | 9 |
| gdtot | 78,353 (active 4,340, dead 73,815, expired 179, unverified 19) | 4,340 | 77,538 (active 2,798; state split pending) | 2,798 |
| gdflix (sibling, for reference) | — (active 13,051) | 13,051 | — (active 892) | 892 |
| photojin | 7,041 (all `unverified`, 0 active) | 0 active / 7,041 unverified | 0 | 0 |

Notes on the task's counts: the task's "~290k XFS" and "12,680 photojin"
do not reproduce as single live counts. Measured XFS-family total
(dl + uploadflix, both tables) is 140,459 rows, 108,917 live.
Photojin is 7,041 DS rows + 0 CAT rows + 20,172 `releases`
rows still carrying a photojin `intermediate_url` pointer
(`SELECT COUNT(*) FROM releases WHERE intermediate_url LIKE
'%photojin%'` = 20,172). The 12,680 figure matches no single live
count; the operative residual is the 7,041 unverified DS rows.

## 1. Generic XFS (uploadflix family) — CRACKED (pre-existing resolver, live-verified)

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
Remaining XFS work is the two dead siblings below (delete-prep, not
a resolver) plus the photojin build.

## 2. dl.indishare.cc — PROVEN-DEAD (parked domain)

- `https://dl.indishare.cc/oocx4lo8ci0f` (+ 2nd id): HTTPS 443 TLS
  reset, direct AND WARP; HTTP/80 answers nginx 404 for both ids.
- `http://dl.indishare.cc/` root: parked-domain page (4,730 B,
  "Send the parked domain's origin as the referrer so the market can
  attribute the visit to this domain's TLD").
- `https://indishare.cc/` apex: same 4,730 B parking page.
  Same file id on the apex → HTTP 404. No live domain for the ids.
- Scope: 3,330 DS-active + 26 CAT-active rows. Delete-prep only
  (see §5); the live uploadflix rows under service `dl` must NOT
  be touched — scope by URL domain, not by service.

## 3. dl.bdupload.in — PROVEN-DEAD (subdomain gone, apex repurposed)

- `dl.bdupload.in` does NOT resolve from the VM (only `bdupload.in`
  → 199.231.235.149). HTTPS direct: "Could not resolve host";
  via WARP: Proxy CONNECT aborted.
- `https://bdupload.in/qriq3li0vmx4` (same id on the apex):
  HTTP 200, 30,768 B — but the page is a torrent-search site
  ("Search torrents on dozens of torrent sites"), not the file
  host. The domain was repurposed.
- Scope: 1,912 DS-active + 9 CAT-active rows. Delete-prep only
  (see §5), scoped by URL domain.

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
CAT 2,798 active (full CAT state split pending — see §5).

## 5. Soft-delete prep (NOT applied — gate-owned)

Statements + rollback-CSV plan live in
`gdtot-indishare-bdupload-soft-delete-prep.sql` (same directory).
Rules:

- Scope by URL domain/host, never by bare service: `dl` holds live
  uploadflix rows that must survive. Predicates:
  - gdtot: `service = 'gdtot'` (DS) / `service = 'gdtot'` (CAT).
  - indishare: `service = 'dl' AND source_url/url LIKE
    '%indishare%'` (DS `source_url`, CAT `url`).
  - bdupload: `service = 'dl' AND source_url/url LIKE '%bdupload%'`.
- Target statuses only: DS `status IN ('active','unverified',
  'expired')` (already-`dead` rows need no change); CAT `state IN
  ('active','unchecked')` — exact CAT state counts to be recomputed
  at gate time from a fresh dump (background scan running on the VM
  into `/tmp/cat-host-states.txt`).
- Gate applies only after a backup, with a rollback CSV (row ids +
  prior status/state) dumped BEFORE the update, in both tables,
  and re-verifies 0 live rows for the three hosts afterwards.
  A later sweep must be watched for re-added rows.

## 6. photojin.study — CRACKED (resolver build in progress)

- `photojin.study/download/<id>` 301s to `photojin.garden`
  (domain rotated study → garden); the `/action` API host is
  the final origin.
- Full chain verified live from the Oracle VM (WARP egress),
  2026-11-30: landing 200 → form POST (access_token) 200 →
  `/action` POST `{"type":"DOWNLOAD_GENERATE","payload":
  {"uid","access_token"}}` → 200 JSON with `download_url`
  `https://lh3.googleusercontent.com/pw/AP1GczOZ...` → Range
  probe HTTP 200, `video/mkv`, 538,146,123 B (~513 MB).
- The existing `import_bolly4u.unwrap_photojin` is BROKEN for the
  rotated domain: it posts `/action` to the INPUT origin
  (`photojin.study`), which 301s to `photojin.buzz/action` and
  404s. Fix: post `/action` to the FINAL origin (garden), and
  add the missing serve-path resolver (`host_resolvers.
  unwrap_photojin` + `SERVICE_PHOTOJIN` + dispatch branch) so the
  7,041 unverified DS rows resolve on press instead of falling
  through to `unknown`.
- No countdown is enforced server-side (form POST works
  immediately); the per-load uid/token rotate, so the Google URL
  is a result, never stored durably.
