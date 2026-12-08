#!/usr/bin/env python3
"""Offline unit tests for the merge-code twin fixes (dedup plan §4).

The merge must stop minting new twins for the same film:
  1. An ambiguous fuzzy match whose candidates all resolve to the SAME work
     (under the projector's work_key_for) attaches to one winner instead of
     raising and dropping the post — and journals the choice.
  2. An ambiguous fuzzy match whose candidates are genuinely different
     works still raises (that refusal is load-bearing).
  3. A 0-byte / empty source is never merged (guard).

Every test executes the apply path (save_scraped_data / merge_site_db on a
real temp SQLite DB) and asserts on the resulting rows — a dry-run
classification cannot see execution-time constraint collisions, so none of
these tests stop at classifying.
"""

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


def _payload(url, slug, title, year, site, quality, source_url):
    return {
        "url": url,
        "slug": slug,
        "title": f"{title} ({year})",
        "clean_title": title,
        "year": year,
        "content_type": "movie",
        "source_site": site,
        "releases": [{
            "release_title": f"{title} {quality}",
            "quality": quality,
            "source_site": site,
            "sources": [{
                "source_name": "Direct",
                "service": "cdn",
                "resource_id": slug,
                "source_url": source_url,
                "final_url": source_url,
                "playback_type": "direct",
            }],
        }],
    }


def _insert_twin(conn, url, canonical_key, title, year, site,
                 imdb_id=None, tmdb_id=None):
    """A pre-existing twin row, filed under a differently-spelled key.

    Twins are inserted directly (not via save_scraped_data): the save path
    would fuzzy-attach the second twin to the first, which is exactly the
    behaviour under test. Direct insertion is how the real catalog got its
    twins — legacy slug keys filed before the fuzzy fallback existed.
    """
    cur = conn.execute(
        "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
        " source_site, canonical_key, is_18_plus, is_animated, imdb_id, tmdb_id)"
        " VALUES (?, ?, ?, ?, ?, 'movie', ?, ?, 0, 0, ?, ?)",
        (url, title.lower().replace(" ", "-"), f"{title} ({year})", title,
         year, site, canonical_key, imdb_id, tmdb_id),
    )
    return cur.lastrowid


def _target_posts(tgt_db):
    with sqlite3.connect(tgt_db) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM posts ORDER BY id").fetchall()


def _post_releases(tgt_db, post_id):
    with sqlite3.connect(tgt_db) as conn:
        return conn.execute(
            "SELECT quality FROM releases WHERE post_id = ? ORDER BY quality",
            (post_id,)).fetchall()


def _post_source_urls(tgt_db, post_id):
    with sqlite3.connect(tgt_db) as conn:
        return [r[0] for r in conn.execute(
            "SELECT ds.source_url FROM download_sources ds"
            " JOIN releases r ON r.id = ds.release_id"
            " WHERE r.post_id = ?", (post_id,)).fetchall()]


def _merge_conflicts(tgt_db):
    with sqlite3.connect(tgt_db) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM merge_conflicts ORDER BY id").fetchall()


