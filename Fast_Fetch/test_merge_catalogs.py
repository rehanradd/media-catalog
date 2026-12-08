#!/usr/bin/env python3
"""Offline unit tests for merge_catalogs.py."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch
import merge_catalogs


class MergeCatalogsTests(unittest.TestCase):
    def test_merge_site_db_migrates_records_with_playback_type(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_multimovies.db"
            tgt_db = Path(td) / "unified_catalog.db"

            # Create source database
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            post_id = fast_fetch.save_scraped_data(
                {
                    "url": "https://m1.multimovies.courses/movie/pushpa-2",
                    "slug": "pushpa-2",
                    "title": "Pushpa 2 (2024)",
                    "clean_title": "Pushpa 2",
                    "year": 2024,
                    "content_type": "movie",
                    "source_site": "multimovies",
                    "releases": [{
                        "release_title": "Pushpa 2 Cineverse",
                        "quality": "1080p",
                        "source_site": "multimovies",
                        "sources": [{
                            "source_name": "Cineverse [iframe]",
                            "service": "cineverse",
                            "resource_id": "pushpa2-cineverse",
                            "source_url": "https://embed.example/movie/pushpa2",
                            "final_url": "https://embed.example/movie/pushpa2",
                            "playback_type": "iframe",
                        }],
                    }],
                },
                enrich_metadata=False,
                ensure_db=False,
            )

            # Now merge into target DB
            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["releases_merged"], 1)
            self.assertEqual(stats["sources_merged"], 1)

            # Verify target DB has the record and playback_type
            fast_fetch.DB_PATH = tgt_db
            with fast_fetch.get_db() as conn:
                row = conn.execute(
                    """
                    SELECT p.clean_title, r.release_title, ds.playback_type, ds.source_url
                    FROM posts p
                    JOIN releases r ON r.post_id = p.id
                    JOIN download_sources ds ON ds.release_id = r.id
                    WHERE p.clean_title = 'Pushpa 2'
                    """
                ).fetchone()

                self.assertIsNotNone(row)
                self.assertEqual(row["clean_title"], "Pushpa 2")
                self.assertEqual(row["playback_type"], "iframe")
                self.assertEqual(row["source_url"], "https://embed.example/movie/pushpa2")

    def test_posts_created_counts_only_genuinely_new_posts(self):
        # Gate caveat 2 (2026-11-13): the merge summary said
        # posts_created 0 while the DB held 999 new MoviesDrive posts —
        # the counter was initialized and never incremented. A merge of
        # one genuinely new post plus one that already exists in the
        # target must report exactly 1 created and 2 merged.
        def payload(slug, title, year):
            return {
                "url": f"https://m1.multimovies.courses/movie/{slug}",
                "slug": slug,
                "title": f"{title} ({year})",
                "clean_title": title,
                "year": year,
                "content_type": "movie",
                "source_site": "multimovies",
                "releases": [{
                    "release_title": f"{title} 720p",
                    "quality": "720p",
                    "source_site": "multimovies",
                    "sources": [{
                        "source_name": "Direct",
                        "service": "cdn",
                        "resource_id": slug,
                        "source_url": f"https://cdn.example/{slug}.mp4",
                        "final_url": f"https://cdn.example/{slug}.mp4",
                        "playback_type": "direct",
                    }],
                }],
            }

        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_multimovies.db"
            tgt_db = Path(td) / "unified_catalog.db"

            # The staging DB holds two posts: one already in the target,
            # one brand new.
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                payload("existing-film", "Existing Film", 2023),
                enrich_metadata=False, ensure_db=False)
            fast_fetch.save_scraped_data(
                payload("brand-new-film", "Brand New Film", 2024),
                enrich_metadata=False, ensure_db=False)

            # Pre-seed the target with the existing film — same URL and
            # title/year — so the merge folds into it instead of creating.
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                payload("existing-film", "Existing Film", 2023),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 2)
            self.assertEqual(stats["posts_created"], 1)

            # And the target holds exactly two posts, not three.
            with sqlite3.connect(tgt_db) as conn:
                count = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
            self.assertEqual(count, 2)


class StagingFamilyMergeTests(unittest.TestCase):
    """The hdhub4u-family staging schema (posts/releases/sources) must merge too."""

    def _make_staging_db(self, path: Path):
        import sqlite3
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT, title TEXT, original_title TEXT, year INTEGER,
                media_type TEXT, imdb_id TEXT, tmdb_id TEXT, poster_url TEXT,
                backdrop_url TEXT, rating REAL, genres TEXT, synopsis TEXT,
                languages TEXT, is_18_plus INTEGER DEFAULT 0, site TEXT, post_url TEXT
            );
            CREATE TABLE releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER, label TEXT, quality TEXT, resolution TEXT,
                size_bytes INTEGER, season_number INTEGER, episode_number INTEGER,
                codec TEXT, bridge_url TEXT, audio_languages TEXT
            );
            CREATE TABLE sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                release_id INTEGER, source_name TEXT, service TEXT, resource_id TEXT,
                source_url TEXT, final_url TEXT, is_temporary INTEGER, quality TEXT
            );
            """
        )
        cur = conn.execute(
            "INSERT INTO posts (canonical_key, title, original_title, year, media_type,"
            " poster_url, backdrop_url, rating, genres, synopsis, languages, is_18_plus, site,"
            " post_url) VALUES ('shivaay_2016', 'Shivaay', 'Shivaay (2016) Hindi', 2016,"
            " 'movie', 'https://cdn/p.jpg', 'https://cdn/b.jpg', 6.1, '[\"Action\"]',"
            " 'A man hunts for his daughter', '[\"Hindi\"]', 0, 'hdhub4u',"
            " 'https://new8.hdhub4u.cl/shivaay-2016.html')"
        )
        post_id = cur.lastrowid
        cur.execute(
            "INSERT INTO releases (post_id, label, quality, resolution, size_bytes,"
            " season_number, episode_number, codec, bridge_url, audio_languages)"
            " VALUES (?, 'Shivaay 1080p', '1080p', '1920x1080', 2408476672, NULL, NULL,"
            " 'x264', 'https://linkrit.example/?id=9', '[\"Hindi\"]')",
            (post_id,),
        )
        rel_id = cur.lastrowid
        conn.execute(
            "INSERT INTO sources (release_id, source_name, service, resource_id,"
            " source_url, final_url, is_temporary, quality) VALUES"
            " (?, 'HubCloud', 'hubcloud', '9', 'https://linkrit.example/?id=9',"
            " 'https://hubcloud.ist/drive/9', 0, '1080p')",
            (rel_id,),
        )
        conn.commit()
        conn.close()

    def test_staging_schema_merges_into_unified(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "hdhub4u.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db(src_db)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["releases_merged"], 1)
            self.assertEqual(stats["sources_merged"], 1)

            fast_fetch.DB_PATH = tgt_db
            with fast_fetch.get_db() as conn:
                post = conn.execute(
                    "SELECT clean_title, content_type, source_site, url, is_18_plus,"
                    " genres, synopsis, imdb_rating, poster_url FROM posts").fetchone()
                self.assertEqual(post["clean_title"], "Shivaay")
                self.assertEqual(post["source_site"], "hdhub4u")
                self.assertEqual(post["url"], "https://new8.hdhub4u.cl/shivaay-2016.html")
                self.assertEqual(post["is_18_plus"], 0)
                self.assertEqual(post["content_type"], "movie")
                self.assertAlmostEqual(float(post["imdb_rating"]), 6.1)
                self.assertIn("Action", post["genres"])

                rel = conn.execute(
                    "SELECT release_title, quality, codec, size, languages, intermediate_url"
                    " FROM releases").fetchone()
                self.assertEqual(rel["release_title"], "Shivaay 1080p")
                self.assertEqual(rel["size"], "2.24 GB")
                self.assertEqual(rel["intermediate_url"], "https://linkrit.example/?id=9")

                src = conn.execute(
                    "SELECT service, final_url, playback_type, status FROM download_sources").fetchone()
                self.assertEqual(src["final_url"], "https://hubcloud.ist/drive/9")
                # The staging page carried no verdict for this mirror, so the merge must
                # store that absence instead of inventing one: 'active' here would claim a
                # probe that never happened (see 8c7488e and _link_state_of).
                self.assertEqual(src["status"], "unverified")

    def test_merge_files_unknown_placeholders_as_null(self):
        """Dev-cleanup (2026-11-20, S2/S3): a staging row that literally
        says "Unknown" must not reach the catalog as the word — the merge
        funnels through save_scraped_data, so the shared normaliser
        files NULL for the post fields and the release languages."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "hdhub4u.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db(src_db)
            conn = sqlite3.connect(src_db)
            conn.execute("ALTER TABLE posts ADD COLUMN industry TEXT")
            conn.execute("ALTER TABLE posts ADD COLUMN country TEXT")
            conn.execute(
                "UPDATE posts SET languages = 'Unknown',"
                " industry = 'Unknown', country = 'N/A'")
            conn.execute(
                "UPDATE releases SET audio_languages = '[\"Unknown\"]'")
            conn.commit()
            conn.close()

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)

            fast_fetch.DB_PATH = tgt_db
            with fast_fetch.get_db() as conn:
                post = conn.execute(
                    "SELECT language, country, industry FROM posts").fetchone()
                self.assertIsNone(post["language"])
                self.assertIsNone(post["country"])
                self.assertIsNone(post["industry"])
                rel = conn.execute(
                    "SELECT languages FROM releases").fetchone()
                self.assertIsNone(rel["languages"])

    def test_duplicate_canonical_keys_merge_into_one_record(self):
        """Two staging rows for the same title must not create sibling catalog records."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "ssrmovies.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db(src_db)
            conn = sqlite3.connect(src_db)
            conn.execute(
                "INSERT INTO posts (canonical_key, title, year, media_type, site, post_url)"
                " VALUES ('shivaay_2016', 'Shivaay', 2016, 'movie', 'ssrmovies',"
                " 'https://other.example/shivaay-2016/')")
            new_pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO releases (post_id, label, quality, size_bytes, codec, bridge_url)"
                " VALUES (?, 'Shivaay 720p', '720p', 966367642, 'x264',"
                " 'https://vcloud.example/77')", (new_pid,))
            rel_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO sources (release_id, source_name, service, resource_id,"
                " source_url, final_url, is_temporary, quality) VALUES"
                " (?, 'VCloud', 'vcloud', '77', 'https://vcloud.example/77',"
                " 'https://vcloud.example/77', 0, '720p')", (rel_id,))
            conn.commit()
            conn.close()

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 2)

            with sqlite3.connect(tgt_db) as conn:
                conn.row_factory = sqlite3.Row
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM download_sources").fetchone()[0], 2)
                # The displaced page URL is preserved as a post source.
                recorded = {r[0] for r in conn.execute(
                    "SELECT url FROM post_sources WHERE post_id = 1").fetchall()}
                self.assertIn("https://other.example/shivaay-2016/", recorded)


    def test_conflicting_post_is_recorded_and_merge_continues(self):
        """One impossible identity must not abandon the remaining thousand posts of a site."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "hdtvb.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db(src_db)
            conn = sqlite3.connect(src_db)
            conn.execute(
                "UPDATE posts SET media_type = 'complete_season' WHERE id = 1")
            conn.execute(
                "UPDATE releases SET season_number = 4 WHERE post_id = 1")
            conn.execute(
                "INSERT INTO posts (canonical_key, title, year, media_type, site, post_url)"
                " VALUES ('other_2021', 'Other', 2021, 'movie', 'hdtvb',"
                " 'https://new8.hdhub4u.cl/other-2021.html')")
            other_pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO releases (post_id, label, quality, size_bytes, codec)"
                " VALUES (?, 'Other 720p', '720p', 1073741824, 'x264')", (other_pid,))
            conn.commit()
            conn.close()

            # First pass: the season page lands in the catalog as a series.
            merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            # Second pass: the same page now claims to be a movie — unmergeable,
            # but it must be logged rather than crash the run.
            conn = sqlite3.connect(src_db)
            conn.execute("UPDATE posts SET media_type = 'movie' WHERE id = 1")
            conn.execute("UPDATE releases SET season_number = NULL WHERE post_id = 1")
            conn.commit()
            conn.close()

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_conflicted"], 1)
            self.assertEqual(stats["posts_merged"], 1)

            with sqlite3.connect(tgt_db) as db:
                db.row_factory = sqlite3.Row
                conflict = db.execute(
                    "SELECT url, error, source_db FROM merge_conflicts").fetchone()
                self.assertIsNotNone(conflict)
                self.assertIn("shivaay-2016", conflict["url"])
                self.assertIn("media type", conflict["error"])
                self.assertEqual(conflict["source_db"], str(src_db))
                # The clean post still merged alongside the conflict.
                titles = {r[0] for r in db.execute("SELECT clean_title FROM posts")}
                self.assertIn("Other", titles)


    def test_season_pack_and_episode_pack_pages_share_one_series(self):
        """The real 7starhd case: an 'S07 complete' page and an 'S07EP(01-06)' page
        are two prints of one season, and must not collapse into a movie or fight."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "7starhd.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db(src_db)
            conn = sqlite3.connect(src_db)
            conn.execute(
                "UPDATE posts SET canonical_key='campus-beats_2026', title='Campus Beats',"
                " original_title='Campus Beats (2026) Hindi ORG S07 Complete Web Series',"
                " year=2026, media_type='series', site='7starhd',"
                " post_url='https://7starhd.rich/campus-beats-2026-s07-complete/' WHERE id = 1")
            conn.execute(
                "UPDATE releases SET season_number = 7, episode_number = NULL WHERE post_id = 1")
            conn.execute(
                "INSERT INTO posts (canonical_key, title, original_title, year, media_type,"
                " site, post_url) VALUES ('campus-beats_2026', 'Campus Beats',"
                " 'Campus Beats (2026) Hindi ORG S07EP(01-06) Web Series HDRip', 2026,"
                " 'movie', '7starhd', 'https://7starhd.rich/campus-beats-2026-s07ep01-06/')")
            ep_pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO releases (post_id, label, quality, size_bytes, codec,"
                " season_number, episode_number) VALUES (?, 'Campus Beats 1080p', '1080p',"
                " 3221225472, 'x264', 7, 3)", (ep_pid,))
            ep_rel = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO sources (release_id, source_name, service, resource_id,"
                " source_url, final_url, is_temporary, quality) VALUES"
                " (?, 'BunnyDrive', 'bunny', '55', 'https://bunny.example/55',"
                " 'https://bunny.example/55/direct', 0, '1080p')", (ep_rel,))
            conn.commit()
            conn.close()

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_conflicted"], 0)
            self.assertEqual(stats["posts_merged"], 2)

            with sqlite3.connect(tgt_db) as db:
                db.row_factory = sqlite3.Row
                posts = db.execute("SELECT id, content_type, url FROM posts").fetchall()
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0]["content_type"], "series")
                self.assertEqual(
                    {r[0] for r in db.execute(
                        "SELECT url FROM post_sources WHERE post_id = ?", (posts[0]["id"],))},
                    {"https://7starhd.rich/campus-beats-2026-s07-complete/",
                     "https://7starhd.rich/campus-beats-2026-s07ep01-06/"},
                )
                rels = {r[0] for r in db.execute("SELECT release_title FROM releases")}
                self.assertEqual(rels, {"Shivaay 1080p", "Campus Beats 1080p"})


