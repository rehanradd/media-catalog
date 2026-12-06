# ops_db — the derived-state database (plan §3.1, gate G3)

`Fast_Fetch/ops_db.py` is the access layer for the ops DB
(`<ledger-dir>/radd_ops.db`, overridable with `RADD_OPS_DB`). It holds
**only derived, reconstructable state** — nothing canonical lives here:

| table | source of truth | rebuild |
|---|---|---|
| `resolved_cache` | re-resolve from `download_sources` | `resolved_cache.py` |
| `fill_serve_stats`, `shared_warm_demand` | re-measure from serve traffic | `resolved_cache.py` |
| `host_health` | re-probe the hosts | `serve_verify.py` |
| `host_clearance` | re-run the clearance check | `host_clearance.py` |
| `clearance_loop_attempts` | re-run the loop | `clearance_loop.py` |
| `resolution_leases` | (schema only in v1; single-flight resolver is §1.1) | — |
| `watchdog_state` | re-derive from live checks | `radd_watchdog.py` |
| `daemon_jobs` | spool files | `radd_scheduler.py` |
| `daemon_metrics` | re-measure (playback p95 etc.) | API |

The ledger keeps: `download_sources`, `releases`, `cat_*`,
`admin_fleet_audit`, `cat_offset_votes`/`cat_offsets`,
`cat_entitlement_rules` — everything a rebuild or a restore must not
lose. If the ops file is deleted, the system re-derives it; if the
ledger is deleted, the ops file cannot rebuild it.

## Why a second file

The API serves reads from the ledger and writes tap-time cache rows
(`resolved_cache`, serve stats, note_failure) at request time. Before
G3 those writes went to the ledger itself, which meant the API was a
second writer of the file the daemon must own exclusively (plan §3.1:
one long-running process is the ONLY writer of the catalog DB). The
ops file moves those writes out of the ledger: the API opens the
ledger read-only and the ops file read-write, under the ops flock.
The daemon is the only process that opens the ledger read-write.

## Access pattern

* `ops_read(ledger_conn=None, *, ledger_path=None)` — read-only URI
  connection (`mode=ro`), busy_timeout = the API timeout (default
  250 ms, `RADD_API_BUSY_TIMEOUT_MS`, clamped 50–1000, absolute max
  1000 ms). If the `resolved_cache` table is missing, the schema is
  created first through one short `ops_write` — a read-only
  connection cannot run DDL, and `lookup_cache` must answer a miss,
  not raise.
* `ops_write(ledger_conn=None, *, ledger_path=None, timeout_ms=None)` —
  acquires the ops flock (`<ops>.lock`, `fcntl.flock`, non-blocking
  retry; `OpsLockBusy` on timeout — API 250 ms, background 5000 ms),
  ensures the schema, yields the connection, commits/rolls back.
  The flock is held across the caller's block, so callers keep blocks
  to one short bounded write.
* `ops_path_for_conn(ledger_conn)` — derives the ops path from a
  ledger connection via `PRAGMA database_list` (`:memory:` falls back
  to the config-derived path).
* `ledger_write_scope(name)` — context manager marking a ledger write
  transaction, for the never-nested guard.
* `enable_lock_order_checking(enabled)` — the daemon enables it
  unconditionally at startup; library users opt in via
  `RADD_SCHEDULER_DEBUG=1`. A violation raises `LockOrderViolation`
  (an `AssertionError`) in debug builds.
* Playback-waiting flag (G3.7): `playback_waiting_dir(spool_dir)` —
  one empty file per in-flight tap; `mark_playback_waiting` /
  `clear_playback_waiting` / `playback_waiting` /
  `playback_waiting_count`.
* `default_spool_dir(ledger_path)` — `RADD_SPOOL_DIR` wins, else
  `<ledger-dir>/spool`.

## The never-nested lock invariant (gate G3.5)

Never hold a main-DB write transaction while acquiring the ops flock,
and never hold the ops flock while acquiring a main-DB write
transaction. A job that needs both files does two separate short
transactions, releasing the first before acquiring the second. The
flock is a file lock, not a transaction, so `record_resolved_cache`'s
bank-time media probe (which runs before its INSERT) holds no DB
transaction across the probe.

## Seven questions the ops DB answers

1. **What lives here, and why not in the ledger?**
   Derived, reconstructable operational state only (see the table
   above). The ledger is the canonical catalog; anything whose loss
   would lose a user-visible fact (a work, a link, a vote, an
   entitlement rule, an audit row) stays in the ledger.
2. **Who may write it, and under what lock?**
   Any process that needs tap-time or background operational writes —
   the API, the watchdog, the daemon, the prefetch worker — under the
   ops flock (`<ops>.lock`, `fcntl.flock`). One writer at a time; the
   flock is non-blocking with a bounded retry (API 250 ms, background
   5000 ms), then `OpsLockBusy` instead of a silent queue.
3. **What happens when the ops file is corrupt or missing?**
   Missing: `ops_write`/`ops_read` create it and its schema on first
   use. Corrupt: the file is deleted and re-derived — nothing
   canonical is lost, only warm cache and recent telemetry. (The
   delete-and-rebuild procedure is a G5 recovery-step, not a v1
   code path.)
4. **How is it backed up?**
   It is not, on purpose. It is derived state; the backup budget
   (G2) covers the ledger. A restore of the ledger re-derives the ops
   file. The recovery state machine (G5) records
   `OPS_DB_CHECKPOINT_VALIDATED` when the ops file exists and its
   schema validates — a checkpoint, not a backup.
5. **How do readers see a consistent view?**
   The ops file is a normal SQLite WAL database: readers see a
   committed snapshot, writers serialize on the flock. The API's
   `lookup_cache` reads a committed row; a concurrent
   `record_resolved_cache` either committed before the read (visible)
   or after (miss, re-resolve). There is no cross-file transaction —
   the ledger and the ops file are never updated atomically together,
   and no caller may assume they are.
6. **What is the size bound?**
   `resolved_cache` is pruned by `prune_resolved_cache` (expiry +
   size cap, same policy as before the split — the table moved, the
   policy did not). `daemon_jobs` is bounded by spool depth (≤ 1,000
   pending + dead-lettered rows; completed rows are pruned by the
   watchdog on a rolling window). `daemon_metrics` is a key/value
   table — tens of rows. `host_health` / `clearance_loop_attempts`
   are bounded by the host count and the loop's retention.
7. **What breaks if the ops DB is unavailable?**
   The API degrades to uncached resolves (lookup misses, re-resolve
   live) — playback still works, slower. The daemon degrades to
   spool-only operation (job records are lost, but the spool files
   are the durable record). The watchdog alerts on the ops-file
   failure. Nothing user-visible is lost, because nothing canonical
   lives here.

## G3.6 — one ops writer

The sweep, watchdog and domain_watch write operational state through
the ops file (via `ops_write`) or through the spool
(`radd_scheduler.submit_job`) — never by opening the ledger. The
sweep's verdicts go through spool job `apply_verdicts`; the watchdog
writes `watchdog_state` and submits merge/project jobs; the domain
watch writes `host_health` and `host_clearance` through the ops file.
