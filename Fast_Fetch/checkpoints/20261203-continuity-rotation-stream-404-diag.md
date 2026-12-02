# CONTINUITY.md rotation — stream-404 diagnostics (2026-12-02)

The 2026-12-02 stream-404 diagnostics entry, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the stream-slowness fix, to bring the index back under its 12,000-byte budget.

## 2026-12-02 - Stream-404 diagnostics + resilience (backend-stream-404-diag, unlanded)
- Per-404 reason logging: _log_stream_404 in the stream 404 else only; one [stream-404] line per 404 (source_id, client_ip, lookup, recheck, resolve_reason, resolve_fail_cause, unwrap_http_status), in the API log. Diagnosis via lookup_cache + _servable_banked_hit (diagnosis=).
- Recheck fail-open on 5xx: serves the banked row as transport (no refresh) on a 500-599 probe; still refuses 404/410/expired/empty-file. Banking: a temporary (is_temporary) row with no measured/derivable expiry banks resolved_at + cache_ttl_h (6h); permanent rows stay NULL.
- 18 new tests: RecheckBankedTests 6, TestBankCeilingExpiry 3, TestLookupDiagnosis 7, bundle-handles 404 log + still-404s 2. Local OK: serve_verify 74, resolved_cache 134, bundle_handles 8, expiry_bank 36, hubcloud_oneround 20, redact 129 (re-run; 1 transient error, known flake).
- CI 46939030683 FAILED on 1 test (hubcloud_oneround: pixeldrain.dev sibling must bank NULL, but gate v1 fired on category B - pixeldrain.dev derives B, is_temporary=0; banked value was now+6h, verified). Gate narrowed to is_temporary alone; regression test added. CI re-run pending. Do NOT merge - parent gates.
