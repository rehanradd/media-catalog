#!/usr/bin/env python3
"""Offline unit tests for repair_penguin_episodes.py — no live DB, no network.

The fixture mirrors the live Penguin rows measured read-only 2026-11-30
(work 4179, seasons 4999/5000, episode ids 30089-30198, the six
season-0-only releases 194861/194978-194982), with a reduced link set:
3 season packs + 2 episode-range prints over S1 1..108, one
single_episode print per E01..E08, and the 6 S0-only releases. Counts
are asserted from the fixture itself, never from the live totals.
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import repair_penguin_episodes as fix

SCHEMA = """
CREATE TABLE cat_works (id INTEGER PRIMARY KEY, work_key TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL, year INTEGER, work_type TEXT NOT NULL DEFAULT 'unknown',
  episode_count INTEGER NOT NULL DEFAULT 0, imdb_id TEXT, tmdb_id INTEGER);
CREATE TABLE cat_seasons (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  number INTEGER NOT NULL, season_type TEXT NOT NULL DEFAULT 'regular',
  title TEXT, episode_count INTEGER NOT NULL DEFAULT 0,
  UNIQUE (work_id, number, season_type));
CREATE TABLE cat_episodes (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  season_id INTEGER NOT NULL, number INTEGER NOT NULL,
  absolute_number INTEGER, title TEXT, air_date TEXT, runtime_minutes INTEGER,
  best_release_id INTEGER, UNIQUE (season_id, number));
CREATE TABLE cat_releases (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  season_number INTEGER, label TEXT, source_site TEXT,
  coverage_type TEXT NOT NULL DEFAULT 'whole_work', episode_range TEXT,
  quality_score INTEGER NOT NULL DEFAULT 0, print_version INTEGER NOT NULL DEFAULT 0,
  streamable_count INTEGER NOT NULL DEFAULT 0, identity_suspect INTEGER NOT NULL DEFAULT 0);
CREATE TABLE cat_release_episodes (release_id INTEGER NOT NULL,
  episode_id INTEGER NOT NULL, ordinal INTEGER NOT NULL,
  PRIMARY KEY (release_id, episode_id));
