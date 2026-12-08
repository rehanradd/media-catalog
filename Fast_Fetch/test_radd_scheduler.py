#!/usr/bin/env python3
"""Offline tests for the G3 scheduler daemon (plan §3.1, gates G3.1–G3.7).

Covers ``Fast_Fetch/radd_scheduler.py`` (spool bounds, P0 reserve,
dedupe/coalescing, atomic write-then-rename, P0-first/FIFO ordering,
dead-letter after 3 failures, restart persistence, abandoned-job
recovery, duplicate execution IDs, heartbeat staleness, the
unit-level negative fence, daemon-down playback, the playback-waiting
flag, the keeper connection, the ledger-connection close) and
``Fast_Fetch/ops_db.py`` (the never-nested lock-order guard,
the busy_timeout policy, the shared 0660 mode of the ops file/lock).

Run from the repo root (the gate) or from Fast_Fetch/:
    python3 -S Fast_Fetch/test_radd_scheduler.py
Stdlib only, temp-dir fixtures, no socket/network, no live DB.

Pattern: ``unittest`` with ``tempfile.TemporaryDirectory`` fixtures,
matching ``test_init_db_busy.py`` (180 of the repo's 181 test files
use ``unittest``; only 3 use a plain ``main()`` — this file follows
the dominant pattern).

Handlers are stubbed where the test is about the daemon machinery,
not about a handler's own work: a stub ``_dispatch`` records calls
and returns ``{"ok": True}`` (or raises, for the failure tests).
Real handlers (``catalog_v2.project``, ``merge_catalogs``) are out
of scope here — they have their own suites.

Honest gaps, pinned in the tests rather than papered over:
* ``radd_scheduler`` exposes no ``is_stale()`` helper — the heartbeat
  staleness test applies the documented watchdog rule
  (``age > HEARTBEAT_STALE_S``) to the heartbeat file itself.
* ``submit_job`` never raises ``DuplicateJob`` even though its
  docstring promises it for a resubmitted completed execution ID —
  the duplicate is rejected at run time by ``Daemon.run_job``
  (``_already_completed``), not at submit time. The test pins the
  run-time rejection and the submit-time behaviour as observed.
* The lock-order guard is thread-local and only raises while
  checking is enabled (``Daemon.__init__`` enables it); the tests
  enable it explicitly and restore the previous state.
"""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import ops_db
import radd_scheduler
import resolved_cache
from radd_scheduler import (
    Daemon,
    DuplicateJob,
    SpoolFull,
    UnknownJobType,
    list_pending,
    spool_depth,
    submit_job,
)


def _env(ledger_path, spool_dir):
    """One isolated fixture: a temp ledger path + its spool dir."""
    return {"ledger_path": Path(ledger_path), "spool_dir": Path(spool_dir)}