class MergeTimeAdultReconciliationTests(unittest.TestCase):
    """The work-level adult law acts when two sites' rows meet — at merge.

    A staging vault declares `canonical_key` PRIMARY KEY/UNIQUE, so a twin cannot exist
    inside one database. The exposure is created by the merge itself, which is why the
    fold lives there (`merge_catalogs.reconcile_adult_on_merge`). It is evidence-scoped:
    a stored flag `is_adult_title()` cannot reproduce propagates to nobody.
    """

    def _make_unified_source(self, path: Path, rows):
        fast_fetch.DB_PATH = path
        fast_fetch.init_db()
        with sqlite3.connect(path) as conn:
            for row in rows:
                conn.execute(
                    "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
                    " source_site, is_18_plus, canonical_key)"
                    " VALUES (?, ?, ?, ?, ?, 'movie', ?, ?, ?)",
                    (row["url"], row["url"].rstrip("/").split("/")[-1], row["title"],
                     row["clean_title"], row["year"], row["site"], row["flag"],
                     row["key"]))

    def _make_target_with_legacy_row(self, path: Path, row):
        """A unified catalog that already holds the pre-law, slug-keyed copy."""
        fast_fetch.DB_PATH = path
        fast_fetch.init_db()
        with sqlite3.connect(path) as conn:
            conn.execute(
                "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
                " source_site, is_18_plus, canonical_key)"
                " VALUES (?, ?, ?, ?, ?, 'movie', ?, ?, ?)",
                (row["url"], row["url"].rstrip("/").split("/")[-1], row["title"],
                 row["clean_title"], row["year"], row["site"], row["flag"],
                 row["key"]))

    def _ledger(self, target: Path):
        conn = sqlite3.connect(target)
        conn.row_factory = sqlite3.Row
        try:
            posts = [(row["clean_title"], int(row["is_18_plus"] or 0)) for row in
                     conn.execute(
                         "SELECT clean_title, is_18_plus FROM posts ORDER BY id")]
            journal = conn.execute(
                "SELECT post_id, source_post_id, evidence FROM adult_fold_journal"
            ).fetchall()
            return posts, journal
        finally:
            conn.close()

    def test_a_legacy_slug_keyed_twin_is_folded_when_the_sites_merge(self):
        """The residual shape: the catalog already holds a slug-keyed unflagged copy
        (`puli-2015`); the merge files the flagged copy under the derived key
        (`puli_2015`), so the key law cannot see across them — the `(clean_title, year)`
        identity the merge fold runs does, and hides the legacy row too.
        """
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmyzilla.db"
            tgt_db = Path(td) / "unified.db"
            self._make_target_with_legacy_row(tgt_db, {
                "url": "https://9xmovies.example/puli-2015-hd/", "title": "Puli (2015)",
                "clean_title": "Puli", "year": 2015, "site": "9xmovies", "flag": 0,
                "key": "puli-2015"})
            self._make_unified_source(src_db, [
                {"url": "https://filmyzilla.example/puli-2015/", "title":
                 "Puli (2015) 18+ Hindi Dubbed", "clean_title": "Puli", "year": 2015,
                 "site": "filmyzilla", "flag": 1, "key": "puli-2015"},
            ])

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["adult_rows_folded"], 1)
            self.assertEqual(stats["adult_exposures_remaining"], 0)
            self.assertEqual(stats["adult_fold_skipped"], 0)

            posts, journal = self._ledger(tgt_db)
            self.assertEqual(posts, [("Puli", 1), ("Puli", 1)],
                             "the legacy copy is hidden with the work")
            self.assertEqual(len(journal), 1)
            self.assertIn("work=('puli', '2015')", journal[0]["evidence"])

    def test_a_disputed_flag_folds_nothing_at_merge(self):
        """The 407-works boundary: a stored flag the rule cannot reproduce must not
        multiply across the work, even though the merge is the moment it could."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "ssrmovies.db"
            tgt_db = Path(td) / "unified.db"
            self._make_target_with_legacy_row(tgt_db, {
                "url": "https://moviezguru.example/nenokkadine/",
                "title": "1 - Nenokkadine (2014)", "clean_title": "1 - Nenokkadine",
                "year": 2014, "site": "moviezguru", "flag": 0,
                "key": "1-nenokkadine-2014"})
            self._make_unified_source(src_db, [
                {"url": "https://ssrmovies.example/nenokkadine/", "title":
                 "1 - Nenokkadine (2014) South Indian Hindi Dubbed",
                 "clean_title": "1 - Nenokkadine", "year": 2014,
                 "site": "ssrmovies", "flag": 1, "key": "1-nenokkadine_2014"},
            ])

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["adult_rows_folded"], 0,
                             "an unreproducible flag must not hide the twin")
            self.assertEqual(stats["adult_exposures_remaining"], 0,
                             "nothing corroborated was left behind")

            posts, journal = self._ledger(tgt_db)
            self.assertEqual(posts, [("1 - Nenokkadine", 0), ("1 - Nenokkadine", 1)],
                             "the twin stays listed until its flag is resolved")
            self.assertEqual(journal, [])

    def test_the_fold_can_be_skipped_explicitly(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmyzilla.db"
            tgt_db = Path(td) / "unified.db"
            self._make_target_with_legacy_row(tgt_db, {
                "url": "https://9xmovies.example/puli-2015-hd/", "title": "Puli (2015)",
                "clean_title": "Puli", "year": 2015, "site": "9xmovies", "flag": 0,
                "key": "puli-2015"})
            self._make_unified_source(src_db, [
                {"url": "https://filmyzilla.example/puli-2015/", "title":
                 "Puli (2015) 18+ Hindi Dubbed", "clean_title": "Puli", "year": 2015,
                 "site": "filmyzilla", "flag": 1, "key": "puli-2015"},
            ])

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False,
                                                 adult_fold=False)
            self.assertEqual(stats["adult_rows_folded"], 0)
            self.assertEqual(stats["adult_fold_skipped"], 1,
                             "'not asked to look' is a different fact from 'looked, found nothing'")
            posts, journal = self._ledger(tgt_db)
            self.assertEqual(posts, [("Puli", 0), ("Puli", 1)],
                             "the twin is listed until a fold is run")
            self.assertEqual(journal, [])


class IngestDedupMergeTests(unittest.TestCase):
    """A re-scrape must attach at merge time, even when the staging rows still
    carry the per-episode keys a pre-fix scraper wrote."""

    def _make_ongoing_staging_db(self, path: Path):
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT, title TEXT, original_title TEXT, year INTEGER,
                media_type TEXT, imdb_id TEXT, tmdb_id TEXT, poster_url TEXT,
                backdrop_url TEXT, rating REAL, genres TEXT, synopsis TEXT,
                languages TEXT, is_18_plus INTEGER DEFAULT 0, site TEXT, post_url TEXT
            );
            CREATE TABLE releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER, label TEXT, quality TEXT, resolution TEXT,
                size_bytes INTEGER, season_number INTEGER, episode_number INTEGER,
                codec TEXT, bridge_url TEXT, audio_languages TEXT
            );
            CREATE TABLE sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                release_id INTEGER, source_name TEXT, service TEXT, resource_id TEXT,
                source_url TEXT, final_url TEXT, is_temporary INTEGER, quality TEXT
            );
            """
        )
        # Two pages of one ongoing season. The staging keys are what a pre-fix
        # scraper filed (one per episode count); the clean titles are what the
        # merge re-derives the identity from, so both must land on one post.
        for key, title, url, episode in (
            ("one-piece-s01e08_2023", "One Piece S01E08",
             "https://7starhd.example/one-piece-s01e08/", 8),
            ("one-piece-s01e09_2023", "One Piece S01E09",
             "https://7starhd.example/one-piece-s01e09/", 9),
        ):
            cur = conn.execute(
                "INSERT INTO posts (canonical_key, title, year, media_type, site,"
                " post_url) VALUES (?, ?, 2023, 'ongoing_season', '7starhd', ?)",
                (key, title, url))
            pid = cur.lastrowid
            conn.execute(
                "INSERT INTO releases (post_id, label, quality, size_bytes,"
                " season_number, episode_number, codec, bridge_url)"
                " VALUES (?, ?, '720p', 1073741824, 1, ?, 'x264',"
                " 'https://vcloud.example/1')", (pid, title, episode))
        conn.commit()
        conn.close()

    def test_ongoing_season_rescrape_merges_to_one_post(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "7starhd.db"
            tgt_db = Path(td) / "unified.db"
            self._make_ongoing_staging_db(src_db)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_conflicted"], 0)
            self.assertEqual(stats["posts_merged"], 2)

            with sqlite3.connect(tgt_db) as db:
                db.row_factory = sqlite3.Row
                posts = db.execute("SELECT id, canonical_key FROM posts").fetchall()
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0]["canonical_key"], "one-piece_2023")
                rels = db.execute(
                    "SELECT season, episode FROM releases ORDER BY episode"
                ).fetchall()
                self.assertEqual(
                    [(r["season"], r["episode"]) for r in rels],
                    [("S01", "E08"), ("S01", "E09")],
                    "bare staging numbers arrive in the one S##/E## spelling",
                )

    def test_ambiguous_fuzzy_match_is_recorded_and_merge_continues(self):
        """Two legacy slug rows normalize to one title+year: the incoming row
        attaches to the same-work winner (dedup plan §4 — the ambiguous
        fuzzy no longer refuses when every candidate is the same work under
        work_key_for) and the choice is journalled in merge_conflicts, not
        guessed silently — and the clean post beside it still merges."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmyzilla.db"
            tgt_db = Path(td) / "unified.db"
            # Target already holds both legacy spellings of the same work.
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                for url, key in (
                    ("https://9xmovies.example/puli-2015/", "puli-2015"),
                    ("https://9xmovies.example/puli.2015/", "puli.2015"),
                ):
                    conn.execute(
                        "INSERT INTO posts (url, slug, title, clean_title, year,"
                        " content_type, source_site, is_18_plus, canonical_key)"
                        " VALUES (?, ?, 'Puli (2015)', 'Puli', 2015, 'movie',"
                        " '9xmovies', 0, ?)", (url, url.rstrip("/").split("/")[-1], key))
            # Source carries the ambiguous work plus one clean film.
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            with sqlite3.connect(src_db) as conn:
                for url, title, clean, year, key in (
                    ("https://filmyzilla.example/puli-2015/", "Puli (2015)",
                     "Puli", 2015, "puli_2015"),
                    ("https://filmyzilla.example/other-2021/", "Other (2021)",
                     "Other", 2021, "other_2021"),
                ):
                    conn.execute(
                        "INSERT INTO posts (url, slug, title, clean_title, year,"
                        " content_type, source_site, is_18_plus, canonical_key)"
                        " VALUES (?, ?, ?, ?, ?, 'movie', 'filmyzilla', 0, ?)",
                        (url, url.rstrip("/").split("/")[-1], title, clean, year, key))

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            # Both twins are the same work (movie:puli:2015), so the incoming
            # Puli attaches to the winner instead of being refused — and the
            # clean Other film merges beside it. The resolution is counted
            # separately from conflicts, never as one.
            self.assertEqual(stats["posts_conflicted"], 0)
            self.assertEqual(stats["posts_fuzzy_resolved"], 1)
            self.assertEqual(stats["posts_merged"], 2)

            with sqlite3.connect(tgt_db) as db:
                db.row_factory = sqlite3.Row
                conflict = db.execute(
                    "SELECT url, error FROM merge_conflicts").fetchone()
                self.assertIsNotNone(conflict)
                self.assertIn("puli-2015", conflict["url"])
                self.assertTrue(
                    conflict["error"].startswith("fuzzy-ambiguous-resolved-to-"),
                    conflict["error"])
                titles = {r[0] for r in db.execute("SELECT clean_title FROM posts")}
                self.assertIn("Other", titles)
                self.assertEqual(
                    len([t for t in titles if t == "Puli"]), 1,
                    "no third Puli twin was created by the resolved merge")

    def test_batch_episode_arrives_as_null_at_merge(self):
        """A unified source whose release carries episode 'Batch' merges with a
        NULL episode, not a bogus 'episode Batch'."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source.db"
            tgt_db = Path(td) / "unified.db"
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                {
                    "url": "https://site.example/batch-show/",
                    "slug": "batch-show",
                    "title": "Batch Show (2024)",
                    "clean_title": "Batch Show",
                    "year": 2024,
                    "content_type": "series",
                    "source_site": "site",
                    "releases": [{
                        "release_title": "Batch Show S01 Batch",
                        "quality": "720p",
                        "season": "1",
                        "episode": "Batch",
                        "sources": [],
                    }],
                },
                enrich_metadata=False,
                ensure_db=False,
            )

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            with sqlite3.connect(tgt_db) as db:
                db.row_factory = sqlite3.Row
                rel = db.execute("SELECT season, episode FROM releases").fetchone()
                self.assertEqual((rel["season"], rel["episode"]), ("S01", None))


