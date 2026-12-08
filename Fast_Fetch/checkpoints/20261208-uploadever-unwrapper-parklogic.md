# 2026-12-08 — Uploadever unwrapper + ParkLogic + domain re-discovery

Lane: Uploadever unwrapper + domain re-discovery (host work). Branch: `fix/uploadever-unwrapper-parklogic`. Base: main `3c3fb39a` (Phase 3 tip).

## What was built

**Uploadever unwrapper** (`Fast_Fetch/importers/host_resolvers.py`): `SERVICE_UPLOADEVER`,
`is_uploadever_url()`, `unwrap_uploadever()`, registered in `RESOLVER_BY_SERVICE` and
`SERVICE_RESOLVERS` (before the mxdrop catch-all). Two live flows, dispatched by the
hop-0 page shape:

- **Joken (uploadever.com, the real file host):** file page = 482 B Cowboy shell
  (`location.replace('.../d/<id>?ch=1&js=<JWT>&sid=<uuid>')`) → 302 to `ww<N>/?tkn=<8-char>`
  → hop 2. The ww host (Express, `vary: Origin` + `access-control-allow-credentials`) 401s a
  stdlib/curl navigation even with the session cookie + full browser headers + Referer, on
  HTTP/1.1 and HTTP/2 (ww547 401; ww80 times out). A 401 is `blocked` + `joken_challenge` —
  never `dead`, never `no_unwrapper`. Unlock needs a browser capture of the hop-2 request.
- **ParkLogic (uploadever.in, a PARKED domain — where the stored links live):** file page =
  5,594 B openresty "Redirecting..." page whose JS fingerprints the browser and POSTs it to
  `router.parklogic.com/d/<id>`; the router answers a redirect URL. Three .in file ids
  (3fAl, 3fAu, 3fAt) all redirect to the same HeadlineLogic News Portal (no file), so a .in
  link is `dead` + `parked domain` note. The fingerprint POST works from stdlib (the router
  accepted a fabricated fingerprint live), so the `dead` verdict is proven, not assumed.

**TLS fix** (`_build_ssl_context` + `Fast_Fetch/importers/certs/le-y-chain.pem`): the stored
links are on uploadever.in, whose leaf is signed by Let's Encrypt YE1 (chain leaf ← YE1 ←
Root YE ← ISRG Root X2). The server sends only leaf + YE1 and Root YE is not yet in the
system CA store, so the default context fails it (verify code 20). The bundle (YE1, YR1
intermediates + cross-signed Root YE by X2 + Root YR by X1, from letsencrypt.org/certs/gen-y/,
valid to 2028-09-02) is loaded as additional trust anchors — `openssl s_client` verify
return code 0 for both uploadever.in and uploadever.com with it. `.gitignore` gains an
exception for this one public CA bundle (`*.pem` still ignored otherwise). `_cookie_jar_fetch`
now honours `follow=False` (two openers sharing one jar) so hop 1 can read the 302 Location.

**Domain re-discovery** (33 sites, Frankfurt egress): 23 alive, 7 proven moved, 3 http_403
(bollyflix, dramadog, missav — bot-block, NOT updated, needs a browser check). The 7 moved
were verified directly (GET + correct title; wp-json sites returned live posts):
7starhd.surgery → 7starhd.domains; 9xmovie.cologne → 9xmovie.deal; bolly4u.moda →
bolly4u.fly; filmyzilla89.com → filmyzilla95.com; m1.multimovies.courses →
m1.multimovies.bar; vegamovies.latino → vegamoviez.cv; xprimehub.pics → xprimehub.rest.
`domain_registry.json` updated (active_base_url, last_verified/last_checked 2026-12-08,
known_mirrors, tld_history, rotation_history, updated_at). `fast_fetch.py` SITE_HOSTS gains
the 7 new hosts (old hosts kept as rewrite history). DEFAULT_DOMAINS / per-importer
DEFAULT_BASE_URL deliberately NOT edited — they are stale fallbacks; the registry overrides
them at read time via `get_domains()` / `get_active_base_url()`.

## Link counts (merged catalog, read-only, 2026-12-08)

cat_links uploadever: 9,593 total — uploadever.com 7,366 (Joken, blocked) +
uploadever.in 2,227 (ParkLogic, dead/parked). download_sources: 9,570.

## Live verdicts (Frankfurt, real links, new code)

- `uploadever.in/d/3fAl` → `dead` (parked domain: ParkLogic redirects to a monetization
  page with no file).
- `uploadever.com/d/3fAl` → `blocked` (joken_challenge, ww 401).

No uploadever link resolves to a playable file in stdlib yet: .com needs a browser capture
at Joken hop 2; .in is parked. The 2,227 .in rows are soft-delete candidates (backup first,
owner decision — NOT done here; this lane is resolver code only, no catalog data touched).

## Tests (all local, HATCH)

- New `Fast_Fetch/importers/test_uploadever_resolver.py`: **21 tests OK** (Joken + ParkLogic
  offline fixtures, no live socket).
- `test_host_resolvers.py` 333 OK, `test_filepress_resolver.py` 21 OK,
  `test_http_keepalive.py` 13 OK, `test_db08_projection_gaps.py` OK,
  `test_fast_probe.py` 96 OK, `test_database.py` 261 OK (skipped=1),
  `test_api_v2.py` 172 OK (one earlier single failure was a flake — clean on re-run).

## Files changed

- `Fast_Fetch/importers/host_resolvers.py` (unwrapper + TLS bundle load + jar follow fix)
- `Fast_Fetch/importers/certs/le-y-chain.pem` (new, public CA bundle)
- `Fast_Fetch/importers/test_uploadever_resolver.py` (new, 21 tests)
- `Fast_Fetch/domain_registry.json` (7 moved sites)
- `Fast_Fetch/fast_fetch.py` (SITE_HOSTS +7 hosts)
- `.gitignore` (exception for the public CA bundle)
- `Fast_Fetch/CONTINUITY.md` (this pointer; count 332→333)
- `Fast_Fetch/checkpoints/README.md` (this entry)

## Open follow-ups

- Browser capture of the Joken hop-2 request (main chat's browser; a generic subagent
  cannot run it) — the unlock for the 7,366 .com links.
- Owner decision: soft-delete the 2,227 parked .in rows (backup first, both tables).
- The 3 http_403 sites (bollyflix, dramadog, missav) need a browser re-check, not a
  registry edit.
