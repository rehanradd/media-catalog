# EarnVids + StreamHG packed-table decode (H3, P0) — 2026-12-09

Branch: `fix/earnvid-streamhg-urlset-decode` (one branch for both hosts — one job).
Source: `~/workspace/player-universality-20261209.md` §1.5 #14, §1.6, §2.2,
§2.5; `lane-B-paths-20261209.md` §§4–5.

## What was proven live first (VM probes, 07:13–07:30 PKT 9 Dec)

The packed `urlset` table does NOT need its assembly function re-derived:
the embed page's Dean Edwards packed block already carries the fully
assembled `links` object (`hls4`/`hls3`/`hls2`). Unpacking the block and
reading `links` is the decoder. Verified on both hosts, two captures each
(07:00 lane-B capture + fresh load ~40 min later):

- EarnVids: `minochinos.com/embed/d554oduizhja` 301 → `callistanise.com`
  embed 200. StreamHG: `hanerix.com/e/mfg57kdtxhah` 200.
- Fresh load rotates the mint values (`t`, `s`, epoch, hls4 sig all new;
  epoch = `s` + 43200, i.e. a 12 h window; `e=129600` = 36 h) while the
  per-file values (token, cdn label, server-id, hash, file_id, srv) stay
  stable. The decoder MUST parse the live page fresh per title — no URL
  is ever banked.
- hls4 is a DECOY for a headless fetch: its master answers 200 with
  480/720/1080 renditions, but every variant playlist serves ad-pixel PNG
  segments (755/755 on tiktokcdn, 0 real media, on both hosts). The hls2
  CDN master serves real MPEG-TS segments (0x47 sync, PAT/PMT, 206 Range)
  on both hosts — EarnVids 720p `seg-2` and `#100`, StreamHG 720p `seg-2`.
  The browser player itself falls back hls4 → hls3 → hls2 on error, so the
  decoder goes hls2-first: the player's own fallback destination, reached
  directly. (A probe that only reads the master would PASS hls4 and hand
  the player pixels — that is why the order matters, not the probe.)
- Egress note: the same hls4/hls2 masters 403 from HATCH egress and 200
  from the VM with no cookies at all — the 403 is egress-IP based, not
  session-based. The server-side resolver runs on VM egress, where it
  works. HATCH-egress 403s on these hosts are not a decoder failure.
- The `ww547…/?tkn=` StreamHG challenge hop did NOT appear on either
  fresh load (embed page loads directly, 200). It is still classified
  (`wwNNN.multimoviesshg.com` → streamhg) in case it reappears per-load.

## What was built

`Fast_Fetch/current_hosts.py` — one decoder serves both hosts:

- `_unwrap_vidhide_page(player_url, fetch, backend)` (new, 3-tuple):
  fetch page (redirects followed) → `unpack_packer` (existing) →
  `extract_hls_links` (existing) → candidates in order hls2, hls3, hls4
  (`_VIDHIDE_LINK_ORDER`), relative links resolved against the fetched
  (post-redirect) page URL. Replaces the old `_unwrap_hanerix_page`,
  which preferred hls4 first (the decoy) and hardcoded `hanerix.com`
  for relative URLs.
- `_unwrap_hanerix_page` kept as a 2-tuple wrapper for the iqsmart
  expansion site in `resolve_copy`.
- `_unwrap_streamhg` (new): direct player page (hanerix /
  multimoviesshg) → vidhide decoder; anything else → `_unwrap_iqsmart`
  (unchanged chain).
- `classify_backend`: `hanerix.com` → streamhg (was unknown);
  `multimoviesshg.com` + `*.multimoviesshg.com` → streamhg;
  `callistanise.com`, `minochinos.com`, `morencius.com` → earnvids (new
  backend). Lookalikes (`notcallistanise.com`, `callistanise.com.evil…`)
  stay unknown (tested).
- `STAGE1_BACKENDS` + `INDEPENDENCE_GROUP` + `WATCH_PREFERENCE` gain
  `earnvids` (watch order directly after `streamhg`).
- `resolve_copy` dispatch: `earnvids` → vidhide decoder; `streamhg` →
  `_unwrap_streamhg`.
- `Fast_Fetch/fast_fetch.py`: `earnvids` added to the three Stage-1
  backend tuples (cached-final-url probe, `stage1_tried`, dispatch)
  — without these the decoder is never reached from the play path.
- `Fast_Fetch/host_classifier.py`: `_HOST_TABLE` gains callistanise /
  minochinos / morencius / multimoviesshg / earnvids → earnvids or
  streamhg; `_SERVICE_TABLE` gains `"earnvids"`.
