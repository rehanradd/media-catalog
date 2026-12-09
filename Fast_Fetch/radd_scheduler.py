#!/usr/bin/env python3
"""radd-scheduler.py — the single-writer scheduler daemon (plan §3.1).

One long-running process is the ONLY writer of the ledger. It runs the
orchestrator (merge → project → verify, in order) and owns the ledger
write queue with priority classes:

* **P0** — ingestion/merge (never starve) and adult classification
  corrections (immediate).
* **P1** — incremental projection (after merge, bounded batches).
* **P2** — verification results (batched, bounded drain).
* **P3** — metadata backfills and domain monitoring (idle periods only).

Every other process submits work through the spool directory
(:func:`submit_job`) and never opens the ledger for writing. The API's
tap-time writes go to the ops file under the ops flock
(:mod:`ops_db`), never to the ledger. The OS-level fence (G3.2) is the
second half of the proof: the ledger file is writable only by the
daemon's user, and the API opens the main DB read-only.

Spool (plan §3.1, gate G3.3): max depth 1,000 request files; the last
100 slots are reserved for P0 (when the spool is full, P1–P3 requests
are rejected with a metric, but a P0 request is still accepted up to
the reserve; if the P0 reserve is also full the daemon alerts
critical — a P0 adult-safety correction is never rejected for
spool-full). Dedupe key (job_type, target_id) with coalescing of
identical pending requests. Atomic write-then-rename. P0-first, then
FIFO within a priority class. Dead-letter after 3 failures
(``spool/dead/`` with the error attached, alerted, never silently
dropped). Entries survive a daemon restart; a job the daemon started
but never finished is detected by its execution ID on restart and
re-queued from its last committed position, never blindly re-run.
Every job carries a unique execution ID; completed IDs are recorded
in the ops DB and the same job is never committed twice.

Playback priority (plan §3.1, gate G3.7): the API signals "playback
waiting" by leaving one empty file per in-flight tap in
``<spool>/playback_waiting/`` (:mod:`ops_db`). The daemon pauses
background writes while the directory is non-empty, and a job that
yields the write lock waits ≥ 1 s before reacquiring it and re-checks
the flag first. Max background write-batch duration 500 ms; a job
that yields re-checks the flag before every batch. (The p95-based
pause — background writes pause when API p95 breaches 300 ms over
5 min, resume when p95 < 200 ms for 5 min — reads
``playback_p95_ms`` from the ops ``daemon_metrics`` table when the
API writes it; the flag directory is the demonstrated mechanism in
v1, the p95 writer is a G4 follow-up.)

Never-nested lock invariant (plan §3.1, gate G3.5): a job that needs
both files does two separate short transactions, releasing the first
before acquiring the second. The daemon enables
:mod:`ops_db`'s lock-order checking unconditionally at startup; a
violation raises in the daemon instead of deadlocking silently.

Supervision (gate G3.1): systemd restarts the daemon on exit
(``Restart=on-failure``, ``RestartSec=5``, ``StartLimitBurst=5`` /
hour — see ``radd-scheduler.service``); the doubling backoff to a
5-minute cap is implemented here, in the daemon, from the restart
state file (systemd's fixed ``RestartSec`` cannot double). The daemon
writes a heartbeat file (timestamp + last completed job + queue depth)
every 60 s; the watchdog alerts if it is older than 5 minutes.

Recovery: on startup the daemon re-queues jobs left in ``running/``
by a crashed run and marks their ``daemon_jobs`` rows abandoned. A
crash mid-job never loses the job and never commits it twice —
handlers are idempotent (verdict upserts, projection upserts, merge
fingerprints) and every committed batch carries its execution ID.

Usage:
    python3 -S Fast_Fetch/radd_scheduler.py [--db PATH] [--spool-dir DIR]
    python3 -S Fast_Fetch/radd_scheduler.py --once [--max-jobs N]
    python3 -S Fast_Fetch/radd_scheduler.py submit --type merge --target SITE
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import logging
import os
import signal
import sqlite3
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ops_db

LOG = logging.getLogger("radd-scheduler")

#: Spool bounds (plan §3.1): max depth 1,000; last 100 slots P0-only.
SPOOL_MAX_DEPTH = 1000
SPOOL_P0_RESERVE = 100
SPOOL_P0_FLOOR = SPOOL_MAX_DEPTH - SPOOL_P0_RESERVE
#: A request that fails this many times moves to spool/dead/.
MAX_ATTEMPTS = 3
#: Heartbeat cadence; the watchdog alerts past 5 minutes.
HEARTBEAT_INTERVAL_S = 60
HEARTBEAT_STALE_S = 300
#: Max background write-batch duration (playback-priority contract).
MAX_BATCH_MS = 500
#: A job that yields the write lock waits at least this long before
#: reacquiring it, and re-checks the playback-waiting flag first.
YIELD_WAIT_S = 1.0
#: Verdict batches are capped at this many rows per transaction
#: (ops-DB background batches: 50–100 rows, < 10 ms hold).
VERDICT_BATCH_ROWS = 100
#: Playback-priority p95 thresholds (ms) — provisional until §0.7 data.
P95_PAUSE_MS = 300
P95_RESUME_MS = 200
#: Restart backoff: delay 5 s, doubling to a 5-minute cap.
RESTART_BASE_DELAY_S = 5
RESTART_MAX_DELAY_S = 300

PRIORITIES = ("P0", "P1", "P2", "P3")
_PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}

#: Job types the daemon knows, with their default priority (plan §3.1).
#: Unknown types are rejected at submit time — the spool is not a
#: generic SQL hole, and a job with no handler would dead-letter.
JOB_TYPES = {
    "merge": "P0",              # fleet merge (ingestion, never starve)
    "adult_correction": "P0",   # adult classification correction (immediate)
    "project": "P1",            # incremental projection (bounded batches)
    "record_offset": "P1",      # learned pack offset / chapter report
    "apply_metadata_fill": "P1",  # live-enrich plan (computed by the API)
    "bank_final_url": "P1",     # sibling-bank ledger UPDATE (press path)
    "set_entitlement": "P1",    # paid/free offer for a work
    "apply_verdicts": "P2",     # sweep verdicts (batched, bounded drain)
    "record_evidence": "P2",    # one cat_link_evidence row per client report
    "apply_device_probes": "P2",  # fold device-probe journal rows (bounded drain)
    "fleet_audit": "P3",        # fleet-run audit rows (idle periods)
}


class SpoolFull(Exception):
    """The spool is at capacity for this job's priority class."""


class UnknownJobType(ValueError):
    """A job type with no handler was submitted."""


class DuplicateJob(Exception):
    """The execution ID already completed — the job is not re-run."""


# ── spool ───────────────────────────────────────────────────────────────────

#: Files the daemon itself keeps in the spool base directory — never
#: job files, so the pending scans ignore them.
_META_FILES = frozenset({"heartbeat.json", "restart_state.json"})


def _is_job_file(path: Path) -> bool:
    return path.suffix == ".json" and path.name not in _META_FILES


