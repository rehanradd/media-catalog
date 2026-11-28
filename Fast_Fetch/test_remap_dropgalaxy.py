#!/usr/bin/env python3
"""Offline tests for `remap_dropgalaxy.py`.

Temp databases only, no network, never touches a real catalog. The
fixture is a minimal `download_sources` table (id, release_id, service,
source_url, final_url, status) with one row per URL shape the live
catalog actually carries, measured 2026-11-28 (Phase 2 item 8 verdicts:
dgdrive.pro 16,028 / dropgalaxy.vip 17,158 / dgdrive.site 9,043 rows).
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import remap_dropgalaxy as rm

#: (service, source_url, final_url, status) — the last two columns of
#: the tuple are the expected post-remap values, None when the column
#: must not move.
FIXTURE = [
    # Plain dgdrive.pro file link, both columns — the verdict's proof code.
    ("dropgalaxy", "https://dgdrive.pro/file/xuiu7grondjf",
     "https://dgdrive.pro/file/xuiu7grondjf", "active",
     "https://dropgalaxy.vip/file/xuiu7grondjf",
     "https://dropgalaxy.vip/file/xuiu7grondjf"),
    # http scheme + query preserved.
    ("dropgalaxy", "http://dgdrive.pro/file/abc123?x=1&y=2", None, "active",
     "http://dropgalaxy.vip/file/abc123?x=1&y=2", None),
    # Port preserved.
    ("dropgalaxy", "https://dgdrive.pro:8443/file/def456", None, "expired",
     "https://dropgalaxy.vip:8443/file/def456", None),
    # Fragment preserved.
    ("dropgalaxy", "https://dgdrive.pro/file/ghi789#part", None, "active",
     "https://dropgalaxy.vip/file/ghi789#part", None),
    # Already on the live domain — untouched.
    ("dropgalaxy", "https://dropgalaxy.vip/file/jkl012", None, "active",
     None, None),
    # Other mirror — untouched (its own verdict, not this remap).
    ("dropgalaxy", "https://dgdrive.site/file/mno345", None, "active",
     None, None),
    # Subdomain is a different host — left alone and reported.
    ("dropgalaxy", "https://www.dgdrive.pro/file/pqr678", None, "active",
     None, None),
    # Host substring, not host — left alone.
    ("dropgalaxy", "https://evil-dgdrive.pro/file/stu901", None, "active",
     None, None),
    # dgdrive.pro inside a path/query is not the host — left alone.
    ("dropgalaxy", "https://example.com/dl?u=https://dgdrive.pro/file/vwx234",
     None, "active", None, None),
    # Uppercase host — matched (LIKE + hostname lowercasing).
    ("dropgalaxy", "https://DGDRIVE.pro/file/yza567", None, "active",
     "https://dropgalaxy.vip/file/yza567", None),
    # final_url on the dead host while source_url is already live.
    ("dropgalaxy", "https://dropgalaxy.vip/file/bcd890",
     "https://dgdrive.pro/file/bcd890", "active",
     None, "https://dropgalaxy.vip/file/bcd890"),
    # NULL / empty / malformed URLs — skipped, never a crash.
    ("dropgalaxy", None, None, "active", None, None),
    ("dropgalaxy", "", None, "active", None, None),
    ("dropgalaxy", "not a url", None, "active", None, None),
    # Another service's row pointing at the dead host still moves —
    # the host is the authority, not the service label.
    ("hubdrive", "https://dgdrive.pro/file/efg123", None, "active",
     "https://dropgalaxy.vip/file/efg123", None),
]

REWRITE_CASES = [
    ("https://dgdrive.pro/file/x", "https://dropgalaxy.vip/file/x"),
    ("http://dgdrive.pro/file/x?q=1#f", "http://dropgalaxy.vip/file/x?q=1#f"),
    ("https://dgdrive.pro:8443/file/x", "https://dropgalaxy.vip:8443/file/x"),
    ("https://user:pass@dgdrive.pro/file/x",
     "https://user:pass@dropgalaxy.vip/file/x"),
    ("https://DGDRIVE.PRO/file/x", "https://dropgalaxy.vip/file/x"),
    ("https://dropgalaxy.vip/file/x", None),
    ("https://dgdrive.site/file/x", None),
    ("https://www.dgdrive.pro/file/x", None),
    ("https://evil-dgdrive.pro/file/x", None),
    ("https://example.com/?u=https://dgdrive.pro/file/x", None),
    ("dgdrive.pro/file/x", None),  # no scheme, no netloc — not a URL row
    ("not a url", None),
    ("", None),
    (None, None),
]


class RemapDropgalaxyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "remap.db"
        conn = sqlite3.connect(str(self.db_path))
        conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " release_id INTEGER, service TEXT, source_url TEXT,"
            " final_url TEXT, status TEXT)")
        conn.executemany(
            "INSERT INTO download_sources (service, source_url, final_url,"
            " status) VALUES (?, ?, ?, ?)",
            [(s, u, f, st) for s, u, f, st, _, _ in FIXTURE])
        conn.commit()
        conn.close()
        # The guard expects ~16,028 rows; the fixture has 6 planned
        # source_url rows, so tests pass expected=6 explicitly.
        self.expected = 6

    def tearDown(self):
        self.temp_dir.cleanup()

    def _row(self, row_id):
        with sqlite3.connect(str(self.db_path)) as conn:
            return conn.execute(
                "SELECT source_url, final_url, status FROM download_sources"
                " WHERE id = ?", (row_id,)).fetchone()

    def test_rewrite_url_cases(self):
        for url, want in REWRITE_CASES:
            with self.subTest(url=url):
                self.assertEqual(rm.rewrite_url(url), want)

    def test_scan_plans_exactly_the_dgdrive_rows(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            plan = rm.scan(conn)
        self.assertEqual(len(plan["planned_source"]), 6)
        self.assertEqual(len(plan["planned_final"]), 2)
        self.assertEqual(plan["by_service"], {"dropgalaxy": 5, "hubdrive": 1})
        self.assertEqual(plan["skipped"], 3)
        self.assertEqual(plan["dropgalaxy_hosts"]["dgdrive.pro"], 5)
        self.assertEqual(plan["dropgalaxy_hosts"]["dropgalaxy.vip"], 2)

    def test_dry_run_writes_nothing(self):
        report = rm.run(self.db_path, apply=False, expected=self.expected)
        self.assertEqual(report["planned_source"], 6)
        self.assertEqual(report["applied"], {"source": 0, "final": 0})
        self.assertEqual(report["verified_remaining"], 6)
        with sqlite3.connect(str(self.db_path)) as conn:
            plan = rm.scan(conn)
        self.assertEqual(len(plan["planned_source"]), 6)

    def test_apply_rewrites_both_columns_and_keeps_status(self):
        report = rm.run(self.db_path, apply=True, expected=self.expected,
                        progress=False)
        self.assertEqual(report["applied"], {"source": 6, "final": 2})
        self.assertEqual(report["verified_remaining"], 0)
        for row_id, (_, _, _, _, want_source, want_final) in enumerate(
                FIXTURE, start=1):
            source_url, final_url, status = self._row(row_id)
            if want_source is not None:
                self.assertEqual(source_url, want_source, f"row {row_id}")
            if want_final is not None:
                self.assertEqual(final_url, want_final, f"row {row_id}")
            self.assertEqual(status, FIXTURE[row_id - 1][3], f"row {row_id}")

    def test_apply_is_idempotent(self):
        rm.run(self.db_path, apply=True, expected=self.expected, progress=False)
        with self.assertRaises(SystemExit):
            # Second run plans zero rows: the guard refuses, by design.
            rm.run(self.db_path, apply=True, expected=self.expected,
                   progress=False)

    def test_proof_code_row_is_in_the_report(self):
        report = rm.run(self.db_path, apply=False, expected=self.expected)
        row = report["proof_code_row"]
        self.assertIsNotNone(row)
        self.assertIn(rm.PROOF_CODE, row["before"])
        self.assertEqual(row["after"],
                         "https://dropgalaxy.vip/file/xuiu7grondjf")

    def test_guard_refuses_zero_rows(self):
        empty = Path(self.temp_dir.name) / "empty.db"
        with sqlite3.connect(str(empty)) as conn:
            conn.execute(
                "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
                " release_id INTEGER, service TEXT, source_url TEXT,"
                " final_url TEXT, status TEXT)")
            conn.execute(
                "INSERT INTO download_sources (service, source_url, status)"
                " VALUES ('dropgalaxy', 'https://dropgalaxy.vip/file/x',"
                " 'active')")
        with self.assertRaises(SystemExit):
            rm.run(empty, apply=False, expected=self.expected)

    def test_guard_refuses_a_drifted_count(self):
        # 6 planned rows against an expected 16,028 is outside +/-10%.
        with self.assertRaises(SystemExit):
            rm.run(self.db_path, apply=False, expected=16028)

    def test_guard_accepts_within_tolerance(self):
        report = rm.run(self.db_path, apply=False, expected=7,
                        tolerance=0.20)
        self.assertEqual(report["planned_source"], 6)

    def test_live_filename_refused_without_flag(self):
        live = Path(self.temp_dir.name) / "merged_catalog_20261025.db"
        live.touch()
        self.assertEqual(rm.main([str(live)]), 2)

    def test_main_dry_run_prints_the_plan(self):
        with patch("sys.stdout") as stdout:
            self.assertEqual(
                rm.main([str(self.db_path), "--expected", "6"]), 0)
        printed = "".join(c.args[0] for c in stdout.write.call_args_list)
        self.assertIn("planned source_url: 6", printed)
        self.assertIn("dgdrive.pro: 5", printed)
        self.assertIn("dry run", printed)


if __name__ == "__main__":
    unittest.main()
