# MovieBox /subject/play client — netcap rollout §3 (2026-12-09)

Branch `fix/moviebox-subject-play`, from main `dbc8a899`. Builds the
`/subject/play` client the netcap rollout unlocked: the play endpoint
is now the detail + play route, with the download endpoint supplying
captions + downloads. Own code written from the technique
descriptions in `~/workspace/netcap-rollout-20261209.md` §3 — no
copied code, no hardcoded clearance, keys, tokens or signed URLs.

## Live proofs (2026-12-09, read-only curl from the Mumbai VM)

Title: Street Fighter, subjectId `1050173597374890184`, detailPath
`street-fighter-2DhSc6ZNzf1`, Referer = the `/movies/` play-page URL.

- `GET /wefeed-h5api-bff/subject/play?subjectId=...&se=0&ep=0&detailPath=...`
  → 200, data keys `streams, freeNum, limited, limitedCode, dash, hls,
  hasResource, vipLocked, codecPriority, playConfig, shareUnlocked`;
  `freeNum: 999, limited: false, hasResource: true, hls: []`. Streams
  (MP4, h264, duration 7458): 360 free (345,080,914 B), 480 free
  (538,604,346 B), **1080 vipLocked:false with a URL** — on the
  `/cms/` path, not `/bt/`.
- Picked 1080p Range probe: **206, video/mp4, 1,024 B,
  `Content-Range: bytes 0-1023/2205964602`** — the play endpoint's
  1080p is really served.
- `GET /wefeed-h5api-bff/subject/download` (same Referer) → 200:
  downloads 360 free, 480 free, **1080 vipLocked:true with an empty
  URL**; captions in 8 languages (ar, en, es, fr, hi, in_id, ms, pt).
- **Contradiction recorded (play vs download disagree, flips per
  session):** the netcap browser capture had play-1080p vipLocked
  with an empty URL; the plain curl replay the same day had
  play-1080p vipLocked:false with a URL that probes 206; the
  download endpoint on that same title still says 1080p vipLocked
  with an empty URL. The client therefore trusts the play
  endpoint's own flags and lets the Range probe decide — it never
  hardcodes a 480p cap and never serves a tier the play endpoint
  locked.
- signCookie/signHeaderKey: present (18-char cookie) in the browser
  capture, **absent** from the plain curl replay. The client records
  only their presence (header name, never the value); the Range
  probe needs Referer only.

## Code

`Fast_Fetch/importers/host_resolvers.py`:

- `_moviebox_resolution(item)` — `resolution` (singular, download
  endpoint) with a `resolutions` fallback (plural, play endpoint).
- `_moviebox_free_streams(streams)` — free MP4 streams, highest
  resolution first; `_moviebox_pick_stream` now uses it.
- `_moviebox_captions(data)` — download `captions[]` →
  `{language, language_name, url}` subtitle records.
- `_moviebox_downloads(data)` — free `downloads[]` → `{url, mime,
  label, size_bytes}`, highest first; the locked 1080p entry has no
  URL and is dropped.
- `_moviebox_trailer(subject)` — detail `trailer.videoAddress.url` +
  cover, as `result["trailer"]` (never a play link).
- `unwrap_moviebox` rewritten: detail gives subjectId + subjectType
  + trailer; TV defaults to se=1/ep=1 when the stored URL names none
  (the download endpoint's rule), movies use 0/0; play call with the
  `/movies/` Referer; free tiers are Range-probed in order and the
  first `active` one wins, a refusal falls through to the next tier
  and is named in `notes`; the download call (same Referer) fills
  `result["subtitles"]` + `result["downloads"]` and a failure there
  costs only the extras; `limited`/`freeNum` and signCookie presence
  are noted. GET Range only, never HEAD.

## Tests

8 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestUnwrapMovieboxSubjectPlay` + `test_moviebox_resolution_reads_both_field_names`;
mocked fetches, offline, fake signed URLs only): full chain picks
480 with captions/downloads/trailer + Referer asserted on both API
calls; 1080 served when the play endpoint says free; top-tier 403
falls through to 480; all tiers refused reports the top tier's
verdict; TV defaults to S1E1; download failure costs extras only;
verify=False probes nothing. Full suite: **360 tests OK**
(`python3 -S Fast_Fetch/importers/test_host_resolvers.py`);
`python3 -S Fast_Fetch/test_docs_invariants.py`: **22 tests OK**.

## CI fix (Backend CI run 48217952963, failure)

The first CI run failed in `test_database.py` only:
`DatabaseSaveTests.test_moviebox_unwrap_picks_the_highest_free_mp4`
has a strict mock fetch that raised `unexpected fetch` on the NEW
`/subject/download` call, and the sources order had changed (the
resolver sorted them highest-first; the test pins the play answer's
order). Fix: `result["sources"]` keeps the play answer's own order
(the sorted free list is only the probe order), and the
`test_database.py` fixture now serves the download endpoint (Referer
asserted, captions + downloads asserted). `test_database.py` then
passes locally (OK, skipped=1); an intermediate local run showed
one failure that did not reproduce on two re-runs (database-locked
retries on the loaded box — a flake, not the fix).

## Notes for the merge

- Overlaps `fix/moviebox-aoneroom-resolver` (Lane B, download
  endpoint, CI-green): that branch rewrote the same unwrapper to use
  `/subject/download` for play and explicitly refused `/subject/play`
  because its 1080p claim "was never Range-proven". It now IS
  Range-proven (206 above), so this branch keeps `/subject/play` as
  the play route and uses `/subject/download` only for captions +
  downloads. The two branches touch the same function and will need
  a manual merge.
- No live token, signature, signCookie value or signed URL is stored
  in code, tests or docs; every signed URL is re-minted per press.