class MergeUnionTests(unittest.TestCase):
    def test_same_key_twin_unions_releases_and_sources(self):
        # Plan §4 test 1: a twin post with the same key unions its releases
        # and sources into the winner — no duplicate post, no duplicate URL.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            # Target already holds the work (720p from site A).
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.save_scraped_data(
                _payload("https://a.example/my-film", "my-film", "My Film",
                         2024, "sitea", "720p", "https://cdn.example/my-film-720p.mp4"),
                enrich_metadata=False, ensure_db=False)
            # Source carries the same work (same key) with a 1080p print.
            fast_fetch.DB_PATH = src_db
            fast_fetch.save_scraped_data(
                _payload("https://b.example/my-film", "my-film", "My Film",
                         2024, "siteb", "1080p", "https://cdn.example/my-film-1080p.mp4"),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["posts_created"], 0)
            self.assertEqual(stats["posts_conflicted"], 0)
            posts = _target_posts(tgt_db)
            self.assertEqual(len(posts), 1)
            qualities = [r[0] for r in _post_releases(tgt_db, posts[0]["id"])]
            self.assertEqual(sorted(qualities), ["1080p", "720p"])
            urls = _post_source_urls(tgt_db, posts[0]["id"])
            self.assertEqual(len(urls), len(set(urls)))

    def test_second_print_adds_releases(self):
        # Plan §4 test 4: a second print (better quality) for the same work
        # adds its releases instead of being skipped or duplicating the post.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.save_scraped_data(
                _payload("https://a.example/my-film", "my-film", "My Film",
                         2024, "sitea", "480p", "https://cdn.example/my-film-480p.mp4"),
                enrich_metadata=False, ensure_db=False)
            fast_fetch.DB_PATH = src_db
            fast_fetch.save_scraped_data(
                _payload("https://b.example/my-film", "my-film", "My Film",
                         2024, "siteb", "1080p", "https://cdn.example/my-film-1080p.mp4"),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            self.assertEqual(stats["posts_created"], 0)
            posts = _target_posts(tgt_db)
            self.assertEqual(len(posts), 1)
            qualities = [r[0] for r in _post_releases(tgt_db, posts[0]["id"])]
            self.assertEqual(sorted(qualities), ["1080p", "480p"])

    def test_single_fuzzy_candidate_still_attaches(self):
        # The pre-existing single-candidate fuzzy path must keep working:
        # one twin under a legacy key, one incoming page, attaches to it.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                twin_id = _insert_twin(conn, "https://a.example/my-film",
                                       "my-film-2024", "My Film", 2024, "sitea")
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                _payload("https://c.example/my-film", "my-film", "My Film",
                         2024, "sitec", "720p", "https://cdn.example/my-film-720p.mp4"),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["posts_created"], 0)
            self.assertEqual(stats["posts_fuzzy_resolved"], 0)
            posts = _target_posts(tgt_db)
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]["id"], twin_id)

    def test_ambiguous_fuzzy_same_work_resolves_and_journals(self):
        # Plan §4 test 2 (the fix): two twins, same work (no ids, same
        # normalized title+year), different key spellings. The incoming page
        # must attach to one winner — not raise, not create a third twin —
        # and the choice must be journalled, counted separately from
        # conflicts.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                twin_a = _insert_twin(conn, "https://a.example/my-film",
                                      "my-film-2024", "My Film", 2024, "sitea")
                twin_b = _insert_twin(conn, "https://b.example/my-film",
                                      "my.film_2024", "My Film", 2024, "siteb")
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                _payload("https://c.example/my-film", "my-film", "My Film",
                         2024, "sitec", "720p", "https://cdn.example/my-film-720p.mp4"),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            self.assertEqual(stats["posts_merged"], 1)
            self.assertEqual(stats["posts_created"], 0)
            self.assertEqual(stats["posts_conflicted"], 0)
            self.assertEqual(stats["posts_fuzzy_resolved"], 1)
            # No third twin: still exactly the two pre-existing posts.
            posts = _target_posts(tgt_db)
            self.assertEqual(len(posts), 2)
            # Deterministic winner: lowest id (both twins carry no id).
            winner = twin_a
            qualities = [r[0] for r in _post_releases(tgt_db, winner)]
            self.assertEqual(qualities, ["720p"])
            self.assertEqual(_post_releases(tgt_db, twin_b), [])
            # The choice is journalled, greppable by its error prefix.
            rows = _merge_conflicts(tgt_db)
            self.assertEqual(len(rows), 1)
            self.assertTrue(
                rows[0]["error"].startswith(
                    f"fuzzy-ambiguous-resolved-to-{winner}"),
                rows[0]["error"])
            self.assertIn(str(twin_b), rows[0]["error"])

    def test_ambiguous_fuzzy_different_works_still_raises(self):
        # Plan §4 test 3: two candidates that are genuinely different works
        # (different IMDb ids) must still refuse — merging two movies is
        # worse than dropping one. The refusal stays a conflict.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "source_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with sqlite3.connect(tgt_db) as conn:
                _insert_twin(conn, "https://a.example/my-film",
                             "my-film-2024", "My Film", 2024, "sitea",
                             imdb_id="tt1111111")
                _insert_twin(conn, "https://b.example/my-film",
                             "my.film_2024", "My Film", 2024, "siteb",
                             imdb_id="tt2222222")
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.save_scraped_data(
                _payload("https://c.example/my-film", "my-film", "My Film",
                         2024, "sitec", "720p", "https://cdn.example/my-film-720p.mp4"),
                enrich_metadata=False, ensure_db=False)

            stats = merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)

            self.assertEqual(stats["posts_merged"], 0)
            self.assertEqual(stats["posts_created"], 0)
            self.assertEqual(stats["posts_conflicted"], 1)
            self.assertEqual(stats["posts_fuzzy_resolved"], 0)
            # Nothing merged, nothing created: still exactly the two twins.
            self.assertEqual(len(_target_posts(tgt_db)), 2)
            rows = _merge_conflicts(tgt_db)
            self.assertEqual(len(rows), 1)
            self.assertIn("Fuzzy title+year match is ambiguous", rows[0]["error"])

    def test_zero_byte_source_raises(self):
        # Empty-source guard (1/2): a 0-byte file is not a database and must
        # never merge — it raises, so the fleet driver records the site as
        # failed and retries it instead of silently "succeeding" on nothing.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "empty_site.db"
            src_db.write_bytes(b"")
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with self.assertRaises(ValueError) as ctx:
                merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertIn("0 bytes", str(ctx.exception))

    def test_empty_source_no_posts_raises(self):
        # Empty-source guard (2/2): a valid database with no posts is a
        # broken/empty scrape, not a successful merge.
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "empty_site.db"
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = src_db
            fast_fetch.init_db()
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with self.assertRaises(ValueError) as ctx:
                merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertIn("no posts to merge", str(ctx.exception))

    def test_source_without_posts_table_raises(self):
        # A file that passes the family check (it has a sources table) but
        # holds no posts table is not a source database either — the guard
        # names it instead of failing on a bare "no such table: posts".
        with tempfile.TemporaryDirectory() as td:
            src_db = Path(td) / "not_a_source.db"
            with sqlite3.connect(src_db) as conn:
                conn.execute("CREATE TABLE sources (id INTEGER, url TEXT)")
            tgt_db = Path(td) / "unified_catalog.db"
            fast_fetch.DB_PATH = tgt_db
            fast_fetch.init_db()
            with self.assertRaises(ValueError) as ctx:
                merge_catalogs.merge_site_db(src_db, tgt_db, verbose=False)
            self.assertIn("no posts table", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
