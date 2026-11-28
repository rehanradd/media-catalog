# Phase 5 census — resolver coverage, refreshed 2026-11-29 ~03:00 PKT

Read-only refresh of the plan-time census. Two scans of the live DB over SSH,
`sqlite3 "file:/home/ubuntu/radd-stream-data/merged_catalog_20261025.db?mode=ro"`
— never a plain copy, no live writes. Scan 1: `GROUP BY service` (11 s, VM load
3.60, sweep + autocrawl merge running). Scan 2: one streaming pass keeping the
first 2 `source_url`s and the top-3 URL hosts per service with ≥1,000 rows
(VM load 1.84). Raw ranking: `/tmp/phase5-census.txt` on the Oracle VM
(also `/tmp/phase5-census.txt` on hatch); samples: `/tmp/phase5-samples.txt`.

## Headline

| | services | rows | share |
|---|---|---|---|
| Total `download_sources` | 831 | 4,782,947 | 100% |
| COVERED — routed by the JIT dispatch or Stage-1 | 89 | 2,694,575 | 56.3% |
| MISS — no resolver route | 742 | 2,088,372 | 43.7% |
| MISS services with ≥1,000 rows | 139 | 2,039,405 | 42.6% |
| Top-30 MISS services | 30 | 1,491,708 | 31.2% |

Plan-time census was 53 services / 1,907,829 rows WITH resolvers and 540 /
1,730,999 WITHOUT (3,638,828 rows total). The catalog has since grown by
+1,144,119 rows. The 53 → 89 gap is definition, not growth: the plan counted
strict unwrappers; this refresh counts every service LABEL the serve path
actually routes — the 32 StreamWish mirror labels, the aliases
(`themoviebox`, `google_drive`, `mixdrop`), the URL-marker routing (a
`hubcloud-ist` row routes on the `hubcloud` in its URL, a `gd-mirror` row on
its `streams.iqsmartgames.com` host), the Stage-1-only labels (`1fichier`,
`hubdrive`, `megaup`, `bbupload`, `superduperload`, `modiplay`,
`fastdl-beer`), and `filepress` (JIT-only — it is missing from
`RESOLVER_BY_SERVICE`). Distinct unwrapper functions are still only ~37–40.
"Covered" here means *routed*, not *proven live*.

## Host-corrected estimate (labels lie; hosts decide)

Two corrections, both exact from the host counters in scan 2:

* MISS labels whose bulk routes anyway (+157,656 rows): `google_cdn` —
  105,042 of 118,124 rows are `vcloud.my` URLs (routed by the `vcloud`
  marker; residual genuinely MISS is `photojin.study`, 12,680); `dl` —
  52,614 of 58,078 rows are `1uploadflix.net` (routed by the uploadflix
  branch, which names the `dl` label explicitly; residual 5,464).
* Covered labels whose rows do NOT route (−177,266 rows): `hubcloud`
  (35,509), `filepress` (55,446), `gdflix` (25,791), `mega` (60,520) rows
  point at `archive.toonworld4all.me/redirect/<hex>` — a Cloudflare-challenged
  redirector (probed 03:0x PKT: HTTP 200 challenge page, `mirrored.to`
  named in the body). No dispatch branch matches it, so those rows are
  unrouted despite their covered label.

Host-corrected: covered ≈ 2,674,965 rows (55.9%), MISS ≈ 2,107,982 (44.1%).

## Top-30 MISS (label rows; see notes — some labels are mixed)

