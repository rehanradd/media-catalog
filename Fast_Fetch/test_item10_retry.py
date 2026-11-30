#!/usr/bin/env python3
"""Item-10 retry pass tests (2026-11-30).

Covers ``retry_release_less.py`` (audit classification, dry-run purity,
apply idempotency on ledger + staging) and the moviesflix recurrence
fix (a ``links_pending`` page books ``scraped = 2``, capped).

Offline only: in-memory / tmp-file SQLite, no sockets, no live DB.
Fixture shapes mirror the live classes measured 30 Nov 2026
(1,349 release-less posts / 1,240 release-less works).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "importers"))

import fast_fetch  # noqa: E402
import import_moviesflix as mf  # noqa: E402
import retry_release_less as retry  # noqa: E402


LEDGER_SCHEMA = """
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, source_site TEXT, url TEXT UNIQUE,
    title TEXT, raw_meta TEXT);
CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER);
CREATE TABLE sitemap_cache (
    loc TEXT PRIMARY KEY, site TEXT, scraped INTEGER DEFAULT 0,
    attempts INTEGER DEFAULT 0, last_cause TEXT,
    lastmod TEXT, last_attempt REAL);
CREATE TABLE cat_works (id INTEGER PRIMARY KEY, release_count INTEGER);
CREATE TABLE cat_work_sites (work_id INTEGER, post_id INTEGER, source_site TEXT);
CREATE TABLE cat_releases (id INTEGER PRIMARY KEY, work_id INTEGER);
CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT);
"""

STAGING_SCHEMA = """
CREATE TABLE posts (
    canonical_key TEXT PRIMARY KEY, url TEXT, raw_meta TEXT);
CREATE TABLE releases (
    id INTEGER PRIMARY KEY, post_canonical_key TEXT);
CREATE TABLE sitemap_cache (
    loc TEXT PRIMARY KEY, scraped INTEGER DEFAULT 0, error_count INTEGER DEFAULT 0);
"""


def _ledger_fixture():
    """One row per live class (ids are fixture-local, shapes are live)."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(LEDGER_SCHEMA)
    posts = [
        # id, site, url, title, raw_meta
        (1, "moviesflix", "https://moviesflix.casa/movie/a-2026",
         "A (2026)", json.dumps({"links_pending": True})),
        (2, "moviesflix", "https://moviesflix.casa/movie/b-2026",
         "B (2026)", json.dumps({"links_pending": True})),
        (3, "katmoviehd", "https://katmoviehd.mom/star-trek-s4/",
         "Star Trek S4", ""),
        (4, "katmoviehd", "https://katmoviehd.mom/old-page/",
         "Old Page", ""),
        (5, "katmoviehd", "https://katmoviehd.mom/how-to-download/",
         "How To Download ?", ""),
        (6, "mp4moviez", "https://mp4moviez.deal/list/bengali-2014",
         "Download Bengali Movies 2014", ""),
        (7, "themoviebox", "https://themoviebox.xyz/detail/x",
         "Switzerland", json.dumps({"postTitle": "Trailer-Switzerland [Hindi]"})),
        (8, "aryplus", "https://aryplus.tv/title/abc",
         "Cheekh OST", ""),
        (9, "filmyhit", "https://filmyhit.mobile/cam-2022-free-download",
         "CAM (2022) Hindi Dubbed", ""),
        (10, "vegamovies", "https://vegamovies.lat/p/1",
         "Real Movie (2026)", ""),
        (11, "filmyzilla", "https://www.filmyzilla91.com/",
         "filmyzilla.com Bollywood Hollywood Hindi Dubbed Movies filmy", ""),
        (12, "katmoviehd", "https://katmoviehd.mom/real-movie-2026/",
         "Real Movie (2026)", ""),
    ]
    conn.executemany(
        "INSERT INTO posts VALUES (?, ?, ?, ?, ?)", posts)
    # Post 10 has a release (healthy control); post 12's work is the
    # projection-stale case: the post HAS a release but its work is rc0.
    conn.executemany(
        "INSERT INTO releases VALUES (?, ?)", [(1, 10), (2, 12)])
    conn.executemany(
        "INSERT INTO sitemap_cache VALUES (?, ?, ?, ?, ?, ?, ?)", [
            # loc, site, scraped, attempts, last_cause, lastmod, last_attempt
            ("https://katmoviehd.mom/star-trek-s4/", "katmoviehd",
             -1, 1, "parse_no_releases", "2026-11-29", 1.0),
            ("https://katmoviehd.mom/old-page/", "katmoviehd",
             -1, 3, "parse_no_releases", "2026-11-20", 1.0),
            ("https://katmoviehd.mom/real-movie-2026/", "katmoviehd",
             -1, 3, "parse_error", "2026-11-20", 1.0),
        ])
    conn.executemany(
        "INSERT INTO cat_works VALUES (?, ?)",
        [(100, 0), (101, 0), (102, 0), (103, 5)])
    conn.executemany(
        "INSERT INTO cat_work_sites VALUES (?, ?, ?)", [
            (100, 1, "moviesflix"),
            (101, 3, "katmoviehd"),
            (102, 12, "katmoviehd"),
            (103, 10, "vegamovies"),
        ])
    conn.execute(
        "INSERT INTO cat_projection_meta VALUES ('projected_at', 'x')")
    conn.commit()
    return conn