class Wave0MergeMetadataTests(unittest.TestCase):
    """Wave 0 (2026-11-16): duration, director, release_date survive the merge
    and raw_meta is carried through to the live catalog.

    The audit found `merge_catalogs.py` never picked any of the four, so
    staging metadata in those columns could never reach the live catalog —
    the 99.99% runtime gap, even though 8 of 10 Group C importers capture
    a duration at staging. Values are stored verbatim (TEXT): sites spell a
    runtime "2h 15m", "PT2H8M", "7200" or "01:18:02", and a release date
    "2025-01-31" or "31 January 2020" — normalising those spellings is a
    separate piece of work, and guessing wrong is worse than storing the
    page's own words.
    """

    _RAW_META = '{"file_info": {"Duration": "2h 15m", "Director": "Ankit Sakhiya"}}'

    def _make_staging_db_with_metadata(self, path: Path, *, duration_col="duration",
                                       with_metadata=True):
        """hdhub4u-family staging schema plus the four Wave 0 columns."""
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT, title TEXT, original_title TEXT, year INTEGER,
                media_type TEXT, imdb_id TEXT, tmdb_id TEXT, poster_url TEXT,
                backdrop_url TEXT, rating REAL, genres TEXT, synopsis TEXT,
                languages TEXT, is_18_plus INTEGER DEFAULT 0, site TEXT, post_url TEXT,
                duration TEXT, runtime TEXT, director TEXT, release_date TEXT,
                raw_meta TEXT
            );
            CREATE TABLE releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER, label TEXT, quality TEXT, resolution TEXT,
                size_bytes INTEGER, season_number INTEGER, episode_number INTEGER,
                codec TEXT, bridge_url TEXT, audio_languages TEXT
            );
            CREATE TABLE sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                release_id INTEGER, source_name TEXT, service TEXT, resource_id TEXT,
                source_url TEXT, final_url TEXT, is_temporary INTEGER, quality TEXT
            );
            """
        )
        if with_metadata:
            duration_value, runtime_value = (
                ("2h 15m", None) if duration_col == "duration" else (None, "2h 15m"))
            conn.execute(
                "INSERT INTO posts (canonical_key, title, original_title, year,"
                " media_type, poster_url, genres, synopsis, languages, is_18_plus,"
                " site, post_url, duration, runtime, director, release_date, raw_meta)"
                " VALUES ('laalo_2025', 'Laalo', 'Laalo (2025)', 2025, 'movie',"
                " 'https://cdn/p.jpg', '[\"Drama\"]', 'A Krishna devotee.',"
                " '[\"Gujarati\"]', 0, 'filmiyin',"
                " 'https://filmiyin.example/laalo-2025/', ?, ?, 'Ankit Sakhiya',"
                " '2025-01-31', ?)",
                (duration_value, runtime_value, self._RAW_META),
            )
        else:
            conn.execute(
                "INSERT INTO posts (canonical_key, title, original_title, year,"
                " media_type, poster_url, genres, synopsis, languages, is_18_plus,"
                " site, post_url) VALUES ('laalo_2025', 'Laalo', 'Laalo (2025)', 2025,"
                " 'movie', 'https://cdn/p.jpg', '[\"Drama\"]', 'A Krishna devotee.',"
                " '[\"Gujarati\"]', 0, 'filmiyin', 'https://filmiyin.example/laalo-2025/')")
        post_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO releases (post_id, label, quality, size_bytes, codec,"
            " bridge_url, audio_languages) VALUES (?, 'Laalo 1080p', '1080p',"
            " 2408476672, 'x264', 'https://link.example/?id=9', '[\"Gujarati\"]')",
            (post_id,),
        )
        rel_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO sources (release_id, source_name, service, resource_id,"
            " source_url, final_url, is_temporary, quality) VALUES"
            " (?, 'HubCloud', 'hubcloud', '9', 'https://link.example/?id=9',"
            " 'https://hubcloud.ist/drive/9', 0, '1080p')",
            (rel_id,),
        )
        conn.commit()
        conn.close()

    def _target_row(self, tgt_db: Path):
        with sqlite3.connect(tgt_db) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                "SELECT duration, director, release_date, raw_meta FROM posts"
            ).fetchone()

    def test_staging_duration_director_release_date_and_raw_meta_survive_merge(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmiyin.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db_with_metadata(src_db)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)

            row = self._target_row(tgt_db)
            self.assertEqual(row["duration"], "2h 15m")
            self.assertEqual(row["director"], "Ankit Sakhiya")
            self.assertEqual(row["release_date"], "2025-01-31")
            self.assertEqual(row["raw_meta"], self._RAW_META)

    def test_missing_industry_country_language_merge_as_null_not_unknown(self):
        """Dev-cleanup (2026-11-18): the merge used to write the literal
        word "Unknown" when a staging row had no industry / country /
        language — 102,877 posts carry country "Unknown" and 103,608
        industry "Unknown" because of it. A missing value is NULL; the
        API nulls the stored placeholders at serve time too, so this
        stops new ones being written."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "site.db"
            tgt_db = Path(td) / "unified.db"
            conn = sqlite3.connect(src_db)
            conn.executescript(
                """
                CREATE TABLE posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_key TEXT, title TEXT, original_title TEXT, year INTEGER,
                    media_type TEXT, imdb_id TEXT, tmdb_id TEXT, poster_url TEXT,
                    backdrop_url TEXT, rating REAL, genres TEXT, synopsis TEXT,
                    languages TEXT, language TEXT, industry TEXT, country TEXT,
                    is_18_plus INTEGER DEFAULT 0, site TEXT, post_url TEXT,
                    duration TEXT, runtime TEXT, director TEXT, release_date TEXT,
                    raw_meta TEXT
                );
                CREATE TABLE releases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_id INTEGER, label TEXT, quality TEXT, resolution TEXT,
                    size_bytes INTEGER, season_number INTEGER, episode_number INTEGER,
                    codec TEXT, bridge_url TEXT, audio_languages TEXT
                );
                CREATE TABLE sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    release_id INTEGER, source_name TEXT, service TEXT, resource_id TEXT,
                    source_url TEXT, final_url TEXT, is_temporary INTEGER, quality TEXT
                );
                """
            )
            # industry / country / languages / language are all absent
            # (NULL) on this staging row — the old defaults wrote "Unknown".
            conn.execute(
                "INSERT INTO posts (canonical_key, title, original_title, year,"
                " media_type, poster_url, genres, synopsis, is_18_plus, site, post_url)"
                " VALUES ('noplace_2024', 'Noplace', 'Noplace (2024)', 2024, 'movie',"
                " 'https://cdn/p.jpg', '[\"Drama\"]', 'Noplace synopsis.', 0, 'somesite',"
                " 'https://somesite.example/noplace-2024/')")
            post_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO releases (post_id, label, quality, size_bytes, codec,"
                " bridge_url, audio_languages) VALUES (?, 'Noplace 1080p', '1080p',"
                " 1000, 'x264', 'https://link.example/?id=9', '[\"Hindi\"]')",
                (post_id,))
            rel_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO sources (release_id, source_name, service, resource_id,"
                " source_url, final_url, is_temporary, quality) VALUES"
                " (?, 'HubCloud', 'hubcloud', '9', 'https://link.example/?id=9',"
                " 'https://hubcloud.ist/drive/9', 0, '1080p')",
                (rel_id,))
            conn.commit()
            conn.close()

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            with sqlite3.connect(tgt_db) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT industry, country, language FROM posts").fetchone()
            self.assertIsNone(row["industry"])
            self.assertIsNone(row["country"])
            self.assertIsNone(row["language"])

    def test_runtime_spelling_is_picked_up_as_duration(self):
        """The shared parser/Cinemeta spell the field `runtime`; the staging
        columns of Group C spell it `duration`. Both must land."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmiyin.db"
            tgt_db = Path(td) / "unified.db"
            self._make_staging_db_with_metadata(src_db, duration_col="runtime")

            merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            row = self._target_row(tgt_db)
            self.assertEqual(row["duration"], "2h 15m")
            self.assertEqual(row["director"], "Ankit Sakhiya")

    def test_remerge_without_metadata_never_blanks_stored_values(self):
        """A re-merge that carries none of the four fields must not blank what
        an earlier page stored — the same incoming-non-empty-wins rule as cast."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmiyin.db"
            tgt_db = Path(td) / "unified.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                conn.execute(
                    "INSERT INTO posts (url, slug, title, clean_title, year,"
                    " content_type, source_site, canonical_key, duration, director,"
                    " release_date, raw_meta) VALUES"
                    " ('https://filmiyin.example/laalo-2025/', 'laalo-2025',"
                    " 'Laalo (2025)', 'Laalo', 2025, 'movie', 'filmiyin',"
                    " 'laalo_2025', '2h 15m', 'Ankit Sakhiya', '2025-01-31', ?)",
                    (self._RAW_META,),
                )
            self._make_staging_db_with_metadata(src_db, with_metadata=False)

            merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            row = self._target_row(tgt_db)
            self.assertEqual(row["duration"], "2h 15m")
            self.assertEqual(row["director"], "Ankit Sakhiya")
            self.assertEqual(row["release_date"], "2025-01-31")
            self.assertEqual(row["raw_meta"], self._RAW_META)

    def test_remerge_with_new_metadata_replaces_stored_values(self):
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "filmiyin.db"
            tgt_db = Path(td) / "unified.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                conn.execute(
                    "INSERT INTO posts (url, slug, title, clean_title, year,"
                    " content_type, source_site, canonical_key, duration, director,"
                    " release_date, raw_meta) VALUES"
                    " ('https://filmiyin.example/laalo-2025/', 'laalo-2025',"
                    " 'Laalo (2025)', 'Laalo', 2025, 'movie', 'filmiyin',"
                    " 'laalo_2025', '1h 30m', 'Old Director', '2024-01-01',"
                    " '{\"old\": true}')")
            self._make_staging_db_with_metadata(src_db)

            merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            row = self._target_row(tgt_db)
            self.assertEqual(row["duration"], "2h 15m")
            self.assertEqual(row["director"], "Ankit Sakhiya")
            self.assertEqual(row["release_date"], "2025-01-31")
            self.assertEqual(row["raw_meta"], self._RAW_META)

    def test_init_db_migrates_an_existing_catalog_to_the_four_columns(self):
        """The live catalog is an existing DB: CREATE TABLE is a no-op there,
        so the four columns must arrive through the `p_cols` ALTER pass."""
        with tempfile.TemporaryDirectory() as td:
            legacy_db = Path(td) / "legacy.db"
            with sqlite3.connect(legacy_db) as conn:
                conn.execute(
                    "CREATE TABLE posts (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " url TEXT UNIQUE NOT NULL, slug TEXT, title TEXT,"
                    " clean_title TEXT, year INTEGER, content_type TEXT,"
                    " cast_names TEXT)")
            fast_fetch.DB_PATH = legacy_db
            fast_fetch.init_db()
            with sqlite3.connect(legacy_db) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
            for col in ("duration", "director", "release_date", "raw_meta"):
                self.assertIn(col, cols)

    def test_unified_source_carries_the_four_fields(self):
        """A source that already uses the unified schema must not drop them
        either — the same gap lived in `_collect_unified_post`."""
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source.db"
            tgt_db = Path(td) / "unified.db"
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            with sqlite3.connect(src_db) as conn:
                conn.execute(
                    "INSERT INTO posts (url, slug, title, clean_title, year,"
                    " content_type, source_site, canonical_key, duration, director,"
                    " release_date, raw_meta) VALUES"
                    " ('https://site.example/laalo/', 'laalo', 'Laalo (2025)',"
                    " 'Laalo', 2025, 'movie', 'site', 'laalo_2025', '2h 15m',"
                    " 'Ankit Sakhiya', '2025-01-31', ?)",
                    (self._RAW_META,),
                )

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertEqual(stats["posts_merged"], 1)
            row = self._target_row(tgt_db)
            self.assertEqual(row["duration"], "2h 15m")
            self.assertEqual(row["director"], "Ankit Sakhiya")
            self.assertEqual(row["release_date"], "2025-01-31")
            self.assertEqual(row["raw_meta"], self._RAW_META)


if __name__ == "__main__":
    unittest.main()