class SchedulerTestCase(unittest.TestCase):
    """Temp-dir fixture + env isolation shared by every test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ledger = self.root / "ledger.db"
        self.spool = self.root / "spool"
        # The ops path honours RADD_OPS_DB / RADD_SPOOL_DIR when set;
        # pin the fixture to its own files regardless of the caller.
        self._saved_env = {}
        for key in ("RADD_OPS_DB", "RADD_SPOOL_DIR",
                    "RADD_API_BUSY_TIMEOUT_MS", "RADD_SCHEDULER_DEBUG"):
            if key in os.environ:
                self._saved_env[key] = os.environ.pop(key)
        self.addCleanup(self._restore_env)
        self._daemons = []
        self.addCleanup(self._release_daemons)

    def _restore_env(self):
        for key, value in self._saved_env.items():
            os.environ[key] = value

    def _release_daemons(self):
        for daemon in self._daemons:
            daemon.release_daemon_lock()

    def _daemon(self, **kw):
        daemon = Daemon(ledger_path=self.ledger, spool_dir=self.spool,
                        **kw)
        self._daemons.append(daemon)
        return daemon

    def _stub_dispatch(self, daemon, calls=None, fail_with=None):
        """Replace the handler dispatch with a recording stub."""
        seen = [] if calls is None else calls

        def dispatch(job):
            seen.append(job["execution_id"])
            if fail_with is not None:
                raise fail_with
            return {"ok": True, "job_type": job["job_type"]}

        daemon._dispatch = dispatch
        return seen

    def _fill(self, count, job_type="project", start=0):
        """Submit ``count`` distinct jobs of one type; return their ids."""
        return [submit_job(self.spool, job_type, f"target-{start + i}")
                for i in range(count)]

    def _spool_files(self, subdir=""):
        base = self.spool / subdir if subdir else self.spool
        return sorted(p for p in base.glob("*.json")
                      if p.name not in ("heartbeat.json",
                                        "restart_state.json"))


class SpoolDepthTests(SchedulerTestCase):
    """Spool max depth 1,000 (plan §3.1, gate G3.3)."""

    def test_fill_to_1000_then_next_submit_raises_spool_full(self):
        # 900 P1 + 100 P0 fills the spool exactly; the 1,001st submit
        # of either class raises SpoolFull. Fails if the cap is higher
        # (a runaway spool) or lower (a P0 correction refused early).
        self._fill(900, "project")
        self._fill(100, "merge")
        self.assertEqual(spool_depth(self.spool)["pending"], 1000)
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "project", "one-too-many")
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "merge", "one-too-many-p0")
        self.assertEqual(spool_depth(self.spool)["pending"], 1000)


class P0ReserveTests(SchedulerTestCase):
    """The last 100 spool slots are reserved for P0 (gate G3.3)."""

    def test_p1_rejected_at_900_p0_accepted_to_1000_then_rejected(self):
        # At 900 pending, P1–P3 are rejected but P0 is still accepted;
        # at 1,000 even P0 is rejected (the reserve is exhausted, and
        # the daemon alerts critical instead of overwriting requests).
        self._fill(900, "project")
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "project", "p1-at-900")
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "apply_verdicts", "p2-at-900")
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "fleet_audit", "p3-at-900")
        self.assertEqual(spool_depth(self.spool)["pending"], 900)
        p0_id = submit_job(self.spool, "merge", "p0-at-900")
        self.assertIsInstance(p0_id, str)
        self.assertEqual(spool_depth(self.spool)["pending"], 901)
        self._fill(99, "merge", start=1000)
        self.assertEqual(spool_depth(self.spool)["pending"], 1000)
        with self.assertRaises(SpoolFull):
            submit_job(self.spool, "merge", "p0-at-1000")


class DedupeAndAtomicTests(SchedulerTestCase):
    """Dedupe/coalescing + atomic write-then-rename (gate G3.3)."""

    def test_second_identical_submit_returns_first_execution_id(self):
        # Dedupe key (job_type, target_id): an identical pending
        # request is coalesced — same execution_id, no second file.
        # A different target is a different job.
        first = submit_job(self.spool, "project", "work-42")
        second = submit_job(self.spool, "project", "work-42")
        self.assertEqual(second, first)
        self.assertEqual(len(self._spool_files()), 1)
        third = submit_job(self.spool, "project", "work-43")
        self.assertNotEqual(third, first)
        self.assertEqual(len(self._spool_files()), 2)
        # Same target, different job type is a different dedupe key.
        fourth = submit_job(self.spool, "merge", "work-42")
        self.assertNotEqual(fourth, first)
        self.assertEqual(len(self._spool_files()), 3)

    def test_unknown_job_type_rejected_at_submit(self):
        with self.assertRaises(UnknownJobType):
            submit_job(self.spool, "not_a_job", "x")

    def test_submitted_job_file_is_complete_valid_json(self):
        # Atomic write-then-rename: a submitted job file is always
        # complete valid JSON, and no .tmp-* partial is left behind.
        execution_id = submit_job(
            self.spool, "project", "work-7",
            payload={"episode_number": 3})
        files = self._spool_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, f"{execution_id}.json")
        job = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(job["execution_id"], execution_id)
        self.assertEqual(job["job_type"], "project")
        self.assertEqual(job["target_id"], "work-7")
        self.assertEqual(job["priority"], "P1")
        self.assertEqual(job["payload"], {"episode_number": 3})
        self.assertEqual(job["attempts"], 0)
        self.assertIn("created_at", job)
        leftovers = [p for p in self.spool.iterdir()
                     if ".tmp-" in p.name]
        self.assertEqual(leftovers, [],
                         "a temp file survived the rename")


class OrderingTests(SchedulerTestCase):
    """P0 first, then FIFO within a priority class (gate G3.3)."""

    def test_p0_first_then_fifo_within_priority(self):
        # Submitted P1-A, P1-B, P0-C, P2-D; list_pending must answer
        # C, A, B, D. The sleeps keep created_at strictly increasing
        # so the FIFO tiebreak (execution_id) never decides the order.
        submit_job(self.spool, "project", "p1-first")
        time.sleep(0.005)
        submit_job(self.spool, "project", "p1-second")
        time.sleep(0.005)
        submit_job(self.spool, "merge", "p0-late")
        time.sleep(0.005)
        submit_job(self.spool, "apply_verdicts", "p2-last")
        order = [j["target_id"] for j in list_pending(self.spool)]
        self.assertEqual(order, ["p0-late", "p1-first", "p1-second",
                                 "p2-last"])


class DeadLetterTests(SchedulerTestCase):
    """Dead-letter after exactly 3 failures (gate G3.3)."""

    def test_failing_job_dead_letters_after_exactly_three_attempts(self):
        daemon = self._daemon()
        self._stub_dispatch(daemon, fail_with=RuntimeError("boom"))
        execution_id = submit_job(self.spool, "project", "doomed")
        for attempt in (1, 2):
            pending = list_pending(self.spool)
            self.assertEqual(len(pending), 1)
            result = daemon.run_job(pending[0])
            self.assertEqual(result["status"], "failed")
            # Still pending, attempts incremented, not yet dead.
            self.assertEqual(spool_depth(self.spool)["pending"], 1)
            self.assertEqual(spool_depth(self.spool)["dead"], 0)
            self.assertEqual(
                list_pending(self.spool)[0]["attempts"], attempt)
        result = daemon.run_job(list_pending(self.spool)[0])
        self.assertEqual(result["status"], "dead")
        self.assertEqual(result["execution_id"], execution_id)
        self.assertEqual(spool_depth(self.spool)["pending"], 0)
        self.assertEqual(spool_depth(self.spool)["dead"], 1)
        dead = json.loads(
            self._spool_files("dead")[0].read_text(encoding="utf-8"))
        self.assertEqual(dead["execution_id"], execution_id)
        self.assertEqual(dead["attempts"], 3)
        self.assertIn("RuntimeError: boom", dead["error"])
        self.assertIn("dead_at", dead)


class RestartPersistenceTests(SchedulerTestCase):
    """Entries survive a daemon restart (gate G3.3)."""

    def test_new_daemon_on_same_spool_sees_and_runs_jobs(self):
        # Submit jobs, throw the first Daemon away without running
        # anything, create a NEW Daemon on the same spool: it must
        # see and run them (the spool is the durable queue, not the
        # process's memory).
        submit_job(self.spool, "project", "work-a")
        submit_job(self.spool, "merge", "work-b")
        first = self._daemon()
        self.assertEqual(len(list_pending(self.spool)), 2)
        second = self._daemon()
        calls = self._stub_dispatch(second)
        outcome = second.run_once()
        self.assertEqual(outcome["ran"], 2)
        self.assertEqual(second.jobs_completed, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(spool_depth(self.spool)["pending"], 0)
        # The first daemon never ran anything.
        self.assertEqual(first.jobs_completed, 0)


class AbandonedRecoveryTests(SchedulerTestCase):
    """A crashed run's running/ jobs are re-queued (gate G3.3)."""

    def test_running_file_requeued_and_row_marked_abandoned(self):
        # A file left in spool/running/ (a daemon that died mid-job)
        # is re-queued by recover_abandoned, and its daemon_jobs row
        # is marked abandoned — the job is never lost, never silently
        # re-run from scratch.
        job = {
            "execution_id": "abandoned-0001",
            "job_type": "project",
            "target_id": "work-9",
            "priority": "P1",
            "payload": {},
            "attempts": 1,
            "created_at": time.time(),
        }
        running_dir = self.spool / "running"
        running_dir.mkdir(parents=True, exist_ok=True)
        radd_scheduler._write_job_file(
            running_dir / "abandoned-0001.json", job)
        daemon = self._daemon()
        recovered = daemon.recover_abandoned()
        self.assertEqual(recovered, 1)
        self.assertEqual(spool_depth(self.spool)["running"], 0)
        self.assertEqual(spool_depth(self.spool)["pending"], 1)
        pending = list_pending(self.spool)[0]
        self.assertEqual(pending["execution_id"], "abandoned-0001")
        self.assertEqual(pending["attempts"], 1)
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            row = conn.execute(
                "SELECT status, error FROM daemon_jobs "
                "WHERE execution_id = ?", ("abandoned-0001",)).fetchone()
        self.assertIsNotNone(row, "no daemon_jobs row was recorded")
        self.assertEqual(row["status"], "abandoned")
        self.assertIn("re-queued", row["error"])


