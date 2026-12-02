"""Block 4: backup verification display, sweep status/control, and
background backup triggers. Every test runs against TEMP files and
TEMP databases only; no test touches a live DB, spawns a real sweep,
or writes a real marker by hand (markers come from the record tool
or from a stale-marker dict, exactly like the gate would leave).
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))
from helpers import TEST_TOTP_KEY, make_service  # noqa: E402
from admin_v2.backup_guard import BackupGuard, FORMAT  # noqa: E402
from admin_v2.errors import ApiError  # noqa: E402
from admin_v2.live_stores import LiveStores  # noqa: E402
from admin_v2.services import Service  # noqa: E402
from admin_v2.server import AdminApp  # noqa: E402
import record_backup_verification as recorder  # noqa: E402

CATALOG_DDL = """
CREATE TABLE app_remote_config (id INTEGER PRIMARY KEY CHECK (id = 1),
  vip_monthly_pkr INTEGER NOT NULL DEFAULT 200,
  vip_yearly_pkr INTEGER NOT NULL DEFAULT 1500,
  maintenance_mode INTEGER NOT NULL DEFAULT 0,
  feature_quality_gate INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0);
CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT,
  is_18_plus INTEGER NOT NULL DEFAULT 0);
CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER);
CREATE TABLE download_sources (id INTEGER PRIMARY KEY, release_id INTEGER,
  status TEXT NOT NULL DEFAULT 'active', is_resumable INTEGER NOT NULL DEFAULT 0);
CREATE TABLE cat_links (id INTEGER PRIMARY KEY, state TEXT);
"""

LEDGER_DDL = """
CREATE TABLE user_accounts (id INTEGER PRIMARY KEY, key_hash TEXT,
  vip_until REAL DEFAULT 0);
CREATE TABLE payment_transactions (id INTEGER PRIMARY KEY, account_id INTEGER,
  plan TEXT, amount_pkr INTEGER, method TEXT, tid TEXT,
  status TEXT, submitted_at INTEGER);
