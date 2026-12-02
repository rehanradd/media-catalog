"""Backup precondition (PNL-08): a live write needs a fresh verified
backup, and fails closed without one. Every check here runs against
TEMP files only; no test ever touches a live DB, and no test ever
creates a real backup — the guard only ever READS markers."""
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
from helpers import make_service, TEST_TOTP_KEY  # noqa: E402
from admin_v2.backup_guard import BackupGuard, FORMAT  # noqa: E402
from admin_v2.errors import ApiError  # noqa: E402
from admin_v2.live_stores import (  # noqa: E402
    LiveStores, ensure_live_remote_config_columns)
from admin_v2.services import Service  # noqa: E402
from admin_v2.server import AdminApp  # noqa: E402
from record_backup_verification import main as record_main  # noqa: E402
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
CREATE TABLE user_accounts (id INTEGER PRIMARY KEY, key_hash TEXT);
CREATE TABLE payment_transactions (id INTEGER PRIMARY KEY, account_id INTEGER,
  plan TEXT, amount_pkr INTEGER, method TEXT, tid TEXT,
  status TEXT, submitted_at INTEGER);
CREATE TABLE movie_requests (id INTEGER PRIMARY KEY, status TEXT);
"""


def _now():
    return datetime.now(timezone.utc)


def _marker(backup_path, source_path, store="catalog", age=None,
            integrity="ok", counts_exact=True, counts=None, fmt=FORMAT,
            verified_at=None, backup_bytes=None, backup_mtime=None):
    """A marker dict as the gate would record it."""
    if counts is None:
        if store == "catalog":
            counts = {"posts": 3, "releases": 2, "download_sources": 1,
                      "cat_links": 1, "page_count": 7}
        else:
            counts = {"user_accounts": 1, "payment_transactions": 0}
    if verified_at is None:
        verified_at = _now() - (age if age is not None else timedelta(hours=1))
    data = {
        "format": fmt,
        "store": store,
        "source_path": source_path,
        "backup_path": backup_path,
        "verified_at": verified_at.isoformat(),
        "verified_by": "test-gate",
        "integrity_check": integrity,
        "counts": counts,
        "counts_exact": counts_exact,
    }
    if backup_bytes is not None:
        data["backup_bytes"] = backup_bytes
    if backup_mtime is not None:
        data["backup_mtime"] = backup_mtime
    return data



# --- Block 4 (2026-12-02): backup verification display, sweep
# status/control, and background backup triggers. Merged here from
# test_block4_backup.py so CI (explicit per-file list in
# backend-ci.yml) runs these tests; production code unchanged.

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



class GuardBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adminv2-backup-guard-")
        self.marker_dir = os.path.join(self.tmp, "markers")
        os.makedirs(self.marker_dir)
        self.backup_path = os.path.join(self.tmp, "gate-backup-test.db")
        with open(self.backup_path, "wb") as fh:
            fh.write(b"fake-backup-bytes")
        self.source_path = os.path.join(self.tmp, "live.db")
        with open(self.source_path, "wb") as fh:
            fh.write(b"fake-live-db")
        self.guard = BackupGuard(marker_dir=self.marker_dir)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_marker(self, name="gate-backup-test.verified.json", **kw):
        kw.setdefault("backup_path", self.backup_path)
        kw.setdefault("source_path", self.source_path)
        data = _marker(**kw)
        path = os.path.join(self.marker_dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path, data

    def _backup_stat(self):
        st = os.stat(self.backup_path)
        return st.st_size, int(st.st_mtime)


class TestGuardRefusals(GuardBase):
    def test_no_marker_dir_configured_refuses(self):
        guard = BackupGuard(marker_dir=None)
        with self.assertRaises(ApiError) as ctx:
            guard.require("catalog", self.source_path)
        self.assertEqual(ctx.exception.code, "backup_required")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("RADD_BACKUP_MARKER_DIR", str(ctx.exception))

    def test_missing_marker_dir_refuses(self):
        guard = BackupGuard(marker_dir=os.path.join(self.tmp, "no-such-dir"))
        with self.assertRaises(ApiError) as ctx:
            guard.require("catalog", self.source_path)
        self.assertEqual(ctx.exception.code, "backup_required")
        self.assertIn("does not exist", str(ctx.exception))

    def test_empty_marker_dir_refuses(self):
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertEqual(ctx.exception.code, "backup_required")
        self.assertIn("no verified backup marker", str(ctx.exception))

    def test_stale_marker_refuses(self):
        self._write_marker(age=timedelta(hours=25))
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("past the", str(ctx.exception))

    def test_integrity_skipped_refuses(self):
        # The real 2026-11-22 gate manifest says integrity "skipped":
        # that is a backup that was never fully verified, and it must
        # not authorise a live write.
        self._write_marker(integrity="skipped")
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("integrity_check", str(ctx.exception))

    def test_counts_not_exact_refuses(self):
        self._write_marker(counts_exact=False)
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("not verified exact", str(ctx.exception))

    def test_missing_count_refuses(self):
        counts = {"posts": 3, "releases": 2, "download_sources": 1,
                  "cat_links": 1}  # no page_count
        self._write_marker(counts=counts)
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("page_count", str(ctx.exception))

    def test_wrong_store_marker_refuses(self):
        self._write_marker(store="ledger")
        with self.assertRaises(ApiError):
            self.guard.require("catalog", self.source_path)
        # ...but the same marker authorises the ledger it covers.
        self.guard.require("ledger", self.source_path)

    def test_source_path_mismatch_refuses(self):
        self._write_marker(source_path="/some/other/catalog.db")
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("backs up", str(ctx.exception))

    def test_backup_file_gone_refuses(self):
        size, mtime = self._backup_stat()
        self._write_marker(backup_bytes=size, backup_mtime=mtime)
        os.unlink(self.backup_path)
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("backup file is gone", str(ctx.exception))

    def test_backup_size_changed_refuses(self):
        size, mtime = self._backup_stat()
        self._write_marker(backup_bytes=size, backup_mtime=mtime)
        with open(self.backup_path, "ab") as fh:
            fh.write(b"more")
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("changed size", str(ctx.exception))

    def test_malformed_marker_refuses_not_crashes(self):
        with open(os.path.join(self.marker_dir, "bad.verified.json"),
                  "w", encoding="utf-8") as fh:
            fh.write("{not json")
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        # Fail closed, and the report says the file could not be read.
        self.assertIn("could not be read", str(ctx.exception))

    def test_future_verified_at_refuses(self):
        self._write_marker(verified_at=_now() + timedelta(hours=1))
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("in the future", str(ctx.exception))

    def test_unknown_format_refuses(self):
        self._write_marker(fmt="radd-backup-verification/2")
        with self.assertRaises(ApiError) as ctx:
            self.guard.require("catalog", self.source_path)
        self.assertIn("format", str(ctx.exception))

    def test_non_marker_files_ignored(self):
        with open(os.path.join(self.marker_dir, "notes.txt"),
                  "w", encoding="utf-8") as fh:
            fh.write("not a marker")
        with self.assertRaises(ApiError):
            self.guard.require("catalog", self.source_path)

    def test_status_never_raises(self):
        st = self.guard.status("catalog", self.source_path)
        self.assertFalse(st["ok"])
        self.assertIsNone(st["marker"])
        st = self.guard.status("nonsense-store", self.source_path)
        self.assertFalse(st["ok"])


class TestGuardAllows(GuardBase):
    def test_fresh_marker_allows_and_reports(self):
        size, mtime = self._backup_stat()
        path, _ = self._write_marker(backup_bytes=size, backup_mtime=mtime,
                                     age=timedelta(hours=1))
        result = self.guard.require("catalog", self.source_path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["marker"], path)
        self.assertLess(result["age_s"], 3600 * 2)

    def test_marker_at_age_boundary(self):
        # 23h old passes a 24h window; 25h old does not.
        self._write_marker(age=timedelta(hours=23))
        self.guard.require("catalog", self.source_path)

    def test_max_age_env_override(self):
        guard = BackupGuard.from_env(
            {"RADD_BACKUP_MARKER_DIR": self.marker_dir,
             "RADD_BACKUP_MAX_AGE_S": "60"})
        self._write_marker(age=timedelta(minutes=2))
        with self.assertRaises(ApiError):
            guard.require("catalog", self.source_path)
        self._write_marker(age=timedelta(seconds=10),
                           name="fresh.verified.json")
        guard.require("catalog", self.source_path)

    def test_max_age_unreadable_falls_back_to_default(self):
        guard = BackupGuard.from_env(
            {"RADD_BACKUP_MARKER_DIR": self.marker_dir,
             "RADD_BACKUP_MAX_AGE_S": "not-a-number"})
        self.assertEqual(guard.max_age_s, 24 * 3600)

    def test_guard_never_writes_anything(self):
        size, mtime = self._backup_stat()
        self._write_marker(backup_bytes=size, backup_mtime=mtime)
        before = sorted(os.listdir(self.marker_dir))
        backup_before = self._backup_stat()
        self.guard.require("catalog", self.source_path)
        with self.assertRaises(ApiError):
            BackupGuard(marker_dir=os.path.join(self.tmp, "empty")).require(
                "catalog", self.source_path)
        self.assertEqual(sorted(os.listdir(self.marker_dir)), before)
        self.assertEqual(self._backup_stat(), backup_before)

    def test_newest_marker_wins(self):
        self._write_marker(age=timedelta(hours=25),
                           name="old.verified.json")
        self._write_marker(age=timedelta(minutes=5),
                           name="new.verified.json")
        result = self.guard.require("catalog", self.source_path)
        self.assertTrue(result["ok"])
        self.assertTrue(result["marker"].endswith("new.verified.json"))


class TestRecorder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adminv2-backup-record-")
        self.marker_dir = os.path.join(self.tmp, "markers")
        os.makedirs(self.marker_dir)
        self.source_path = os.path.join(self.tmp, "live.db")
        conn = sqlite3.connect(self.source_path)
        conn.executescript(CATALOG_DDL)
        conn.execute("INSERT INTO app_remote_config (id) VALUES (1)")
        conn.commit()
        conn.close()
        self.backup_path = os.path.join(self.tmp, "gate-backup-test.db")
        conn = sqlite3.connect(self.backup_path)
        conn.executescript(CATALOG_DDL)
        conn.execute("INSERT INTO app_remote_config (id) VALUES (1)")
        conn.execute("INSERT INTO posts (id, title) VALUES (1, 'a')")
        conn.execute("INSERT INTO posts (id, title) VALUES (2, 'b')")
        conn.execute("INSERT INTO posts (id, title) VALUES (3, 'c')")
        conn.execute("INSERT INTO releases (id, post_id) VALUES (1, 1)")
        conn.execute("INSERT INTO releases (id, post_id) VALUES (2, 2)")
        conn.execute("INSERT INTO download_sources (id, release_id) "
                     "VALUES (1, 1)")
        conn.execute("INSERT INTO cat_links (id, state) VALUES (1, 'active')")
        conn.commit()
        conn.close()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _args(self, **overrides):
        args = ["--backup", self.backup_path, "--store", "catalog",
                "--source", self.source_path, "--integrity", "ok",
                "--counts-exact", "--marker-dir", self.marker_dir]
        for key, value in overrides.items():
            args += ["--" + key.replace("_", "-"), value]
        return args

    def test_recorder_writes_marker_the_guard_accepts(self):
        self.assertEqual(record_main(self._args()), 0)
        marker = os.path.join(self.marker_dir,
                              "gate-backup-test.verified.json")
        self.assertTrue(os.path.isfile(marker))
        with open(marker, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["format"], FORMAT)
        self.assertEqual(data["store"], "catalog")
        self.assertEqual(data["integrity_check"], "ok")
        self.assertTrue(data["counts_exact"])
        # Counts were read out of the backup file itself.
        self.assertEqual(data["counts"]["posts"], 3)
        self.assertEqual(data["counts"]["releases"], 2)
        self.assertEqual(data["counts"]["download_sources"], 1)
        self.assertEqual(data["counts"]["cat_links"], 1)
        self.assertGreater(data["counts"]["page_count"], 0)
        guard = BackupGuard(marker_dir=self.marker_dir)
        result = guard.require("catalog", self.source_path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["marker"], marker)

    def test_recorder_refuses_integrity_not_ok(self):
        self.assertEqual(record_main(self._args(integrity="skipped")), 2)
        self.assertEqual(os.listdir(self.marker_dir), [])

    def test_recorder_refuses_without_counts_exact(self):
        args = ["--backup", self.backup_path, "--store", "catalog",
                "--source", self.source_path, "--integrity", "ok",
                "--marker-dir", self.marker_dir]
        self.assertEqual(record_main(args), 2)
        self.assertEqual(os.listdir(self.marker_dir), [])

    def test_recorder_refuses_missing_backup(self):
        args = self._args()
        args[args.index("--backup") + 1] = os.path.join(self.tmp, "gone.db")
        self.assertEqual(record_main(args), 2)

    def test_recorder_refuses_missing_source(self):
        args = self._args()
        args[args.index("--source") + 1] = os.path.join(self.tmp, "gone.db")
        self.assertEqual(record_main(args), 2)

    def test_recorder_refuses_non_catalog_backup(self):
        empty = os.path.join(self.tmp, "empty.db")
        conn = sqlite3.connect(empty)
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()
        args = self._args()
        args[args.index("--backup") + 1] = empty
        self.assertEqual(record_main(args), 2)

    def test_recorder_never_touches_live_or_backup(self):
        before_backup = os.stat(self.backup_path)
        before_source = os.stat(self.source_path)
        self.assertEqual(record_main(self._args()), 0)
        after_backup = os.stat(self.backup_path)
        after_source = os.stat(self.source_path)
        self.assertEqual((before_backup.st_size, int(before_backup.st_mtime)),
                         (after_backup.st_size, int(after_backup.st_mtime)))
        self.assertEqual((before_source.st_size, int(before_source.st_mtime)),
                         (after_source.st_size, int(after_source.st_mtime)))

    def test_recorder_ledger(self):
        ledger_source = os.path.join(self.tmp, "ledger-live.db")
        ledger_backup = os.path.join(self.tmp, "ledger-backup.db")
        for path in (ledger_source, ledger_backup):
            conn = sqlite3.connect(path)
            conn.executescript(LEDGER_DDL)
            conn.execute("INSERT INTO user_accounts (id, key_hash) "
                         "VALUES (1, 'abc')")
            conn.commit()
            conn.close()
        args = ["--backup", ledger_backup, "--store", "ledger",
                "--source", ledger_source, "--integrity", "ok",
                "--counts-exact", "--marker-dir", self.marker_dir]
        self.assertEqual(record_main(args), 0)
        guard = BackupGuard(marker_dir=self.marker_dir)
        guard.require("ledger", ledger_source)
        with self.assertRaises(ApiError):
            guard.require("catalog", ledger_source)


class LiveWriteBase(unittest.TestCase):
    """A temp catalog copy + a guard pointed at a temp marker dir."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adminv2-backup-live-")
        self.marker_dir = os.path.join(self.tmp, "markers")
        os.makedirs(self.marker_dir)
        self.catalog_path = os.path.join(self.tmp, "catalog.db")
        conn = sqlite3.connect(self.catalog_path)
        conn.executescript(CATALOG_DDL)
        conn.execute("INSERT INTO app_remote_config (id) VALUES (1)")
        conn.execute("INSERT INTO posts (id, title) VALUES (1, 'a')")
        conn.execute("INSERT INTO releases (id, post_id) VALUES (1, 1)")
        conn.execute("INSERT INTO download_sources (id, release_id) "
                     "VALUES (1, 1)")
        conn.execute("INSERT INTO cat_links (id, state) VALUES (1, 'active')")
        conn.commit()
        conn.close()
        self.guard = BackupGuard(marker_dir=self.marker_dir)
        self.live = LiveStores(catalog_path=self.catalog_path,
                               backup_guard=self.guard)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record_marker(self):
        args = ["--backup", self.catalog_path, "--store", "catalog",
                "--source", self.catalog_path, "--integrity", "ok",
                "--counts-exact", "--marker-dir", self.marker_dir]
        self.assertEqual(record_main(args), 0)

    def _catalog_row(self):
        conn = sqlite3.connect(self.catalog_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM app_remote_config WHERE id=1").fetchone()
        conn.close()
        return dict(row)


class TestLiveWritesGuarded(LiveWriteBase):
    def test_save_remote_config_refused_without_marker(self):
        with self.assertRaises(ApiError) as ctx:
            self.live.save_remote_config({"vip_monthly_pkr": 201})
        self.assertEqual(ctx.exception.code, "backup_required")
        self.assertEqual(ctx.exception.status, 409)
        # The write never happened.
        self.assertEqual(self._catalog_row()["vip_monthly_pkr"], 200)

    def test_save_remote_config_allowed_with_fresh_marker(self):
        self._record_marker()
        self.live.save_remote_config({"vip_monthly_pkr": 201})
        self.assertEqual(self._catalog_row()["vip_monthly_pkr"], 201)

    def test_reads_are_never_gated(self):
        # An operator must still SEE the catalog when no backup exists:
        # reads go through _ro, which the guard never touches.
        counts = self.live.catalog_counts()
        self.assertEqual(counts["posts"], 1)

    def test_ledger_write_refused_without_marker(self):
        ledger_path = os.path.join(self.tmp, "ledger.db")
        conn = sqlite3.connect(ledger_path)
        conn.executescript(LEDGER_DDL)
        conn.commit()
        conn.close()
        ledger_live = LiveStores(ledger_path=ledger_path,
                                 backup_guard=self.guard)
        with self.assertRaises(ApiError) as ctx:
            ledger_live._rw(ledger_path, "ledger")
        self.assertEqual(ctx.exception.code, "backup_required")

    def test_guard_none_instance_is_unguarded(self):
        # Fixture/test instances (backup_guard=None) behave exactly as
        # before: no marker needed. Only live instances are guarded.
        unguarded = LiveStores(catalog_path=self.catalog_path)
        unguarded.save_remote_config({"vip_monthly_pkr": 202})
        self.assertEqual(self._catalog_row()["vip_monthly_pkr"], 202)


class TestServiceGuarded(LiveWriteBase):
    def setUp(self):
        super().setUp()
        self._old_env = dict(os.environ)
        os.environ["RADD_BACKUP_MARKER_DIR"] = self.marker_dir
        self.addCleanup(self._restore_env)
        self.svc, self.owner, _aud = make_service()
        # Wire the temp catalog in as the live store, with the guard
        # built from the environment exactly as run.py does.
        self.svc.live = LiveStores(
            catalog_path=self.catalog_path,
            backup_guard=BackupGuard.from_env())
        # D7: the startup migration runs at Service construction when
        # a live catalog is wired — this suite wires it after
        # construction (make_service builds panel-only), so run the
        # migration explicitly, exactly as construction would have.
        # Without it the minimal CATALOG_DDL lacks the staged columns
        # and the publish raises schema_drift.
        ensure_live_remote_config_columns(self.catalog_path)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def test_put_monetization_refused_without_marker(self):
        with self.assertRaises(ApiError) as ctx:
            self.svc.put_monetization(self.owner, {"vip_monthly_pkr": 201})
        self.assertEqual(ctx.exception.code, "backup_required")
        # The live row is untouched; the panel draft stays staged so
        # the operator can record a backup and press Publish again
        # without re-entering the values.
        self.assertEqual(self._catalog_row()["vip_monthly_pkr"], 200)
        row = self.svc._config_row()
        self.assertEqual(row["vip_monthly_pkr"], 201)

    def test_put_monetization_allowed_with_fresh_marker(self):
        self._record_marker()
        out = self.svc.put_monetization(self.owner, {"vip_monthly_pkr": 201})
        self.assertEqual(out["publish_status"], "ok")
        self.assertEqual(self._catalog_row()["vip_monthly_pkr"], 201)

    def test_backup_status_reports(self):
        status = self.svc.backup_status()
        self.assertIn("catalog", status)
        self.assertFalse(status["catalog"]["ok"])
        self._record_marker()
        status = self.svc.backup_status()
        self.assertTrue(status["catalog"]["ok"])
        self.assertIsNotNone(status["catalog"]["marker"])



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
