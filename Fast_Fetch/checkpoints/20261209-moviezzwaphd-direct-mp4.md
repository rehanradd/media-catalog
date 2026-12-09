# moviezzwaphd.direct MP4 resolver — get-everything §2B item 13 / §6B item 20 (2026-12-09)

Branch `fix/moviezzwaphd-direct-mp4`, from main `dbc8a899`. Adds the
MoviezWap direct-MP4 resolver: post page → `/dwload.php?file=<id>` →
`/download.php?file=<id>` → direct `.mp4` href on a `moviezzwaphd`
host, signed `?st=<token>&e=<epoch>`. Own code written from the
technique description — no copied code, no hardcoded host/token.

## Live proofs (2026-12-09, Oracle VM, read-only)

- Sitemap `https://www.moviezwap.tours/sitemap.xml` 200 (70,133 B).
  Post `Modern-Missamma-(2026)-Telugu-ORG` 200 carries three
  `dwload.php?file=<id>` links (85224/85225/85226, one per quality).
- `dwload.php?file=85224` 200 carries `/download.php?file=85224`
  ("Click to Go to Download Page"); `download.php?file=85224` 200
  carries one direct `.mp4` href on `10g1.moviezzwaphd.xyz` with
  `?st=<token>&e=<epoch>` (e an absolute epoch, ~19–24 h out at mint).
  File id 85225 gives the same shape on `10g4.moviezzwaphd.xyz`
  (480p) — the subdomain rotates per file and is read off the page,
  never stored.
- The signed file URL Range-probed bytes=0-511: **206 video/mp4,
  ftypisom**, total 324,635,190 B for the 320p file (matches the
  download page's "309 MB"). Two conditions decide it: the request
  MUST carry a full browser UA — the short `Mozilla/5.0` UA answers
  301 to the site root, the full Chrome UA answers 206 (Referer
  makes no difference: full UA without Referer is 206, short UA
  with Referer is 301). The resolver therefore probes through the
  module's default fetch, whose `USER_AGENT` is a full Chrome
  string, pinned by a regression test.
- The `st` token differs between the two mints of the same file, so
  the signed URL is a result, never stored durably; the resolver
  re-resolves on every press. `expiry_from_url` reads `e` as an
  absolute epoch; `signed_params` reports `["e", "st"]` (`"st"` added
  to `SIGNED_QUERY_KEYS` — a generic signed-query key name).

## Code

`Fast_Fetch/importers/host_resolvers.py`: `SERVICE_MOVIEZZWAPHD`,
`MOVIEZZWAP_DWLOAD_RE`, `MOVIEZZWAP_DOWNLOAD_HREF_RE`,
`MOVIEZZWAPHD_MP4_RE`, `MOVIEZZWAPHD_QUALITY_RE`,
`_moviezzwap_file_id(url)`, `is_moviezzwaphd_url(url)`,
`_moviezzwaphd_quote(url)`, `unwrap_moviezzwaphd(url, fetch=None,
verify=True, referer=None)` — dwload hop → download hop → direct
href; the href's path carries literal spaces (category folder
"Telugu (2026) Movies"), so `_moviezzwaphd_quote` percent-encodes
the path only and leaves the signed query untouched; quality label
(`320p`/`480p`) read from the file name; expiry + signed params, then
`_finish_media` Range-probes. A direct `moviezzwaphd` `.mp4` URL
skips the page hops and probes directly. Status dead/blocked/unknown
by HTTP code on each hop. Wired into `SERVICE_RESOLVERS` and
`RESOLVER_BY_SERVICE`.

## Tests

13 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestMoviezzwaphdRecognition` ×2, `TestUnwrapMoviezzwaphd` ×11 —
full chain active from dwload, path spaces percent-encoded, download
link skips the dwload hop, direct file URL probes with one fetch,
page failure shapes 404/410 dead, 403/429 blocked, 500 unknown on
both hops, dwload page with no download link is unknown, download
page with no file link is unknown, verify-off stops after the href,
default UA stays a full browser string, non-MoviezWap URL refused
before any request, dispatch routes by shape + service). Fixtures
follow the live trace with an invented `st` token and a dynamic
expiry (~19 h out). Full suite: 365 tests OK.
`test_docs_invariants.py`: 22 tests OK.

## Live re-verification of the shipped code

The branch's `host_resolvers.py` run on the VM via its own
`resolve_url` against the live dwload link: status `active`, 206
video/mp4, 324,635,190 B, quality `320p`, `expires_in` 86400,
`signed_params` `["e", "st"]`. Backend CI on the branch (run id in
the parent report).

## Caveat

Single-title pattern (two file ids of one post). The resolver's
per-link Range probe is what guards generality. The MoviezWap
importer itself does not exist yet — this resolver is the per-link
half; the scraper-fix coordinator owns the harvester.
