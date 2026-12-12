#!/usr/bin/env python3
"""ops_db — the ops SQLite file (plan §3.1, "High-churn tables live in a
separate ops SQLite file").

The ops file holds ONLY derived, reconstructable operational state — never
canonical truth:

* ``resolved_cache`` — banked resolved URLs (+ ``fill_serve_stats``,
  ``shared_warm_demand`` telemetry, via :mod:`resolved_cache`).
* ``host_health`` — the host circuit breaker (via :mod:`serve_verify`).
* ``host_clearance`` + ``clearance_loop_attempts`` — earned clearances.
* ``resolution_leases`` — single-flight resolver leases (schema only in
  v1; the single-flight resolver itself is §1.1 work).
* ``watchdog_state`` — watchdog state (the watchdog never writes the
  main DB to record what it saw).
* ``daemon_jobs`` / ``daemon_metrics`` — the scheduler daemon's own
  execution records and metrics (completed execution IDs, playback p95).

The canonical ledger and the serving projection (``cat_*``) stay together
in the main DB. Every row here can be rebuilt from the ledger +
verification events + current policy, so the ops file needs no cross-DB
transaction with the ledger — a job that needs both files does two
separate short transactions (the never-nested invariant, below).

Access rules (plan §3.1):

* Every ops-file write — from the daemon, the API, or any other process
  — takes the same ops lock file (``<ops>.lock``, ``fcntl.flock``),
  is short and bounded (50–100 rows/txn, < 10 ms hold for background
  batches), and never holds a DB transaction during a network request.
  The flock is a file lock, not a transaction: :func:`resolved_cache`
  's bank-time media probe runs before its INSERT, so no DB
  transaction is ever held across the probe — but the flock IS held
  across the caller's block, so callers must keep blocks short (the
  probe is bounded to 10 s and is typically < 1 s).
* Reads take no lock (WAL readers) and never run DDL.
* Per-workload busy_timeout: API short bounded waits (default 250 ms,
  ``RADD_API_BUSY_TIMEOUT_MS``, absolute max 1000 ms) + fast failure
  and retry; background jobs 5000 ms; the daemon yields instead of
  blocking (it retries on its next tick).

Never-nested lock invariant (plan §3.1, Claude closure defect F): never
hold a main-DB write transaction while acquiring the ops flock; never
hold the ops flock while acquiring a main-DB write lock. A job that
needs both files does two separate short transactions, releasing the
first before acquiring the second. The invariant is enforced by a
thread-local guard (see :func:`enable_lock_order_checking`): the daemon
enables it unconditionally at startup; library users opt in with
``RADD_SCHEDULER_DEBUG=1``. A violation raises :class:`AssertionError`
in debug — it is easy to violate silently, so the check exists to be
tripped in tests, not just stated in a doc.

Path resolution: ``RADD_OPS_DB`` wins; otherwise the ops file sits
beside the ledger (``<ledger-dir>/radd_ops.db``). ``ops_read`` /
``ops_write`` accept a ledger connection and derive the path from it
(``PRAGMA database_list``), which is how the request path — which
already holds a ledger connection — reaches the ops file without
knowing any path.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import sqlite3
import threading
import time
from pathlib import Path

try:
    import config as _config
except Exception:  # pragma: no cover - package-style import fallback
    try:
        from Fast_Fetch import config as _config  # type: ignore
    except Exception:  # pragma: no cover
        _config = None  # type: ignore

__all__ = [
    "OPS_DB_FILENAME",
    "API_BUSY_TIMEOUT_MS",
    "BACKGROUND_BUSY_TIMEOUT_MS",
    "MAX_API_BUSY_TIMEOUT_MS",
    "OpsLockBusy",
    "LockOrderViolation",
    "ops_path",
    "ops_path_for_conn",
    "ops_lock_path",
    "ops_read",
    "ops_write",
    "ensure_ops_schema",
    "default_spool_dir",
    "playback_waiting_dir",
    "playback_waiting",
    "playback_waiting_count",
    "mark_playback_waiting",
    "clear_playback_waiting",
    "enable_lock_order_checking",
    "lock_order_checking_enabled",
    "ledger_write_scope",
]

#: The ops file name, beside the ledger.
OPS_DB_FILENAME = "radd_ops.db"

#: API tap-time waits: short bounded waits + fast failure and retry.
#: Tuned to 100–250 ms in §0.7/G4.2; 1000 ms is the absolute max.
MAX_API_BUSY_TIMEOUT_MS = 1000


def _api_busy_timeout_ms() -> int:
    try:
        value = int(os.environ.get("RADD_API_BUSY_TIMEOUT_MS", "250"))
    except ValueError:
        value = 250
    return max(50, min(MAX_API_BUSY_TIMEOUT_MS, value))


API_BUSY_TIMEOUT_MS = _api_busy_timeout_ms()

#: Background jobs (verification, TTL, backfill): bounded retries, 5000 ms.
BACKGROUND_BUSY_TIMEOUT_MS = 5000

#: How long a tap-time writer waits for the ops flock before giving up
#: (banking is best-effort; a skipped bank never fails the press).
OPS_LOCK_API_TIMEOUT_MS = 250
#: How long a background writer waits for the ops flock.
OPS_LOCK_BACKGROUND_TIMEOUT_MS = 5000
#: Frankfurt blitz assign/report: twelve lanes share one token and one
#: ops flock; the tap-time 250 ms budget made every overlap a 503 and
#: the fixed Retry-After re-synchronised the retries into waves that
#: killed lanes (2026-12-12). These are server-to-server calls with no
#: tap waiting on them, so they queue for the flock instead.
OPS_LOCK_FRANKFURT_TIMEOUT_MS = 20000


class OpsLockBusy(TimeoutError):
    """The ops flock could not be acquired inside the caller's budget."""