- `Fast_Fetch/catalog_v2.py`: `_SERVER_RESOLVABLE_SERVICES` gains
  `"streamhg"` + `"earnvids"` — a directly-saved iframe row now maps to
  `resolve` (not `external`) in `viewer.link_view`.

## Tests (offline, mocked fetches, stdlib unittest)

- `Fast_Fetch/test_current_hosts.py`: 11 new tests in
  `VidhideFamilyTests` (103 total, was 92). Fixtures are SYNTHETIC: a
  tiny packer in the test builds the packed block from fake tokens, so no
  live token/epoch/hash/sig is banked. Covers: unpack round-trip,
  hls2-first preference, relative resolution against the post-redirect
  final URL, 403 → blocked, linkless → unverified, hanerix wrapper shape,
  classification of all 6 hosts + lookalikes, streamhg dispatch
  (direct page vs iqsmart chain), `resolve_copy` end-to-end for both
  hosts (probe passes hls2 only for EarnVids).
- `Fast_Fetch/test_tiers.py`: `streamhg` + `earnvids` added to the
  resolvable-services test list (69 total).
- Suites run green: `test_current_hosts.py` 103 OK,
  `test_host_classifier.py` 85 OK, `test_tiers.py` 69 OK,
  `test_database.py` OK (skipped=1), `test_api_v2.py` 195 OK,
  `test_vidout.py` 6 OK, `test_docs_invariants.py` 22 OK.

## Still owed (NOT claimed)

- The two netcap captures from the brief (§2.5): a browser session
  playing the EarnVids embed (modiplay → EarnVids sub-server) and the
  StreamHG embed (`hanerix.com/e/mfg57kdtxhah`), recording the assembled
  file URL each player actually requests, and noting whether the
  `ww547…/?tkn=` hop appears. This subagent has no live browser; the
  headless proof above (master + variant playlist + MPEG-TS segments on
  both hosts, twice) is network-level, not a played session. If a capture
  shows the browser player requesting hls4 (not hls2) and playing real
  media through it, the hls2-first order should be revisited — the
  evidence says hls4 is a decoy headlessly, which is exactly the case
  the server-side decoder serves.
- Follow-up (not this job): `probe_media` only reads the playlist master
  — a decoy master with real-looking renditions passes the probe. A
  variant-segment Range check in the playlist probe would catch that
  class generally. Not attempted here; the hls2-first order is the fix
  for this family.

## Merge-time fix — minochinos is EarnVids, not Filelions (2026-12-09)

Backend CI 48313429719 FAILED on the original tip: `test_host_classifier`
expected `filelions` for `https://minochinos.com/f/aaezcy3dxp82` while the
classifier said `earnvids`. The classifier was right: the parent verified
live from the VM that BOTH the `/f/` and `/embed/` URLs 301 to
callistanise.com, an EarnVids host (the 403 after is a datacenter block).
The branch's `/embed/` evidence was correct; the `/f/` URL's backend was
unproven until that probe. Fix, on the branch:

- `importers/import_5movierulz.py`: `("minochinos", "filelions")` →
  `("minochinos", "earnvids")` in `PROVIDER_BY_HOST`; `"earnvids":
  "EarnVids"` added to `PROVIDER_LABELS`.
- `host_classifier.py`: removed the now-shadowed `("minochinos.com", …,
  "filelions")` row — the bare-label EarnVids row above it already covers
  minochinos.com first-match-wins; leaving it would be contradictory.
- `test_host_classifier.py`: expectation for the `/f/` URL → `earnvids`.
- `importers/test_5movierulz_import.py`: `assertIn("filelions", services)`
  → `assertIn("earnvids", services)` (the fixture's printed platform name
  still reads "Filelions"; the service is the dedup key).
- Lesson (hard rule): whenever `host_classifier.py` changes, ALWAYS run
  `test_host_classifier.py` locally — round 2 ran only the branch's own
  suites and missed this.

## Files changed

- `Fast_Fetch/current_hosts.py` (decoder + classification + dispatch)
- `Fast_Fetch/fast_fetch.py` (Stage-1 tuples)
- `Fast_Fetch/host_classifier.py` (host/service tables)
- `Fast_Fetch/catalog_v2.py` (resolvable services)
- `Fast_Fetch/test_current_hosts.py` (11 new tests + synthetic fixtures)
- `Fast_Fetch/test_tiers.py` (resolvable-services list)

(Count claim updated 349→350 / 346→347 dated: +1 new session note.)
