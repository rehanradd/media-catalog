# Second-egress re-check of the down registry sites — 2026-11-29 (backend loop)

Re-check of every site the daily registry probe called "down" on 28 Nov
(`Fast_Fetch/checkpoints/20261128-domain-map.md`: 33 registry sites — 23
active, 8 down, 2 unverifiable; down sites hold 79,093 live posts).
Probes ran 02:52–02:57 PKT 29 Nov 2026 (21:52–21:57 UTC 28 Nov), read-only:
plain `curl` GET of each site's homepage only, `--max-time 20`, browser UA,
no download followed, no writes anywhere, no gate actions.

## Dropgalaxy exclusion — premise does not match the map

The assignment said the 8th down site is dropgalaxy, being remapped to
dropgalaxy.vip. **Dropgalaxy does not appear in the domain map at all**
(`grep -i dropgalaxy` over `20261128-domain-map.md`: zero hits; it is not
one of the 33 registry sites). It is a *link host*, not a registry site:
Phase 2 item 8 verdicts (`20261128-phase2-host-verdicts.md`, 28 Nov
21:50–22:00 PKT) found dropgalaxy ALIVE from Oracle egress (200s, 429s,
resets), with `dgdrive.pro` dead everywhere (SERVFAIL) and the same file
codes returning 200 on dropgalaxy.vip — a migration, with a remap of
16,028 `dgdrive.pro` rows to dropgalaxy.vip owed on a separate branch.
So there was no dropgalaxy entry to exclude from the down list. Rather
than drop one of the 8 registry-down sites arbitrarily to force the
count to 7, **all 8 were re-checked**; the discrepancy is flagged here
for the coordinator.

## Egresses

| Egress | How | Exit IP seen |
|---|---|---|
| (a) Oracle VM direct | plain `curl` from the VM | 92.4.95.252 |
| (b) Oracle VM via WARP | `curl --proxy socks5h://127.0.0.1:40000` (HTTP proxy form gives the same exit IP) | 104.28.200.96 |
| (c) Hatch VM | `curl` from this machine (egress proxy, short timeouts) | 2a04:4e41:14:3a49::b8de:3a49 (IPv6) |

WARP note: `warp-cli --accept-tos status` → Connected, network healthy,
Always On: true — but the mode is **WarpProxy on port 40000**, so plain
`curl` on the VM does NOT go through WARP (egress stays 92.4.95.252);
the WARP path needs the explicit `--proxy`. The "on vs off" comparison
below is therefore proxy-path vs direct-path. The daemon was **never
toggled** (no `warp-cli disconnect`/`connect`): with Always On true and
other work on the box, flipping the daemon to test a curl was not worth
the risk. `warp-svc` + `wg0` are up; tunnel protocol MASQUE.

Method note: real content vs block page was judged on HTTP status +
body: a real homepage title + a body of tens of KB–MB that is
byte-identical across independent egresses is real content; a
Cloudflare "Just a moment..." / "One moment, please..." page or a
25-byte "Your request was blocked." is a block. The re-check used a
browser UA; the daily probe's UA may differ, which is one hypothesis
for why it called these sites down (see follow-ups).

## Verdicts

| Site | Registry base | Live posts | Hatch | Oracle direct | Oracle via WARP | Verdict |
|---|---|---|---|---|---|---|
| 10xflix | https://10xflix.beer | 7,082 | 200, 17,745 B, real title | 200, 17,745 B, identical | 200, 17,745 B, identical | **LIVE** everywhere |
| animeworld | https://animeworld.live | 0 | 200, 121,329 B, real title | 200, 121,329 B, identical | 000, SOCKS host-unreachable (see below) | **LIVE** (WARP-path artifact, not dead) |
| dramadog | https://dramadog.app | 130 | 403 Cloudflare challenge "Just a moment..." (3,284 B; re-probe 1,919 B) | 403 challenge, 5,669 B | 403 challenge, 5,669 B, identical | **BOT-FILTERED** on all 3 egresses |
| harpalgeo | https://www.harpalgeo.tv | 506 | 200, 322,384 B, real title | 200, 322,384 B, identical | 200 but Cloudflare "One moment, please..." interstitial, 12,016 B | **LIVE** (WARP egress gets the challenge interstitial) |
| hdtvb | https://hdboss.in | 3,732 | 301 → https://hdhubs.in/ | 301 → https://hdhubs.in/ | 301 → https://hdhubs.in/ | **MOVED** → hdhubs.in (200, 171,246 B, identical on all 3 egresses) |
| megacartoons | https://www.megacartoons.net | 12 | 200, 138,168 B, real title | 200, 132,435 B, real title | 200, 132,435 B, identical | **LIVE** everywhere |
| movienestbd | https://movienestbd.best | 4,264 | 403 "Your request was blocked." 25 B, Cloudflare (re-probe identical) | 200, 257,883 B, real title | 200, 257,883 B, identical | **LIVE** on Oracle; bot-filtered on hatch egress only |
| themoviebox | https://themoviebox.xyz | 63,367 | 200, 1,661,098 B, real title | 200, 1,654,020 B, real title | 200, 1,654,020 B, identical | **LIVE** everywhere |

