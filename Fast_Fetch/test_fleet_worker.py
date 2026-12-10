#!/usr/bin/env python3
"""Tests for fleet_worker.py (gap A20)."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fleet_worker as fw


def make_catalog_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE admin_fleet_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "crawler_id TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL, "
        "started_at INTEGER NOT NULL, finished_at INTEGER, pid INTEGER, "
        "exit_code INTEGER, detail TEXT NOT NULL DEFAULT '')")
    conn.commit()
    conn.close()


def make_panel_db(path: Path, rows) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE fleet_crawlers (site_key TEXT PRIMARY KEY, "
        "status TEXT NOT NULL DEFAULT 'idle', last_sync_at INTEGER, "
        "progress INTEGER NOT NULL DEFAULT 0, failure_reason TEXT, "
        "created_at INTEGER, updated_at INTEGER)")
    conn.executemany(
        "INSERT INTO fleet_crawlers (site_key, last_sync_at) VALUES (?,?)", rows)
    conn.commit()
    conn.close()


class FleetCommandTests(unittest.TestCase):
    BASE = "/opt/radd-stream/Fast_Fetch"

    def test_importer_sites_take_sync_limit_for_both_modes(self):
        for site in ("castle", "dramadog", "megacartoons",
                     "themoviebox", "missav"):
            for mode in ("sync", "crawl"):
                with self.subTest(site=site, mode=mode):
                    self.assertEqual(
                        fw.fleet_command(site, mode, 10, base_dir=self.BASE),
                        ["python3", "%s/importers/import_%s.py" % (self.BASE, site),
                         "sync", "--limit", "10"])

    def test_new_script_sites_use_their_validated_flag(self):
        # B3: harpalgeo / movienestbd / xprimehub were unrunnable; their
        # commands were validated 2026-12-09.
        self.assertEqual(
            fw.fleet_command("harpalgeo", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/import_harpalgeo.py" % self.BASE,
             "--sync-google-sitemaps"])
        self.assertEqual(
            fw.fleet_command("movienestbd", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/import_movienestbd.py" % self.BASE, "--sync-search"])
        self.assertEqual(
            fw.fleet_command("xprimehub", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/import_xprimehub.py" % self.BASE, "--sync-sitemap"])

    def test_movies4u_sync_enumerates_and_crawl_fetches(self):
        # Phase C (2026-12-10): movies4u sync only enumerates (queues URLs);
        # crawl fetches the queue — unlike the other importer sites, whose
        # sync subcommand is the whole harvest.
        self.assertEqual(
            fw.fleet_command("movies4u", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/importers/import_movies4u.py" % self.BASE,
             "sync", "--limit", "100"])
        self.assertEqual(
            fw.fleet_command("movies4u", "crawl", 25, base_dir=self.BASE),
            ["python3", "%s/importers/import_movies4u.py" % self.BASE,
             "crawl", "--limit", "25"])

    def test_wp_family_sites_use_the_shared_importer(self):
        # B3: sync enumerates + stages; crawl fetches queued pages bounded.
        self.assertEqual(
            fw.fleet_command("moviehax", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/importers/import_wp_family.py" % self.BASE,
             "moviehax", "sync"])
        self.assertEqual(
            fw.fleet_command("animeworld", "crawl", 25, base_dir=self.BASE),
            ["python3", "%s/importers/import_wp_family.py" % self.BASE,
             "animeworld", "crawl", "--limit", "25"])
        for site in ("hindidubbedmovies", "hindianimeszone"):
            with self.subTest(site=site):
                self.assertEqual(
                    fw.fleet_command(site, "sync", 100, base_dir=self.BASE)[-2:],
                    [site, "sync"])

    def test_engine_sync_sites(self):
        self.assertEqual(
            fw.fleet_command("rogmovies", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/fast_fetch.py" % self.BASE, "sync", "--site", "rogmovies"])
        self.assertEqual(
            fw.fleet_command("vegamovies", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/fast_fetch.py" % self.BASE, "sync", "--site", "vegamovies"])

    def test_script_sync_sites_use_their_flag(self):
        self.assertEqual(
            fw.fleet_command("9xmovies", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/import_9xmovies.py" % self.BASE, "--sync-api"])
        self.assertEqual(
            fw.fleet_command("hdtvb", "sync", 100, base_dir=self.BASE),
            ["python3", "%s/import_hdtvb.py" % self.BASE, "--sync-sitemap"])

    def test_crawl_mode(self):
        self.assertEqual(
            fw.fleet_command("multimovies", "crawl", 25, base_dir=self.BASE),
            ["python3", "%s/import_multimovies.py" % self.BASE, "--limit-roots", "25"])
        self.assertEqual(
            fw.fleet_command("9xmovies", "crawl", 25, base_dir=self.BASE),
            ["python3", "%s/import_9xmovies.py" % self.BASE, "--limit", "25"])

    def test_unknown_site_is_refused(self):
        with self.assertRaises(ValueError):
            fw.fleet_command("notasite", "sync", 10, base_dir=self.BASE)

    def test_unrunnable_panel_sites_are_refused(self):
        # B3: only moviesdrive (Cloudflare-blocked) and bollyflix (broken
        # base) stay unrunnable — a permanently failing site would be
        # picked at every firing and starve the rotation. javmost is
        # owner-deleted and is refused too. harpalgeo, movienestbd and
        # xprimehub were unrunnable before B3 and are runnable now.
        for site in ("moviesdrive", "bollyflix", "javmost"):
            with self.subTest(site=site):
                with self.assertRaises(ValueError):
                    fw.fleet_command(site, "sync", 10, base_dir=self.BASE)

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            fw.fleet_command("rogmovies", "bogus", 10, base_dir=self.BASE)

    def test_runnable_set_is_34_sites(self):
        self.assertEqual(len(fw.RUNNABLE_SITES), 34)
        self.assertEqual(len(fw.FLEET_SITES), 21)
        self.assertEqual(len(fw.IMPORTER_SITES), 9)
        self.assertEqual(len(fw.WP_FAMILY_SITES), 4)
        self.assertEqual(fw.UNRUNNABLE_SITES, {"moviesdrive", "bollyflix"})


class PickStalestTests(unittest.TestCase):
    def test_never_synced_first_then_oldest(self):
        with tempfile.TemporaryDirectory() as tmp:
            panel_db = Path(tmp) / "admin_v2.db"
            make_panel_db(panel_db, [
                ("vegamovies", 1700000000),
                ("rogmovies", None),
                ("ssrmovies", 1600000000),
                ("moviesdrive", None),  # unrunnable: must be skipped
            ])
            conn = sqlite3.connect(str(panel_db))
            try:
                self.assertEqual(fw.pick_stalest(conn), "rogmovies")
            finally:
                conn.close()

    def test_oldest_synced_when_none_are_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            panel_db = Path(tmp) / "admin_v2.db"
            make_panel_db(panel_db, [
                ("vegamovies", 1700000000),
                ("ssrmovies", 1600000000),
            ])
            conn = sqlite3.connect(str(panel_db))
            try:
                self.assertEqual(fw.pick_stalest(conn), "ssrmovies")
            finally:
                conn.close()

    def test_none_when_only_unrunnable_sites_remain(self):
        with tempfile.TemporaryDirectory() as tmp:
            panel_db = Path(tmp) / "admin_v2.db"
            make_panel_db(panel_db, [("moviesdrive", None), ("bollyflix", None)])
            conn = sqlite3.connect(str(panel_db))
            try:
                self.assertIsNone(fw.pick_stalest(conn))
            finally:
                conn.close()


class EnsureFleetRowsTests(unittest.TestCase):
    """B3: the worker seeds fleet_crawlers rows for runnable sites the
    panel never seeded, so pick_stalest can pick them."""

    def test_seeds_all_runnable_sites_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            panel_db = Path(tmp) / "admin_v2.db"
            make_panel_db(panel_db, [("vegamovies", 1700000000)])
            conn = sqlite3.connect(str(panel_db))
            try:
                inserted = fw.ensure_fleet_rows(conn)
                self.assertEqual(inserted, len(fw.RUNNABLE_SITES) - 1)
                count = conn.execute(
                    "SELECT COUNT(*) FROM fleet_crawlers").fetchone()[0]
                self.assertEqual(count, len(fw.RUNNABLE_SITES))
                # Second call inserts nothing.
                self.assertEqual(fw.ensure_fleet_rows(conn), 0)
                # The pre-existing row kept its last_sync_at.
                row = conn.execute(
                    "SELECT last_sync_at FROM fleet_crawlers "
                    "WHERE site_key='vegamovies'").fetchone()
                self.assertEqual(row[0], 1700000000)
                # A newly seeded site is pickable (NULLs first, then
                # site_key ASC — 10xflix sorts first).
                self.assertEqual(fw.pick_stalest(conn), "10xflix")
            finally:
                conn.close()


class RunOneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.catalog_db = Path(self.tmp.name) / "catalog.db"
        self.panel_db = Path(self.tmp.name) / "admin_v2.db"
        self.log_dir = Path(self.tmp.name) / "logs"
        make_catalog_db(self.catalog_db)
        make_panel_db(self.panel_db, [("dramadog", None), ("rogmovies", None)])

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_runner(self, exit_code):
        calls = []

        def runner(command, log_path):
            calls.append((command, log_path))
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("fake crawler output\n")
            return exit_code

        runner.calls = calls
        return runner

    def test_success_marks_synced_and_audits_done(self):
        runner = self._fake_runner(0)
        result = fw.run_one("dramadog", "sync", 10, catalog_db=self.catalog_db,
                            panel_db=self.panel_db, base_dir="/opt/radd-stream/Fast_Fetch",
                            log_dir=self.log_dir, load_ceiling=9999,
                            max_wait_seconds=1, runner=runner)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["audit_id"], 1)
        # The command is the importer command.
        self.assertEqual(runner.calls[0][0][-3:], ["sync", "--limit", "10"])
        conn = sqlite3.connect(str(self.catalog_db))
        try:
            row = conn.execute(
                "SELECT crawler_id, status, exit_code FROM admin_fleet_audit WHERE id=1"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row, ("dramadog", "done", 0))
        conn = sqlite3.connect(str(self.panel_db))
        try:
            row = conn.execute(
                "SELECT status, last_sync_at, failure_reason FROM fleet_crawlers "
                "WHERE site_key='dramadog'").fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], "idle")
        self.assertIsNotNone(row[1])
        self.assertIsNone(row[2])

    def test_failure_audits_failed_and_records_reason(self):
        runner = self._fake_runner(3)
        result = fw.run_one("dramadog", "sync", 10, catalog_db=self.catalog_db,
                            panel_db=self.panel_db, base_dir="/opt/radd-stream/Fast_Fetch",
                            log_dir=self.log_dir, load_ceiling=9999,
                            max_wait_seconds=1, runner=runner)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 3)
        conn = sqlite3.connect(str(self.catalog_db))
        try:
            row = conn.execute(
                "SELECT status, exit_code FROM admin_fleet_audit WHERE id=1").fetchone()
        finally:
            conn.close()
        self.assertEqual(row, ("failed", 3))
        conn = sqlite3.connect(str(self.panel_db))
        try:
            row = conn.execute(
                "SELECT status, last_sync_at, failure_reason FROM fleet_crawlers "
                "WHERE site_key='dramadog'").fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], "idle")
        self.assertIsNone(row[1])  # not synced
        self.assertIn("exit 3", row[2])

    def test_dry_run_writes_nothing_and_spawns_nothing(self):
        runner = self._fake_runner(0)
        result = fw.run_one("dramadog", "sync", 10, catalog_db=self.catalog_db,
                            panel_db=self.panel_db, base_dir="/opt/radd-stream/Fast_Fetch",
                            log_dir=self.log_dir, load_ceiling=9999,
                            max_wait_seconds=1, dry_run=True, runner=runner)
        self.assertTrue(result["dry_run"])
        self.assertEqual(runner.calls, [])
        conn = sqlite3.connect(str(self.catalog_db))
        try:
            count = conn.execute("SELECT COUNT(*) FROM admin_fleet_audit").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_load_gate_yields_when_the_box_is_busy(self):
        runner = self._fake_runner(0)
        result = fw.run_one("dramadog", "sync", 10, catalog_db=self.catalog_db,
                            panel_db=self.panel_db, base_dir="/opt/radd-stream/Fast_Fetch",
                            log_dir=self.log_dir, load_ceiling=0.0,
                            max_wait_seconds=0, runner=runner)
        self.assertEqual(result["status"], "yielded")
        self.assertEqual(runner.calls, [])

    def test_wait_for_quiet_machine_returns_true_when_quiet(self):
        self.assertTrue(fw.wait_for_quiet_machine(9999, max_wait_seconds=1))


class LockedCatalogTests(unittest.TestCase):
    """Nov 13 2026-11-13: the very first INSERT in `record_run_start`
    died with `database is locked` (default 5 s busy timeout, no retry)
    while the fast-probe sweep held the catalog's write lock. The run
    lost a day. These tests prove the hardening: a 30 s busy timeout on
    the catalog connection plus a bounded retry on the audit writes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.catalog_db = Path(self.tmp.name) / "catalog.db"
        self.panel_db = Path(self.tmp.name) / "admin_v2.db"
        self.log_dir = Path(self.tmp.name) / "logs"
        make_catalog_db(self.catalog_db)
        make_panel_db(self.panel_db, [("dramadog", None), ("rogmovies", None)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_catalog_connect_uses_30s_busy_timeout(self):
        conn = fw._catalog_connect(self.catalog_db)
        try:
            timeout_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(timeout_ms, 30000)

    def test_record_run_start_retries_a_locked_database(self):
        # Hold an exclusive lock on the catalog, release it after 0.3 s,
        # and call record_run_start on a connection with NO busy timeout
        # (timeout=0) so the first attempt really raises "database is
        # locked" instead of waiting it out — this proves the retry, not
        # just the timeout. Attempt 1 fails at once, the 0.5 s retry
        # delay lands after the release, attempt 2 succeeds.
        locker = sqlite3.connect(str(self.catalog_db), check_same_thread=False)
        locker.execute("BEGIN EXCLUSIVE")
        locker.execute(
            "INSERT INTO admin_fleet_audit (crawler_id, action, status, "
            "started_at, detail) VALUES ('locker','run','running',0,'')")
        release = threading.Timer(0.3, lambda: (locker.rollback(), locker.close()))
        release.start()
        try:
            conn = sqlite3.connect(str(self.catalog_db), timeout=0)
            try:
                started = time.monotonic()
                audit_id = fw.record_run_start(conn, "dramadog", "sync", 10)
                elapsed = time.monotonic() - started
            finally:
                conn.close()
        finally:
            release.cancel()
            try:
                locker.close()
            except sqlite3.Error:
                pass
        self.assertEqual(audit_id, 1)  # the locker's INSERT was rolled
        # back, so its rowid was never consumed — the retry's row is id 1
        self.assertGreaterEqual(elapsed, 0.4)  # waited out one retry delay
        conn = sqlite3.connect(str(self.catalog_db))
        try:
            row = conn.execute(
                "SELECT crawler_id, status FROM admin_fleet_audit WHERE id=1"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row, ("dramadog", "running"))

    def test_record_run_start_still_raises_when_the_lock_never_clears(self):
        # A lock held past all 3 attempts must still fail — the retry is
        # bounded, not infinite — and it must raise the lock error, not
        # swallow it.
        locker = sqlite3.connect(str(self.catalog_db), check_same_thread=False)
        locker.execute("BEGIN EXCLUSIVE")
        try:
            conn = sqlite3.connect(str(self.catalog_db), timeout=0)
            try:
                started = time.monotonic()
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    fw.record_run_start(conn, "dramadog", "sync", 10)
                elapsed = time.monotonic() - started
            finally:
                conn.close()
        finally:
            locker.rollback()
            locker.close()
        self.assertIn("locked", str(caught.exception).lower())
        self.assertGreaterEqual(elapsed, 1.4)  # 0.5 s + 1.0 s delays
        self.assertLess(elapsed, 10.0)

    def test_non_lock_error_raises_at_once_without_retry(self):
        # Only "database is locked" is retried; any other failure (here
        # a missing table) raises immediately, with no retry sleeps.
        missing = Path(self.tmp.name) / "empty.db"
        conn = sqlite3.connect(str(missing))
        try:
            started = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError) as caught:
                fw.record_run_start(conn, "dramadog", "sync", 10)
            elapsed = time.monotonic() - started
        finally:
            conn.close()
        self.assertIn("no such table", str(caught.exception))
        self.assertLess(elapsed, 0.4)

    def test_run_one_survives_a_brief_lock(self):
        # End to end: the sweep holds the catalog's write lock for ~0.4 s
        # while run_one starts. The 30 s busy timeout makes the first
        # INSERT wait it out, so the run completes instead of dying.
        def hold_lock():
            locker = sqlite3.connect(str(self.catalog_db))
            try:
                locker.execute("BEGIN EXCLUSIVE")
                locker.execute(
                    "INSERT INTO admin_fleet_audit (crawler_id, action, "
                    "status, started_at, detail) "
                    "VALUES ('locker','run','running',0,'')")
                time.sleep(0.4)
                locker.rollback()
            finally:
                locker.close()

        holder = threading.Thread(target=hold_lock)
        holder.start()
        time.sleep(0.05)  # let the holder take the lock first
        try:
            calls = []

            def runner(command, log_path):
                calls.append(command)
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_text("fake crawler output\n")
                return 0

            result = fw.run_one(
                "dramadog", "sync", 10, catalog_db=self.catalog_db,
                panel_db=self.panel_db, base_dir="/opt/radd-stream/Fast_Fetch",
                log_dir=self.log_dir, load_ceiling=9999,
                max_wait_seconds=1, runner=runner)
        finally:
            holder.join(timeout=10)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["audit_id"], 1)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