class LockOrderViolation(AssertionError):
    """A never-nested lock invariant was violated (debug builds only)."""


# ── paths ───────────────────────────────────────────────────────────────────

def _ledger_dir(ledger_path=None) -> Path:
    if ledger_path is not None:
        return Path(ledger_path).expanduser().resolve().parent
    if _config is not None:
        try:
            return Path(_config.DB_PATH).expanduser().resolve().parent
        except Exception:
            pass
    return Path(__file__).resolve().parent


def ops_path(ledger_path=None) -> Path:
    """The ops file for a ledger path (``RADD_OPS_DB`` wins)."""
    env = os.environ.get("RADD_OPS_DB")
    if env:
        return Path(env).expanduser()
    return _ledger_dir(ledger_path) / OPS_DB_FILENAME


def ops_path_for_conn(ledger_conn) -> Path:
    """The ops file for a ledger connection (``PRAGMA database_list``).

    A ``:memory:`` ledger has no file; that answers the config-derived
    path, which is the only sane pairing for an in-memory test DB.
    """
    try:
        rows = ledger_conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == "main" and row[2]:
                return ops_path(row[2])
    except sqlite3.Error:
        pass
    return ops_path()


def ops_lock_path(ops_file) -> Path:
    """The flock file for an ops file."""
    return Path(str(ops_file) + ".lock")


def default_spool_dir(ledger_path=None) -> Path:
    """The daemon spool directory (``RADD_SPOOL_DIR`` wins)."""
    env = os.environ.get("RADD_SPOOL_DIR")
    if env:
        return Path(env).expanduser()
    return _ledger_dir(ledger_path) / "spool"


# ── never-nested lock-order guard ─────────────────────────────────────────────

_TLS = threading.local()
_LOCK_ORDER_CHECKING = bool(os.environ.get("RADD_SCHEDULER_DEBUG"))


def enable_lock_order_checking(enabled: bool = True) -> None:
    """Turn the never-nested assertion on/off (daemon: always on)."""
    global _LOCK_ORDER_CHECKING
    _LOCK_ORDER_CHECKING = bool(enabled)


def lock_order_checking_enabled() -> bool:
    return _LOCK_ORDER_CHECKING


def _state():
    state = getattr(_TLS, "ops_lock_state", None)
    if state is None:
        state = {"ops_lock": 0, "ledger_write": 0}
        _TLS.ops_lock_state = state
    return state


def _check_no_ops_lock(where: str) -> None:
    if _LOCK_ORDER_CHECKING and _state()["ops_lock"]:
        raise LockOrderViolation(
            f"{where}: acquiring a main-DB write lock while holding the "
            "ops flock — the never-nested invariant forbids it (do the "
            "ops write first, release it, then the ledger write)")