| # | service | rows | real hosts (scan 2) | verdict |
|---|---|---|---|---|
| 1 | javmost | 281,097 | www.javmost.ws (all) | TRIAGE — adult site-label, not a file host. Page (200, 69 KB) carries only same-host iframes; no third-party embeds. A resolver would be a JAV page scraper — out of scope this window, adult-gate review owed. Rows stay flagged. |
| 2 | google_cdn | 118,124 | vcloud.my 105,042; photojin.study 12,680 | MIXED — vcloud bulk already routes; residual photojin.study (file host, `/download/<id>`) is a genuine MISS, ~12.7k rows. |
| 3 | mobilejsr | 110,426 | mobilejsr.com (all) | DONE — already fully dead in the table (0 active, Phase 2). No action. |
| 4 | res.cloudinary.com | 92,994 | res.cloudinary.com (all) | TRIAGE — `.vtt` subtitle files (`…/Player Uncut/1.ar.vtt`), direct URLs. Not video; no stream resolver. |
| 5 | gdtot | 78,356 | new26.gdtot.dad 65,229; new.gdtot.eu 2,755 | BLOCKED — `new.gdtot.eu` and `new26.gdtot.dad` both connection-timeout from Oracle egress (15 s). Whole gdtot family ≈ 92,052 rows incl. `newN` labels. Needs second-egress check; no plain-HTTP resolver provable from here. |
| 6 | jiofiles | 59,280 | movienestbd.click 58,697 | DEAD LINKS, host alive — `.click` 301s to `movienestbd.best/<id>`, which 404s (2 ids sampled). Shortener targets gone; sweep marks rows dead. No mass delete on 2 samples. |
| 7 | dl | 58,078 | 1uploadflix.net 52,614 | MIXED — bulk routes via uploadflix marker (see above); residual 5,464 (indishare/bdupload) MISS. |
| 8 | clicknupload | 52,987 | clicknupload.cam/club/cfd | MISS — XFS-style file host. Candidate for a generic XFS resolver (see §XFS). |
| 9 | filmyzilla_server | 46,372 | filmdb.in 33,258; filmyzilla75.com 13,114 | ENDPOINT DEAD — `filmdb.in/download/<id>/server_1` 301s host-wide to a bare homepage (`filmyzillas.info`, `hdfilms.red`, 2 ids). Host answers, so NOT a soft-delete candidate; the stored download endpoint is gone. Successor site needs its own `/server/` investigation. With `fzcdn` (33,258, same host) = 79,630 rows. |
| 10 | dropgalaxy | 42,346 | dropgalaxy.vip 17,158; dgdrive.pro 16,028; dgdrive.site 9,043 | ALIVE, no resolver — Phase 2 proved `.vip` alive; `dgdrive.pro` dead (remap owed, separate branch). Crack candidate. |
| 11 | direct | 41,720 | luluvdo.com, wlinksi.site, i.imageflix.cam, updown.cam | TRIAGE — junk-drawer label, heterogeneous small hosts. No single resolver. |
| 12 | doodstream | 39,948 | doodstream.com (all) | BUILD — unwrapper exists + tested; the JIT chain never calls it (only gap of its kind). Wiring it covers the doodstream family ≈ 70,605 rows (see §Build). Host is CF-challenged from Oracle egress (playmogo 403 Just-a-moment; doodstream.com conn reset), so live yield is unproven from here — the wiring is still correct and the verdict becomes honest `blocked` instead of `no_unwrapper`. |
| 13 | mediafire | 38,005 | www.mediafire.com (all) | BLOCKED — 403 Cloudflare Just-a-moment from Oracle egress. No plain-HTTP resolver provable from here. |
| 14 | appdrive | 35,863 | archive.toonworld4all.me 35,848 | BLOCKED — behind the CF-challenged redirector (see host-corrected note). |
| 15 | desiupload | 35,188 | desiupload.co 34,807 | MISS — XFS-style file host. XFS candidate. |
| 16 | fzcdn | 33,258 | filmdb.in (all) | Same as #9 (filmdb.in endpoint dead). |
| 17 | sub.cdnauto.xyz | 32,692 | sub.cdnauto.xyz (all) | TRIAGE — `.vtt` subtitles, direct URLs. Not video. |
| 18 | uploadhub | 28,473 | uploadhub.dad 22,853 | MISS — XFS-style file host. XFS candidate. |
| 19 | vupload | 26,717 | vupload.com (all) | MISS — XFS-style file host. XFS candidate. |
| 20 | vikingfile | 25,778 | vikingfile.com (all) | ALIVE, no resolver (Phase 2). Crack candidate. |
| 21 | hexload | 24,447 | hexload.com (all) | MISS — XFS-style file host. XFS candidate. |
| 22 | sendnow | 23,641 | send.now (all) | MISS — SendCM family. Crack candidate (with `send`, 23,585, same hosts). |
| 23 | send | 23,585 | send.now 12,683; send.cm 10,850 | Same as #22; combined 47,226 rows. |
| 24 | dl6 | 22,917 | files.indi-share.com 22,915 | MISS — indishare file host. |
| 25 | ddownload | 22,064 | ddownload.com (all) | MISS — XFS-style file host. XFS candidate. |
| 26 | userscloud | 19,803 | userscloud.com (all) | MISS — XFS-style file host. XFS candidate. |
| 27 | linkrit | 19,750 | linkrit.com (all) | TRIAGE — bridge/shortener (`/linkspw/drive/embed.php`, `/torrent/`). Not a file host. |
| 28 | linkskeep | 19,389 | new2.linkskeep.lat (all) | TRIAGE — bridge (`/view/<id>`). Not a file host. |
| 29 | do7go.com | 19,351 | playmogo.com (all) | BUILD — doodstream family (see #12). |
| 30 | gateway | 19,059 | fastilinks.beauty (all) | TRIAGE — bridge (`/view/<id>`). Not a file host. |

## §XFS — the generic win behind the list

`clicknupload`, `desiupload`, `uploadhub`, `vupload`, `hexload`,
`ddownload`, `userscloud`, `frdl` (17,302), `uptomega` (12,454),
`uploadbuzz` (11,275), `usersdrive` (10,514), `uploadever` (9,559),
`videobin` (7,643), `dailyuploads` (6,993), `clickndownload` (5,843) and
kin are one family: XFileSharing-style file hosts (`/<id>` file page, form
POST, direct link). One generic XFS resolver, proven against one host's live
page shape and keyed by a host allow-list, would cover ≈ 290k rows. NOT
built this window (no live page shape was captured — every XFS host above is
unprobed from Oracle egress); it is the highest-value follow-up. Note
`uploadflix` was already cracked as "generic XFS doFree" (Session 104b) —
that code is the starting point.

## §Build — what this phase builds

1. **Doodstream JIT wiring** (this branch): `unwrap_doodstream` exists in
   `host_resolvers` (recognition + full chain already tested) and is in
   `SERVICE_RESOLVERS` + `RESOLVER_BY_SERVICE`, but `resolve_live_source`'s
   elif chain has NO doodstream branch — `resolve_service` is called nowhere
   in the serve path, so the unwrapper is unreachable at play time. Adding
   the branch (mirroring the gofile branch) routes `doodstream` (39,948) +
   `do7go.com` (19,351, playmogo.com) + `do7go` (1,633) + `dood` (7,582) +
   `dooood` (1,008) + `playmogo` (1,083) = 70,605 rows. The regex additions
   cover `dood.yt` (729 of the `dood` rows) and `dooood.com` (all 1,008
   `dooood` rows), which the old regex missed.
2. **Direct-media identity resolver** (this branch): `aryzap-vod` (10,860,
   all `unverified`, permanent) and `bcdnxw.hakunaymatata.com` (4,862, all
   `unverified`, temporary) store URLs that ARE the media (`.m3u8` /
   signed `.mp4`) yet hit `no_unwrapper`. `unwrap_direct_media` returns the
   stored URL as `final_url` and lets the existing Range probe prove it
   (`probe_range` already counts HLS masters as active). 15,722 rows.
   (`chat.imostatic.com`, `hlscdn.vip`, `hugh.cdn.rumble.cloud` are direct
   media too but already `active` in the table — no action.)
3. **embedpk.net soft-delete PREP** (this branch, NOT applied):
   `embedpk.net` is NXDOMAIN from a public resolver (Google DoH status 3) —
   the domain does not exist, so it cannot answer from any egress: 16,338
   rows, proven dead. Script + rollback-CSV generator on the branch;
   application stays a gated operation with a backup first.

## Live-probe evidence (Oracle VM egress unless noted)

| probe | result |
|---|---|
| `doodstream.com/e/iv2ktjzlcnm8` | conn reset (curl 35) |
| `playmogo.com/e/iv2ktjzlcnm8` | 403, Cloudflare Just-a-moment challenge |
| `embedpk.net/embed-renr9wsit44n.html` | DNS failure on VM; NXDOMAIN via Google DoH (hatch) |
| `new1.filesdl.co/cloud/<token>` | 403, Cloudflare challenge (8× challenge, 5× cloudflare) — filesdl is challenge-blocked; the hubcdn "Preparing Download" note already says the asset lives on filesdl behind a JS challenge. No plain resolver. |
| `new.gdtot.eu/file/1021705764`, `new26.gdtot.dad/file/1021705764` | connection timeout (15 s) both |
| `filmdb.in/download/102120/server_1` | 301 → `https://filmyzillas.info/` (200); second id → 301 → `https://hdfilms.red/` — host-wide redirect, endpoint dead |
| `movienestbd.click/68e24af8bc336a08aa3630bd` (+1 more id) | 301 → `movienestbd.best/<id>` → 404 |
| `www.mediafire.com/?ksyki0bi4xyxs4f` | 403, Cloudflare Just-a-moment challenge |
| `www.javmost.ws/DAL-013-REDUCING-MOSAIC/` | 200, 69 KB; only same-host iframes |
| `archive.toonworld4all.me/redirect/<hex>` (×2) | 200, Cloudflare challenge page (`mirrored.to` named) — redirect target unrecoverable from Oracle egress |

## Triage notes (no build)

* Subtitle rows are not video: `res.cloudinary.com` (92,994 `.vtt`),
  `sub.cdnauto.xyz` (32,692 `.vtt`). Direct URLs; no stream resolver.
* Site-label rows are not file hosts: `javmost` (adult, see table),
  `csplayer` (9,674, dramacool.li episode pages), `dramadog` (5,723),
  `bridge` (10,771, pagalmovies pages), `megacartoons` (2,902),
  `1vegamovies` (1,920, bare homepage), `5centscdn` (3,429, harpalgeo.tv
  program pages).
* Bridges/shorteners, not file hosts: `linkrit`, `linkskeep`, `gateway`
  (fastilinks.beauty), `tw4all_worker` (3,844, workers.dev redirect),
  `mfdl.store` (4,214), `linkshub` (2,004), `mirrorace` (1,204),
  `cloudflare_worker` (1,196, photolinx.beauty).
* Torrents are not streams: `torrent` (6,155 `.torrent` files).
* `linkszilla` has an unwrapper but only at import time
  (`unwrap_linkszilla` called from the extractor, never from
  `resolve_live_source`) — 2 rows, negligible.
* `mobilejsr` already fully dead in the table; `dropgalaxy`'s `dgdrive.pro`
  rows (16,028) are a remap, not a delete (separate branch, Phase 2).
* `new1.filesdl.co` (17,132) + `new6.filesdl.site` (1,035) +
  `new1.filesdl.in` (2,489) share hubcdn's `/cloud/<token>` shape but are a
  DIFFERENT gateway (filesdl, CF-challenged) — `unwrap_hubcdn` correctly
  refuses them (`is_hubcdn_cloud_page` is hubcdn.io-only). Not extendable
  without clearance.