def _staging_fixture():
    conn = sqlite3.connect(":memory:")
    conn.executescript(STAGING_SCHEMA)
    conn.executemany(
        "INSERT INTO posts VALUES (?, ?, ?)", [
            ("a-2026", "https://moviesflix.casa/movie/a-2026",
             json.dumps({"links_pending": True})),
            ("b-2026", "https://moviesflix.casa/movie/b-2026",
             json.dumps({"links_pending": True})),
            ("c-2026", "https://moviesflix.casa/movie/c-2026",
             json.dumps({"links_pending": True})),
            ("d-2026", "https://moviesflix.casa/movie/d-2026",
             json.dumps({"links_pending": False})),
        ])
    conn.executemany(
        "INSERT INTO sitemap_cache VALUES (?, ?, ?)", [
            ("https://moviesflix.casa/movie/a-2026", 1, 0),
            ("https://moviesflix.casa/movie/b-2026", 0, 0),
            ("https://moviesflix.casa/movie/c-2026", -1, 3),
            ("https://moviesflix.casa/movie/d-2026", 1, 0),
        ])
    conn.commit()
    return conn


def _pending_post(canonical_key="a-2026", pending=True):
    return {
        "canonical_key": canonical_key,
        "title": "A (2026)",
        "clean_title": "A",
        "year": 2026,
        "media_type": "movie",
        "poster_url": None,
        "backdrop_url": None,
        "backdrop_urls": None,
        "imdb_id": None,
        "tmdb_id": None,
        "imdb_rating": None,
        "synopsis": None,
        "genres": None,
        "director": None,
        "cast_names": None,
        "duration": None,
        "release_date": None,
        "languages": None,
        "industry": None,
        "country": None,
        "seasons": None,
        "url": f"https://moviesflix.casa/movie/{canonical_key}",
        "slug": canonical_key,
        "is_18_plus": 0,
        "is_animated": 0,
        "releases": [],
        "raw_meta": {"site": "moviesflix", "links_pending": pending},
    }


class ParityTests(unittest.TestCase):
    def test_transient_set_matches_fast_fetch(self):
        self.assertEqual(retry.TRANSIENT_CRAWL_CAUSES,
                         fast_fetch.TRANSIENT_CRAWL_CAUSES)

    def test_max_attempts_matches_fast_fetch(self):
        self.assertEqual(retry.MAX_CRAWL_ATTEMPTS,
                         fast_fetch.MAX_CRAWL_ATTEMPTS)


