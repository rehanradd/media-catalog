# Dramadog API clients: suggest / eps / geo / e (2026-12-09)

Branch `fix/dramadog-apis`, from main `dbc8a899`. Netcap item 4 (P0):
the netcap rollout (Dramadog §2) captured the site's JSON APIs in a
stealth browser — discovery + episodes need no scraping at all. The
`/px/` relay fetcher for the manifests these APIs return already
lives on branch `fix/dramadog-px-relay` (robots re-check §2 F1) and
converges at merge time; this branch builds only the API clients.

## Sources (technique descriptions only)

- `~/workspace/netcap-rollout-20261209.md` §2 (Dramadog) + §8 queue.
- Robots re-check §2 F1 (relay) / F7 (`/search` CF-free fallback).
- No live token values were copied anywhere: the netcap `.har`
  files carry a guest CSRF value and raw signed URLs — internal
  only. All fixtures here use synthetic ids/uids. `post_telemetry`
  takes the uid + events from its caller and hardcodes nothing.

## What shipped

`Fast_Fetch/importers/import_dramadog.py` (addition only):

- `parse_suggest_results` / `suggest_dramas` — `GET
  /api/suggest?q=<query>` → items `{t, s, c, e}` (title, slug,
  cover, episode count). Netcap: `q=prison` → 200, 6 results, first
  hit "My Prison Girlfriend" (slug `my-prison-girlfriend`, 7 eps).
  Parser accepts a bare array or a results/data/items/suggestions
  wrapper; fails closed on unparsable/empty/slug-less input. Note:
  suggest needs a CF-passing fetcher headlessly — `/search` (Q3
  branch) stays the CF-free fallback.
- `fetch_episode_groups` — `GET /api/eps/<id>` preserved per host:
  `[{host, urls}]`. The host set is PER-DRAMA (netcap: id 21726 →
  2 groups, `v.73920583.xyz` + `v.dramadog.app`, 51 URLs each; id
  33475 → 1 group, `video-v1.mydramawave.com`, 7 URLs). Never
  hardcode a mirror list or a fixed host count. (The existing
  `fetch_episode_urls` flattens to one list and is untouched.)
- `fetch_geo` — `GET /api/geo` → `{"tg": 1, "bot":
  "dramadog_app_bot", "low": 1}` (netcap). Flags, not content; fails
  closed to `{}`.
- `http_post_json` + `post_telemetry` — `POST /api/e` page-view +
  image-performance telemetry with a caller-supplied uid. A blank
  uid or empty event list sends nothing. No body shape is assumed
  for the acknowledgement.

## Tests

13 new tests in `TestDramadogApis`
(`Fast_Fetch/importers/test_dramadog_import.py`): suggest mapping +
wrapper + slug-less/bad-item skips + fail-closed; suggest URL
encoding + limit; episode groups for the two-host and one-host
shapes + fail-closed; geo flags + fail-closed; telemetry uid/event
round-trip + sends-nothing without uid/events. Full suite: **43
tests OK** (was 30).

## Caveats (from the netcap report, carried over)

- In-page playback showed an error state even though the manifest
  fetched 200 and valid — manifest fetch via `/px/` is proven;
  segment playback in the page is NOT yet proven (re-test with a
  longer Play wait before building on it).
- The `v.<digits>.xyz` host rotates numerically; the `video-v<N>`
  host rotates per episode. Both come from the live `/api/eps`
  response, never from a list in code.

## Session bookkeeping

- Count claim updated 349→350 / 346→347 dated: +1 new session note.
- No CONTINUITY rotation on this branch: main's rotation already
  covers the oldest pointers and the index stays under budget
  (~11,621 bytes after the pointer line).
