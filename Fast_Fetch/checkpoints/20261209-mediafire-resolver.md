# MediaFire resolver — re-crack report §16 (2026-12-09)

Branch `fix/mediafire-resolver`, from main `a9cc5fe9`. Adds the
MediaFire resolver the §16 world4ufree chain completed to: the file
page's Download button href is the direct file URL
`downloadNNNN.mediafire.com/<token>/<fileid>/<filename>`. Own code
written from the technique description — no copied code.

## Live proofs (2026-12-09)

- The §16 direct URL Range-probed from HATCH: HTTP 206,
  video/x-matroska, 1,166,506,558 B (1.09 GB),
  `Content-Range: bytes 0-0/1166506558`, `Accept-Ranges: bytes`.
  The pattern is live.
- File page `mediafire.com/file/afb8uo7pw1lonob/` with a bare
  browser UA: 403 Forbidden from BOTH HATCH and the Mumbai VM.
  With the fuller browser header set (Chrome 120 UA + Accept +
  Accept-Language + Referer `https://www.mediafire.com/` +
  Sec-Fetch-Dest/Mode/Site + Upgrade-Insecure-Requests): 200,
  317,640 B, exactly ONE `download\d+.mediafire.com` href, filename
  in page. The resolver sends that header set (`MEDIAFIRE_PAGE_HEADERS`).
- The href's token DIFFERS from the §16 token for the same file id +
  filename: the token is minted per page load (like HubCloud's
  per-load token). The resolver fetches fresh per resolve and never
  banks the direct URL as permanent.
- Bogus file (`/file/0000000000000/nonexistent-file.mkv`) from the VM
  with the same headers: 404 — a deleted file is a clean 404, so
  the resolver's status mapping (404/410 → dead) handles it.

## Code

`Fast_Fetch/importers/host_resolvers.py`: `SERVICE_MEDIAFIRE`,
`MEDIAFIRE_FILE_RE`, `MEDIAFIRE_DIRECT_RE`,
`MEDIAFIRE_PAGE_HEADERS`, `is_mediafire_file(url)`,
`unwrap_mediafire(url, fetch=None, verify=True, referer=None)` —
GET the file page, read the Download href, one Range probe is the
gate evidence, `is_temporary=True`, filename from the direct URL
tail into `sources[0]["label"]`, status dead/blocked/unknown by HTTP
code, "file page carries no download link" → unknown. Wired into
`SERVICE_RESOLVERS` and `RESOLVER_BY_SERVICE`.

## Tests

9 new tests in `Fast_Fetch/importers/test_host_resolvers.py`
(`TestMediafireRecognition` ×1, `TestUnwrapMediafire` ×8 — full
chain active, page fetch carries browser headers, deleted file is
dead, no-download-link is unknown, failure shapes 404/410 dead,
403/429 blocked, 500 unknown, verify-off stops after the href,
non-MediaFire URL refused before any request, dispatch routes by
shape + service). Fixtures use the REAL §16 values (file id
`afb8uo7pw1lonob`, filename `Drk.S1E1.108p_w4ufree.site.mkv`,
direct URL `download2288...`, size 1166506558). Full suite:
342 tests OK. One test was fixed during writing: an early version
called live `resolve_url` inside a test — removed, since the test
file replaces `socket.socket` with a raiser and tests must use the
injected fetch only.

## Caveat

Single-sample pattern: confirmed on ONE live file (upload
2026-12-01). The resolver's per-link Range probe is what guards
generality. Backend CI on the branch (run id in the parent report).