class DuplicateExecutionTests(SchedulerTestCase):
    """A completed execution ID is never committed twice (gate G3.3)."""

    def test_completed_execution_id_is_not_rerun(self):
        # Run a job to completion, submit the SAME execution_id again,
        # run the daemon again: the handler must not be called a
        # second time and run_job must report "duplicate".
        daemon = self._daemon()
        calls = self._stub_dispatch(daemon)
        execution_id = submit_job(
            self.spool, "project", "work-dup",
            execution_id="dup-exec-0001")
        result = daemon.run_job(list_pending(self.spool)[0])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(calls, ["dup-exec-0001"])
        # NOTE (honest gap): submit_job does NOT raise DuplicateJob
        # for a resubmitted completed ID, although its docstring says
        # it does — DuplicateJob is defined but never raised by
        # submit_job. The rejection happens at run time, below.
        resubmitted = submit_job(
            self.spool, "project", "work-dup",
            execution_id="dup-exec-0001")
        self.assertEqual(resubmitted, "dup-exec-0001")
        self.assertEqual(len(list_pending(self.spool)), 1)
        result = daemon.run_job(list_pending(self.spool)[0])
        self.assertEqual(result["status"], "duplicate")
        self.assertEqual(calls, ["dup-exec-0001"],
                         "the handler ran a second time for a "
                         "completed execution ID")
        self.assertEqual(spool_depth(self.spool)["pending"], 0)
        self.assertIsInstance(DuplicateJob(), Exception)