def _check_no_ledger_write(where: str) -> None:
    if _LOCK_ORDER_CHECKING and _state()["ledger_write"]:
        raise LockOrderViolation(
            f"{where}: acquiring the ops flock while holding a main-DB "
            "write transaction — the never-nested invariant forbids it "
            "(commit/release the ledger transaction first)")


@contextlib.contextmanager
def ledger_write_scope(where: str = "ledger write"):
    """Mark a main-DB write transaction (daemon ledger work).

    The daemon wraps every ledger transaction in this scope so the
    guard can prove no ops flock is acquired inside it. Raises
    :class:`LockOrderViolation` in debug when the ops flock is held.
    """
    _check_no_ops_lock(where)
    _state()["ledger_write"] += 1
    try:
        yield
    finally:
        _state()["ledger_write"] -= 1


# ── the ops flock ─────────────────────────────────────────────────────────────

def _ensure_shared_mode(path) -> None:
    """Best-effort ``chmod 660`` on a shared ops file (fence, G3.2).

    The ops file and its flock are written by BOTH the daemon user and
    the API user (same group, ``raddread``). SQLite creates its files
    mode 0644 & ~umask, so a file created under umask 022 lands 0644
    and the other user cannot open it read-write — the first process
    to touch the file must make it group-writable. Whoever creates
    the file owns it, so this chmod succeeds for the creator; for any
    other caller it is a no-op (EPERM ignored). Deployment order is
    still daemon-first — this only removes the ordering hazard.
    """
    try:
        os.chmod(path, 0o660)
    except OSError:
        pass


@contextlib.contextmanager
def _ops_flock(ops_file, timeout_ms: int):
    """Hold an exclusive flock on ``<ops>.lock`` for the block.

    Non-blocking attempts in a short sleep loop, so the caller fails
    fast instead of blocking behind a stuck writer. Raises
    :class:`OpsLockBusy` on timeout. The guard records the hold so a
    nested ledger write inside the block trips the invariant in debug.
    """
    _check_no_ledger_write("ops_write")
    lock_file = ops_lock_path(ops_file)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_ms / 1000.0
    handle = open(lock_file, "a+b")
    _ensure_shared_mode(lock_file)
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OpsLockBusy(
                        f"ops lock {lock_file} busy after {timeout_ms} ms")
                time.sleep(0.005)
        _state()["ops_lock"] += 1
        try:
            yield handle
        finally:
            _state()["ops_lock"] -= 1
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        except Exception:
            pass
        handle.close()


# ── schema ────────────────────────────────────────────────────────────────────

_RESOLUTION_LEASES_DDL = """
CREATE TABLE IF NOT EXISTS resolution_leases (
    lease_id TEXT PRIMARY KEY,
    source_id INTEGER NOT NULL,
    owner_token TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'held'
);
CREATE INDEX IF NOT EXISTS idx_leases_source
    ON resolution_leases(source_id, expires_at);
"""