"""


def build_fixture(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO cat_works (id, work_key, title, year, work_type,"
        " episode_count, imdb_id, tmdb_id) VALUES"
        " (4179, 'imdb:tt15435876', 'The Penguin', 2024, 'series', 110,"
        " 'tt15435876', 194764)")
    conn.execute(
        "INSERT INTO cat_seasons (id, work_id, number, episode_count)"
        " VALUES (4999, 4179, 1, 108), (5000, 4179, 0, 2)")
    # Live id layout: S1 1..8 -> 30089..30096, S0 1 -> 30097,
    # S1 9..108 -> 30098..30197, S0 5 -> 30198.
    ep_ids = {}
    for n in range(1, 109):
        eid = 30088 + n if n <= 8 else 30089 + n
        title = None
        if n == 1:
            title = "Server"
        elif 2 <= n <= 5:
            title = "Filesforever Mirror"
        elif n in (6, 7):
            title = "Server"
        elif n == 8:
            title = "Filesforever Mirror"
        conn.execute(
            "INSERT INTO cat_episodes (id, work_id, season_id, number,"
            " absolute_number, title, best_release_id)"
            " VALUES (?, 4179, 4999, ?, ?, ?, 194969)",
            (eid, n, n + 2, title))
        ep_ids[n] = eid
    for eid, n, absolute in ((30097, 1, 1), (30198, 5, 2)):
        conn.execute(
            "INSERT INTO cat_episodes (id, work_id, season_id, number,"
            " absolute_number, title, best_release_id)"
            " VALUES (?, 4179, 5000, ?, ?, NULL, NULL)", (eid, n, absolute))
        ep_ids[("s0", n)] = eid
    # 3 season packs + 2 episode-range prints over all of S1 1..108.
    rel = 194900
    for cov in ("season_pack", "season_pack", "season_pack",
                "episode_range", "episode_range"):
        rel += 1
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, 1, ?, 'katmoviehd', ?, 605, 1)",
            (rel, f"pack {rel}", cov))
        for n in range(1, 109):
            conn.execute(
                "INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                (rel, ep_ids[n], n))
    # One single_episode print per real episode; best quality wins.
    for n in range(1, 9):
        rid = 194800 + n
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, 1, ?, 'multimovies', 'single_episode', 700, 1)",
            (rid, f"The Penguin S01E0{n} Server"))
        conn.execute("INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                     (rid, ep_ids[n], n))
    # The vegamovies season pack every junk row points at.
    conn.execute(
        "INSERT INTO cat_releases (id, work_id, season_number, label,"
        " source_site, coverage_type, quality_score, streamable_count)"
        " VALUES (194969, 4179, 1, 'The Penguin Season 1 Zip Pack',"
        " 'vegamovies', 'season_pack', 605, 1)")
    # The six season-0-only releases.
    for rid, ep in ((194861, ("s0", 1)), (194978, ("s0", 1)),
                    (194979, ("s0", 5)), (194980, ("s0", 1)),
                    (194981, ("s0", 5)), (194982, ("s0", 1))):
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, NULL, ?, 'ssrmovies', 'single_episode', 500, 0)",
            (rid, f"s0-only {rid}"))
        conn.execute("INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                     (rid, ep_ids[ep], ep[1]))
    conn.commit()
    return conn


class RepairPenguinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "penguin.db"
        self.conn = build_fixture(self.db)
        self.csv = Path(self.tmp.name) / "rollback.csv"

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def counts(self):
        c = self.conn
        return {
            "episodes": c.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE work_id = 4179"
            ).fetchone()[0],
            "links": c.execute(
                "SELECT COUNT(*) FROM cat_release_episodes re"
                " JOIN cat_episodes e ON e.id = re.episode_id"
                " WHERE e.work_id = 4179").fetchone()[0],
            "work_count": c.execute(
                "SELECT episode_count FROM cat_works WHERE id = 4179"
            ).fetchone()[0],
        }

    def test_dry_run_writes_nothing_but_reports_the_plan(self):
        before = self.counts()
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv)])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts(), before)
        self.assertTrue(self.csv.exists())
        rows = fix.read_rollback(self.csv)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "delete_episode"), 102)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "delete_link"), 506)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "insert_link"), 41)

    def test_apply_repairs_and_verifies(self):
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts(), {
            "episodes": 8, "links": 89, "work_count": 8})
        self.assertEqual(
            self.conn.execute(
                "SELECT number, absolute_number FROM cat_episodes"
                " ORDER BY number").fetchall(),
            [(n, n) for n in range(1, 9)])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE title IN"
                " ('Server', 'Filesforever Mirror')").fetchone()[0], 0)
        # Best print is now the single-episode print, not the pack.
        self.assertEqual(
            self.conn.execute(
                "SELECT DISTINCT best_release_id FROM cat_episodes"
            ).fetchall(),
            [(194801,), (194802,), (194803,), (194804,), (194805,),
             (194806,), (194807,), (194808,)])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_release_episodes"
                " WHERE release_id = 194861").fetchone()[0], 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_release_episodes"
                " WHERE release_id = 194978").fetchone()[0], 8)
        self.assertEqual(fix.verify(self.conn), [])

    def test_restore_reverses_an_apply(self):
        self.assertEqual(fix.main(
            ["--db", str(self.db), "--rollback-csv", str(self.csv),
             "--apply"]), 0)
        before = self.counts()
        self.assertEqual(before["episodes"], 8)
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--restore"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts()["episodes"], 110)
        self.assertEqual(self.counts()["links"], 554)
        self.assertEqual(self.counts()["work_count"], 110)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE season_id = 5000"
            ).fetchone()[0], 2)

    def test_second_apply_is_a_noop(self):
        self.assertEqual(fix.main(
            ["--db", str(self.db), "--rollback-csv", str(self.csv),
             "--apply"]), 0)
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 0)

    def test_wrong_work_aborts_without_writing(self):
        self.conn.execute(
            "UPDATE cat_works SET title = 'Not Penguin' WHERE id = 4179")
        self.conn.commit()
        before = self.counts()
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 2)
        self.assertEqual(self.counts(), before)


if __name__ == "__main__":
    unittest.main()
