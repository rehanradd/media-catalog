#!/usr/bin/env python3
"""Speed lane 2026-12-12: covering indexes + v1 exact-total cache.

Post-v4 measurement: nginx micro-cache HIT 0.027 s, but v1 posts origin
6.5-10.3 s — the COUNT(*) walked every post through the adult-fold and
serve-gate EXISTS legs over wide ledger rows. Pins: init_db mints
idx_posts_visibility + idx_cat_work_sites_post_work, the projection DDL
mints the bridge covering index, and viewer._posts_total_cached caches
only large totals (small totals stay exact after insert-then-list).
Offline, stdlib, temp fixtures. Run:
python3 -S Fast_Fetch/test_speed_indexes_total_cache.py
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import catalog_v2  # noqa: E402
import fast_fetch  # noqa: E402
import viewer  # noqa: E402


class CoveringIndexTests(unittest.TestCase):
    def test_init_db_mints_visibility_and_bridge_covering_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "catalog.db"
            # Projection tables first, as on the live catalog: init_db
            # only mints the bridge index when the table exists.
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE cat_work_sites"
                         " (work_id INTEGER, page_url TEXT, post_id INTEGER)")
            conn.commit()
            conn.close()
            fast_fetch.init_db(db)
            conn = sqlite3.connect(db)
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")}
            conn.close()
            self.assertIn("idx_posts_visibility", names)
            self.assertIn("idx_cat_work_sites_post_work", names)

    def test_projection_ddl_mints_bridge_covering_index(self):
        self.assertIn("idx_cat_work_sites_post_work", catalog_v2.DDL)
        self.assertIn("ON cat_work_sites(post_id, work_id)", catalog_v2.DDL)


class PostsTotalCacheTests(unittest.TestCase):
    def setUp(self):
        viewer._POSTS_TOTAL_CACHE.clear()
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE posts (id INTEGER, is_18_plus INTEGER)")

    def tearDown(self):
        viewer._POSTS_TOTAL_CACHE.clear()
        self.conn.close()

    def _fill(self, n, start=0):
        self.conn.executemany(
            "INSERT INTO posts VALUES (?, 0)",
            [(i,) for i in range(start, start + n)])

    def test_small_total_never_cached_exact_after_insert(self):
        self._fill(3)
        self.assertEqual(
            viewer._posts_total_cached(self.conn, "p.is_18_plus = 0", []), 3)
        self._fill(2, start=100)
        self.assertEqual(
            viewer._posts_total_cached(self.conn, "p.is_18_plus = 0", []), 5)
        self.assertEqual(viewer._POSTS_TOTAL_CACHE, {})

    def test_large_total_cached_within_ttl(self):
        self._fill(viewer._POSTS_TOTAL_CACHE_MIN_TOTAL + 10)
        first = viewer._posts_total_cached(self.conn, "p.is_18_plus = 0", [])
        self._fill(5, start=100000)
        second = viewer._posts_total_cached(self.conn, "p.is_18_plus = 0", [])
        self.assertEqual(first, second)
        self.assertEqual(len(viewer._POSTS_TOTAL_CACHE), 1)

    def test_different_where_never_shares_entry(self):
        self._fill(viewer._POSTS_TOTAL_CACHE_MIN_TOTAL + 10)
        viewer._posts_total_cached(self.conn, "p.is_18_plus = 0", [])
        other = viewer._posts_total_cached(self.conn, "p.is_18_plus = 1", [])
        self.assertEqual(other, 0)


if __name__ == "__main__":
    unittest.main()
