# GD mirror / insertunit HLS — Multimovies §2.3.2 (2026-12-09)

Branch: `fix/gd-mirror-insertunit-hls`. Base: main `6496fba5`.

## What was built

- `insertunit_parse_url` / `is_insertunit_embed` — movie form only,
  `api.insertunit.ws/embed/imdb/<tt>` (the TV form is unverified, so
  no season/episode shape is invented).
- `unwrap_insertunit` — `GET api.insertunit.ws/embed/imdb/<tt>` → 200
  HTML carrying the HLS master URL on `*.interkh.com` straight in the
  page → master → tallest variant → first segment probe via the shared
  `_verify_hls` helper. No auth. The failover CDN `x-bc.interkh.com`
  mirrors every variant inside the master; when the page lists both
  hosts, the primary (non-`x-bc`) master URL is preferred. Expiry is
  read from the master's `t=` query epoch (~10 days).
- Shared `_verify_hls` + `_hls_audio_languages` helpers (own copies —
  this branch is from main, which does not contain the Vidara branch's
  copies; the merge coordinator owns deduping the two copies). The
  master is fetched whole, not Range-cut.
- Registered in `SERVICE_RESOLVERS` (before the mxdrop catch-all) and
  `RESOLVER_BY_SERVICE`.

## Double-verify corrections applied (06:00–06:20 PKT)

- English audio DOES exist on some titles (Sinners: eng8 among 9
  tracks) and variants are per-title — the resolver reads languages
  and rungs from the manifest per title; nothing in code, comments, or
  tests assumes "Russian-only" or a fixed rung set. A synthetic
  English-audio master test (1280x720 top, `en` among the languages)
  pins this. The sampled title's Russian-default + Ukrainian audio is
  a per-title fact, recorded as such, never as a property of the host.
- 10-day expiry VERIFIED (fresh `t` values 36 min apart differ by
  2,169 s — re-minted per load).

## Vidrock NOT shipped (downgrade applied)

Vidrock is UNPROVEN on fresh probes: the minting API
(`vidrock.net/api/movie/<tmdb-id>`) times out from the VM
(double-verify 06:00–06:20 PKT), so no vidrock resolver ships on
this branch and nothing here claims it works. The earlier trace is
kept as investigation only: the page is a React app (0 m3u8 in static
HTML), the stream API takes TMDB numeric ids only (IMDb→TMDB via the
existing `WECOLLEGE_FIND_URL`), Nova's URL is a base64url AES-GCM
ciphertext decrypted with the bundle's single 64-hex key to the
checkup's master, and that master answered 200 only with
`Origin: https://vidrock.net`. All of it needs fresh proof before any
resolver is built — the branch is named `fix/gd-mirror-insertunit-hls`,
not `fix/gd-mirror-vidrock-hls`, for exactly that reason.

## Live evidence (re-probed from the VM 2026-12-09, fresh)

- `GET https://api.insertunit.ws/embed/imdb/tt35866986` → 200, 17,077 B
  (same size as the 9 Dec probe); master URL present verbatim, same
  host/path as the checkup, fresh signed params (`t=1797644058`).
- Master → 200, 4,422 B, `application/vnd.apple.mpegurl`: 2 video
  variants 1258x680 @1.47 Mbps + 666x360 @651 kbps (24 fps, SDR),
  audio rus0 DEFAULT + ukr1 + ukr2, `x-bc.interkh.com` failover
  mirrors — identical shape to the 9 Dec probe.

## Tests

10 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestInsertunitRecognition`, `TestUnwrapInsertunit`): movie-form
parse + rejections, active 680p with audio languages + ~10-day
expiry + primary-host preference, English-audio master reads its own
languages/rungs, verify=False, failover-listed-first still prefers
primary, embed 404 → dead, embed without master → unknown, master
not a playlist → unknown, non-insertunit URL → unknown with zero
fetches. Fixtures preserve the live shape with placeholder
hosts/params — no real signed values in the repo. Full suite:
**362 tests OK**. `test_docs_invariants.py`: OK.

## CI

Backend CI (workflow 398476976) run: in the parent report (same
pattern as the MediaFire lane's session log).
