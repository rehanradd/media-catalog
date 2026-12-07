# Phase 2 — prepare per-candidate bound + host skip (2026-12-08, ~02:00 PKT)

Branch `fix/prepare-fallback-next-print` (Phase 1 tip `152ef49b`). Phase 1's
per-band fallback was starved live: Inception's best prints carry uploadflix
links that take 30–37 s to fail and eat the whole 15 s prepare deadline, and
the live links sit past the 6-resolve cap. Scratch proof 01:02 PKT 8 Dec:
Inception 0 qualities, FD 3.

## What changed

- **Per-candidate bound (8 s)** — `api_v2._PREPARE_PER_CANDIDATE_SECONDS`.
  A round that blocks a later TIER link (a fallback print, not a backup
  handle of the same print) cuts its candidates off at the bound and waits
  at most that long; a round with nothing behind it gets the whole remaining
  call deadline, so a 10 s live re-unwrap still verifies (release 619440,
  2026-12-06 — the pre-existing test pins this). The bound is enforced twice:
  the resolver caps its own fetches at the remaining time, and the route's
  round wait is the backstop.
- **Resolver honours the bound** — `host_resolvers.resolve_deadline_scope`
  (thread-local, nested scopes take the min, restored on exit) +
  `_cap_fetch_timeout`, applied in `http_request`, `_http_request_urllib`,
  `KeepAliveFetch.fetch`, `_cookie_jar_fetch._fetch`, `_unverified_fetch`;
  `current_hosts.default_fetch` borrows the cap defensively (no-op if the
  module is not importable). `fast_fetch.resolve_deadline_scope` delegates
  to it (no-op when the resolvers module is absent). Set by
  `_prepare_live_resolve_job` on its pool-worker thread, so it covers the
  resolve's failover siblings on the same thread. The Stage-1 sibling
  failover runs on pool threads and is NOT covered — its own 10 s budget
  and the route's wait bound it instead.
- **Host skip** — `_prepare_host_key` (hostname of source/final URL, lower,
  `www.` stripped) + `_prepare_failure_is_host_level` (transport verdict,
  403/429/5xx, `bridge_unresolved` / `no_unwrapper` / `stale_probe_failed` /
  rate-limited). A host that fails at host level in this call is skipped for
  its later candidates. File-level failures (404/410, `not_media`) do NOT
  skip the host. `_prepare_live_resolve_job` now returns
  `(accepted, rate_limited, host_failed)`.
- **Slots carry tier_count** — `_prepare_quality_slots` returns
  `(quality, band, candidates, tier_count)`; the bound applies only while a
  later tier link waits. The old `blocks_later` counted backup handles too,
  which broke the 10 s test (a single-print slot with backups was bounded
  and no candidate ever completed).

## Tests (all fail on old code — host-skip fails behaviourally 2 != 1, the
## rest on the missing new attributes; verified against a temp worktree at
## 152ef49b)

- `test_api_v2.py` +3: slow candidate abandoned for the fallback (bound
  0.3 s patched in; 3 s stub; elapsed < 2.5 s; first call's deadline is the
  bound); failed host skipped for later candidates; file-level failure does
  NOT skip the host. Slot test now also pins `tier_count == 2`.
- `test_resolver_probes.py` +4 `ResolveDeadlineTests`: cap identity, cap to
  remaining deadline, nested min + restore, floor 0.05 s, `http_request`
  passes the capped timeout to the pool.
- `test_current_hosts.py` +1: `default_fetch` caps its socket timeout
  inside a deadline scope.

Local: test_api_v2 163 OK, test_resolver_probes 22 OK, test_current_hosts
92 OK, test_resolver_stage1 36 OK, test_resolver_stage2 20 OK,
test_database 261 OK (skipped=1).

## Proof owed (not yet run)

Scratch proof on a copy of the live DB (`launch-v3.pathc-20261207.db`):
Inception prepare must return >= 1 quality (expect 480p only — the 1080p
themoviebox needs round 2 with ~2.8 s left and 5.4 s of work; a per-slot
pipeline would be needed for 1080p too, not attempted here), FD still 3.
CI runs to be dispatched after commit; do NOT merge/publish/restart live.
