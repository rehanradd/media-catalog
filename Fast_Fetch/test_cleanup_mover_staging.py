#!/usr/bin/env python3
"""Tests for cleanup_mover_staging.py — the mover staging rotation.

Stdlib only, temp dirs only, no network, no live DB. Every test builds its
own fake data dir with empty ``launch-v3.autogrow-*.db`` files and explicit
mtimes, so the keep/delete decisions are fully deterministic.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cleanup_mover_staging as cms


def _touch(path: Path, mtime: float, content: bytes = b"") -> Path:
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # Base time: real now — run_cleanup() reads the wall clock for the
        # recent-file guard, so fixture mtimes must be old relative to it.
        self.now = time.time()
        self.old = self.now - 10 * 3600

    def tearDown(self):
        self.tmp.cleanup()

    def _staging(self, name: str, age_hours: float = 10.0) -> Path:
        return _touch(self.dir / name, self.now - age_hours * 3600)

    def _plan(self, keep: int = 2, **kwargs):
        return cms.plan_cleanup(self.dir, keep=keep, now=self.now, **kwargs)

    def test_keeps_latest_two_deletes_older(self):
        for i in range(5):
            self._staging(f"launch-v3.autogrow-2026120{i}-01000{i}.db",
                          age_hours=10.0 - i)
        plan = self._plan(keep=2)
        self.assertEqual(
            [p.name for p in plan["kept"]],
            ["launch-v3.autogrow-20261204-010004.db",
             "launch-v3.autogrow-20261203-010003.db"],
        )
        self.assertEqual(
            [p.name for p in plan["delete"]],
            ["launch-v3.autogrow-20261202-010002.db",
             "launch-v3.autogrow-20261201-010001.db",
             "launch-v3.autogrow-20261200-010000.db"],
        )
        self.assertEqual(plan["skipped_live"], [])
        self.assertEqual(plan["skipped_recent"], [])

    def test_live_db_never_deleted_even_when_oldest(self):
        oldest = self._staging("launch-v3.autogrow-20261208-010002.db",
                               age_hours=30.0)
        self._staging("launch-v3.autogrow-20261209-010001.db", age_hours=20.0)
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        (self.dir / "fast_fetch.db").symlink_to(oldest)
        plan = self._plan(keep=2)
        self.assertIn(oldest, plan["kept"])
        self.assertIn(oldest, plan["skipped_live"])
        self.assertNotIn(oldest, plan["delete"])
        # The newest non-live file is kept by the window; nothing to delete.
        self.assertEqual(plan["delete"], [])

    def test_live_db_outside_keep_window_still_kept(self):
        live = self._staging("launch-v3.autogrow-20261207-010000.db",
                             age_hours=50.0)
        for i in range(3):
            self._staging(f"launch-v3.autogrow-2026120{8 + i}-01000{i}.db",
                          age_hours=10.0 - i)
        (self.dir / "fast_fetch.db").symlink_to(live)
        plan = self._plan(keep=2)
        self.assertIn(live, plan["kept"])
        self.assertNotIn(live, plan["delete"])
        # One non-live file falls outside the keep-2 window and is deleted.
        self.assertEqual(len(plan["delete"]), 1)

    def test_recent_file_never_deleted(self):
        # The recent guard only bites outside the keep window, so the
        # recent file must be third-newest: two newer files fill the
        # keep-2 window, the recent one is skipped, the old one deleted.
        self._staging("launch-v3.autogrow-20261210-060003.db", age_hours=0.03)
        self._staging("launch-v3.autogrow-20261210-060002.db", age_hours=0.05)
        self._staging("launch-v3.autogrow-20261210-060000.db", age_hours=0.1)
        self._staging("launch-v3.autogrow-20261208-010002.db", age_hours=30.0)
        plan = self._plan(keep=2)
        recent = self.dir / "launch-v3.autogrow-20261210-060000.db"
        self.assertIn(recent, plan["kept"])
        self.assertIn(recent, plan["skipped_recent"])
        self.assertNotIn(recent, plan["delete"])
        self.assertEqual([p.name for p in plan["delete"]],
                         ["launch-v3.autogrow-20261208-010002.db"])

    def test_non_staging_files_never_candidates(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        self._staging("launch-v3.autogrow-20261208-010002.db", age_hours=20.0)
        self._staging("launch-v3.autogrow-20261208-192233.db", age_hours=30.0)
        protected = [
            "launch-v2.adder-20261206.db",          # pool source
            "launch-v2.db",
            "launch-v3.yearfold-20261208.db",       # previous live / rollback
            "launch-v3.pathc-20261208.db",          # rollback
            "gate-backup-20261210-0207.db",         # today's backup
            "autogrow.db",                          # work DB
            "merged_catalog_20261025.db",
            "notes.txt",
        ]
        for name in protected:
            _touch(self.dir / name, self.old)
        plan = self._plan(keep=2)
        self.assertEqual(len(plan["delete"]), 1)
        self.assertEqual(plan["delete"][0].name,
                         "launch-v3.autogrow-20261208-192233.db")
        for name in protected:
            self.assertTrue((self.dir / name).exists(), name)

    def test_proof_and_dryrun_variants_are_staging(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        self._staging("launch-v3.autogrow-proof-20261207.db", age_hours=20.0)
        self._staging("launch-v3.autogrow-dryrun-20261207.db", age_hours=30.0)
        plan = self._plan(keep=1)
        self.assertEqual(
            [p.name for p in plan["delete"]],
            ["launch-v3.autogrow-proof-20261207.db",
             "launch-v3.autogrow-dryrun-20261207.db"],
        )

    def test_empty_dir_plans_nothing(self):
        plan = self._plan(keep=2)
        self.assertEqual(plan, {"kept": [], "delete": [],
                                "skipped_live": [], "skipped_recent": []})

    def test_keep_one(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        self._staging("launch-v3.autogrow-20261208-010002.db", age_hours=20.0)
        plan = self._plan(keep=1)
        self.assertEqual([p.name for p in plan["kept"]],
                         ["launch-v3.autogrow-20261209-190001.db"])
        self.assertEqual([p.name for p in plan["delete"]],
                         ["launch-v3.autogrow-20261208-010002.db"])

    def test_keep_zero_rejected(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        with self.assertRaises(ValueError):
            self._plan(keep=0)

    def test_missing_dir_raises(self):
        with self.assertRaises(FileNotFoundError):
            cms.plan_cleanup(self.dir / "no-such-dir", keep=2, now=self.now)

    def test_broken_live_symlink_is_no_protection(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        self._staging("launch-v3.autogrow-20261208-010002.db", age_hours=20.0)
        self._staging("launch-v3.autogrow-20261208-192233.db", age_hours=30.0)
        (self.dir / "fast_fetch.db").symlink_to(self.dir / "gone.db")
        plan = self._plan(keep=2)
        self.assertEqual(len(plan["delete"]), 1)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def _staging(self, name: str, age_hours: float = 10.0) -> Path:
        return _touch(self.dir / name, self.now - age_hours * 3600)

    def test_dry_run_deletes_nothing(self):
        doomed = self._staging("launch-v3.autogrow-20261208-010002.db",
                               age_hours=30.0)
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        self._staging("launch-v3.autogrow-20261209-010001.db", age_hours=20.0)
        logs: list[str] = []
        plan = cms.run_cleanup(self.dir, keep=2, apply=False, log=logs.append)
        self.assertTrue(doomed.exists())
        self.assertEqual(plan["deleted"], [])
        self.assertEqual(len(plan["would_delete"]), 1)
        self.assertTrue(any("would delete: launch-v3.autogrow-20261208-010002.db"
                            in line for line in logs))

    def test_apply_deletes_file_and_sidecars(self):
        doomed = self._staging("launch-v3.autogrow-20261208-010002.db",
                               age_hours=30.0)
        _touch(self.dir / "launch-v3.autogrow-20261208-010002.db-shm",
               self.now - 30 * 3600)
        _touch(self.dir / "launch-v3.autogrow-20261208-010002.db-wal",
               self.now - 30 * 3600)
        kept = self._staging("launch-v3.autogrow-20261209-190001.db",
                             age_hours=10.0)
        _touch(self.dir / "launch-v3.autogrow-20261209-190001.db-wal",
               self.now - 10 * 3600)
        self._staging("launch-v3.autogrow-20261209-010001.db", age_hours=20.0)
        logs: list[str] = []
        plan = cms.run_cleanup(self.dir, keep=2, apply=True, log=logs.append)
        self.assertFalse(doomed.exists())
        self.assertFalse((self.dir / "launch-v3.autogrow-20261208-010002.db-shm").exists())
        self.assertFalse((self.dir / "launch-v3.autogrow-20261208-010002.db-wal").exists())
        self.assertTrue(kept.exists())
        self.assertTrue((self.dir / "launch-v3.autogrow-20261209-190001.db-wal").exists())
        self.assertEqual(plan["deleted"], [doomed])
        self.assertTrue(any("deleted: launch-v3.autogrow-20261208-010002.db"
                            in line for line in logs))

    def test_main_dry_run_and_apply(self):
        self._staging("launch-v3.autogrow-20261209-190001.db", age_hours=10.0)
        doomed = self._staging("launch-v3.autogrow-20261208-010002.db",
                               age_hours=30.0)
        self._staging("launch-v3.autogrow-20261209-010001.db", age_hours=20.0)
        rc = cms.main(["--data-dir", str(self.dir), "--keep", "2"])
        self.assertEqual(rc, 0)
        self.assertTrue(doomed.exists(), "dry-run (default) must delete nothing")
        rc = cms.main(["--data-dir", str(self.dir), "--keep", "2", "--apply"])
        self.assertEqual(rc, 0)
        self.assertFalse(doomed.exists())

    def test_main_missing_dir_returns_one(self):
        rc = cms.main(["--data-dir", str(self.dir / "no-such-dir")])
        self.assertEqual(rc, 1)

    def test_main_keep_zero_is_arg_error(self):
        with self.assertRaises(SystemExit) as ctx:
            cms.main(["--data-dir", str(self.dir), "--keep", "0"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
