## 2026-12-03 - Stream-404 recheck-refresh backfill (backend-stream-404-recheck-backfill, unlanded)
- recheck_banked refresh backfills expires_at: a temporary (is_temporary) row with expires_at NULL gets resolved_at + cache_ttl_h (6h) on a successful re-probe; permanent rows keep NULL, an existing expiry is never overwritten. The 403 carve-out now applies to pre-fix banked rows on their next refresh. reverify_after is unchanged by the backfill (same horizon either way).
- 3 new tests in RecheckRefreshBackfillTests (temporary NULL -> ceiling; permanent NULL stays NULL; existing expiry kept). Local OK: serve_verify 77, resolved_cache 134, hubcloud_oneround 20, bundle_handles 8, expiry_bank 36.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.

## 2026-12-03 - Stream-slowness fail-open serve (backend-stream-slow-serve, unlanded)
- Fail-open serve: aging banked row on want="watch" serves at once; the re-probe runs in a background daemon thread. A refused row is invalidated so the next press misses. Fresh rows unchanged; download still blocks.
- Timing: [stream-404] carries lookup/recheck/resolve/bank/total ms; a successful press past 5s emits [stream-slow]. Coalescing wait 12s -> 25s (under the 50s watchdog, 60s nginx timeout).
- Nginx: /api/v1/stream already runs proxy_read_timeout 60s in both vhosts (measured; the 15s figure was wrong) — NO change. The 5x 504s were full 60s upstream timeouts — the resolve stalling under lock; the fail-open serve is the fix.
- Download: failover answers carry failover_release_id/quality; want="download" gets no cross-release siblings; a winner banks under its own row; descriptors carry failover + resolved_quality + resolved_stream_id (opaque). App-side refusal is the sibling app lane's job.
- 17 new tests. Local OK: serve_verify 89, resolved_cache 134, bundle_handles 8, expiry_bank 36, fast_fetch 43, api_v2 131.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.