class LockOrderTests(SchedulerTestCase):
    """The never-nested lock invariant, in debug (gate G3.5)."""

    def setUp(self):
        super().setUp()
        self._was_enabled = ops_db.lock_order_checking_enabled()
        ops_db.enable_lock_order_checking(True)
        self.addCleanup(ops_db.enable_lock_order_checking,
                        self._was_enabled)

    def test_ops_flock_inside_ledger_write_scope_raises(self):
        # Holding a main-DB write transaction (ledger_write_scope)
        # and then acquiring the ops flock violates the invariant.
        with ops_db.ledger_write_scope("test ledger write"):
            with self.assertRaises(ops_db.LockOrderViolation):
                with ops_db.ops_write(ledger_path=self.ledger):
                    pass

    def test_ledger_write_scope_inside_ops_flock_raises(self):
        # The other direction: holding the ops flock and then opening
        # a main-DB write scope violates it too.
        with ops_db.ops_write(ledger_path=self.ledger):
            with self.assertRaises(ops_db.LockOrderViolation):
                with ops_db.ledger_write_scope("test nested write"):
                    pass

    def test_sequential_scopes_do_not_raise(self):
        # The invariant is about NESTING, not sequence: an ops write
        # released before a ledger write (and vice versa) is legal.
        with ops_db.ops_write(ledger_path=self.ledger):
            pass
        with ops_db.ledger_write_scope("test sequential"):
            pass
        with ops_db.ops_write(ledger_path=self.ledger):
            pass

    def test_guard_is_off_without_checking_enabled(self):
        # The guard only fires in debug: with checking disabled the
        # same nesting is (silently) allowed — which is why the
        # daemon enables it unconditionally at startup.
        ops_db.enable_lock_order_checking(False)
        try:
            with ops_db.ops_write(ledger_path=self.ledger):
                with ops_db.ledger_write_scope("unchecked nesting"):
                    pass
        finally:
            ops_db.enable_lock_order_checking(True)


class HeartbeatTests(SchedulerTestCase):
    """Heartbeat file + the 5-minute staleness rule (gate G3.1)."""

    def test_heartbeat_carries_timestamp_last_job_and_depth(self):
        daemon = self._daemon()
        calls = self._stub_dispatch(daemon)
        submit_job(self.spool, "project", "work-hb")
        daemon.run_once()
        heartbeat = json.loads(
            (self.spool / "heartbeat.json").read_text(encoding="utf-8"))
        self.assertIn("timestamp", heartbeat)
        self.assertLess(abs(heartbeat["timestamp"] - time.time()), 60)
        self.assertEqual(heartbeat["jobs_completed"], 1)
        self.assertEqual(heartbeat["queue_depth"], 0)
        self.assertEqual(
            heartbeat["last_completed_job"]["execution_id"], calls[0])
        self.assertEqual(heartbeat["pid"], os.getpid())

    def test_heartbeat_older_than_300s_counts_stale(self):
        # NOTE: radd_scheduler exposes no is_stale() helper — the
        # test applies the documented watchdog rule itself:
        # stale iff age > HEARTBEAT_STALE_S (300 s). A fresh
        # heartbeat is not stale; one stamped 301 s ago is.
        self.assertEqual(radd_scheduler.HEARTBEAT_STALE_S, 300)
        self.assertEqual(radd_scheduler.HEARTBEAT_INTERVAL_S, 60)
        # NOTE: write_heartbeat() assumes the spool dir already exists
        # (run_once/recover_abandoned create it; __init__ does not), so
        # a fresh spool needs _ensure_spool_dirs first.
        radd_scheduler._ensure_spool_dirs(self.spool)
        daemon = self._daemon()
        daemon.write_heartbeat()
        heartbeat = json.loads(
            (self.spool / "heartbeat.json").read_text(encoding="utf-8"))
        fresh_age = time.time() - heartbeat["timestamp"]
        self.assertLess(fresh_age, radd_scheduler.HEARTBEAT_STALE_S)
        stale_payload = dict(heartbeat)
        stale_payload["timestamp"] = time.time() - 301
        radd_scheduler._write_job_file(
            self.spool / "heartbeat.json", stale_payload)
        reread = json.loads(
            (self.spool / "heartbeat.json").read_text(encoding="utf-8"))
        stale_age = time.time() - reread["timestamp"]
        self.assertGreater(stale_age, radd_scheduler.HEARTBEAT_STALE_S)


class NegativeFenceTests(SchedulerTestCase):
    """Unit-level negative fence (gate G3.2): a writer outside the
    daemon must fail, not silently write."""

    def test_second_daemon_cannot_acquire_daemon_lock(self):
        # The OS-level single-writer fence at unit level: a second
        # Daemon on the same spool cannot hold daemon.lock.
        first = self._daemon()
        self.assertTrue(first.acquire_daemon_lock())
        second = self._daemon()
        self.assertFalse(second.acquire_daemon_lock())
        first.release_daemon_lock()
        # After the first releases, a third daemon may take it.
        third = self._daemon()
        self.assertTrue(third.acquire_daemon_lock())

    def test_ops_write_with_busy_flock_raises_instead_of_queueing(self):
        # A writer outside the daemon that finds the ops flock held
        # fails fast with OpsLockBusy — it is never silently queued
        # behind the holder.
        ops_file = ops_db.ops_path(self.ledger)
        ops_file.parent.mkdir(parents=True, exist_ok=True)
        lock_path = ops_db.ops_lock_path(ops_file)
        holder = open(lock_path, "a+b")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        with self.assertRaises(ops_db.OpsLockBusy):
            with ops_db.ops_write(ledger_path=self.ledger,
                                  timeout_ms=50):
                self.fail("ops_write acquired a held flock")