CREATE TABLE movie_requests (id INTEGER PRIMARY KEY, status TEXT);
"""


def _make_db(path, ddl, rows=()):
    conn = sqlite3.connect(path)
    try:
        conn.executescript(ddl)
        for sql, params in rows:
            conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _stale_marker(backup_path, source_path, store, days=2):
    """A marker dict as the gate would record it, verified days ago
    (no backup_bytes/mtime, so no file-size check applies)."""
    counts = ({"posts": 3, "releases": 2, "download_sources": 1,
               "cat_links": 1, "page_count": 7} if store == "catalog"
              else {"user_accounts": 1, "payment_transactions": 0})
    return {
        "format": FORMAT, "store": store, "source_path": source_path,
        "backup_path": backup_path,
        "verified_at": (datetime.now(timezone.utc)
                        - timedelta(days=days)).isoformat(),
        "verified_by": "test-gate", "integrity_check": "ok",
        "counts": counts, "counts_exact": True,
    }


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _login(app):
    status, _ctype, payload, cookie, _loc = app.handle(
        "POST", "/admin/login", {},
        {"Content-Type": "application/json"},
        json.dumps({"username": "owner",
                    "password": "correct horse battery staple"}).encode())
    assert status == 200, payload.decode()
    data = json.loads(payload.decode())
    return cookie.split(";")[0], data["data"]["csrf_token"]


class LiveBase(unittest.TestCase):
    """A live-wired service over TEMP DBs, with a marker dir.

    The catalog template is built (and startup-migrated) once per
    class and copied per test: Service construction runs
    ensure_live_remote_config_columns, ~40 ALTERs at ~70ms each on
    this box, so building the catalog fresh per test would cost
    ~3s per test for nothing.
    """
    _tmpl_dir = None
    _tmpl_catalog = None
    _tmpl_ledger = None

    @classmethod
    def setUpClass(cls):
        from admin_v2.live_stores import ensure_live_remote_config_columns
        cls._tmpl_dir = tempfile.mkdtemp(
            prefix="block4-tmpl-",
            dir=os.path.dirname(os.path.abspath(__file__)))
        cls._tmpl_catalog = os.path.join(cls._tmpl_dir, "tmpl-catalog.db")
        _make_db(cls._tmpl_catalog, CATALOG_DDL, [
            ("INSERT INTO posts (id, title) VALUES (?, ?)", (1, "Mock One")),
            ("INSERT INTO posts (id, title) VALUES (?, ?)", (2, "Mock Two")),
            ("INSERT INTO posts (id, title) VALUES (?, ?)", (3, "Mock Three")),
            ("INSERT INTO releases (id, post_id) VALUES (?, ?)", (1, 1)),
            ("INSERT INTO releases (id, post_id) VALUES (?, ?)", (2, 2)),
            ("INSERT INTO download_sources (id, release_id) VALUES (?, ?)", (1, 1)),
            ("INSERT INTO cat_links (id, state) VALUES (?, ?)", (1, "active")),
        ])
        ensure_live_remote_config_columns(cls._tmpl_catalog)
        cls._tmpl_ledger = os.path.join(cls._tmpl_dir, "tmpl-ledger.db")
        _make_db(cls._tmpl_ledger, LEDGER_DDL, [
            ("INSERT INTO user_accounts (id, key_hash) VALUES (?, ?)", (1, "x")),
        ])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmpl_dir, ignore_errors=True)

    def setUp(self):
        # The gate-backup end-to-end test needs ~2 GB of headroom on
        # the marker dir's filesystem; /tmp here is a 512M tmpfs, so
        # the temp tree lives next to this test file (big disk) and
        # tearDown removes it.
        self.tmp = tempfile.mkdtemp(
            prefix="block4-test-",
            dir=os.path.dirname(os.path.abspath(__file__)))
        self.marker_dir = os.path.join(self.tmp, "markers")
        os.makedirs(self.marker_dir)
        self.catalog_src = os.path.join(self.tmp, "live-catalog.db")
        shutil.copyfile(self._tmpl_catalog, self.catalog_src)
        self.ledger_src = os.path.join(self.tmp, "live-ledger.db")
        shutil.copyfile(self._tmpl_ledger, self.ledger_src)
        self.guard = BackupGuard(marker_dir=self.marker_dir)
        self.live = LiveStores(
            catalog_path=self.catalog_src, ledger_path=self.ledger_src,
            backup_guard=self.guard,
            sweep_log_path=os.path.join(self.tmp, "sweep.log"),
            sweep_stop_path=os.path.join(self.tmp, "sweep.stop"),
            sweep_runner=self._fake_sweep)
        self.sweep_state = {"service": "inactive", "probe": "",
                            "merge": ""}
        self.sweep_commands = []
        self.admin_dir = os.path.join(self.tmp, "admin")
        self.svc = Service(self.admin_dir, totp_key=TEST_TOTP_KEY,
                           live=self.live)
        self.owner_id = self.svc.create_owner(
            "owner", "correct horse battery staple")
        self.owner = {"id": self.owner_id, "username": "owner",
                      "role": "owner"}
        self.auditor = {"id": 999, "username": "auditor",
                        "role": "auditor"}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_sweep(self, cmd):
        """Deterministic systemctl/pgrep stand-in, driven by
        self.sweep_state. Records start commands."""
        self.sweep_commands.append(list(cmd))
        if cmd[:2] == ["systemctl", "is-active"]:
            return 0, self.sweep_state["service"]
        if cmd[:2] == ["pgrep", "-f"] and cmd[2] == "fast_probe.py":
            return (0, self.sweep_state["probe"]) if self.sweep_state["probe"] else (1, "")
        if cmd[:2] == ["pgrep", "-f"] and cmd[2] == "merge_fleet.py":
            return (0, self.sweep_state["merge"]) if self.sweep_state["merge"] else (1, "")
        if cmd[:3] == ["sudo", "-n", "systemctl"]:
            return 0, ""
        return 1, ""

    def _record_fresh(self, store="catalog"):
        """A real backup file + a fresh marker via the record tool."""
        src = self.catalog_src if store == "catalog" else self.ledger_src
        backup = os.path.join(self.marker_dir,
                              "gate-backup-test-%s.db" % store)
        shutil.copyfile(src, backup)
        path, _marker = recorder.record(backup, store, src, "ok", True,
                                        "test", marker_dir=self.marker_dir)
        return backup, path

    def _poll_job(self, job_id, timeout_s=30):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            job = self.svc._read_backup_job(job_id)
            if job is not None and job.get("status") in ("done", "failed"):
                return job
            time.sleep(0.2)
        return self.svc._read_backup_job(job_id)


class TestBackupVerificationStatus(LiveBase):
    def test_fixture_service_reports_not_available(self):
        svc, owner, _aud = make_service()
        res = svc.backup_verification_status(owner)
        self.assertFalse(res["available"])
        self.assertEqual(res["stores"], [])

    def test_fresh_marker_is_verified_with_counts(self):
        self._record_fresh("catalog")
        self._record_fresh("ledger")
        res = self.svc.backup_verification_status(self.owner)
        self.assertTrue(res["available"])
        by_store = {s["store"]: s for s in res["stores"]}
        cat = by_store["catalog"]
        self.assertEqual(cat["state"], "fresh")
        self.assertTrue(cat["ok"])
        self.assertEqual(cat["backup"], "gate-backup-test-catalog.db")
        self.assertEqual(cat["counts"]["posts"], 3)
        self.assertGreaterEqual(cat["counts"]["page_count"], 1)
        self.assertIsNotNone(cat["verified_at_ts"])
        self.assertLess(cat["age_s"], 3600)
        led = by_store["ledger"]
        self.assertEqual(led["state"], "fresh")
        self.assertEqual(led["counts"]["user_accounts"], 1)

    def test_stale_marker_is_stale_not_missing(self):
        backup = os.path.join(self.marker_dir, "gate-backup-old.db")
        shutil.copyfile(self.catalog_src, backup)
        _write_json(
            os.path.join(self.marker_dir, "gate-backup-old.verified.json"),
            _stale_marker(backup, self.catalog_src, "catalog", days=2))
        res = self.svc.backup_verification_status(self.owner)
        cat = {s["store"]: s for s in res["stores"]}["catalog"]
        self.assertEqual(cat["state"], "stale")
        self.assertFalse(cat["ok"])
        self.assertEqual(cat["age_words"], "2.0d")
        self.assertIn("past the", cat["reason"])

    def test_no_marker_is_missing(self):
        res = self.svc.backup_verification_status(self.owner)
        by_store = {s["store"]: s for s in res["stores"]}
        self.assertEqual(by_store["catalog"]["state"], "missing")
        self.assertEqual(by_store["ledger"]["state"], "missing")
        self.assertIsNone(by_store["catalog"]["backup"])

    def test_invalid_marker_is_invalid_not_stale(self):
        backup = os.path.join(self.marker_dir, "gate-backup-bad.db")
        shutil.copyfile(self.catalog_src, backup)
        data = _stale_marker(backup, self.catalog_src, "catalog", days=0)
        data["integrity_check"] = "skipped"
        _write_json(
            os.path.join(self.marker_dir, "gate-backup-bad.verified.json"),
            data)
        res = self.svc.backup_verification_status(self.owner)
        cat = {s["store"]: s for s in res["stores"]}["catalog"]
        self.assertEqual(cat["state"], "invalid")
        self.assertFalse(cat["ok"])

    def test_auditor_can_read_but_not_trigger(self):
        with self.assertRaises(ApiError) as ctx:
            self.svc.trigger_integrity_check(
                self.auditor, {"store": "catalog", "confirm": True})
        self.assertEqual(ctx.exception.code, "forbidden")


class TestSweepStatus(LiveBase):
    def test_running_sweep_reports_both_signals(self):
        self.sweep_state.update(service="active", probe="2921921\n")
        log = os.path.join(self.tmp, "sweep.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("\n".join("batch %d probed=10" % i for i in range(5)))
            fh.write("\n")
        res = self.svc.sweep_status(self.owner)
        self.assertTrue(res["available"])
        self.assertTrue(res["running"])
        self.assertEqual(res["service_state"], "active")
        self.assertTrue(res["probe_running"])
        self.assertFalse(res["stop_file"])
        self.assertFalse(res["merge_running"])
        self.assertEqual(len(res["log_tail"]), 3)
        self.assertIn("batch 4", res["log_tail"][-1])
        self.assertIsNotNone(res["log_mtime"])

    def test_stopped_sweep_with_stop_file(self):
        self.sweep_state.update(service="inactive", probe="")
        open(os.path.join(self.tmp, "sweep.stop"), "w").close()
        res = self.svc.sweep_status(self.owner)
        self.assertTrue(res["available"])
        self.assertFalse(res["running"])
        self.assertTrue(res["stop_file"])
        self.assertIn("stopped", res["detail"])

    def test_no_trace_means_not_available(self):
        self.sweep_state.update(service="")
        self.live.sweep_runner = lambda cmd: (127, "")
        res = self.svc.sweep_status(self.owner)
        self.assertFalse(res["available"])
        self.assertFalse(res["running"])

    def test_fixture_service_sweep_not_available(self):
        svc, owner, _aud = make_service()
        res = svc.sweep_status(owner)
        self.assertFalse(res["available"])

    def test_stop_touches_the_stop_file(self):
        self.sweep_state.update(service="active", probe="1\n")
        res = self.svc.sweep_stop(self.owner, {"confirm": True})
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "sweep.stop")))
        self.assertIn("Stop requested", res["note"])
        row = self.svc.admin.execute(
            "SELECT * FROM admin_audit_log WHERE action='sweep.stop'").fetchone()
        self.assertIsNotNone(row)

    def test_stop_needs_confirm(self):
        with self.assertRaises(ApiError):
            self.svc.sweep_stop(self.owner, {})
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sweep.stop")))

    def test_start_removes_stop_file_and_starts_unit(self):
        open(os.path.join(self.tmp, "sweep.stop"), "w").close()
        res = self.svc.sweep_start(self.owner, {"confirm": True})
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sweep.stop")))
        self.assertIn(["sudo", "-n", "systemctl", "start",
                       "radd-sweep.service"], self.sweep_commands)
        self.assertIn("Start requested", res["note"])

    def test_start_failure_is_a_plain_refusal(self):
        self.live.sweep_runner = lambda cmd: (1, "Failed to start unit")
        with self.assertRaises(ApiError) as ctx:
            self.svc.sweep_start(self.owner, {"confirm": True})
        self.assertIn("Cannot start", str(ctx.exception))


class TestBackupTriggers(LiveBase):
    def test_integrity_check_runs_in_background_and_passes(self):
        backup, _path = self._record_fresh("catalog")
        res = self.svc.trigger_integrity_check(
            self.owner, {"store": "catalog", "confirm": True})
        self.assertEqual(res["status"], "queued")
        job = self._poll_job(res["job_id"])
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["result"]["integrity"], "ok")
        self.assertEqual(job["result"]["counts"]["posts"], 3)
        log_path = os.path.join(self.svc._backup_jobs_dir(),
                                res["job_id"] + ".log")
        self.assertTrue(os.path.exists(log_path))
        # No new marker: an integrity pass alone never re-records.
        self.assertEqual(
            len([n for n in os.listdir(self.marker_dir)
                 if n.endswith(".verified.json")]), 1)

    def test_integrity_check_refuses_without_a_recorded_backup(self):
        with self.assertRaises(ApiError) as ctx:
            self.svc.trigger_integrity_check(
                self.owner, {"store": "catalog", "confirm": True})
        self.assertIn("No verified backup", str(ctx.exception))

    def test_triggers_need_confirm(self):
        self._record_fresh("catalog")
        with self.assertRaises(ApiError):
            self.svc.trigger_integrity_check(self.owner, {"store": "catalog"})
        with self.assertRaises(ApiError):
            self.svc.trigger_gate_backup(self.owner, {"store": "catalog"})

    def test_gate_backup_verifies_and_records_a_marker(self):
        res = self.svc.trigger_gate_backup(
            self.owner, {"store": "catalog", "confirm": True})
        self.assertEqual(res["status"], "queued")
        job = self._poll_job(res["job_id"])
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["result"]["integrity"], "ok")
        self.assertEqual(job["result"]["counts"]["posts"], 3)
        markers = [n for n in os.listdir(self.marker_dir)
                   if n.endswith(".verified.json")]
        self.assertEqual(len(markers), 1)
        self.assertTrue(markers[0].startswith("gate-backup-"))
        self.assertTrue(markers[0].endswith("-panel-catalog.verified.json"))
        # The new marker authorises writes: the guard reports fresh.
        st = self.guard.status("catalog", self.catalog_src)
        self.assertTrue(st["ok"])
        self.assertEqual(st["state"], "fresh")

    def test_gate_backup_refuses_while_sweep_runs(self):
        self.sweep_state.update(service="active", probe="2921921\n")
        with self.assertRaises(ApiError) as ctx:
            self.svc.trigger_gate_backup(
                self.owner, {"store": "catalog", "confirm": True})
        self.assertEqual(ctx.exception.code, "conflict")
        self.assertIn("sweep is running", str(ctx.exception))

    def test_gate_backup_refuses_while_merge_runs(self):
        self.sweep_state.update(service="inactive", merge="1234\n")
        with self.assertRaises(ApiError) as ctx:
            self.svc.trigger_gate_backup(
                self.owner, {"store": "catalog", "confirm": True})
        self.assertIn("merge is running", str(ctx.exception))

    def test_stale_running_job_is_marked_failed_not_blocking(self):
        job_id = "gate-backup-catalog-20000101-000000-1"
        path, _log = self.svc._backup_job_paths(job_id)
        os.makedirs(self.svc._backup_jobs_dir(), exist_ok=True)
        _write_json(path, {"job_id": job_id, "kind": "gate-backup",
                           "store": "catalog", "status": "running",
                           "created_ts": int(time.time()) - 7 * 3600,
                           "detail": "old"})
        self.assertIsNone(self.svc._running_backup_job(
            kind="gate-backup", store="catalog"))
        after = self.svc._read_backup_job(job_id)
        self.assertEqual(after["status"], "failed")
        self.assertIn("panel restarted", after["detail"])

    def test_list_backup_jobs_returns_newest_first(self):
        self._record_fresh("catalog")
        res = self.svc.trigger_integrity_check(
            self.owner, {"store": "catalog", "confirm": True})
        self._poll_job(res["job_id"])
        jobs = self.svc.list_backup_jobs(self.owner)["jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["job_id"], res["job_id"])


class TestPages(LiveBase):
    def setUp(self):
        super().setUp()
        self.app = AdminApp(self.svc)
        self.cookie, self.csrf = _login(self.app)

    def _get(self, path):
        return self.app.handle("GET", path, {},
                               {"Cookie": self.cookie}, b"")

    def _post_form(self, path, fields):
        fields = dict(fields)
        fields.setdefault("csrf_token", self.csrf)
        fields.setdefault("_next", "/admin/fleet")
        body = urllib.parse.urlencode(fields).encode()
        return self.app.handle(
            "POST", path, {},
            {"Cookie": self.cookie,
             "Content-Type": "application/x-www-form-urlencoded"}, body)

    def test_dashboard_shows_backup_card_fixture_note(self):
        svc, owner, _aud = make_service()
        app = AdminApp(svc)
        cookie, _csrf = _login(app)
        status, _ct, payload, _ck, _loc = app.handle(
            "GET", "/admin", {}, {"Cookie": cookie}, b"")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("Backup verification", html)
        self.assertIn("No live store is wired here", html)

    def test_dashboard_shows_stale_badge_for_live_store(self):
        backup = os.path.join(self.marker_dir, "gate-backup-old.db")
        shutil.copyfile(self.catalog_src, backup)
        _write_json(
            os.path.join(self.marker_dir, "gate-backup-old.verified.json"),
            _stale_marker(backup, self.catalog_src, "catalog", days=2))
        status, _ct, payload, _ck, _loc = self._get("/admin")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("Backup verification", html)
        self.assertIn("Stale", html)
        self.assertIn("gate-backup-old.db", html)
        self.assertIn("Take a gate backup", html)

    def test_fleet_shows_sweep_card_and_controls(self):
        self.sweep_state.update(service="active", probe="2921921\n")
        log = os.path.join(self.tmp, "sweep.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("2026-12-02T07:00:00Z batch probed=10\n")
        status, _ct, payload, _ck, _loc = self._get("/admin/fleet")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("Sweep", html)
        self.assertIn("radd-sweep.service", html)
        self.assertIn("Stop sweep", html)
        self.assertIn("Start sweep", html)
        self.assertIn("batch probed=10", html)
        self.assertIn("Idle is normal", html)

    def test_fleet_form_error_redirects_with_reason(self):
        status, _ct, _pl, _ck, loc = self._post_form(
            "/admin/api/v2/sweep/stop", {})
        self.assertEqual(status, 303)
        self.assertIn("error=", loc)

    def test_sweep_stop_form_redirects_to_fleet(self):
        self.sweep_state.update(service="active", probe="1\n")
        status, _ct, _pl, _ck, loc = self._post_form(
            "/admin/api/v2/sweep/stop", {"confirm": "1"})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/admin/fleet")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "sweep.stop")))

    def test_integrity_trigger_form_redirects_to_dashboard(self):
        self._record_fresh("catalog")
        status, _ct, _pl, _ck, loc = self._post_form(
            "/admin/api/v2/backup/integrity-check",
            {"store": "catalog", "confirm": "1", "_next": "/admin"})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/admin")


if __name__ == "__main__":
    unittest.main()
