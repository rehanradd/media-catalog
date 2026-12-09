# theneozen file-index API — netcap multimovies §5 (2026-12-09)

Branch `fix/theneozen-file-index-api`, from main `dbc8a899`. Builds
the theneozen file-index resolver the netcap capture unlocked: the
file index gives real release filenames + sizes, so HDTC vs WEB-DL
is visible before any byte moves. Own code written from the
technique descriptions in
`~/workspace/netcap-multimovies-20261209.md` §5 + §8 items 3 and 7
and the iqsmart sibling chain already in the repo — no copied code,
no hardcoded clearance, keys, tokens or signed URLs.

## Live proofs (2026-12-09, read-only probes from the Mumbai VM)

Title: Dhurandhar, IMDb `tt39139925`, embed URL taken live from the
multimovies movie page (key kept in memory only, never printed or
stored).

- `GET streams.theneozen.com/mymovieapi?imdbid=tt39139925&key=...`
  (Referer = the embed page) → 200, 4 files: WEB-DL 1080p 3.94 GB
  ×2, HDTC 1080p 4.4 GB, HDTC 720p 1.19 GB.
- `GET pro.theneozen.com/evid/<first fileslug>` → **302** to a
  minted `/svid/<38-char token>` (the 302's Location header is
  lowercase on the live host — the lookup is case-insensitive);
  svid page → 200.
- `POST pro.theneozen.com/embedhelper2.php`
  (`sid=<fileslug>&UserFavSite=&currentDomain=["streams.theneozen.com","pro.theneozen.com"]`,
  Referer = svid page) → 200: sources smwh (streamhg) / flmn
  (byse) / flls (earnvids) + base64 mresult with 12-char codes.
- `POST pro.theneozen.com/embeds/check_st_strm.php` → 200 body
  `Online` — but ONLY with the mirror's **encrypted** fields from
  the helper answer (`fileCode=encryptedValue`,
  `siteName=encryptedSiteName`, `key=encryptedApiKey`); the plain
  code + `streamhg`/`smwh` + embed key answered `Invalid Links`.
  The resolver forwards the encrypted fields per mint.
- `GET hanerix.com/e/<smwh code>` → 200, packed config unpacks to
  an HLS master on `cdn-centaurus.com` (`hls2/.../.urlset/master.m3u8`,
  `e=129600` = 36 h); Range probe → **200,
  application/vnd.apple.mpegurl, 1,798 B, "HLS master playlist"**.
- **End-to-end with the repo's own code** (`unwrap_theneozen`,
  run on the VM): status `active`, HTTP 200, HLS master as above,
  chosen file the WEB-DL 1080p 3.94 GB copy (not the bigger HDTC),
  health check `Online`, 4 files indexed.
- **Contradiction C7 confirmed:** insertunit never appeared in the
  live session; this flow is the live path and insertunit is never
  assumed.

## Code

`Fast_Fetch/importers/host_resolvers.py`:

- `SERVICE_THENEOZEN`, `THENEOZEN_HOST_RE/CONTENT_RE`,
  `theneozen_parse_url` / `is_theneozen_embed` (embed entry point
  is the streams host only; the pro `/svid/` page is not one).
- `_theneozen_parse_size` (`'3.94 GB'` → bytes),
  `_theneozen_file_score` / `_theneozen_rank_files` — print first
  (WEB-DL > WEBRip > HDTV > HDTC/HDTS/CAM), then resolution, then
  size.
- `_decode_mresult` — base64 mresult → mirror map or None; a list
  (empty `W10=`) answers None instead of crashing on `.get`.
- `_hanerix_m3u8s(fetch, code, referer)` — the packed-config hop
  shared with iqsmart (fetch hanerix page, unpack, read the m3u8s).
- `_post_form` — urlencoded POST tolerating a fetch with no data kwarg.
- `unwrap_theneozen`: file index (Referer = embed page; no
  Referer → 403 "Invalid dg") → ranked files → per file: evid
  302 → svid page → embedhelper2 → health check with the encrypted
  fields (a non-Online answer is a note, the Range probe is the
  verdict) → hanerix HLS + `_finish_media`. Files that fail any hop
  fall through to the next copy; no-smwh answers name the alternate
  mirrors (byse/earnvids) instead of resolving them. The TV path
  (`/myseriesapi`) follows the iqsmart sibling's shape and is NOT
  yet live-proven for theneozen.
- `unwrap_iqsmart` refactored onto `_decode_mresult` +
  `_hanerix_m3u8s` (behaviour unchanged) — this also fixes its
  live-noted crash when mresult decodes to a list.
- Wired into `SERVICE_RESOLVERS` (after iqsmart) and
  `RESOLVER_BY_SERVICE`.

## Tests

14 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(mocked fetches, offline, fake codes/URLs only):
`TestTheneozenRecognition` (3), `TestTheneozenUnpack` (9: full
chain prefers WEB-DL over the bigger HDTC, svid failure falls
through to the next file, list mresult is unknown not a crash,
no-streamhg names the alternates, empty index is dead, missing
key is unknown, TV calls myseriesapi, non-Online health check is
a note not a failure, ranking + size parsing), the iqsmart
list-mresult regression test, and a theneozen dispatch test.
Full suite: **366 tests OK**
(`python3 -S Fast_Fetch/importers/test_host_resolvers.py`).

## Notes for the merge

- No live token, signature, encrypted value, key or signed URL is
  stored in code, tests or docs; the key comes from the input embed
  URL, the encrypted health-check fields and the mirror codes are
  forwarded per mint, and every signed URL is re-minted per press.