def _spool_dirs(spool_dir) -> dict:
    base = Path(spool_dir)
    return {
        "base": base,
        "pending": base,
        "running": base / "running",
        "dead": base / "dead",
    }


def _ensure_spool_dirs(spool_dir) -> dict:
    dirs = _spool_dirs(spool_dir)
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def _job_filename(execution_id: str) -> str:
    return f"{execution_id}.json"


def _read_job_file(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_job_file(path: Path, job: dict) -> None:
    """Atomic write-then-rename: the daemon never reads a partial file."""
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(job, indent=2, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, path)


def _new_execution_id() -> str:
    return uuid.uuid4().hex


def submit_job(spool_dir, job_type: str, target_id: str, *,
               priority: str | None = None, payload: dict | None = None,
               execution_id: str | None = None) -> str:
    """Append one job to the spool (atomic rename). Returns execution_id.

    Dedupe key (job_type, target_id): an identical pending request is
    coalesced — the existing execution_id is returned and no second
    file is written. Queue-full: P1–P3 are rejected at 900 pending;
    P0 is accepted up to 1,000; past that every submission raises
    :class:`SpoolFull` (the caller logs "spool full" with a metric —
    the watchdog never overwrites or deletes requests to make room).
    Unknown job types raise :class:`UnknownJobType`. A resubmitted
    completed execution_id is accepted here and skipped at run time:
    :meth:`Daemon.run_job` sees the completed ID in the ops
    ``daemon_jobs`` table, never re-runs the handler, and deletes the
    redundant spool file (``{"status": "duplicate"}``). Submit time
    cannot check completion — it knows only the spool dir, not the ops
    DB path — so the run-time check is the enforcement point, and the
    ``DuplicateJob`` exception stays defined for callers that want to
    raise on a duplicate they detect themselves.
    """
    if job_type not in JOB_TYPES:
        raise UnknownJobType(f"unknown job type {job_type!r}")
    priority = priority or JOB_TYPES[job_type]
    if priority not in PRIORITIES:
        raise ValueError(f"unknown priority {priority!r}")
    execution_id = execution_id or _new_execution_id()
    dirs = _ensure_spool_dirs(spool_dir)
    pending = [p for p in dirs["pending"].glob("*.json")
               if _is_job_file(p)]
    for path in pending:
        try:
            job = _read_job_file(path)
        except (OSError, ValueError):
            continue
        if (job.get("job_type") == job_type
                and str(job.get("target_id")) == str(target_id)):
            return str(job["execution_id"])  # coalesced, not duplicated
    depth = len(pending)
    if priority == "P0":
        if depth >= SPOOL_MAX_DEPTH:
            raise SpoolFull(
                f"spool full ({depth}/{SPOOL_MAX_DEPTH}): even the P0 "
                "reserve is exhausted — alert critical")
    elif depth >= SPOOL_P0_FLOOR:
        raise SpoolFull(
            f"spool full for {priority} ({depth}/{SPOOL_MAX_DEPTH}): "
            "last 100 slots are reserved for P0")
    job = {
        "execution_id": execution_id,
        "job_type": job_type,
        "target_id": str(target_id),
        "priority": priority,
        "payload": payload or {},
        "attempts": 0,
        "created_at": time.time(),
    }
    _write_job_file(dirs["pending"] / _job_filename(execution_id), job)
    return execution_id


def spool_depth(spool_dir) -> dict:
    """``{"pending": n, "running": n, "dead": n}`` (missing dirs count 0)."""
    dirs = _spool_dirs(spool_dir)
    out = {}
    for name in ("pending", "running", "dead"):
        try:
            out[name] = len([p for p in dirs[name].glob("*.json")
                   if _is_job_file(p)])
        except OSError:
            out[name] = 0
    return out


def _mark_probe_rows(ops_conn, row_ids, *, folded: int) -> None:
    """Mark device-probe journal rows folded/held on an open ops connection.

    The caller owns the transaction (and the flock); this only runs the
    UPDATE. An empty id list is a no-op — never a malformed `IN ()`.
    """
    ids = [int(value) for value in (row_ids or ())]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    ops_conn.execute(
        f"UPDATE device_probe_reports SET folded = ? WHERE id IN ({marks})",
        [int(folded)] + ids)


def _probe_fold_batch() -> int:
    """One `apply_device_probes` run's drain cap.

    `RADD_PROBE_FOLD_BATCH` wins when it parses to a positive int;
    an unset, empty, or unparseable value keeps the shipped
    `device_probes.PROBE_FOLD_BATCH` (500). The blitz sets 2000 so
    the fold keeps up with ingest (link-priority design §3.2); the
    default is unchanged when the blitz is not running.
    """
    import device_probes

    try:
        value = int(str(os.environ.get("RADD_PROBE_FOLD_BATCH") or "").strip())
    except (TypeError, ValueError):
        return device_probes.PROBE_FOLD_BATCH
    return value if value > 0 else device_probes.PROBE_FOLD_BATCH


def list_pending(spool_dir) -> list[dict]:
    """Pending jobs, P0 first then FIFO within a priority class."""
    dirs = _spool_dirs(spool_dir)
    jobs = []
    for path in dirs["pending"].glob("*.json"):
        if not _is_job_file(path):
            continue
        try:
            jobs.append(_read_job_file(path))
        except (OSError, ValueError):
            continue
    jobs.sort(key=lambda j: (_PRIORITY_RANK.get(j.get("priority"), 9),
                             j.get("created_at", 0),
                             j.get("execution_id", "")))
    return jobs


# ── daemon ──────────────────────────────────────────────────────────────────

#: Audit-row DDL — mirrors ``admin_panel._AUDIT_DDL`` (the canonical
#: definition). The daemon is the only writer of this table now, so it
#: ensures the table before writing; the panel only reads it.
_AUDIT_DDL = (
    "CREATE TABLE IF NOT EXISTS admin_fleet_audit ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "crawler_id TEXT NOT NULL, "
    "action TEXT NOT NULL, "
    "status TEXT NOT NULL, "
    "started_at INTEGER NOT NULL, "
    "finished_at INTEGER, "
    "pid INTEGER, "
    "exit_code INTEGER, "
    "detail TEXT NOT NULL DEFAULT '')"
)


class Daemon:
    """One scheduler-daemon instance (single writer of the ledger)."""

    def __init__(self, *, ledger_path, spool_dir, heartbeat_path=None,
                 ops_path=None, debug: bool = False):
        self.ledger_path = Path(ledger_path)
        self.spool_dir = Path(spool_dir)
        self.heartbeat_path = (Path(heartbeat_path) if heartbeat_path
                               else self.spool_dir / "heartbeat.json")
        self.ops_path = ops_path
        self.debug = debug
        self.stop_requested = False
        self.started_at = time.time()
        self.last_completed_job: dict | None = None
        self.jobs_completed = 0
        self.jobs_failed = 0
        self.playback_paused = False
        self._lock_handle = None
        self._last_heartbeat = 0.0
        self._keeper_conn: sqlite3.Connection | None = None
        ops_db.enable_lock_order_checking(True)

    # -- paths ----------------------------------------------------------

    @contextlib.contextmanager
    def _ledger_connect(self):
        """The daemon's RW ledger connection (background busy_timeout).

        The daemon is the only writer, so this is the only RW ledger
        connection in the system. Callers wrap ledger transactions in
        ``ops_db.ledger_write_scope`` so the never-nested guard can
        prove no ops flock is acquired inside them.

        A context manager, not a plain connection: ``with
        sqlite3.connect(...) as conn`` does NOT close the connection
        (it only commits/rolls back), and the connection object sits
        in a reference cycle with its cursors, so CPython's refcount
        never frees it — only a cyclic ``gc.collect()`` does. A
        mostly-idle daemon therefore leaked one ledger connection
        (3 fds: db + wal + shm) per job (fence test, 6 Dec: 1 job
        left 3 fds open, 4 jobs left 9). This manager commits on
        success, rolls back on error, and always closes.
        """
        conn = sqlite3.connect(
            self.ledger_path, timeout=ops_db.BACKGROUND_BUSY_TIMEOUT_MS / 1000.0)
        conn.row_factory = sqlite3.Row
        conn.execute(
            f"PRAGMA busy_timeout = {ops_db.BACKGROUND_BUSY_TIMEOUT_MS}")
        try:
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

    def _open_keeper(self) -> None:
        """Hold one idle RW ledger connection for the daemon's life.

        Fence (G3.2): a mode=ro WAL reader CANNOT open the ledger
        when no ``-shm`` exists — SQLite must create/recover the
        wal-index, which is a write (fence test, 6 Dec: ro SELECT as
        the API role failed ``attempt to write a readonly database``
        with no ``-shm`` present, passed once the daemon had opened
        the ledger). The ``-shm``/``-wal`` vanish when the LAST
        connection closes, so an idle daemon with no open connection
        would break every API read until its next job. The keeper
        keeps one connection open so the files exist whenever the
        daemon runs. It holds no transaction: the probe SELECT is
        committed at once, so it pins no WAL snapshot and blocks no
        checkpoint. Re-opened at every daemon start (a ledger
        restore/replace invalidates it — the recovery state machine
        restarts the daemon, so the keeper is re-established).
        Best-effort: if it cannot open (ledger absent), the daemon
        still runs — jobs open their own connections.
        """
        if self._keeper_conn is not None:
            return
        try:
            conn = sqlite3.connect(
                self.ledger_path,
                timeout=ops_db.BACKGROUND_BUSY_TIMEOUT_MS / 1000.0,
                isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute(
                f"PRAGMA busy_timeout = {ops_db.BACKGROUND_BUSY_TIMEOUT_MS}")
            conn.execute(
                "SELECT COUNT(*) FROM sqlite_master").fetchone()
            self._keeper_conn = conn
            LOG.info("keeper ledger connection open (%s)", self.ledger_path)
        except Exception as exc:  # noqa: BLE001 — keeper is best-effort
            LOG.warning("keeper ledger connection unavailable: %s", exc)
            self._keeper_conn = None

    def _close_keeper(self) -> None:
        """Close the keeper connection (daemon shutdown)."""
        conn, self._keeper_conn = self._keeper_conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    # -- single instance ------------------------------------------------

    def acquire_daemon_lock(self) -> bool:
        """Hold the daemon lock file; a second daemon exits immediately.

        Returns False when another daemon already holds it.
        """
        _ensure_spool_dirs(self.spool_dir)
        lock_path = self.spool_dir / "daemon.lock"
        handle = open(lock_path, "a+b")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        self._lock_handle = handle
        return True

    def release_daemon_lock(self) -> None:
        if self._lock_handle is not None:
            try:
                fcntl.flock(self._lock_handle, fcntl.LOCK_UN)
                self._lock_handle.close()
            except Exception:
                pass
            self._lock_handle = None

    # -- heartbeat ------------------------------------------------------

    def write_heartbeat(self) -> None:
        """Heartbeat file (timestamp + last completed job + queue depth)."""
        _ensure_spool_dirs(self.spool_dir)
        depth = spool_depth(self.spool_dir)
        payload = {
            "timestamp": time.time(),
            "pid": os.getpid(),
            "uptime_s": round(time.time() - self.started_at, 1),
            "last_completed_job": self.last_completed_job,
            "jobs_completed": self.jobs_completed,
            "jobs_failed": self.jobs_failed,
            "queue_depth": depth["pending"],
            "running": depth["running"],
            "dead": depth["dead"],
            "playback_paused": self.playback_paused,
            "spool_full_critical": depth["pending"] >= SPOOL_MAX_DEPTH,
        }
        _write_job_file(self.heartbeat_path, payload)
        self._last_heartbeat = time.time()

    # -- playback priority ----------------------------------------------

    def _playback_p95_ms(self) -> float | None:
        """API p95 (ms) from the ops metrics table, when the API writes it."""
        try:
            with ops_db.ops_read(ledger_path=self.ledger_path) as conn:
                row = conn.execute(
                    "SELECT value FROM daemon_metrics "
                    "WHERE key = 'playback_p95_ms'").fetchone()
                return float(row[0]) if row else None
        except Exception:
            return None

    def playback_waiting(self) -> bool:
        """Pause condition: a tap is in flight, or p95 breached 300 ms."""
        if ops_db.playback_waiting(self.spool_dir):
            return True
        p95 = self._playback_p95_ms()
        return p95 is not None and p95 > P95_PAUSE_MS

    def wait_for_playback_clear(self) -> bool:
        """Yield while playback waits (≥ 1 s, re-check the flag first).

        Returns False when a stop was requested while waiting.
        """
        waited = False
        while self.playback_waiting():
            self.playback_paused = True
            LOG.info("playback waiting — pausing background writes")
            time.sleep(YIELD_WAIT_S)
            waited = True
            if self.stop_requested:
                return False
        if waited:
            LOG.info("playback clear — resuming background writes")
        self.playback_paused = False
        return True

    # -- job execution ---------------------------------------------------

    def _record_job(self, job: dict, status: str, error: str | None = None
                    ) -> None:
        """Record an execution ID + status in the ops DB (never nested).

        This is a separate short ops transaction — it runs outside any
        ledger transaction, per the never-nested invariant.
        """
        try:
            with ops_db.ops_write(
                    ledger_path=self.ledger_path,
                    timeout_ms=ops_db.OPS_LOCK_BACKGROUND_TIMEOUT_MS) as conn:
                now = time.time()
                conn.execute(
                    "INSERT INTO daemon_jobs (execution_id, job_type, "
                    "target_id, priority, status, attempts, error, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(execution_id) DO UPDATE SET "
                    "status = excluded.status, attempts = excluded.attempts, "
                    "error = excluded.error, updated_at = excluded.updated_at",
                    (job["execution_id"], job["job_type"],
                     str(job["target_id"]), job["priority"], status,
                     int(job.get("attempts", 0)), error,
                     float(job.get("created_at", now)), now))
        except Exception as exc:  # noqa: BLE001 — a lost record must not
            LOG.warning("could not record job %s: %s",  # fail the job
                        job.get("execution_id"), exc)

    def _already_completed(self, execution_id: str) -> bool:
        """True when this execution ID already committed (duplicate job)."""
        try:
            with ops_db.ops_read(ledger_path=self.ledger_path) as conn:
                row = conn.execute(
                    "SELECT status FROM daemon_jobs WHERE execution_id = ?",
                    (execution_id,)).fetchone()
                return row is not None and row[0] == "completed"
        except Exception:
            return False

    def recover_abandoned(self) -> int:
        """Re-queue jobs a crashed run left in ``running/``.

        Returns how many were recovered. A job the daemon started but
        never finished is re-queued from its last committed position —
        handlers are idempotent, so the re-run is a no-op for already
        committed batches — never blindly re-run from scratch.
        """
        dirs = _ensure_spool_dirs(self.spool_dir)
        recovered = 0
        for path in list(dirs["running"].glob("*.json")):
            try:
                job = _read_job_file(path)
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            self._record_job(job, "abandoned",
                             error="daemon crashed mid-job; re-queued")
            job["attempts"] = int(job.get("attempts", 0))
            _write_job_file(dirs["pending"] / _job_filename(
                job["execution_id"]), job)
            path.unlink(missing_ok=True)
            recovered += 1
            LOG.warning("recovered abandoned job %s (%s)",
                        job["execution_id"], job["job_type"])
        return recovered

    def _dead_letter(self, job: dict, error: str) -> None:
        """Move a 3-times-failed job to spool/dead/ with its error."""
        dirs = _ensure_spool_dirs(self.spool_dir)
        job = dict(job)
        job["error"] = error
        job["dead_at"] = time.time()
        _write_job_file(dirs["dead"] / _job_filename(
            job["execution_id"]), job)
        LOG.error("job %s (%s) dead-lettered after %d attempts: %s",
                  job["execution_id"], job["job_type"],
                  job.get("attempts", 0), error)

    def run_job(self, job: dict) -> dict:
        """Run one job: claim, execute, complete / requeue / dead-letter."""
        execution_id = str(job["execution_id"])
        dirs = _ensure_spool_dirs(self.spool_dir)
        if self._already_completed(execution_id):
            LOG.info("duplicate job %s already completed — skipping",
                     execution_id)
            # The execution already committed; the spool file is
            # redundant. Remove it so the daemon does not keep picking
            # it up (and so a re-submitted duplicate cannot wedge the
            # queue behind itself).
            (dirs["pending"] / _job_filename(execution_id)
             ).unlink(missing_ok=True)
            return {"status": "duplicate", "execution_id": execution_id}
        if not self.wait_for_playback_clear():
            return {"status": "stopped", "execution_id": execution_id}
        pending_path = dirs["pending"] / _job_filename(execution_id)
        running_path = dirs["running"] / _job_filename(execution_id)
        try:
            os.replace(pending_path, running_path)
        except OSError:
            return {"status": "gone", "execution_id": execution_id}
        self._record_job(job, "running")
        try:
            result = self._dispatch(job)
        except Exception as exc:  # noqa: BLE001 — a job failure is data
            attempts = int(job.get("attempts", 0)) + 1
            job["attempts"] = attempts
            error = f"{type(exc).__name__}: {exc}"
            self._record_job(job, "failed", error=error)
            running_path.unlink(missing_ok=True)
            if attempts >= MAX_ATTEMPTS:
                self._dead_letter(job, error)
                self.jobs_failed += 1
                return {"status": "dead", "execution_id": execution_id,
                        "error": error}
            _write_job_file(pending_path, job)
            LOG.warning("job %s failed (attempt %d/%d), re-queued: %s",
                        execution_id, attempts, MAX_ATTEMPTS, error)
            return {"status": "failed", "execution_id": execution_id,
                    "error": error}
        running_path.unlink(missing_ok=True)
        self._record_job(job, "completed")
        self.last_completed_job = {
            "execution_id": execution_id, "job_type": job["job_type"],
            "target_id": str(job["target_id"]),
            "completed_at": time.time(), "result": result,
        }
        self.jobs_completed += 1
        self.write_heartbeat()
        return {"status": "completed", "execution_id": execution_id,
                "result": result}

    # -- handlers --------------------------------------------------------

    def _dispatch(self, job: dict) -> dict:
        handler = getattr(self, "_handle_" + job["job_type"], None)
        if handler is None:
            raise UnknownJobType(f"no handler for {job['job_type']!r}")
        return handler(job)

    def _handle_project(self, job: dict) -> dict:
        """Incremental projection (P1, bounded batches, reset=False)."""
        import catalog_v2

        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("project"):
                return catalog_v2.project(conn, reset=False, verbose=False)

    def _handle_merge(self, job: dict) -> dict:
        """Fleet merge (P0): one site, or the whole fleet."""
        import merge_catalogs
        import merge_fleet

        payload = job.get("payload", {})
        target = self.ledger_path
        report_path = Path(str(target) + ".report.json")
        results: dict = {}
        if report_path.exists():
            try:
                results = json.loads(report_path.read_text())
            except (OSError, ValueError):
                results = {}
        sites = ([payload["site"]] if payload.get("site")
                 else list(merge_fleet.SITES))
        for site in sites:
            if self.stop_requested:
                break
            if not self.wait_for_playback_clear():
                break
            src = merge_fleet.SOURCES.get(
                site, merge_fleet.DATA_DIR / f"{site}.db")
            if not src.exists():
                results[site] = {"skipped": "missing"}
                continue
            fingerprint = merge_fleet.staging_fingerprint(src)
            if not merge_fleet._needs_merge(results.get(site, {}),
                                            fingerprint):
                results[site] = dict(results.get(site, {}),
                                     skipped="unchanged")
                continue
            started = time.time()
            try:
                with ops_db.ledger_write_scope("merge"):
                    stats = merge_catalogs.merge_site_db(
                        src, target, verbose=False)
            except Exception as exc:  # noqa: BLE001 — one site must not
                stats = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            stats["elapsed_seconds"] = round(time.time() - started, 1)
            if "error" not in stats and fingerprint is not None:
                stats["staging_fingerprint"] = fingerprint
            results[site] = stats
            try:
                report_path.write_text(json.dumps(results, indent=2))
            except OSError:
                pass
        return {"sites": len(sites), "results": results}

    def _handle_adult_correction(self, job: dict) -> dict:
        """P0 adult-safety correction: re-derive the denylist, apply it.

        Idempotent and bounded (the denylist is tens of rows). The
        correction never waits behind a backup and never takes an
        out-of-band write path — it goes through this daemon like every
        other ledger write.
        """
        import adult_denylist

        return adult_denylist.run_report(str(self.ledger_path), apply=True)

    def _handle_record_offset(self, job: dict) -> dict:
        """One learned pack offset / chapter report (P1)."""
        import catalog_v2

        payload = job.get("payload", {})
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("record_offset"):
                return catalog_v2.record_offset(
                    conn, work_key=payload["work_key"],
                    episode_number=int(payload["episode_number"]),
                    offset_seconds=int(payload["offset_seconds"]),
                    season_number=int(payload.get("season_number", 0)),
                    release_label=payload.get("release_label", ""),
                    chapter_title=payload.get("chapter_title"))

    def _handle_bank_final_url(self, job: dict) -> dict:
        """One sibling-bank ledger UPDATE (P1, press path).

        The single UPDATE the press used to run inline: set the
        sibling's fresh ``final_url`` and re-assert the banked state
        (``status='active'``, timestamps, cleared failure fields).
        Idempotent — a re-run sets the same values — and a no-op when
        the row is gone (``updated`` 0). Payload is exactly
        ``{link_id, final_url}``; ``is_temporary`` is not carried
        because ingest already wrote the per-service constant onto the
        row. A job with no usable payload is skipped, never a
        dead-letter: a missing URL is a caller bug, not a retryable
        failure.
        """
        payload = job.get("payload", {})
        try:
            link_id = int(payload["link_id"])
        except (KeyError, TypeError, ValueError):
            return {"skipped": "no link_id", "updated": 0}
        final_url = payload.get("final_url")
        if not isinstance(final_url, str) or not final_url:
            return {"skipped": "no final_url", "updated": 0}
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("bank_final_url"):
                cur = conn.execute(
                    "UPDATE download_sources "
                    "SET final_url = ?, status = 'active', "
                    "last_checked_at = CURRENT_TIMESTAMP, "
                    "updated_at = CURRENT_TIMESTAMP, "
                    "last_failed_at = NULL, failure_class = NULL "
                    "WHERE id = ?",
                    (final_url, link_id))
                return {"updated": cur.rowcount, "link_id": link_id}

    def _handle_apply_metadata_fill(self, job: dict) -> dict:
        """One live-enrich plan (P1): apply it to the ledger (G3 §3.1).

        The API computes the fill plan read-only in-request (the
        response already carries the filled values) and spools the
        persistence here, so the API never writes the ledger. Payload
        is ``{"updates": {post_id: {field: [value, source]}}}`` — the
        ``fill_one(apply=False)`` plan shape. ``_apply_plan`` guards
        every column fill-only-empty, so a delayed or repeated apply
        is safe: a value another fill landed first is never clobbered,
        and a re-run updates nothing. A job with no usable payload is
        skipped, never a dead-letter.
        """
        import metadata_backfill

        payload = job.get("payload", {})
        updates = payload.get("updates") or {}
        if not isinstance(updates, dict) or not updates:
            return {"skipped": "no updates", "updated": 0}
        plan = metadata_backfill.Plan()
        for post_id, fields in updates.items():
            try:
                pid = int(post_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(fields, dict):
                continue
            for field, value_source in fields.items():
                try:
                    value, source = value_source
                except (TypeError, ValueError):
                    continue
                plan.add(pid, str(field), value, str(source), force=True)
        if not plan.updates:
            return {"skipped": "no usable updates", "updated": 0}
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("apply_metadata_fill"):
                updated = metadata_backfill._apply_plan(conn, plan)
                return {"updated": len(updated), "post_ids": updated}

    def _handle_set_entitlement(self, job: dict) -> dict:
        """One paid/free offer for a work (P1)."""
        import catalog_v2

        payload = job.get("payload", {})
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("set_entitlement"):
                return catalog_v2.set_entitlement(
                    conn, work_key=payload["work_key"],
                    model=payload["model"],
                    release_label=payload.get("release_label", ""),
                    region=payload.get("region", ""),
                    price_minor=int(payload.get("price_minor", 0)),
                    currency=payload.get("currency", "INR"))

    def _handle_apply_verdicts(self, job: dict) -> dict:
        """Sweep verdicts (P2): batched, bounded, 500 ms budget per batch.

        Verdicts are idempotent status updates, so a continuation job
        for the remainder is safe: the same verdict applied twice is
        the same row. When the batch budget is spent, the un-applied
        remainder is re-queued as a continuation job (new execution
        ID) instead of holding the write lock past 500 ms.
        """
        import link_state

        payload = job.get("payload", {})
        updates = list(payload.get("updates", []))
        scope = payload.get("scope", "default")
        run_id = payload.get("run_id", job["execution_id"])
        applied = 0
        started = time.time()
        with self._ledger_connect() as conn:
            while updates:
                if not self.wait_for_playback_clear():
                    break
                batch = updates[:VERDICT_BATCH_ROWS]
                with ops_db.ledger_write_scope("apply_verdicts"):
                    link_state._apply_batch(
                        conn, scope, run_id, started, batch,
                        int(payload.get("cursor_to", 0)),
                        sync_proj=bool(payload.get("sync_proj", True)),
                        evidence=bool(payload.get("evidence", True)),
                        batch_rows=len(batch))
                applied += len(batch)
                updates = updates[VERDICT_BATCH_ROWS:]
                if updates and (time.time() - started) * 1000 >= MAX_BATCH_MS:
                    break
        if updates:
            submit_job(self.spool_dir, "apply_verdicts",
                       str(job["target_id"]),
                       priority=job["priority"],
                       payload=dict(payload, updates=updates))
            return {"applied": applied, "continued": len(updates)}
        return {"applied": applied, "continued": 0}

    def _handle_record_evidence(self, job: dict) -> dict:
        """One client-report evidence row (P2, the measured axis).

        The report route records the telemetry in the ops file and
        spools this: ``INSERT INTO cat_link_evidence (link_id,
        probed_at, ok, latency_ms, error)`` — the row the wire prints
        back as ``probe_error`` and the detail ladder reads. ``ok``
        is 1 for a source that played/resolved, 0 for one that
        stalled/failed. A ``dead_handle`` payload also writes the
        ledger negative-cache record for the handle's ledger id
        (last_failed_at now, failure_class 'probe_failed',
        failure_resolver_v from the payload) in the same transaction,
        so the /play walk skips the dead winner on the next press.
        Skipped when the table is absent (a ledger that never
        projected it) and on a bad payload — never a dead-letter: a
        lost evidence row is re-measured by the next report.
        """
        payload = job.get("payload", {})
        try:
            link_id = int(payload["link_id"])
            ok = 1 if int(payload.get("ok", 0)) else 0
        except (KeyError, TypeError, ValueError):
            return {"skipped": "no link_id/ok", "inserted": 0}
        latency_ms = payload.get("latency_ms")
        error = payload.get("error")
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("record_evidence"):
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table'").fetchall()}
                if "cat_link_evidence" not in tables:
                    return {"skipped": "no cat_link_evidence table",
                            "inserted": 0}
                cur = conn.execute(
                    "INSERT INTO cat_link_evidence "
                    "(link_id, probed_at, ok, latency_ms, error) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (link_id, time.time(), ok, latency_ms, error))
                inserted = cur.rowcount
                # G3: a dead_handle report also writes the ledger
                # negative-cache record — the half of the old inline
                # strike the report route can no longer buy (the API
                # writes no ledger rows). Same transaction as the
                # evidence row, same values the old
                # fast_fetch._record_resolve_failure_on wrote, so the
                # /play walk's _release_has_unfailed_candidate skips
                # this winner on the next press instead of live-
                # resolving onto it again. Other failure classes never
                # touch the negative cache. A payload without the
                # dead_handle fields (older jobs) writes evidence only.
                neg = 0
                if payload.get("dead_handle"):
                    try:
                        ledger_link_id = int(payload["ledger_link_id"])
                        failure_v = int(payload["failure_resolver_v"])
                    except (KeyError, TypeError, ValueError):
                        ledger_link_id = None
                        failure_v = None
                    if ledger_link_id is not None and failure_v is not None:
                        neg = conn.execute(
                            "UPDATE download_sources SET last_failed_at = ?,"
                            " failure_class = 'probe_failed',"
                            " failure_resolver_v = ? WHERE id = ?",
                            (time.time(), failure_v,
                             ledger_link_id)).rowcount
                return {"inserted": inserted, "link_id": link_id,
                        "negative_cache": neg}

    def _handle_apply_device_probes(self, job: dict) -> dict:
        """Fold device-probe journal rows into the sweep's own path (P2).

        Design §2/§3: each accepted device result (ops
        `device_probe_reports`, `folded = 0` or `2`) is folded exactly
        like a sweep probe — `catalog_v2.apply_evidence()` (which
        blends via `link_health.merge_health_history()` and flips
        state only on the existing `corroborated_dead()` rule), plus
        `serve_verify.record_probe_failure()` for failures (resolved-
        cache circuit + host circuit on the ops connection) and
        `link_state._record_host_health()` for the successes. The one
        difference from a sweep probe is the quorum gate: a failure
        run flips a link only when its failures come from >=2 distinct
        device tokens, unless a sweep verdict already corroborates
        it (`device_probes.device_failure_quorum`). A run that has
        not met quorum is HELD (`folded = 2`) — journaled, never
        dropped — and re-examined on the next fold, when a second
        device may have reported the same link. A success needs no
        quorum and always folds. A no-verdict sample (blocked /
        blocklisted / invalid URL) is recorded and marked folded: it
        carries no endpoint evidence and must never reach the journal.

        One report never flips a state: `apply_evidence` itself gates
        the flip on 2 hard / 3 flaky failures spanning >=2 UTC days,
        and this handler additionally refuses to fold a single-device
        failure run at all. The ledger negative cache is written only
        when a link actually flips to dead (the same values
        `record_probe_failure` writes for a hard sweep failure), so a
        lone device failure can demote a link's score — that is what
        an EWMA is for — but can never make the /play walk skip it.

        Bounded (`RADD_PROBE_FOLD_BATCH`, else `PROBE_FOLD_BATCH` rows
        per run) and idempotent: a re-run folds only rows still marked
        0/2, and `apply_evidence` re-derives every value from the whole
        journal. A link whose projected row is gone is orphaned (marked
        folded, counted, never retried). Never a dead-letter: a lost
        device sample is re-measured by the next assignment. Ops
        marking happens in one ops write AFTER the ledger transaction
        — never nested inside it (the lock-order guard forbids an ops
        flock inside a ledger write scope).

        Frankfurt rows (`source='frankfurt'`, link-priority design
        §3.8) are SWEEP-GRADE: a Frankfurt failure folds immediately
        into the EWMA — it bypasses the device-quorum hold, so a
        single Frankfurt failure never sits at `folded = 2` waiting
        for a second device. A Frankfurt failure in this batch (or
        already in the `cat_link_evidence` journal as an `ok = 0` row
        predating the device report, which the sweep check below
        already sees) counts as sweep corroboration for a device
        failure on the same link. The state-flip gate does NOT
        change: `apply_evidence` / `corroborated_dead()` (2 hard /
        3 flaky spanning >=2 UTC days) still decides every flip.
        """
        import device_probes
        import link_health

        import catalog_v2
        import fast_fetch
        import link_state
        import ops_db
        import serve_verify

        now = time.time()
        with ops_db.ops_write(ledger_path=self.ledger_path,
                              timeout_ms=ops_db.OPS_LOCK_BACKGROUND_TIMEOUT_MS) as ops_conn:
            rows = ops_conn.execute(
                "SELECT * FROM device_probe_reports"
                " WHERE folded IN (0, 2) ORDER BY created_at ASC LIMIT ?",
                (_probe_fold_batch(),)).fetchall()
            link_ids = sorted({int(row["link_id"]) for row in rows})
            token_sets: dict[int, list] = {}
            if link_ids:
                marks = ",".join("?" * len(link_ids))
                for link_id, token_hash, first_at in ops_conn.execute(
                        "SELECT link_id, device_token_hash, MIN(created_at)"
                        " FROM device_probe_reports"
                        f" WHERE link_id IN ({marks})"
                        " GROUP BY link_id, device_token_hash",
                        tuple(link_ids)).fetchall():
                    entry = token_sets.setdefault(
                        int(link_id), [set(), None])
                    entry[0].add(str(token_hash))
                    first = float(first_at) if first_at is not None else None
                    if entry[1] is None or (first is not None
                                            and first < entry[1]):
                        entry[1] = first
        rows = [dict(row) for row in rows]
        if not rows:
            return {"folded": 0, "held": 0, "skipped_no_verdict": 0,
                    "links": 0, "state_flips_dead": [], "orphaned": 0}
        by_link: dict[int, list] = {}
        for row in rows:
            by_link.setdefault(int(row["link_id"]), []).append(row)
        LOG.info("apply_device_probes: folding %d rows across %d links",
                 len(rows), len(by_link))
        folded_ids: list[int] = []
        held_ids: list[int] = []
        no_verdict_ids: list[int] = []
        orphaned_ids: list[int] = []
        failure_records: list[tuple] = []
        host_successes: list[tuple[str, bool]] = []
        folded = held = no_verdict = orphaned = 0
        flips_dead: list[int] = []
        # Batched write-back (fold-speed fix): one apply_evidence call
        # per link recomputed the full-catalog rollup (~1s) every time,
        # so ~200 links/job = 3-4 min per job, 30-50 min per run — the
        # "stall". Accumulate the whole job's evidence and write it
        # back once; the rollup then runs once per job.
        batch_evidence: list = []
        batch_link_ids: list[int] = []
        pending_flip: list[tuple] = []
        pending_folded_ids: list[int] = []
        pending_host_successes: list[tuple[str, bool]] = []
        pending_failure_records: list[tuple] = []
        processed = 0
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("apply_device_probes"):
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table'").fetchall()}
                if "cat_links" not in tables \
                        or "cat_link_evidence" not in tables:
                    return {"skipped": "no cat_link_evidence table",
                            "folded": 0, "held": 0,
                            "skipped_no_verdict": 0, "links": 0,
                            "state_flips_dead": [], "orphaned": 0}
                for link_id, samples in sorted(by_link.items()):
                    link = conn.execute(
                        "SELECT id, ledger_link_id, url, final_url, state"
                        " FROM cat_links WHERE id = ?",
                        (link_id,)).fetchone()
                    if link is None:
                        orphaned += len(samples)
                        orphaned_ids.extend(int(r["id"]) for r in samples)
                        continue
                    # The trailing failure run for this link: device
                    # tokens that ever reported it, and whether a sweep
                    # failure predates the first device report (a
                    # journal row can only be sweep evidence before
                    # any device row for this link exists, because
                    # device rows enter the journal only through here).
                    tokens, first_device_at = token_sets.get(
                        link_id, (set(), None))
                    sweep_ok = False
                    if first_device_at is not None:
                        sweep_row = conn.execute(
                            "SELECT 1 FROM cat_link_evidence"
                            " WHERE link_id = ? AND ok = 0 AND probed_at < ?"
                            " LIMIT 1",
                            (link_id, first_device_at)).fetchone()
                        sweep_ok = sweep_row is not None
                    # Sweep-grade Frankfurt (§3.8): a Frankfurt failure
                    # in this batch corroborates a device failure on
                    # the same link, exactly like a sweep verdict. (A
                    # Frankfurt failure already folded sits in the
                    # journal, so the sweep check above sees it too.)
                    # A no-verdict Frankfurt row corroborates nothing.
                    frankfurt_failed = any(
                        str(sample.get("source") or "") == "frankfurt"
                        and not sample["ok"]
                        and not link_health.is_no_verdict(
                            str(sample.get("error") or ""))
                        for sample in samples)
                    quorate = device_probes.device_failure_quorum(
                        tokens, sweep_corroborated=sweep_ok or frankfurt_failed)
                    link_url = str(link["url"] or link["final_url"] or "")
                    foldable = []
                    for sample in samples:
                        sample_dict = {
                            "ok": bool(sample["ok"]),
                            "http_status": int(sample["http_status"] or 0),
                            "protocol": str(sample["protocol"] or ""),
                            "content_type": str(sample["content_type"] or ""),
                            "size_bytes": int(sample["size_bytes"] or 0),
                            "latency_ms": int(sample["latency_ms"] or 0),
                            "speed_mbps": float(sample["speed_mbps"] or 0.0),
                            "accepts_ranges": bool(sample["accepts_ranges"]),
                            "resumable": bool(sample["resumable"]),
                            "cors_open": bool(sample["cors_open"]),
                            "streamable": bool(sample["streamable"]),
                            "downloadable": bool(sample["downloadable"]),
                            "error": str(sample["error"] or ""),
                            "checked_at": float(sample["checked_at"] or 0.0),
                            "app_version": str(sample["app_version"] or ""),
                            "device_form": str(sample["device_form"] or ""),
                        }
                        if link_health.is_no_verdict(sample_dict["error"]):
                            no_verdict += 1
                            no_verdict_ids.append(int(sample["id"]))
                            continue
                        # A Frankfurt failure is sweep-grade: it folds
                        # immediately and never waits held for a second
                        # device. A device failure still needs quorum.
                        is_frankfurt = (str(sample.get("source") or "")
                                        == "frankfurt")
                        if not sample_dict["ok"] and not quorate \
                                and not is_frankfurt:
                            held += 1
                            held_ids.append(int(sample["id"]))
                            continue
                        foldable.append((sample, sample_dict))
                    if not foldable:
                        continue
                    # Accumulate for the single batched write-back at
                    # the end of the job (phase 2 below): calling
                    # apply_evidence per link paid the ~1s rollup once
                    # per link. Restricting to this link's id keeps the
                    # fold O(batch) — link_ids is the batch, not the
                    # whole journal join (the a9d3ea40 scope fix).
                    state_before = str(link["state"] or "")
                    evidence = [device_probes.probe_result_to_evidence(
                        sample_dict, link_id=link_id, link_url=link_url)
                        for _sample, sample_dict in foldable]
                    batch_evidence.extend(evidence)
                    batch_link_ids.append(link_id)
                    pending_flip.append(
                        (link_id, state_before, link["ledger_link_id"]))
                    pending_folded_ids.extend(
                        int(s["id"]) for s, _d in foldable)
                    host = device_probes.host_of_url(link_url)
                    for sample, sample_dict in foldable:
                        if not host:
                            continue
                        if sample_dict["ok"]:
                            pending_host_successes.append((host, True))
                        else:
                            pending_failure_records.append((
                                int(link["ledger_link_id"])
                                if link["ledger_link_id"] is not None else 0,
                                sample_dict["error"] or
                                "http_%d" % sample_dict["http_status"],
                                int(sample_dict["http_status"]),
                                link_url,
                                float(sample_dict["checked_at"] or now)))
                    processed += 1
                    if processed % 50 == 0:
                        LOG.info("apply_device_probes: gated %d/%d links",
                                 processed, len(by_link))
                # Phase 2 — one batched write-back for the whole job.
                # apply_evidence's ~1s rollup now runs once per job,
                # not once per link. On failure nothing is marked
                # folded: the rows stay 0/2 and the next fold retries
                # them (apply_evidence re-derives from the journal,
                # so the retry is a no-op for rows already written).
                if batch_link_ids:
                    try:
                        catalog_v2.apply_evidence(
                            conn, batch_evidence, link_ids=batch_link_ids)
                    except Exception:  # noqa: BLE001 — whole batch retries
                        LOG.warning(
                            "apply_device_probes: batched write-back failed"
                            " for %d links; rows stay unfolded",
                            len(batch_link_ids))
                    else:
                        folded = len(pending_folded_ids)
                        folded_ids = pending_folded_ids
                        host_successes = pending_host_successes
                        failure_records = pending_failure_records
                        for link_id, state_before, ledger_link_id \
                                in pending_flip:
                            state_after = conn.execute(
                                "SELECT state FROM cat_links WHERE id = ?",
                                (link_id,)).fetchone()
                            state_after = (str(state_after[0] or "")
                                           if state_after else "")
                            if state_after == "dead" \
                                    and state_before != "dead":
                                flips_dead.append(link_id)
                                # Corroborated dead: the /play walk skips
                                # this winner on the next press, exactly
                                # as a hard sweep failure would.
                                try:
                                    if ledger_link_id is not None:
                                        fast_fetch._record_resolve_failure_on(
                                            conn, int(ledger_link_id),
                                            "probe_failed", now=now)
                                except Exception:  # noqa: BLE001 — best-effort
                                    pass
                        LOG.info("apply_device_probes: wrote back %d links,"
                                 " %d rows folded, %d dead flips",
                                 len(batch_link_ids), folded, len(flips_dead))
        # Ops side, after the ledger transaction: mark the rows, feed
        # the failures to the resolved-cache + host circuits, and the
        # successes to the host counters. Failures go through
        # `record_probe_failure` (which owns the host failure record);
        # successes go through `_record_host_health` — never both for
        # one outcome, or a single failure would count twice.
        with ops_db.ops_write(ledger_path=self.ledger_path,
                              timeout_ms=ops_db.OPS_LOCK_BACKGROUND_TIMEOUT_MS) as ops_conn:
            _mark_probe_rows(ops_conn, folded_ids, folded=1)
            _mark_probe_rows(ops_conn, held_ids, folded=2)
            _mark_probe_rows(ops_conn, no_verdict_ids, folded=1)
            _mark_probe_rows(ops_conn, orphaned_ids, folded=1)
            for ledger_id, reason, http_status, final_url, checked_at \
                    in failure_records:
                if not ledger_id:
                    continue
                try:
                    serve_verify.record_probe_failure(
                        ops_conn, ledger_id, reason,
                        http_status=http_status, final_url=final_url,
                        now=checked_at)
                except Exception:  # noqa: BLE001 — best-effort
                    pass
            if host_successes:
                try:
                    link_state._record_host_health(ops_conn, host_successes)
                except Exception:  # noqa: BLE001 — best-effort
                    pass
        return {"folded": folded, "held": held,
                "skipped_no_verdict": no_verdict,
                "links": len(by_link), "state_flips_dead": flips_dead,
                "orphaned": orphaned}

    def _handle_fleet_audit(self, job: dict) -> dict:
        """One fleet-run audit row (P3, idle periods only)."""
        import fleet_worker

        payload = job.get("payload", {})
        with self._ledger_connect() as conn:
            with ops_db.ledger_write_scope("fleet_audit"):
                conn.execute(_AUDIT_DDL)
                audit_id = fleet_worker.record_run_start(
                    conn, payload.get("site", "fleet"),
                    payload.get("mode", "stalest"),
                    int(payload.get("limit", 100)))
                fleet_worker.record_run_finish(
                    conn, audit_id, status=payload.get("status", "ok"),
                    exit_code=int(payload.get("exit_code", 0)))
                return {"audit_id": audit_id}

    # -- main loop ---------------------------------------------------------

    def run_once(self, max_jobs: int | None = None) -> dict:
        """Drain the pending spool once (``--once`` / tests)."""
        self._open_keeper()
        try:
            return self._run_once_inner(max_jobs=max_jobs)
        finally:
            self._close_keeper()

    def _run_once_inner(self, max_jobs: int | None = None) -> dict:
        self.recover_abandoned()
        done = 0
        while not self.stop_requested:
            pending = list_pending(self.spool_dir)
            if not pending:
                break
            self.run_job(pending[0])
            done += 1
            if max_jobs is not None and done >= max_jobs:
                break
        self.write_heartbeat()
        return {"jobs_completed": self.jobs_completed,
                "jobs_failed": self.jobs_failed, "ran": done}

    def serve_forever(self) -> int:
        """Poll the spool until a stop is requested."""
        self._open_keeper()
        try:
            self.recover_abandoned()
            self.write_heartbeat()
            while not self.stop_requested:
                if time.time() - self._last_heartbeat >= HEARTBEAT_INTERVAL_S:
                    self.write_heartbeat()
                pending = list_pending(self.spool_dir)
                if not pending:
                    time.sleep(1.0)
                    continue
                self.run_job(pending[0])
            self.write_heartbeat()
            return 0
        finally:
            self._close_keeper()


# ── restart backoff + supervision ───────────────────────────────────────────

def _restart_state_path(spool_dir) -> Path:
    return Path(spool_dir) / "restart_state.json"


def restart_backoff_delay(spool_dir) -> float:
    """Doubling backoff from the restart state (5 s → 5-min cap).

    A clean shutdown records zero consecutive failures; a crash leaves
    the running marker behind, so the next start counts it and sleeps
    longer. Returns 0 on a first or clean start.
    """
    state_path = _restart_state_path(spool_dir)
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return 0.0
    failures = int(state.get("consecutive_failures", 0))
    if failures <= 0:
        return 0.0
    return min(RESTART_BASE_DELAY_S * (2 ** (failures - 1)),
               RESTART_MAX_DELAY_S)


def _note_start(spool_dir) -> None:
    """Record this start (running marker + incremented failure count)."""
    state_path = _restart_state_path(spool_dir)
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {"consecutive_failures": 0}
    state["consecutive_failures"] = int(
        state.get("consecutive_failures", 0)) + 1
    state["last_start_at"] = time.time()
    try:
        _write_job_file(state_path, state)
    except OSError:
        pass


def _note_clean_shutdown(spool_dir) -> None:
    """A clean exit resets the consecutive-failure count to zero."""
    state_path = _restart_state_path(spool_dir)
    try:
        _write_job_file(state_path, {"consecutive_failures": 0,
                                     "last_clean_at": time.time()})
    except OSError:
        pass


# ── CLI ─────────────────────────────────────────────────────────────────────

def _resolve_paths(args) -> tuple[Path, Path]:
    ledger_path = Path(args.db) if args.db else None
    if ledger_path is None:
        import config
        ledger_path = Path(config.DB_PATH)
    spool_dir = (Path(args.spool_dir) if args.spool_dir
                 else ops_db.default_spool_dir(ledger_path))
    return ledger_path, spool_dir


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="radd-scheduler — the single-writer scheduler daemon "
                    "(plan §3.1).")
    parser.add_argument("--db", default=None,
                        help="ledger DB path (default: RADD_DB_PATH / config)")
    parser.add_argument("--spool-dir", default=None,
                        help="spool directory (default: <ledger-dir>/spool)")
    parser.add_argument("--heartbeat", default=None,
                        help="heartbeat file (default: <spool>/heartbeat.json)")
    parser.add_argument("--once", action="store_true",
                        help="drain the pending spool once, then exit")
    parser.add_argument("--max-jobs", type=int, default=None,
                        help="with --once: stop after N jobs")
    parser.add_argument("--debug", action="store_true",
                        help="verbose logging + lock-order assertions")
    sub = parser.add_subparsers(dest="command")
    submit = sub.add_parser("submit", help="submit one spool job and exit")
    submit.add_argument("--type", required=True, dest="job_type")
    submit.add_argument("--target", required=True)
    submit.add_argument("--priority", default=None)
    submit.add_argument("--payload", default="{}")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    ledger_path, spool_dir = _resolve_paths(args)

    if args.command == "submit":
        try:
            payload = json.loads(args.payload)
        except ValueError as exc:
            print(f"bad --payload JSON: {exc}", file=sys.stderr)
            return 2
        try:
            execution_id = submit_job(
                spool_dir, args.job_type, args.target,
                priority=args.priority, payload=payload)
        except (UnknownJobType, SpoolFull, ValueError) as exc:
            print(f"submit refused: {exc}", file=sys.stderr)
            return 1
        print(execution_id)
        return 0

    daemon = Daemon(ledger_path=ledger_path, spool_dir=spool_dir,
                    heartbeat_path=args.heartbeat, debug=args.debug)
    if not daemon.acquire_daemon_lock():
        LOG.error("another scheduler daemon already holds %s/daemon.lock "
                  "— exiting (a second daemon never starts)",
                  spool_dir)
        return 1

    delay = restart_backoff_delay(spool_dir)
    if delay:
        LOG.warning("restart backoff: sleeping %.0f s after %s",
                    delay, "repeated crashes")
        time.sleep(delay)
    _note_start(spool_dir)

    def _stop(signum, frame):  # noqa: ARG001
        LOG.info("signal %s — finishing the current batch, then stopping",
                 signum)
        daemon.stop_requested = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        if args.once:
            daemon.run_once(max_jobs=args.max_jobs)
            return 0
        return daemon.serve_forever()
    finally:
        daemon.release_daemon_lock()
        _note_clean_shutdown(spool_dir)
        LOG.info("scheduler daemon stopped")


if __name__ == "__main__":
    sys.exit(main())