class FenceFixTests(SchedulerTestCase):
    """Fence-test findings (gate G3.2, proven on animepeak0 6 Dec).

    F3: a mode=ro WAL reader cannot open the ledger when no -shm
    exists — the daemon's keeper connection holds one open so the
    -shm exists whenever the daemon runs. F4: ``with
    sqlite3.connect(...) as conn`` never closes the connection (it
    sits in a reference cycle with its cursors; only the cyclic GC
    frees it) — the daemon leaked one ledger connection (3 fds) per
    job. F5: SQLite creates files 0644 & ~umask, so under umask 022
    the ops file and its flock land 0644 and the other user cannot
    open them read-write — ops_write/_ops_flock chmod them 0660.
    """

    def _wal_ledger(self, links=3):
        """A WAL ledger with the columns bank_final_url needs."""
        conn = sqlite3.connect(str(self.ledger))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS download_sources ("
                "id INTEGER PRIMARY KEY, final_url TEXT, "
                "status TEXT NOT NULL DEFAULT 'pending', "
                "last_checked_at TEXT, updated_at TEXT, "
                "last_failed_at TEXT, failure_class TEXT)")
            for i in range(1, links + 1):
                conn.execute(
                    "INSERT OR IGNORE INTO download_sources (id) "
                    "VALUES (?)", (i,))
            conn.commit()
        finally:
            conn.close()

    def _ledger_fds(self):
        """Fds of this process pointing at the fixture ledger."""
        if not os.path.exists("/proc/self/fd"):
            self.skipTest("no /proc/self/fd (Linux-only fd audit)")
        found = []
        for fd in os.listdir("/proc/self/fd"):
            try:
                target = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                continue
            if target.startswith(str(self.ledger)):
                found.append(target)
        return found

    def test_ledger_connections_close_after_jobs(self):
        # Real bank_final_url jobs (no stubbed dispatch): each opens
        # a ledger connection through _ledger_connect. Before the
        # fix the daemon held 3 fds per job after run_once returned
        # (9 after 3 jobs); now it holds none — the keeper closes
        # with run_once and every job connection closes on exit.
        self._wal_ledger(links=3)
        for i in (1, 2, 3):
            submit_job(self.spool, "bank_final_url", str(i), payload={
                "link_id": i,
                "final_url": f"https://example.invalid/final{i}.mkv"})
        daemon = self._daemon()
        result = daemon.run_once()
        self.assertEqual(result["ran"], 3)
        conn = sqlite3.connect(str(self.ledger))
        try:
            banked = conn.execute(
                "SELECT COUNT(*) FROM download_sources "
                "WHERE final_url IS NOT NULL").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(banked, 3)
        self.assertEqual(self._ledger_fds(), [])

    def test_keeper_holds_shm_for_ro_readers(self):
        # With the keeper open, a mode=ro reader works (the -shm
        # exists); after it closes, the -shm is gone again. The
        # keeper also blocks nothing: a second RW connection writes
        # while it is open.
        self._wal_ledger(links=3)
        shm = Path(str(self.ledger) + "-shm")
        self.assertFalse(shm.exists())
        daemon = self._daemon()
        daemon._open_keeper()
        try:
            self.assertTrue(shm.exists())
            ro = sqlite3.connect(f"file:{self.ledger}?mode=ro", uri=True)
            try:
                n = ro.execute(
                    "SELECT COUNT(*) FROM download_sources").fetchone()[0]
            finally:
                ro.close()
            self.assertEqual(n, 3)
            writer = sqlite3.connect(str(self.ledger))
            try:
                writer.execute(
                    "UPDATE download_sources SET status = 'active' "
                    "WHERE id = 1")
                writer.commit()
            finally:
                writer.close()
        finally:
            daemon._close_keeper()
        self.assertFalse(shm.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX file modes only")
    def test_ops_file_and_lock_land_group_writable(self):
        # Pin the precondition the fix exists for: umask 022 would
        # otherwise land both files 0644 (SQLite's 0644 base).
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        with ops_db.ops_write(ledger_path=self.ledger):
            pass
        ops_file = ops_db.ops_path(self.ledger)
        import stat
        self.assertEqual(stat.S_IMODE(os.stat(ops_file).st_mode), 0o660)
        lock_file = ops_db.ops_lock_path(ops_file)
        self.assertEqual(stat.S_IMODE(os.stat(lock_file).st_mode), 0o660)


class DaemonDownPlaybackTests(SchedulerTestCase):
    """Playback does not need the daemon (gate G3.7)."""

    def test_lookup_cache_answers_with_daemon_stopped(self):
        # No Daemon is ever created or started here. A banked
        # resolved_cache row must still answer through ops_read —
        # the playback read path is independent of the daemon.
        now = time.time()
        with ops_db.ops_write(ledger_path=self.ledger) as conn:
            conn.execute(
                "INSERT INTO resolved_cache (link_id, url, category, "
                "kind, mime_type, file_size_bytes, resolved_at, "
                "expires_at, reverify_after, is_resumable, http_status, "
                "source, ip_bound, minted_ip, r2_bucket, fail_count) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (424242, "https://example.invalid/file.mkv", "A", "file",
                 "video/x-matroska", 123456, now, now + 3600,
                 now + 3600, 1, 200, "jit", None, None, None))
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            hit = resolved_cache.lookup_cache(conn, 424242)
        self.assertIsNotNone(hit, "lookup_cache missed a fresh banked row")
        self.assertEqual(hit["url"], "https://example.invalid/file.mkv")
        self.assertEqual(hit["kind"], "file")
        # And a link with no banked row answers a miss, not an error.
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            self.assertIsNone(resolved_cache.lookup_cache(conn, 999999))