class JunkRuleTests(unittest.TestCase):
    def test_homepage_and_info_pages(self):
        cases = [
            ("https://www.filmyzilla91.com/", "filmyzilla.com ...", "filmyzilla"),
            ("https://katmoviehd.mom/how-to-download/", "How To Download ?", "katmoviehd"),
            ("https://katmoviehd.mom/join-whatsapp-group-2/", "Join TeleGram Channel", "katmoviehd"),
            ("https://katmoviehd.mom/trailer-latest/", "Trailer latest", "katmoviehd"),
            ("https://www.filmyzilla91.com/more-movies-websites.html",
             "More Movies Downloads Website Filmyzilla", "filmyzilla"),
            ("https://ww16.katmoviehd.fit/katmoviehd-com/?sub1=x",
             "katmoviehd.fit - This website is for sale!", "katmoviehd"),
            ("https://new17.hdhub4u.cl/xmlrpc.php?rsd",
             "Xmlrpc.Php?Rsd", "hdhub4u"),
        ]
        for url, title, site in cases:
            with self.subTest(url=url):
                self.assertIsNotNone(retry.is_junk_post(url, title, site, ""))

    def test_parked_domain_title(self):
        self.assertIsNotNone(retry.is_junk_post(
            "https://ww16.katmoviehd.nl/trailer-latest/?sub1=x",
            "katmoviehd.nl - katmoviehd Resources and Information.",
            "katmoviehd", ""))

    def test_trailer_and_ost_pages(self):
        self.assertEqual("trailer-page", retry.is_junk_post(
            "https://themoviebox.xyz/detail/x", "Switzerland", "themoviebox",
            json.dumps({"postTitle": "Trailer-Switzerland [Hindi]"})))
        self.assertEqual("ost-page", retry.is_junk_post(
            "https://aryplus.tv/title/abc", "Cheekh OST", "aryplus", ""))

    def test_category_listings(self):
        for title in ("Hollywood Hindi Dubbed Movies", "Bollywood Movies",
                      "Tamil Movies", "Download Bengali Movies 2014",
                      "Hollywood Movies In Hindi Dubbed",
                      "Hollywood Hindi Dubbed Movies (below",
                      "New Bollywood Movies", "New Hindi Bollywood Movies",
                      "Bollywwood Movies"):
            with self.subTest(title=title):
                self.assertEqual("category-listing", retry.is_junk_post(
                    "https://mp4moviez.deal/list/x", title, "mp4moviez", ""))

    def test_real_titles_are_not_junk(self):
        for url, title, site in [
            ("https://moviesflix.casa/movie/stop-2025-gujarati-hdtc-300mb-480p-720p-1080p",
             "Stop", "moviesflix"),
            ("https://filmyhit.mobile/cam-2022-hindi-dubbed-free-download",
             "CAM (2022) Hindi Dubbed", "filmyhit"),
            ("https://m1.multimovies.courses/movie/wonder-woman-1984-785",
             "Wonder Woman 1984", "multimovies"),
            ("https://mp4moviez.deal/yan-jia-master", "Yan Jia Master", "mp4moviez"),
        ]:
            with self.subTest(title=title):
                self.assertIsNone(retry.is_junk_post(url, title, site, ""))


class AuditTests(unittest.TestCase):
    def test_classification_counts(self):
        conn = _ledger_fixture()
        try:
            rep = retry.audit_ledger(conn)
        finally:
            conn.close()
        # 12 posts, 2 with releases -> 10 release-less.
        self.assertEqual(rep["posts_no_rel"], 10)
        self.assertEqual(len(rep["pending_moviesflix"]), 2)
        self.assertEqual(len(rep["queue_eligible"]), 1)   # post 3
        # Only post 4: post 12's queue row is exhausted too, but post 12
        # HAS a release, so the reset scope (release-less posts only)
        # correctly skips it.
        self.assertEqual(len(rep["queue_exhausted"]), 1)
        self.assertEqual(rep["junk"], {
            "info-page": 1, "category-listing": 1,
            "trailer-page": 1, "ost-page": 1, "homepage": 1,
        })
        self.assertEqual(rep["manual_by_site"], {"filmyhit": 1})
        # Work 102 is projection-stale: its post has a release.
        self.assertEqual(rep["stale_works"], [102])
        self.assertEqual(rep["works_no_rel"], 3)
        # Only posts 1 and 3 have work rows in this fixture; the other
        # 8 release-less posts are orphans.
        self.assertEqual(rep["orphan_posts"], 8)

    def test_audit_writes_nothing(self):
        conn = _ledger_fixture()
        try:
            before = "\n".join(conn.iterdump())
            retry.audit_ledger(conn)
            self.assertEqual(before, "\n".join(conn.iterdump()))
        finally:
            conn.close()

    def test_site_filter(self):
        conn = _ledger_fixture()
        try:
            rep = retry.audit_ledger(conn, site="filmyhit")
        finally:
            conn.close()
        self.assertEqual(rep["posts_no_rel"], 1)
        self.assertEqual(rep["manual_by_site"], {"filmyhit": 1})


