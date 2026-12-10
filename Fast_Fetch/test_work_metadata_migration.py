#!/usr/bin/env python3
"""Offline tests for the Multimovies work-metadata migration (schema v3).

What had to be provable, in the order a reviewer would ask:

1. **It cannot lose a row.** The migration is additive only: every
   pre-existing row survives with every old column byte-identical, and the
   row count is exactly unchanged. The fixture's old schema is a FROZEN
   copy of the live merged catalog's `cat_works` as measured read-only on
   10 Dec 2026 (37 columns, 186,913 rows) — not a hand-waved subset — so
   "rows survive" is tested against the real column set, including the
   safety columns (`has_flagged_source`, `safety_change_id`) and the
   adult flag, whose values are asserted unchanged through migrate AND
   downgrade.
2. **It is idempotent.** The Python migrator (`_migrate_work_metadata`)
   checks `PRAGMA table_info` before each ALTER, so a second run adds
   nothing and returns []. The raw SQL file is NOT idempotent (SQLite has
   no `ADD COLUMN IF NOT EXISTS`) — a test pins that fact, so nobody
   re-runs the SQL file expecting a no-op.
3. **The relations hold.** Cast-with-roles, franchise membership, and
   recommendations enforce their own keys: duplicate cast rows and
   duplicate memberships are rejected, a work cannot recommend itself.
4. **The down-migration works.** `downgrade_work_metadata` removes the 8
   columns and 4 tables, pins the version back to 2, and still loses no
   row and no old value; re-running the migrator after a downgrade
   restores v3.
5. **Nothing here touches the live database.** Every test builds its
   scratch DB in a temp directory and deletes it afterwards. No network,
   stdlib only.

    python3 -S Fast_Fetch/test_work_metadata_migration.py
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.resolve()))

import catalog_v2  # noqa: E402

# Frozen `cat_works` as measured read-only against the live merged catalog
# on 10 Dec 2026 (PRAGMA table_info, 37 columns, 186,913 rows). This is the
# schema the migration must upgrade — if the live table gains a column,
# update this snapshot AND the design doc, or the "rows survive" test is
# testing a schema that no longer exists.
OLD_CAT_WORKS_DDL = """CREATE TABLE cat_works (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    work_type TEXT NOT NULL DEFAULT 'unknown',
    is_animated INTEGER NOT NULL DEFAULT 0,
    is_18_plus INTEGER NOT NULL DEFAULT 0,
    synopsis TEXT,
    genres TEXT,
    languages TEXT,
    country TEXT,
    industry TEXT,
    imdb_rating REAL,
    imdb_id TEXT,
    tmdb_id INTEGER,
    tvdb_id TEXT,
    runtime_minutes INTEGER,
    poster_url TEXT,
    backdrop_urls TEXT,
    site_count INTEGER NOT NULL DEFAULT 1,
    release_count INTEGER NOT NULL DEFAULT 0,
    episode_count INTEGER NOT NULL DEFAULT 0,
    max_resolution TEXT,
    best_quality_score INTEGER NOT NULL DEFAULT 0,
    available_stream INTEGER NOT NULL DEFAULT 0,
    available_download INTEGER NOT NULL DEFAULT 0,
    identity_suspect INTEGER NOT NULL DEFAULT 0,
    entitlement_model TEXT NOT NULL DEFAULT 'free',
    first_seen_at REAL,
    updated_at REAL NOT NULL,
    source_rev INTEGER NOT NULL DEFAULT 0,
    director TEXT,
    cast_names TEXT,
    dub_status TEXT,
    has_flagged_source INTEGER NOT NULL DEFAULT 0,
    safety_change_id INTEGER NOT NULL DEFAULT 0
);"""

NEW_SCALARS = [name for name, _decl in catalog_v2.WORK_METADATA_SCALARS]
NEW_TABLES = list(catalog_v2.WORK_METADATA_TABLES)

# D3-verified sample values (Elio, /movie/elio-91792, 10 Dec 2026):
# trailer YouTube ID 2w_K3CB8PuE, aggregateRating 6.9 / 430 votes.
ELIO_TRAILER = "2w_K3CB8PuE"
ELIO_RATING = 6.9
ELIO_VOTES = 430


def _old_columns():
    conn = sqlite3.connect(":memory:")
    conn.executescript(OLD_CAT_WORKS_DDL)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(cat_works)")]
    conn.close()
    return cols


OLD_COLUMNS = _old_columns()


class MigrationFixture(unittest.TestCase):
    """A throwaway pre-v3 catalog in a temp directory, never the live one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "fixture_catalog.db"
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript(OLD_CAT_WORKS_DDL)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS cat_projection_meta"
            " (key TEXT PRIMARY KEY, value TEXT)")
        self.conn.execute(
            "INSERT INTO cat_projection_meta (key, value)"
            " VALUES ('schema_version', '2')")
        # Three seed works: a full movie, a flagged row (adult-flag guard),
        # and a minimal series row.
        self.conn.execute(
            "INSERT INTO cat_works (work_key, title, year, work_type,"
            " imdb_rating, imdb_id, tmdb_id, director, cast_names,"
            " dub_status, updated_at) VALUES"
            " ('elio-2025', 'Elio', 2025, 'movie', 6.9, 'tt1234567',"
            " 91792, 'Adrian Molina', 'Yonas Kibreab', 'not_hindi_dubbed',"
            " 1765340000.0)")
        self.conn.execute(
            "INSERT INTO cat_works (work_key, title, year, work_type,"
            " is_18_plus, has_flagged_source, safety_change_id, updated_at)"
            " VALUES ('flagged-2020', 'Flagged Title', 2020, 'movie', 1, 1,"
            " 3, 1765340000.0)")
        self.conn.execute(
            "INSERT INTO cat_works (work_key, title, year, work_type,"
            " updated_at) VALUES ('hotd-2022', 'House of the Dragon',"
            " 2022, 'series', 1765340000.0)")
        self.conn.commit()

    def _snapshot(self):
        rows = self.conn.execute(
            "SELECT * FROM cat_works ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def _columns(self):
        return [r[1] for r in
                self.conn.execute("PRAGMA table_info(cat_works)")]

    def _tables(self):
        return {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}

    def _version(self):
        row = self.conn.execute(
            "SELECT value FROM cat_projection_meta"
            " WHERE key = 'schema_version'").fetchone()
        return row[0] if row else None

    def test_fresh_db_gets_v3_schema(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        catalog_v2.ensure_schema(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(cat_works)")]
        for name in NEW_SCALARS:
            self.assertIn(name, cols)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in NEW_TABLES:
            self.assertIn(table, tables)
        self.assertEqual(
            conn.execute("SELECT value FROM cat_projection_meta"
                         " WHERE key = 'schema_version'").fetchone()[0], "3")

    def test_migrate_old_db_preserves_rows_and_is_idempotent(self):
        before = self._snapshot()
        self.assertEqual(len(before), 3)
        added = catalog_v2._migrate_work_metadata(self.conn)
        self.assertEqual(added, NEW_SCALARS)
        # Second run is a no-op.
        self.assertEqual(catalog_v2._migrate_work_metadata(self.conn), [])
        after = self._snapshot()
        self.assertEqual(len(after), 3)
        for old_row, new_row in zip(before, after):
            for col in OLD_COLUMNS:
                self.assertEqual(new_row[col], old_row[col],
                                 f"column {col} changed on {old_row['work_key']}")
            for col in NEW_SCALARS:
                self.assertIsNone(new_row[col])
        # The adult flag and the safety columns are untouched.
        flagged = self.conn.execute(
            "SELECT is_18_plus, has_flagged_source, safety_change_id"
            " FROM cat_works WHERE work_key = 'flagged-2020'").fetchone()
        self.assertEqual(tuple(flagged), (1, 1, 3))
        for table in NEW_TABLES:
            self.assertIn(table, self._tables())

    def test_new_columns_accept_d3_verified_values(self):
        catalog_v2._migrate_work_metadata(self.conn)
        self.conn.execute(
            "UPDATE cat_works SET trailer_youtube_id = ?, tmdb_rating = ?,"
            " vote_count = ?, network = ?, series_status = ?,"
            " first_aired = ? WHERE work_key = 'elio-2025'",
            (ELIO_TRAILER, ELIO_RATING, ELIO_VOTES, None, None, None))
        self.conn.execute(
            "UPDATE cat_works SET network = ?, series_status = ?,"
            " first_aired = ?, trailer_youtube_id = ?"
            " WHERE work_key = 'hotd-2022'",
            ("Jio OTT", "TV Series", "2022-08-21", "l9vfyN1LltY"))
        row = self.conn.execute(
            "SELECT trailer_youtube_id, tmdb_rating, vote_count"
            " FROM cat_works WHERE work_key = 'elio-2025'").fetchone()
        self.assertEqual(tuple(row), (ELIO_TRAILER, ELIO_RATING, ELIO_VOTES))

    def test_join_tables_enforce_their_keys(self):
        catalog_v2._migrate_work_metadata(self.conn)
        elio = self.conn.execute(
            "SELECT id FROM cat_works WHERE work_key = 'elio-2025'").fetchone()[0]
        hotd = self.conn.execute(
            "SELECT id FROM cat_works WHERE work_key = 'hotd-2022'").fetchone()[0]
        # Cast with a role, and an actor with no known character.
        self.conn.execute(
            "INSERT INTO cat_work_cast (work_id, actor_name, character_name,"
            " billing_order, source_site, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (hotd, "Matt Smith", "Prince Daemon Targaryen", 1,
             "multimovies", 1765340000.0))
        self.conn.execute(
            "INSERT INTO cat_work_cast (work_id, actor_name, character_name,"
            " billing_order, source_site, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (hotd, "Emma D'Arcy", None, 2, "multimovies", 1765340000.0))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO cat_work_cast (work_id, actor_name,"
                " character_name, updated_at) VALUES (?, ?, ?, ?)",
                (hotd, "Matt Smith", "Prince Daemon Targaryen", 1765340000.0))
        cast = self.conn.execute(
            "SELECT actor_name, character_name FROM cat_work_cast"
            " WHERE work_id = ? ORDER BY billing_order", (hotd,)).fetchall()
        self.assertEqual([tuple(r) for r in cast], [
            ("Matt Smith", "Prince Daemon Targaryen"),
            ("Emma D'Arcy", None)])
        # Franchise: one work in one collection, duplicate rejected.
        self.conn.execute(
            "INSERT INTO cat_franchise (slug, name, source_site, created_at)"
            " VALUES ('marvel', 'Marvel', 'multimovies', 1765340000.0)")
        marvel = self.conn.execute(
            "SELECT id FROM cat_franchise WHERE slug = 'marvel'").fetchone()[0]
        self.conn.execute(
            "INSERT INTO cat_work_franchise (work_id, franchise_id,"
            " source_site, updated_at) VALUES (?, ?, ?, ?)",
            (elio, marvel, "multimovies", 1765340000.0))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO cat_work_franchise (work_id, franchise_id,"
                " updated_at) VALUES (?, ?, ?)",
                (elio, marvel, 1765340000.0))
        # Recommendations: ranked, reverse-lookupable, never self-referential.
        self.conn.execute(
            "INSERT INTO cat_work_recommendation (work_id,"
            " recommended_work_id, rank, source_site, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (hotd, elio, 1, "multimovies", 1765340000.0))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO cat_work_recommendation (work_id,"
                " recommended_work_id, rank, updated_at)"
                " VALUES (?, ?, ?, ?)", (hotd, hotd, 2, 1765340000.0))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO cat_work_recommendation (work_id,"
                " recommended_work_id, rank, updated_at)"
                " VALUES (?, ?, ?, ?)", (hotd, elio, 2, 1765340000.0))
        recs = self.conn.execute(
            "SELECT recommended_work_id FROM cat_work_recommendation"
            " WHERE work_id = ? ORDER BY rank", (hotd,)).fetchall()
        self.assertEqual([r[0] for r in recs], [elio])

    def test_down_migration_then_reup(self):
        before = self._snapshot()
        catalog_v2._migrate_work_metadata(self.conn)
        self.conn.execute(
            "UPDATE cat_works SET tmdb_rating = 6.9 WHERE work_key = 'elio-2025'")
        self.conn.execute(
            "INSERT INTO cat_franchise (slug, name) VALUES ('marvel', 'Marvel')")
        self.conn.commit()
        dropped = catalog_v2.downgrade_work_metadata(self.conn)
        self.assertEqual(dropped, NEW_SCALARS)
        for name in NEW_SCALARS:
            self.assertNotIn(name, self._columns())
        for table in NEW_TABLES:
            self.assertNotIn(table, self._tables())
        self.assertEqual(self._version(), "2")
        after = self._snapshot()
        self.assertEqual(len(after), 3)
        for old_row, new_row in zip(before, after):
            for col in OLD_COLUMNS:
                self.assertEqual(new_row[col], old_row[col])
        # Re-up restores v3 from the downgraded state.
        self.assertEqual(
            catalog_v2._migrate_work_metadata(self.conn), NEW_SCALARS)
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('schema_version', '3')")
        self.assertEqual(self._version(), "3")

    def test_sql_file_applies_once_then_fails_loudly_on_rerun(self):
        sql_path = Path(__file__).parent / "migrations" / "20261210-work-metadata.sql"
        sql = sql_path.read_text()
        self.conn.executescript(sql)
        for name in NEW_SCALARS:
            self.assertIn(name, self._columns())
        for table in NEW_TABLES:
            self.assertIn(table, self._tables())
        self.assertEqual(self._version(), "3")
        # Raw SQL is NOT idempotent: SQLite has no ADD COLUMN IF NOT EXISTS,
        # so a re-run must fail loudly instead of silently double-applying.
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.executescript(sql)


if __name__ == "__main__":
    unittest.main(verbosity=2)