_WATCHDOG_STATE_DDL = """
CREATE TABLE IF NOT EXISTS watchdog_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""

#: Device-probe assignments (design §10.4) — the same shape as
#: `resolution_leases`, because it is the same problem (single-flight
#: work with an owner and an expiry), but its own rows: a resolve
#: lease and a probe assignment are different work, and mixing them
#: would let a stuck resolve block a probe (or the reverse). One extra
#: column the design's sketch omits: `link_id` — a handle is minted
#: per call, so "is this link held right now?" cannot be answered
#: from the handle string alone (`device_probes` documents why).
_PROBE_ASSIGNMENTS_DDL = """
CREATE TABLE IF NOT EXISTS probe_assignments (
    lease_id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL,
    link_id INTEGER NOT NULL,
    device_token_hash TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'held'
);
CREATE INDEX IF NOT EXISTS idx_probe_assignments_link
    ON probe_assignments(link_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_probe_assignments_device
    ON probe_assignments(device_token_hash, acquired_at);
CREATE INDEX IF NOT EXISTS idx_probe_assignments_stream
    ON probe_assignments(stream_id, expires_at);
"""

#: Device-probe journal (design §2) — one row per accepted device
#: result, tagged `source='device'`, in the ops DB beside
#: `client_link_reports`. The audit trail every crowd verdict traces
#: to, and the input the folding job drains. `folded`: 0 pending,
#: 1 folded, 2 held (a failure run that has not met quorum yet —
#: re-examined on the next fold, never dropped).
_DEVICE_PROBE_REPORTS_DDL = """
CREATE TABLE IF NOT EXISTS device_probe_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link_id INTEGER NOT NULL,
    ledger_link_id INTEGER NOT NULL,
    device_token_hash TEXT NOT NULL,
    ok INTEGER NOT NULL,
    http_status INTEGER NOT NULL DEFAULT 0,
    protocol TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    speed_mbps REAL,
    accepts_ranges INTEGER NOT NULL DEFAULT 0,
    resumable INTEGER NOT NULL DEFAULT 0,
    cors_open INTEGER NOT NULL DEFAULT 0,
    streamable INTEGER NOT NULL DEFAULT 0,
    downloadable INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL,
    app_version TEXT NOT NULL DEFAULT '',
    device_form TEXT NOT NULL DEFAULT 'phone',
    source TEXT NOT NULL DEFAULT 'device',
    folded INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_device_probe_reports_device
    ON device_probe_reports(device_token_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_device_probe_reports_link
    ON device_probe_reports(link_id, created_at);
CREATE INDEX IF NOT EXISTS idx_device_probe_reports_folded
    ON device_probe_reports(folded, created_at);
"""

_DAEMON_JOBS_DDL = """
CREATE TABLE IF NOT EXISTS daemon_jobs (
    execution_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'P2',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_daemon_jobs_type
    ON daemon_jobs(job_type, status);
"""

_DAEMON_METRICS_DDL = """
CREATE TABLE IF NOT EXISTS daemon_metrics (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""

#: Shortened download links (G3 viewer retarget). Shortening is
#: operational state, not catalog state: the mint is request-time (a
#: 302 must carry the shortened target at once, so this never goes
#: through the spool), the cache only saves shortener quota, and a
#: lost row costs one more API call, never a fact. Same shape as the
#: ledger's old ``cat_shortened_links`` — the table moved files, the
#: columns did not — so ``viewer.ensure_shortened_links`` keeps
#: working on any connection it is handed.
_SHORTENED_LINKS_DDL = """
CREATE TABLE IF NOT EXISTS cat_shortened_links (
    original_url TEXT PRIMARY KEY,
    shortener_name TEXT,
    shortened_url TEXT,
    created_at INTEGER
);
"""


def _exec_ddl(conn: sqlite3.Connection, ddl: str) -> None:
    """Execute a DDL block statement by statement.

    ``sqlite3.Connection.execute`` runs one statement only, and
    ``executescript`` issues an implicit COMMIT first — neither is
    acceptable inside a caller-owned transaction. The blocks here are
    static, semicolon-terminated, comment-free DDL, so a split is
    exact.
    """
    for stmt in ddl.split(";"):
        stmt = stmt.strip()
        if stmt:
            conn.execute(stmt)


def ensure_ops_schema(conn: sqlite3.Connection) -> None:
    """Create every ops table (idempotent, IF NOT EXISTS).

    Called by :func:`ops_write` on every write open — cheap after the
    first — and never by :func:`ops_read` (a read-only connection cannot
    run DDL). The caller owns the transaction; this never commits.
    """
    import resolved_cache
    import serve_verify
    import host_clearance

    resolved_cache.init_resolved_cache(conn)
    resolved_cache._ensure_fill_serve_stats(conn)
    resolved_cache._ensure_demand_table(conn)
    serve_verify._ensure_host_health(conn)
    for statement in host_clearance._DDL_STATEMENTS:
        conn.execute(statement)
    _exec_ddl(conn, _RESOLUTION_LEASES_DDL)
    _exec_ddl(conn, _PROBE_ASSIGNMENTS_DDL)
    _exec_ddl(conn, _DEVICE_PROBE_REPORTS_DDL)
    _exec_ddl(conn, _WATCHDOG_STATE_DDL)
    _exec_ddl(conn, _DAEMON_JOBS_DDL)
    _exec_ddl(conn, _DAEMON_METRICS_DDL)
    _exec_ddl(conn, _SHORTENED_LINKS_DDL)
    # clearance_loop_attempts lives in the ops file too (W13).
    try:
        import clearance_loop
        for statement in clearance_loop._ATTEMPTS_DDL:
            conn.execute(statement)
    except Exception:
        pass


def _has_resolved_cache(ops_file) -> bool:
    """True when the ops file already has the resolved_cache table."""
    try:
        conn = sqlite3.connect(f"file:{ops_file}?mode=ro", uri=True,
                               timeout=0.25)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'resolved_cache'").fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


# ── connections ───────────────────────────────────────────────────────────────

@contextlib.contextmanager
def ops_read(ledger_conn=None, *, ledger_path=None):
    """A read-only ops connection (no flock, no DDL, short busy_timeout).

    If the ops file has no ``resolved_cache`` table yet (fresh deploy),
    the schema is created first through one short :func:`ops_write` —
    a read-only connection cannot run DDL, and ``lookup_cache`` on a
    missing table must answer a miss, not raise.
    """
    ops_file = (ops_path_for_conn(ledger_conn) if ledger_conn is not None
                else ops_path(ledger_path))
    if not _has_resolved_cache(ops_file):
        with ops_write(ledger_conn, ledger_path=ledger_path,
                       timeout_ms=OPS_LOCK_API_TIMEOUT_MS):
            pass
    conn = sqlite3.connect(f"file:{ops_file}?mode=ro", uri=True,
                           timeout=API_BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {API_BUSY_TIMEOUT_MS}")
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def ops_write(ledger_conn=None, *, ledger_path=None, timeout_ms=None):
    """A write ops connection under the ops flock (short, bounded).

    Acquires the flock first (``OpsLockBusy`` on timeout — the caller
    fails fast and retries; banking is best-effort), ensures the
    schema, yields the connection, and commits on success / rolls back
    on error. The flock is held across the caller's block: keep blocks
    to one short bounded write (50–100 rows, < 10 ms hold for
    background batches). Never open a main-DB write transaction inside
    this block — the guard raises in debug.
    """
    if timeout_ms is None:
        timeout_ms = OPS_LOCK_BACKGROUND_TIMEOUT_MS
    ops_file = (ops_path_for_conn(ledger_conn) if ledger_conn is not None
                else ops_path(ledger_path))
    ops_file.parent.mkdir(parents=True, exist_ok=True)
    with _ops_flock(ops_file, timeout_ms):
        conn = sqlite3.connect(ops_file, timeout=timeout_ms / 1000.0)
        _ensure_shared_mode(ops_file)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                f"PRAGMA busy_timeout = {BACKGROUND_BUSY_TIMEOUT_MS}")
            ensure_ops_schema(conn)
            yield conn
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()


# ── playback-waiting flag (G3.7) ──────────────────────────────────────────────

def playback_waiting_dir(spool_dir) -> Path:
    """``<spool>/playback_waiting`` — one empty file per in-flight tap."""
    return Path(spool_dir) / "playback_waiting"


def mark_playback_waiting(spool_dir, token: str) -> Path:
    """Signal "a playback request is in flight" (API tap start).

    One file per tap (``<token>``); concurrent taps each leave their
    own file, so no refcount can race. Best-effort, never raises.
    """
    flag_dir = playback_waiting_dir(spool_dir)
    try:
        flag_dir.mkdir(parents=True, exist_ok=True)
        flag = flag_dir / str(token)
        flag.touch(exist_ok=True)
        return flag
    except OSError:
        return flag_dir / str(token)


def clear_playback_waiting(spool_dir, token: str) -> None:
    """Clear one tap's flag (API tap end). Best-effort, never raises."""
    try:
        (playback_waiting_dir(spool_dir) / str(token)).unlink(
            missing_ok=True)
    except OSError:
        pass


def playback_waiting(spool_dir) -> bool:
    """True while any playback request is in flight."""
    return playback_waiting_count(spool_dir) > 0


def playback_waiting_count(spool_dir) -> int:
    """How many playback requests are in flight (0 when the dir is absent)."""
    try:
        return len(list(playback_waiting_dir(spool_dir).iterdir()))
    except OSError:
        return 0
