# VidBolt resolve resolver — align to the proven shape (netcap rollout §7, P0)

**Date:** 2026-12-09. **Branch:** `fix/vidbolt-resolve-resolver`. **Base:** main `dbc8a899`.

## What was built

`unwrap_vidbolt` in `Fast_Fetch/importers/host_resolvers.py` aligned to the
shape the netcap rollout proved live from Frankfurt (rollout §7), with 7 new
tests in `Fast_Fetch/importers/test_host_resolvers.py` (suite 359 OK):

- `GET /api/resolve?type=<movie|tv>&id=<tmdb_id>&hevc=0` (the `&hevc=0`
  was missing) with the **player URL** as Referer
  (`https://vidbolt.xyz/movie/<id>`, tv form for episodes) — the old
  homepage Referer is the wrong one: the player route 404s on direct
  navigation but 200s in an iframe, so the site was never dead, just
  Referer-gated.
- The response's inline `master` playlist is now parsed
  (`vidbolt_parse_master`): 3 variants (1080p 5 Mbps, 720p 2 Mbps, 480p
  800k) + the SUBTITLES renditions (12+ languages live) ride in the
  verdict as `variants` / `subtitles`. `final_url` stays the master
  handle (`https://img.rousav.tech/media/<id>/index.m3u8?api_key=...`) —
  the player needs the master, not one variant.
- `stream.server` ("orion" live) is recorded in the notes, and
  `freshUntil` (epoch s/ms, digit string, or ISO-8601) drives
  `expires_in` when present, falling back to the URL expiry / the 4 h
  default. TV keeps `&season=&episode=` and gains `&hevc=0`.

## Live verification: BLOCKED from the VM (fresh evidence, 2026-12-09)

- `GET /api/resolve?type=movie&id=1007757&hevc=0` and `id=1582770`,
  Referer = the player URL → **403 Cloudflare "Attention Required!"**
  (4,544 B HTML) on both ids, from the Oracle VM.
- Retried id 1007757 with a fuller Chrome header set (Accept-Language,
  sec-ch-ua, Sec-Fetch-*) → **403 again**; the homepage itself → **403**.
- This is the IP-based block the rollout report already documented
  (Mumbai 403, Frankfurt 200 — the resolve path was proven live from
  Frankfurt in-iframe). No live VidBolt byte was obtained from the VM,
  so the resolver is proven by the report's shape + the offline tests
  only; the first press from a non-datacenter egress (or Frankfurt) is
  the remaining live proof. No further VM retries: the block is
  IP-based, not header-based.

## Tests

7 new, all offline with synthetic fixtures (invented rousav-style URLs,
invented `api_key` value, invented master playlist): the proven request
shape (hevc=0 + player Referer, movie and tv), 403 → blocked, inline
master parsing (variants + subtitles + relative-URL resolution),
`freshUntil` shapes, and the full unwrap carrying the inline master.
`python3 -S Fast_Fetch/importers/test_host_resolvers.py` → 359 OK.
`python3 -S Fast_Fetch/test_docs_invariants.py` → OK.

## Next

Parent merges `fix/nexus-resolver` (Backend CI run 48218831691, in
progress at write time) and this branch when green.
