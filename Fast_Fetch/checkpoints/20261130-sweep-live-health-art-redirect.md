# 2026-11-30 - Sweep (a) live service health: art redirect crash

Branch `sweep-live-health-art-redirect-20261130` off cb0c7f8d (origin/main verified
via `git ls-remote` before starting).

## Live checks (SSH, read-only; API serve PID 1687068, port 8080)

- GET /api/v1/posts → 200, ~0.9s. GET /api/v1/posts?q=spongebob → 200, 0.64s.
- GET /api/v1/search/by-media?q=spongebob → 200, 2.5s.
- GET /api/v1/facets → 200 (4.21s first, 0.005s cached on re-measure).
- GET /api/v1/related?work_id=1327 → 200 in 3.67s, then one transient 503 at
  10.05s, retried to 200 in 5.59s and 4.83s — load contention, not a new
  deterministic failure (item-10 fix intact: total 184,525).
- POST /api/v2/play {"release_id": 90212} → 200 in 0.03s but served release
  252505 (Like Crazy), NOT 90212. Cause: the route defaults
  `legacy_release_id=True`, so a bare cat id is translated through
  `cat_id_map` (90212 → 252505 at rev 14). NOT a bug: the app sends
  `legacy_release_id=false` for v2 plays (`DetailViewModel`, `workId < 0`
  rule), and the default is the documented Salaar behaviour for v1 callers.
  With the flag false, 90212 answers as SpongeBob S08E21 1080p HEVC — but
  `playable: false, reason: download_only`: its 3 stream candidates are all
  dead (1 expired, 2 dead). Work-level play of 1327 also returns
  download_only (best print 90088, 0 stream candidates). Data state, no live
  DB writes made.
- Play path itself works: the mistranslated Like Crazy bundle's tier token
  → GET /api/v1/stream?id=<28-char token> → 302 in 3.04s to a presigned R2 URL.
- Error rates from /tmp/radd-api.log (window ~08:05–08:54, 715 lines, 23
  tracebacks): 15 × UnicodeEncodeError in `_serve_art` (below), 2 ×
  `sqlite3.OperationalError: database is locked` in `record_link_report`,
  rest parser noise. No 4xx/5xx access-log lines — the file is app stdout,
  not an access log.

## FOUND 1 (fixed): art redirect crash — `UnicodeEncodeError` in `_serve_art`

`viewer.py _serve_art` sent the stored poster URL raw as the `Location`
header; `send_header` encodes latin-1, so any non-ASCII character raised and
the request died with no HTTP response at all. Reproduced live on post 55
(KONOSUBA poster URL with an en dash): curl exit 52, http 000, and the
traceback count went 23 → 24 with the crash at `viewer.py:8369`.
Blast radius: 215,502 `posts` rows carry a non-ASCII poster URL, 56,439 a
non-ASCII backdrop URL (of 462,071 posts).

Fix: `redact.safe_location_url()` percent-encodes a redirect target
(already-encoded sequences survive, ASCII passes through, unparseable answers
None), applied at every `Location` sender — art, live-tv, stream cache hit,
resolve, download in `viewer.py`, and /v2/resolve in `api_v2.py`. An
unencodable target degrades to the JSON descriptor (or 404 for art) instead
of dropping the connection.

## FOUND 2 (fixed): locked link-report write dropped the connection

POST /links/{id}/report hit `database is locked` (busy_timeout is already
30000 — the sweep/merge writer held the lock longer) and the exception
escaped `route_post`, so the client saw a network error. Now a lock error
degrades to problem `unavailable` (503) with `Retry-After: 60`; any other
write failure still raises.

## Tests (local, hatch; full test_redact.py is load-flaky here — see below)

- New: 5 `SafeLocationUrlTests` + 2 `ArtUnicodeRedirectTests` (real loopback
  server, unicode poster → 302 with `%E2%80%93` Location) in
  `test_edge_phase1.py` — 26 tests OK; 1 new lock-degradation test in
  `test_api_v2.py` — 126 tests OK; `test_download_endpoint.py` 31 OK.
- `test_redact.py` full suite flakes locally under load (load ~4–5 on this
  1-vCPU box): 1–3 TimeoutErrors in HTTP play tests per run with the fix,
  and the BASE commit fails the same way at the same load (2 TimeoutErrors),
  while base passes at lower load. Per root AGENTS.md, only CI's timing
  decides; the affected tests pass in isolation with the fix.

## CI

Backend run 46353016656 + Android run 46353023767, both `success` on code
tip 25934893 (dispatched with `gh api -i`, 204 each; the push-triggered
backend run 46352995632 was cancelled as superseded). Gate-ready; NOT gated,
NOT merged, NOT landed. A docs-only follow-up commit (this note's own
recording) re-runs CI on the new tip; its run IDs are in the sweep report.
