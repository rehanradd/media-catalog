# CONTINUITY.md rotation — projector-prune-stale-ledger-release (2026-12-04)

The oldest session entry, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the projector-prune-stale-ledger-release fix, to bring the index back under its 12,000-byte budget.

## 2026-12-04 - Stream-nonmedia-1-16 (backend-stream-nonmedia-1-16, unlanded)
- The stream route 302'd the player at a known non-media target: link 6340419 is a 1.2 GB .zip (HubCloud drive, mime application/x-zip) — the bank refuses it as non-media (no resolved_cache row), the Stage-2 gate accepts kind "file" for watch, and the serve decision read only success+url, so the player stalled ~50 s on a file it can never play.
- Fix in `viewer.py` (/api/v1/stream only): `_is_non_media_mime` denylist (application/x-zip, application/zip, text/*, application/xhtml+xml) applied between the bank block and the 302 decision — a non-media resolve answer becomes success=False and falls through to the existing 404 no_playable_source branch. Download untouched (a .zip is a real file to download). Known gap, not this fix: a .zip served as application/octet-stream still banks and 302s (a verify_media_bytes gap).
- Tests: new `test_stream_refuses_to_302_a_zip_archive` in `test_download_endpoint.py` (proves 302 pre-fix, 404 + no Location post-fix, and the same link still 302s on /api/v1/download). Local OK: test_download_endpoint 32, TestBankRefusesNonMedia 3.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.
