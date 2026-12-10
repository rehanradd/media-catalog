-- 20261210-work-metadata.sql — Multimovies work-metadata schema (v3).
--
-- WHY: the D3 audit (~/workspace/metadata-lane-D3-multimovies-audit-20261210.md)
-- proved all 11 fields are missing from the merged catalog (186,913 cat_works,
-- full-schema grep, no separate metadata table holds them) while Multimovies
-- title pages DO publish almost all of them (JSON-LD VideoObject /
-- aggregateRating, series spec block, /collection/* pages, "You Might Also
-- Like"). The blocker is schema, not source. This migration unblocks the
-- import; it moves NO data (every new column starts NULL) and touches NO
-- existing column — see the design doc
-- ~/workspace/multimovies-schema-design-20261210.md for the shape decision
-- (scalars on cat_works vs a metadata table), the source-per-column table,
-- and the four questions the parent must approve before anyone applies this.
--
-- HOW TO APPLY (idempotent path): run the Python migrator, which checks
-- PRAGMA table_info before each ALTER — a second run is a no-op:
--
--     python3 -S Fast_Fetch/catalog_v2.py            # ensure_schema() path
--     # or, from Python:
--     #   import catalog_v2; catalog_v2._migrate_work_metadata(conn)
--
-- This SQL file is the REVIEWED ARTIFACT and the manual-run path. It is NOT
-- idempotent on its own: SQLite has no `ADD COLUMN IF NOT EXISTS`, so
-- re-running the UP section errors on the first duplicate column. That error
-- is harmless (nothing was changed by the failed statement) — but prefer the
-- Python migrator for any re-run.
--
-- SAFETY (read before applying — the apply lane owns this checklist):
--   1. Backup first (sqlite3.backup, never a file copy of a live WAL DB),
--      and verify the backup: PRAGMA quick_check + exact row counts.
--   2. No gate running (no /tmp/fast-probe-sweep.stop owned by another job),
--      sweep stopped for the window; the API keeps serving (ALTER ADD COLUMN
--      is metadata-only, no table rewrite, no lock beyond the DDL itself).
--   3. Apply to the merged catalog FIRST; the live launch DB gets the same
--      migration via ensure_schema() on its next rebuild/restart, or by
--      running this file against it — never edit one and assume the other.
--   4. Verify after: all 8 columns present, all 4 tables present, row
--      counts EXACTLY unchanged (cat_works 186,913 at audit time — re-measure
--      at apply time), PRAGMA quick_check ok, schema_version = '3'.
--   5. Never touch is_18_plus / has_flagged_source / safety_change_id here.
--      This migration adds columns only; it does not read, write, or
--      re-derive any adult flag.
--
-- UP — apply once. Each ALTER is metadata-only in SQLite: no rewrite of
-- the 186k-row table, no data movement, existing rows read NULL.

ALTER TABLE cat_works ADD COLUMN tmdb_rating REAL;
ALTER TABLE cat_works ADD COLUMN vote_count INTEGER;
ALTER TABLE cat_works ADD COLUMN trailer_youtube_id TEXT;
ALTER TABLE cat_works ADD COLUMN network TEXT;
ALTER TABLE cat_works ADD COLUMN content_rating TEXT;
ALTER TABLE cat_works ADD COLUMN writer TEXT;
ALTER TABLE cat_works ADD COLUMN series_status TEXT;
ALTER TABLE cat_works ADD COLUMN first_aired TEXT;

CREATE TABLE IF NOT EXISTS cat_work_cast (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    actor_name TEXT NOT NULL,
    character_name TEXT,
    billing_order INTEGER,
    source_site TEXT,
    updated_at REAL NOT NULL,
    UNIQUE (work_id, actor_name, character_name)
);
CREATE TABLE IF NOT EXISTS cat_franchise (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    source_site TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS cat_work_franchise (
    work_id INTEGER NOT NULL,
    franchise_id INTEGER NOT NULL,
    source_site TEXT,
    updated_at REAL,
    PRIMARY KEY (work_id, franchise_id)
);
CREATE TABLE IF NOT EXISTS cat_work_recommendation (
    work_id INTEGER NOT NULL,
    recommended_work_id INTEGER NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0,
    source_site TEXT,
    updated_at REAL,
    PRIMARY KEY (work_id, recommended_work_id),
    CHECK (work_id <> recommended_work_id)
);
CREATE INDEX IF NOT EXISTS idx_cat_work_cast_work
    ON cat_work_cast(work_id, billing_order);
CREATE INDEX IF NOT EXISTS idx_cat_work_franchise_work
    ON cat_work_franchise(work_id);
CREATE INDEX IF NOT EXISTS idx_cat_work_franchise_franchise
    ON cat_work_franchise(franchise_id);
CREATE INDEX IF NOT EXISTS idx_cat_work_recommendation_work
    ON cat_work_recommendation(work_id, rank);
CREATE INDEX IF NOT EXISTS idx_cat_work_recommendation_target
    ON cat_work_recommendation(recommended_work_id);

-- Record the version (cat_projection_meta is created by ensure_schema/DDL;
-- this line is a no-op if the table does not exist in a hand-built DB —
-- run it only where the table exists).
INSERT OR REPLACE INTO cat_projection_meta (key, value)
    VALUES ('schema_version', '3');

-- DOWN — reverse the UP section. DESTRUCTIVE by design: data stored in the
-- dropped columns/tables is lost. Every other column and every row survives.
-- DROP COLUMN needs SQLite >= 3.35 (2021-03). Run only against a
-- backup-verified copy, and only to roll back a bad v3 apply — never as
-- routine maintenance. The Python equivalent is
-- catalog_v2.downgrade_work_metadata(conn).
--
-- ALTER TABLE cat_works DROP COLUMN tmdb_rating;
-- ALTER TABLE cat_works DROP COLUMN vote_count;
-- ALTER TABLE cat_works DROP COLUMN trailer_youtube_id;
-- ALTER TABLE cat_works DROP COLUMN network;
-- ALTER TABLE cat_works DROP COLUMN content_rating;
-- ALTER TABLE cat_works DROP COLUMN writer;
-- ALTER TABLE cat_works DROP COLUMN series_status;
-- ALTER TABLE cat_works DROP COLUMN first_aired;
-- DROP TABLE IF EXISTS cat_work_cast;
-- DROP TABLE IF EXISTS cat_franchise;
-- DROP TABLE IF EXISTS cat_work_franchise;
-- DROP TABLE IF EXISTS cat_work_recommendation;
-- INSERT OR REPLACE INTO cat_projection_meta (key, value)
--     VALUES ('schema_version', '2');
