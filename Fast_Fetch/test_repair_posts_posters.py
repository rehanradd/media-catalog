#!/usr/bin/env python3
"""Poster-only posts repair (2026-12-11): blocked shared poster URLs in
`posts` are restored from the work's own sibling art, else keyless
Cinemeta, else NULL — writing ONLY `poster_url`, skipping adult-flagged
posts entirely. Scratch DB only; the Cinemeta resolver is a stub.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import repair_posts_posters as repair

BAD = "https://image.tmdb.org/t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg"
GOOD = "https://image.tmdb.org/t/p/w500/own-art.jpg"
CINEMETA_POSTER = "https://images.metahub.space/poster/medium/tt1234567/img"

SCHEMA = """
CREATE TABLE posts (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    title TEXT, clean_title TEXT, year INTEGER,
    content_type TEXT, seasons TEXT,
    poster_url TEXT, backdrop_urls TEXT, imdb_rating TEXT,
    genres TEXT, synopsis TEXT,
    is_18_plus INTEGER DEFAULT 0,
    canonical_key TEXT, tmdb_id INTEGER, imdb_id TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


class RepairPostsPostersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "catalog.db"
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._next_id = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add_post(self, *, key, poster=BAD, adult=0, title="Example Film",
                 year=2024, imdb_id=None):
        self._next_id += 1
        post_id = self._next_id
        self.conn.execute(
            "INSERT INTO posts (id, url, title, clean_title, year,"
            " content_type, seasons, poster_url, backdrop_urls, imdb_rating,"
            " genres, synopsis, is_18_plus, canonical_key, tmdb_id, imdb_id,"
            " updated_at) VALUES (?, ?, ?, ?, ?, 'movie', NULL, ?,"
            " '[\"https://cdn/backdrop.jpg\"]', '7.5', '[\"Action\"]',"
            " 'site synopsis', ?, ?, 4242, ?, '2026-01-01 00:00:00')",
            (post_id, f"https://site.example/post-{post_id}/",
             f"{title} ({year})", title, year, poster, adult, key, imdb_id))
        self.conn.commit()
        return post_id

    def row(self, post_id):
        return dict(self.conn.execute(
            "SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone())

    def test_own_art_copied_from_sibling_post(self):
        affected = self.add_post(key="example-film_2024")
        self.add_post(key="example-film_2024", poster=GOOD)
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD],
            resolver=lambda row: self.fail("own art must win over Cinemeta"))
        self.assertEqual(counters["own_art"], 1)
        self.assertEqual(counters["updated"], 1)
        self.assertEqual(self.row(affected)["poster_url"], GOOD)

    def test_cinemeta_writes_poster_only(self):
        affected = self.add_post(key="lonely-film_2024",
                                 imdb_id="tt1234567")
        before = self.row(affected)
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD],
            resolver=lambda row: CINEMETA_POSTER)
        self.assertEqual(counters["cinemeta"], 1)
        after = self.row(affected)
        self.assertEqual(after["poster_url"], CINEMETA_POSTER)
        for column, value in before.items():
            if column != "poster_url":
                self.assertEqual(after[column], value,
                                 f"{column} must not be touched")

    def test_no_match_falls_back_to_null(self):
        affected = self.add_post(key="unknown-film_2024")
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD],
            resolver=lambda row: None)
        self.assertEqual(counters["null"], 1)
        self.assertEqual(counters["no_match"], 1)
        self.assertIsNone(self.row(affected)["poster_url"])

    def test_adult_flagged_post_skipped_entirely(self):
        affected = self.add_post(key="adult-film_2024", adult=1)
        self.add_post(key="adult-film_2024", poster=GOOD)
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD],
            resolver=lambda row: self.fail("adult posts are never resolved"))
        self.assertEqual(counters["skipped_adult"], 1)
        self.assertEqual(counters["updated"], 0)
        self.assertEqual(self.row(affected)["poster_url"], BAD)

    def test_dry_run_counts_exactly_and_writes_nothing(self):
        own = self.add_post(key="own-film_2024")
        self.add_post(key="own-film_2024", poster=GOOD)
        cine = self.add_post(key="cine-film_2024", imdb_id="tt1234567")
        null = self.add_post(key="null-film_2024")
        adult = self.add_post(key="adult-film_2024", adult=1)
        before = {pid: self.row(pid) for pid in (own, cine, null, adult)}
        counters = repair.repair_posts_posters(
            self.conn, dry_run=True, urls=[BAD],
            resolver=lambda row: CINEMETA_POSTER
            if row["imdb_id"] else None)
        self.assertEqual(counters["scanned"], 4)
        self.assertEqual(counters["own_art"], 1)
        self.assertEqual(counters["cinemeta"], 1)
        self.assertEqual(counters["null"], 1)
        self.assertEqual(counters["no_match"], 1)
        self.assertEqual(counters["skipped_adult"], 1)
        self.assertEqual(counters["updated"], 0)
        for pid, snapshot in before.items():
            self.assertEqual(self.row(pid), snapshot,
                             "dry run must write nothing")

    def test_blocked_detection_counts_distinct_keys(self):
        for n in range(10):
            self.add_post(key=f"shared-film-{n}_2024")
        # Ten more posts under ONE key sharing another URL: one work's
        # many pages legitimately share its poster — not blocked.
        for _ in range(10):
            self.add_post(key="one-work_2024",
                          poster="https://cdn/one-work.jpg")
        self.assertEqual(repair.blocked_poster_urls(self.conn), [BAD])

    def test_limit_and_after_id_resume(self):
        first = self.add_post(key="first-film_2024")
        second = self.add_post(key="second-film_2024")
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD], limit=1,
            resolver=lambda row: None)
        self.assertEqual(counters["scanned"], 1)
        self.assertEqual(counters["last_id"], first)
        self.assertIsNone(self.row(first)["poster_url"])
        self.assertEqual(self.row(second)["poster_url"], BAD)
        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD],
            after_id=counters["last_id"], resolver=lambda row: None)
        self.assertEqual(counters["scanned"], 1)
        self.assertEqual(counters["last_id"], second)
        self.assertIsNone(self.row(second)["poster_url"])

    def test_resolver_error_leaves_row_untouched(self):
        affected = self.add_post(key="flaky-film_2024")

        def boom(row):
            raise RuntimeError("cinemeta unreachable")

        counters = repair.repair_posts_posters(
            self.conn, dry_run=False, urls=[BAD], resolver=boom)
        self.assertEqual(counters["errors"], 1)
        self.assertEqual(counters["updated"], 0)
        self.assertEqual(self.row(affected)["poster_url"], BAD)


if __name__ == "__main__":
    unittest.main()