class PlaybackWaitingTests(SchedulerTestCase):
    """The playback-waiting flag pauses background writes (gate G3.7)."""

    def test_mark_makes_playback_waiting_true_and_clear_resumes(self):
        daemon = self._daemon()
        self.assertFalse(daemon.playback_waiting())
        ops_db.mark_playback_waiting(self.spool, "tap-1")
        self.addCleanup(ops_db.clear_playback_waiting, self.spool,
                        "tap-1")
        self.assertTrue(daemon.playback_waiting())
        self.assertEqual(ops_db.playback_waiting_count(self.spool), 1)
        ops_db.mark_playback_waiting(self.spool, "tap-2")
        self.addCleanup(ops_db.clear_playback_waiting, self.spool,
                        "tap-2")
        self.assertEqual(ops_db.playback_waiting_count(self.spool), 2)
        ops_db.clear_playback_waiting(self.spool, "tap-1")
        self.assertTrue(daemon.playback_waiting())
        ops_db.clear_playback_waiting(self.spool, "tap-2")
        self.assertFalse(daemon.playback_waiting())
        self.assertEqual(ops_db.playback_waiting_count(self.spool), 0)

    def test_wait_for_playback_clear_pauses_then_resumes(self):
        # While the flag is set, wait_for_playback_clear() blocks
        # (the daemon pauses background writes); clearing the flag
        # lets it return. The wait is ≥ YIELD_WAIT_S per loop, so
        # the thread must still be alive 0.3 s in and must finish
        # promptly once the flag clears — no wall-clock staleness
        # waiting, just the flag transition.
        daemon = self._daemon()
        self.assertTrue(daemon.wait_for_playback_clear())
        ops_db.mark_playback_waiting(self.spool, "tap-1")
        outcome = {}

        def wait():
            outcome["result"] = daemon.wait_for_playback_clear()

        waiter = threading.Thread(target=wait, daemon=True)
        waiter.start()
        try:
            time.sleep(0.3)
            self.assertTrue(waiter.is_alive(),
                            "wait returned while playback was waiting")
            self.assertTrue(daemon.playback_paused)
            ops_db.clear_playback_waiting(self.spool, "tap-1")
            waiter.join(timeout=5)
            self.assertFalse(waiter.is_alive(),
                             "wait did not return after the flag cleared")
            self.assertTrue(outcome["result"])
            self.assertFalse(daemon.playback_paused)
        finally:
            ops_db.clear_playback_waiting(self.spool, "tap-1")
            waiter.join(timeout=5)


