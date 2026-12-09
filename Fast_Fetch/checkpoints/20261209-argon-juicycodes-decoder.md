# argon _juicycodes decoder → groovy.monster HLS (2026-12-09)

Branch `fix/argon-juicycodes-decoder`, from main `6496fba5`. Re-verify
report §5 item 3 (Lanes B + C, two independent decodes).

## What was built

`Fast_Fetch/importers/host_resolvers.py`: `decode_juicycodes`,
`_extract_juicycodes_payload`, `_parse_juicycodes_config`,
`_argon_config_file`, `unwrap_argon` (`SERVICE_ARGON = "argon"`),
plus `is_argon_embed` and dispatch entries in `SERVICE_RESOLVERS`
and `RESOLVER_BY_SERVICE`. `Fast_Fetch/importers/test_host_resolvers.py`:
`TestDecodeJuicycodes` + `TestUnwrapArgon`, 22 new tests (suite 352 → 374 OK).

## The decoder (own code, from the observed behaviour)

The page's player bundle hides the jwplayer setup inside a
`_juicycodes` payload. Rebuilt here from the technique, never pasted:

1. the last three payload characters are the salt: each code point
   minus 100, concatenated as decimal text (`"hgj"` → `436`);
2. the rest is URL-safe base64; decoding it yields a string written
   only in the ten symbols `` ` % - + * $ ! _ ^ = `` (the bundle's
   ROT13 step around this point is an identity on that alphabet —
   it holds no letters — so it is not replayed);
3. each symbol becomes its index digit, digits are read in groups of
   four, and each group gives one character:
   `chr(int(group) % 1000 - salt)`.

The decoded script is a `var config = {...}` jwplayer setup; the
resolver parses it as JSON (balanced-brace scan, string-aware) and
takes `sources.file` — a groovy.monster `.m3u8` master — plus
`sources.labels` (360/720/1080) and `title` into `notes`. The master
URL is minted per load (long token in its path), so it is a result,
never stored durably. The extractor accepts the payload as one
quoted string or as `"..."+"..."` chunks (the S01E11 page carries
170 of them).

## Verification against live payloads (no network in tests)

The shipped `decode_juicycodes` was run against the two lane
payloads saved on the VM (`/tmp/payload.txt`,
`/tmp/laneB-reverify/pages/juicycodes2.txt`), with the lane harness's
own decoded outputs as ground truth:

- S01E01 (7,811 chars, salt 436): decodes byte-for-byte to the
  1,464-char player script — title `Wistoria  Wand and Sword S01E01
  [RareToonsIndia]`, labels 360P SD / 720P HD / 1080P FHD, type
  `application/x-mpegURL`, file on
  `wfbrcpgcgcwjrqh.groovy.monster`. That payload is embedded in the
  test file as `ARGON_PAYLOAD_SAMPLE` and asserted the same way.
- S01E11 (8,267 chars, salt 115): title, file and labels all match
  the lane's captured `argon_setup.json` (the only diff is
  `qualityLabels`, which the page's setup wrapper adds after the
  decode — the payload's own `sources.labels` is what the resolver
  reads).

## ⚠️ PLAY PROOF OWED — do not ship as "plays" yet

The decode is proven; playback is not. The decoded master could not
be fetched from any headless egress (VM direct 000, WARP 000/502,
text-fetch failed). `unwrap_argon(verify=True)` therefore reports
the probe honestly (status `error`, final URL still set) instead of
claiming `active`. A browser must open the master and confirm it
plays before this resolver is presented as working playback
(re-verify §6 browser assignment B-argon). The docstring carries
the same flag.

## Tests

`python3 -S Fast_Fetch/importers/test_host_resolvers.py`: 374 OK
(352 baseline + 22 new). `python3 -S
Fast_Fetch/test_docs_invariants.py`: OK.
