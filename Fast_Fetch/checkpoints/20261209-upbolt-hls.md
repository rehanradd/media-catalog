# upbolt HLS — desiserials Server 1 (re-verify §5.12, Lane B item 33, 2026-12-09)

Branch `fix/upbolt-hls`, from main `dbc8a899`. New `unwrap_upbolt` in
`Fast_Fetch/importers/host_resolvers.py`: desiserials episode page iframe
`https://upbolt.to/emb-<code>` → embed page prints the signed HLS master
in plain JS (`sources: [{file:"https://<sNNN>.upbolt.to/hls2/.../master.m3u8?..."}]`)
→ Range-probe the master (Referer: the embed page) → fetch the whole
master (~1.7 KB) for its renditions (640x360 + 852x480) and the subtitle
`.vtt`. Expiry from the master's own `s=` (issue epoch) + `e=` (lifetime,
86400 = 24 h). Registered in `SERVICE_RESOLVERS` + `RESOLVER_BY_SERVICE`
as service `upbolt`. Own code from the technique description — no copied code.

## Live proofs (2026-12-09, Mumbai VM)

- Fresh Anupamaa 9 Dec 2026 episode page 200; single iframe
  `upbolt.to/emb-2s7yda5rl3ol` (same code as Lane B — stable per episode);
  embed 200, 170,747 B; master freshly minted `s=1796782296`
  (2026-12-09 02:11:36 UTC), `e=86400`, expires 2026-12-10 02:11:36 UTC
  (07:11:36 PKT); master probe 200, 1,692 B, valid `#EXTM3U`, renditions
  640x360 + 852x480; subtitle `.vtt` on `i.upbolt.to`.
- **The pool 403s this host — ALPN is the discriminator (measured,
  same headers/IP/URL):** stock urllib answers 200 while the repo's
  keep-alive pool answers 403 "Just a moment..." (Cloudflare). Byte-level
  proof: both ClientHellos are 517 B, but urllib's carries the ALPN
  `http/1.1` extension and the pool's carries none (the padding extension
  makes the lengths equal — length alone hides it). Header order, the
  `Connection: close` header, the edge IP (all three CF A records tried),
  and request sequencing were each isolated and ruled out. Fix: the
  resolver fetches through the repo's own urllib transport with a new
  ALPN-enabled context (`_ALPN_CONTEXT`, `_upbolt_fetch`); `_open` /
  `_http_request_urllib` take an optional `context` (default call shape
  unchanged, so the existing transport tests pass unmodified). Offline
  byte-level check: the new fetch path's hello carries ALPN `http/1.1`;
  the pool's and the default-context urllib transport's do not.

## Code

- `Fast_Fetch/importers/host_resolvers.py`: `SERVICE_UPBOLT`,
  `is_upbolt_embed`, `upbolt_master_url`, `upbolt_subtitle_url`,
  `upbolt_renditions`, `unwrap_upbolt`, `_upbolt_fetch`, `_ALPN_CONTEXT`,
  `context` threading through `_open` / `_http_request_urllib`.
- `Fast_Fetch/importers/test_host_resolvers.py`: 14 new offline tests in
  `TestUnwrapUpbolt` (full chain, renditions, subtitle, failure shapes,
  verify-off, dispatch, ALPN opener/context wiring). Full suite 366 OK
  (352 existing + 14 new).

## Open / not done here

- End-to-end run of the fixed resolver on the VM against the live embed
  is still owed: SSH egress was down (banner-exchange timeouts) at
  session end. The mechanism is proven byte-level (ALPN hello) + the
  stock-urllib live 200; re-run `unwrap_upbolt` from the VM once SSH
  recovers.
- vkspeed (the other desiserials iframe, Server 2 on older episodes)
  lives on the separate `fix/desiserials-vk-iframes` branch — untouched
  here, as briefed.