class BusyTimeoutTests(SchedulerTestCase):
    """The busy_timeout policy (plan §3.1): API 250 ms clamped to
    ≤1000 ms, background 5000 ms."""

    def test_api_timeout_clamped_to_50_1000(self):
        # _api_busy_timeout_ms() reads RADD_API_BUSY_TIMEOUT_MS at
        # call time and clamps it to [50, 1000]; unparseable/unset
        # means the 250 ms default.
        cases = [
            (None, 250),
            ("250", 250),
            ("100", 100),
            ("10", 50),        # floor
            ("5000", 1000),    # ceiling — the absolute max
            ("1000", 1000),
            ("not-a-number", 250),
        ]
        for env_value, expected in cases:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADD_API_BUSY_TIMEOUT_MS", None)
                if env_value is not None:
                    os.environ["RADD_API_BUSY_TIMEOUT_MS"] = env_value
                self.assertEqual(ops_db._api_busy_timeout_ms(), expected,
                                 f"env={env_value!r}")
        self.assertEqual(ops_db.MAX_API_BUSY_TIMEOUT_MS, 1000)

    def test_ops_read_uses_api_timeout_and_ops_write_uses_5000(self):
        # Assert the values the code actually sets on the returned
        # connections, via PRAGMA busy_timeout — not the constants.
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            read_timeout = conn.execute(
                "PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(read_timeout, ops_db.API_BUSY_TIMEOUT_MS)
        self.assertGreaterEqual(read_timeout, 50)
        self.assertLessEqual(read_timeout, 1000)
        with ops_db.ops_write(ledger_path=self.ledger) as conn:
            write_timeout = conn.execute(
                "PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(write_timeout,
                         ops_db.BACKGROUND_BUSY_TIMEOUT_MS)
        self.assertEqual(write_timeout, 5000)
        # The daemon's ledger connection uses the same background value.
        # _ledger_connect is a context manager (it closes on exit —
        # a bare connect() leaks: the connection sits in a reference
        # cycle with its cursors and only gc.collect() frees it).
        daemon = self._daemon()
        with daemon._ledger_connect() as conn:
            self.assertEqual(
                conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)


class ConstantsTests(SchedulerTestCase):
    """The plan §3.1 constants the other tests rely on."""

    def test_constants(self):
        self.assertEqual(radd_scheduler.SPOOL_MAX_DEPTH, 1000)
        self.assertEqual(radd_scheduler.SPOOL_P0_RESERVE, 100)
        self.assertEqual(radd_scheduler.MAX_ATTEMPTS, 3)
        self.assertEqual(radd_scheduler.HEARTBEAT_INTERVAL_S, 60)
        self.assertEqual(radd_scheduler.MAX_BATCH_MS, 500)
        self.assertEqual(radd_scheduler.YIELD_WAIT_S, 1.0)
        self.assertEqual(ops_db.BACKGROUND_BUSY_TIMEOUT_MS, 5000)
        self.assertEqual(ops_db.OPS_LOCK_API_TIMEOUT_MS, 250)
        self.assertEqual(ops_db.OPS_LOCK_BACKGROUND_TIMEOUT_MS, 5000)


class DeviceProbeFoldTests(SchedulerTestCase):
    """The `apply_device_probes` folding job (design §§2-3).

    One daemon job drains the ops `device_probe_reports` journal
    through the sweep's own fold (`catalog_v2.apply_evidence`): a
    success moves the rank, a single-device failure is held, and two
    devices failing the same link on different days flip it dead.
    """

    def _ledger_with_link(self, *, link_id=7, ledger_id=70,
                          url='https://hub.example/f'):
        import catalog_v2
        conn = sqlite3.connect(self.ledger)
        # `ensure_schema` owns the projection tables: a hand-made
        # `cat_works` without its `year` column breaks the index
        # the DDL creates, so the schema goes first, rows second.
        catalog_v2.ensure_schema(conn)
        conn.execute(
            "INSERT OR IGNORE INTO cat_works (id, work_key, title)"
            " VALUES (1, 'fold:fold:2024', 'Fold')")
        conn.execute(
            "INSERT OR IGNORE INTO cat_releases (id, work_id)"
            " VALUES (1, 1)")
        conn.execute(
            "INSERT INTO cat_links (id, release_id, ledger_link_id,"
            " work_id, url, final_url, state, rank_score)"
            " VALUES (?, 1, ?, 1, ?, '',"
            " 'active', 500)",
            (link_id, ledger_id, url))
        conn.commit()
        conn.close()
        return link_id, ledger_id

    def _report_row(self, *, link_id=7, ledger_id=70, token="hash-a",
                    ok=1, status=200, error="", days_ago=0,
                    source="device"):
        import ops_db
        with ops_db.ops_write(ledger_path=self.ledger) as conn:
            conn.execute(
                "INSERT INTO device_probe_reports (link_id,"
                " ledger_link_id, device_token_hash, ok, http_status,"
                " protocol, content_type, size_bytes, latency_ms,"
                " speed_mbps, accepts_ranges, resumable, cors_open,"
                " streamable, downloadable, error, checked_at,"
                " app_version, device_form, source, folded, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'progressive', 'video/mp4',"
                " 1500000, 120, 42.0, 1, 1, 0, 1, 1, ?, ?,"
                " '2.0.0-test', 'phone', ?, 0, ?)",
                (link_id, ledger_id, token, ok, status, error,
                 time.time() - days_ago * 86400, source,
                 time.time() - days_ago * 86400))

    def _folded_flags(self, link_id=7):
        import ops_db
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            return [row[0] for row in conn.execute(
                "SELECT folded FROM device_probe_reports"
                " WHERE link_id = ? ORDER BY id", (link_id,)).fetchall()]

    def _run_fold(self):
        daemon = self._daemon()
        execution_id = submit_job(self.spool, "apply_device_probes",
                                  "device-probes")
        self.assertTrue(execution_id)
        return daemon.run_once()

    def _link_state(self, link_id=7):
        conn = sqlite3.connect(self.ledger)
        try:
            return conn.execute(
                "SELECT state, last_evidence_at, rank_score FROM cat_links"
                " WHERE id = ?", (link_id,)).fetchone()
        finally:
            conn.close()

    def _folded_flag(self, link_id=7):
        import ops_db
        with ops_db.ops_read(ledger_path=self.ledger) as conn:
            row = conn.execute(
                "SELECT folded FROM device_probe_reports WHERE link_id = ?",
                (link_id,)).fetchone()
        return row[0] if row else None

    def test_a_success_folds_and_moves_the_rank(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id)
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(link_id), 1)
        state, checked_at, rank = self._link_state(link_id)
        self.assertEqual(state, "active")
        self.assertIsNotNone(checked_at)
        self.assertNotEqual(rank, 500)

    def test_the_fold_is_scoped_to_the_batch_not_the_whole_catalog(self):
        # The blitz fold fell 2.7x behind ingest because each
        # apply_evidence call re-folded EVERY link that has evidence
        # (its queue is the whole journal join) once per link in the
        # batch — O(batch x catalog), 19,776 links x 450 on live.
        # The fix passes link_ids=[link_id]. Prove the scope: link 8
        # has a journal row and a deliberately wrong rank; folding a
        # batch that holds only link 7 must leave link 8 untouched.
        self._ledger_with_link(link_id=7, ledger_id=70)
        self._ledger_with_link(link_id=8, ledger_id=80,
                               url='https://hub.example/g')
        self._report_row(link_id=8, ledger_id=80)
        self._run_fold()
        _state, _checked, rank8 = self._link_state(link_id=8)
        self.assertNotEqual(rank8, 500)
        conn = sqlite3.connect(self.ledger)
        conn.execute("UPDATE cat_links SET rank_score = 123 WHERE id = 8")
        conn.commit()
        conn.close()
        self._report_row(link_id=7, ledger_id=70)
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(link_id=7), 1)
        _state, _checked, rank7 = self._link_state(link_id=7)
        self.assertNotEqual(rank7, 500)  # link 7 folded
        _state, _checked, rank8_after = self._link_state(link_id=8)
        self.assertEqual(rank8_after, 123)  # link 8 NOT re-folded

    def test_a_single_device_failure_is_held(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404")
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(link_id), 2)
        state, checked_at, _rank = self._link_state(link_id)
        self.assertNotEqual(state, "dead")
        self.assertIsNone(checked_at)

    def test_two_devices_failing_on_different_days_flip_dead(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="hash-a", days_ago=2)
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="hash-b", days_ago=0)
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(link_id), 1)
        state, _checked_at, rank = self._link_state(link_id)
        self.assertEqual(state, "dead")
        self.assertEqual(rank, 0)

    def test_a_no_verdict_sample_is_recorded_never_folded(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=0,
                         error="blocked_target")
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(link_id), 1)
        state, checked_at, _rank = self._link_state(link_id)
        self.assertEqual(state, "active")
        self.assertIsNone(checked_at)
        conn = sqlite3.connect(self.ledger)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM cat_link_evidence WHERE link_id = ?",
                (link_id,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_an_orphaned_link_is_counted_never_retried(self):
        self._ledger_with_link()
        self._report_row(link_id=999, ledger_id=999)
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flag(999), 1)

    def test_a_frankfurt_failure_folds_immediately_and_drops_the_score(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt")
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        # Sweep-grade: folded at once, never held at folded=2 waiting
        # for a second device.
        self.assertEqual(self._folded_flag(link_id), 1)
        state, checked_at, rank = self._link_state(link_id)
        self.assertEqual(state, "active")
        self.assertIsNotNone(checked_at)
        self.assertLess(rank, 500)

    def test_a_frankfurt_failure_alone_does_not_flip_dead(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt")
        self._run_fold()
        state, _checked_at, _rank = self._link_state(link_id)
        self.assertNotEqual(state, "dead")

    def test_two_frankfurt_failures_on_different_days_flip_dead(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt", days_ago=2)
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt", days_ago=0)
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        self.assertEqual(self._folded_flags(link_id), [1, 1])
        state, _checked_at, rank = self._link_state(link_id)
        self.assertEqual(state, "dead")
        self.assertEqual(rank, 0)

    def test_a_device_failure_with_a_frankfurt_failure_is_corroborated(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt")
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="hash-a")
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        # Same batch: the Frankfurt failure corroborates the device
        # failure, so neither is held.
        self.assertEqual(self._folded_flags(link_id), [1, 1])
        state, _checked_at, _rank = self._link_state(link_id)
        self.assertEqual(state, "active")

    def test_a_device_failure_after_a_folded_frankfurt_failure_is_corroborated(self):
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="frankfurt",
                         source="frankfurt")
        self._run_fold()
        self.assertEqual(self._folded_flag(link_id), 1)
        self._report_row(link_id=link_id, ok=0, status=404,
                         error="http_404", token="hash-a")
        result = self._run_fold()
        self.assertEqual(result["jobs_completed"], 1, result)
        # The Frankfurt failure is already in the evidence journal, so
        # the later device failure is corroborated, not held.
        self.assertEqual(self._folded_flags(link_id), [1, 1])

    def test_fold_batch_is_env_configurable(self):
        os.environ["RADD_PROBE_FOLD_BATCH"] = "1"
        self.addCleanup(os.environ.pop, "RADD_PROBE_FOLD_BATCH", None)
        link_id, _ledger_id = self._ledger_with_link()
        self._report_row(link_id=link_id, token="frankfurt",
                         source="frankfurt")
        self._report_row(link_id=link_id, token="frankfurt",
                         source="frankfurt")
        self._run_fold()
        self.assertEqual(sorted(self._folded_flags(link_id)), [0, 1])
        self._run_fold()
        self.assertEqual(self._folded_flags(link_id), [1, 1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