Totals: **0 of 8 confirmed dead.** 6 live outright (75,231 posts:
10xflix 7,082 + animeworld 0 + harpalgeo 506 + megacartoons 12 +
movienestbd 4,264 + themoviebox 63,367); 1 moved (hdtvb, 3,732 posts);
1 bot-filtered (dramadog, 130 posts). The 79,093 "down" posts are
accounted for: 75,231 + 3,732 + 130 = 79,093.

## Per-site notes

- **themoviebox (63,367 posts, biggest down site): LIVE.** Serves the
  real MovieBox homepage from all three egresses (~1.65 MB). The 28 Nov
  probe+chain failure does not reproduce at all — most likely a
  transient outage or a probe-side (UA / datacenter-egress) filter on
  the day, not a dead site.
- **10xflix / megacartoons: LIVE.** Real homepages, byte-identical
  across egresses (10xflix exactly 17,745 B on all three). The only
  "cloudflare" string in the 10xflix body is the Cloudflare Insights
  beacon script — analytics, not a block.
- **animeworld (0 posts): LIVE, with a WARP-only reachability failure.**
  Direct and hatch both serve the real 121,329 B homepage. Via WARP the
  SOCKS5 proxy answers "Can't complete SOCKS5 connection to
  animeworld.live. (4)" — host unreachable — on socks5h, socks5 and
  HTTP-proxy forms, twice, and with `curl -4` too. The site's DNS
  returns IPv6 addresses first plus IPv4 93.127.173.120 / 147.79.69.220;
  direct IPv6 also fails (connect error), so the site is effectively
  IPv4-only and the WARP egress cannot reach it. That is a failure of
  the WARP path, not of the site — and the map's own note says the 28 Nov
  probe "hit WAF (blocked)", which does not reproduce from Oracle
  direct today.
- **dramadog (130 posts): BOT-FILTERED, not proven dead.** Cloudflare
  "Just a moment..." challenge on all three egresses (challenge-page
  size varies by egress: 1,919–5,669 B). The server answers; a browser
  or residential egress may clear the challenge. No delete verdict:
  never delete on a challenge page alone.
- **harpalgeo (506 posts): LIVE.** Real 322,384 B homepage from hatch
  and Oracle direct (byte-identical). Via WARP only, Cloudflare serves
  the "One moment, please..." interstitial (12,016 B, 5 s auto-reload,
  HTTP 200) — same site, different egress treatment. A status-only
  probe would misread that 200 as live; the body is what proves the
  challenge.
- **hdtvb (3,732 posts): MOVED, not down.** `hdboss.in` 301s to
  `https://hdhubs.in/` from every egress, and hdhubs.in serves the real
  HDHub4u homepage (171,246 B, byte-identical on all three). Registry
  remap owed: `hdboss.in` → `hdhubs.in` (follow-up, not this branch —
  the registry is service-written, never hand-edited).
- **movienestbd (4,264 posts): LIVE on Oracle, blocked on hatch only.**
  Oracle direct and WARP both serve the real 257,883 B homepage
  (byte-identical); hatch gets a flat Cloudflare 403, 25-byte body
  "Your request was blocked.", twice. The daily probe runs from Oracle
  egress, so it should see this site live — its 28 Nov failure is
  unexplained by today's egress behaviour and may have been transient.

## What is blocked, and why

- **dramadog** — blocked on all 3 egresses by the Cloudflare JS
  challenge (bot filter). Reason: datacenter/proxy egress reputation,
  not a dead server. Needs a residential/browser confirmation before
  any verdict.
- **harpalgeo via WARP only** — Cloudflare interstitial ("One moment,
  please...") on the WARP exit IP; live on direct + hatch.
- **movienestbd on hatch egress only** — Cloudflare WAF hard block
  ("Your request was blocked."); live on both Oracle paths.
- **animeworld via WARP only** — WARP proxy cannot reach the host at
  all (SOCKS host-unreachable); live on direct + hatch.
- Nothing else blocked. No site returned a connection failure, a DNS
  failure, a parked-domain page, or a 404 from any egress.

## Follow-ups (not this branch — no code, no registry edits made here)

1. **hdtvb remap:** `hdboss.in` → `hdhubs.in` via the normal
   `resolve_site` / registry-move path (gate-owned; the registry files
   are service-written).
2. **dramadog:** residential or real-browser confirmation owed before
   any dead verdict; a challenge page is not a delete verdict.
3. **Probe UA hypothesis:** today's re-check used a browser UA and
   6/8 sites answered real content from Oracle direct, where the daily
   probe (28 Nov, probe+chain) failed all 8. Worth the coordinator
   checking what UA / client `probe_site` sends — if it is a bare
   urllib UA, the "down" calls may be UA-filtering rather than
   downtime, and the probe would keep re-failing live sites.
4. **No action on the other 7 sites:** live sites need no registry
   change; `last_verified` refresh is the probe's own job (see the
   domain map's observation that a no-change probe success does not
   advance `last_verified`).
5. **WARP as a probe egress is weak for this job:** the proxy path
   adds its own failure modes (animeworld unreachable, harpalgeo
   interstitial) that direct egress does not have. Second-egress
   value here came mostly from hatch vs Oracle disagreeing
   (movienestbd), not from WARP.