class ApplyLedgerTests(unittest.TestCase):
    def test_reset_only_exhausted_rows_and_idempotent(self):
        conn = _ledger_fixture()
        try:
            first = retry.apply_ledger(conn)
            self.assertEqual(first, 1)
            attempts = dict(conn.execute(
                "SELECT loc, attempts FROM sitemap_cache").fetchall())
            self.assertEqual(attempts["https://katmoviehd.mom/old-page/"], 0)
            # The eligible row (attempts=1) is untouched.
            self.assertEqual(
                attempts["https://katmoviehd.mom/star-trek-s4/"], 1)
            # The exhausted row for post 12 (which HAS a release) is out
            # of scope and keeps its budget spent.
            self.assertEqual(
                attempts["https://katmoviehd.mom/real-movie-2026/"], 3)
            conn.commit()
            self.assertEqual(retry.apply_ledger(conn), 0)
        finally:
            conn.close()

    def test_apply_leaves_posts_and_releases_alone(self):
        conn = _ledger_fixture()
        try:
            before_posts = conn.execute(
                "SELECT COUNT(*) FROM posts").fetchone()[0]
            before_releases = conn.execute(
                "SELECT COUNT(*) FROM releases").fetchone()[0]
            retry.apply_ledger(conn)
            self.assertEqual(before_posts, conn.execute(
                "SELECT COUNT(*) FROM posts").fetchone()[0])
            self.assertEqual(before_releases, conn.execute(
                "SELECT COUNT(*) FROM releases").fetchone()[0])
        finally:
            conn.close()

    def test_locs_scope_respects_classification(self):
        # The raw scope would reset post 4's row; scoping to an empty
        # classified set (the live case: both exhausted rows are junk)
        # resets nothing, and scoping to post 4 resets exactly it.
        conn = _ledger_fixture()
        try:
            self.assertEqual(retry.apply_ledger(conn, locs=[]), 0)
            self.assertEqual(retry.apply_ledger(
                conn, locs=["https://katmoviehd.mom/old-page/"]), 1)
            conn.commit()
            self.assertEqual(retry.apply_ledger(
                conn, locs=["https://katmoviehd.mom/old-page/"]), 0)
        finally:
            conn.close()


class ApplyStagingTests(unittest.TestCase):
    def test_audit_staging(self):
        conn = _staging_fixture()
        try:
            rep = retry.audit_staging(conn)
        finally:
            conn.close()
        self.assertEqual(rep["pending"], 3)
        self.assertEqual(rep["requeueable"], 1)     # a-2026 (scraped=1)
        self.assertEqual(rep["already_queued"], 1)  # b-2026 (scraped=0)
        self.assertEqual(rep["parked_terminal"], 1)  # c-2026 (errors=3)

    def test_requeue_and_idempotent(self):
        conn = _staging_fixture()
        try:
            first = retry.apply_staging(conn)
            self.assertEqual(first, 1)
            self.assertEqual(conn.execute(
                "SELECT scraped FROM sitemap_cache"
                " WHERE loc = 'https://moviesflix.casa/movie/a-2026'"
            ).fetchone()[0], 0)
            # Terminal row (errors=3) and already-queued row untouched.
            self.assertEqual(conn.execute(
                "SELECT scraped FROM sitemap_cache"
                " WHERE loc = 'https://moviesflix.casa/movie/c-2026'"
            ).fetchone()[0], -1)
            conn.commit()
            self.assertEqual(retry.apply_staging(conn), 0)
        finally:
            conn.close()


class MoviesflixPendingMarkTests(unittest.TestCase):
    def _staging_db(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def _mark(self, db_path, canonical_key):
        conn = sqlite3.connect(db_path, timeout=60)
        try:
            row = conn.execute(
                "SELECT scraped, raw_json FROM sitemap_cache WHERE loc = ?",
                (f"https://moviesflix.casa/movie/{canonical_key}",)).fetchone()
            return row[0], json.loads(row[1]) if row and row[1] else {}
        finally:
            conn.close()

    def test_pending_page_books_retryable_then_parks(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 2)
        self.assertEqual(payload["status"], "links_pending")
        self.assertEqual(payload["pending_retries"], 1)
        # Second pending save: still retryable, counter at 2.
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 2)
        self.assertEqual(payload["pending_retries"], 2)
        # Third pending save: budget spent, parks as done-pending.
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["pending_retries"], 3)

    def test_page_that_gains_links_books_done(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        self.assertEqual(self._mark(db_path, "a-2026")[0], 2)
        record = _pending_post("a-2026", pending=False)
        record["releases"] = [{
            "label": "A (2026) [720p]", "quality": "720p",
            "resolution": "720p", "size_bytes": 123,
            "codec": None, "season_number": None, "episode_number": None,
            "audio_languages": None, "bridge_url": record["url"],
            "origin_url": record["url"], "raw_meta": {},
            "sources": [{
                "source_name": "moviesflix", "service": "mfdl.store",
                "resource_id": "0",
                "source_url": "https://mfdl.store/download/a?v=0",
                "final_url": "https://mfdl.store/download/a?v=0",
                "playback_type": "download", "status": "unverified",
                "is_temporary": 0, "quality": "720p",
                "last_checked": None,
            }],
        }]
        mf.export_staging(db_path, [record])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["pending_retries"], 0)

    def test_non_pending_page_still_books_done(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("b-2026", pending=False)])
        scraped, payload = self._mark(db_path, "b-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["status"], "ok")


if __name__ == "__main__":
    unittest.main()
