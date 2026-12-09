#!/usr/bin/env python3
"""
test_desicinemas.py — Offline Unit Tests for DesiCinemas Importer & HLS Resolver
"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from import_desicinemas import (
    LEGAL_MEDIA_TYPES,
    PENDING_SELECT,
    QUEUED_SCRAPE_STATES,
    SITE,
    clean_desicinemas_title,
    extract_groundbanks_links,
    extract_trailer_youtube_id,
    init_staging_db,
    is_adult_content,
    normalize_media_type,
    parse_desicinemas_content,
    save_post_to_staging,
    scrape_post_item,
    slug_from_url,
    sync_sitemaps,
    unpack_dean_edwards,
)


class TestDesiCinemasImporter(unittest.TestCase):
    def test_clean_desicinemas_title_movie(self):
        raw = "Auron Mein Kahan Dum Tha (HD)"
        title, year, s_num, e_num, q, langs, mtype, key = clean_desicinemas_title(
            raw, "https://www.desicinemas.pk/movies/auron-mein-kahan-dum-tha/"
        )
        self.assertEqual(title, "Auron Mein Kahan Dum Tha")
        self.assertEqual(q, "HD")
        self.assertIsNone(s_num)
        self.assertIsNone(e_num)
        self.assertEqual(mtype, "movie")
        self.assertEqual(key, "auron-mein-kahan-dum-tha")

    def test_clean_desicinemas_title_with_year_and_lang(self):
        raw = "Pind Aala School (Punjabi) (HD) 2024"
        title, year, s_num, e_num, q, langs, mtype, key = clean_desicinemas_title(
            raw, "https://www.desicinemas.pk/movies/pind-aala-school/"
        )
        self.assertEqual(title, "Pind Aala School")
        self.assertEqual(year, 2024)
        self.assertEqual(langs, "Punjabi")
        self.assertEqual(q, "HD")
        self.assertEqual(mtype, "movie")
        self.assertEqual(key, "pind-aala-school-2024")

    def test_clean_desicinemas_title_episode(self):
        raw = "24 India Season 2 Episode 10"
        title, year, s_num, e_num, q, langs, mtype, key = clean_desicinemas_title(
            raw, "https://www.desicinemas.pk/episode/24-india-season-2-episode-10/"
        )
        self.assertEqual(title, "24 India")
        self.assertEqual(s_num, 2)
        self.assertEqual(e_num, 10)
        # D1: an episode page describes a series; 'episode' is not a catalog type.
        self.assertEqual(mtype, "series")
        self.assertIn(mtype, LEGAL_MEDIA_TYPES)
        self.assertEqual(key, "24-india-s02e10")

    def test_normalize_media_type(self):
        self.assertEqual(normalize_media_type("episode"), "series")
        self.assertEqual(normalize_media_type("series"), "series")
        self.assertEqual(normalize_media_type("complete_season"), "complete_season")
        self.assertEqual(normalize_media_type("ongoing_season"), "ongoing_season")
        self.assertEqual(normalize_media_type(None), "movie")
        self.assertEqual(normalize_media_type("cartoon"), "movie")
        for value in ("episode", "season", "anime", None, ""):
            self.assertIn(normalize_media_type(value), LEGAL_MEDIA_TYPES)

    def test_slug_from_url(self):
        self.assertEqual(
            slug_from_url("https://www.desicinemas.pk/movies/auron-mein-kahan-dum-tha/"),
            "movies/auron-mein-kahan-dum-tha",
        )

    def test_adult_filter(self):
        self.assertTrue(is_adult_content("Hotshots 18+ Sensual Web Series"))
        self.assertTrue(is_adult_content("Ullu Erotic Video"))
        self.assertTrue(is_adult_content("Kooku Uncensored Romance"))
        self.assertFalse(is_adult_content("Auron Mein Kahan Dum Tha (HD)"))
        self.assertFalse(is_adult_content("Pind Aala School (Punjabi)"))

    def test_unpack_dean_edwards(self):
        # Realistic packed string from peytonepre.com
        sample_packed = """
        eval(function(p,a,c,k,e,d){while(c--)if(k[c])p=p.replace(new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}('4 0="3://1.2/5/6.7";',8,8,'stream_url|example|com|https|var|hls|master|m3u8'.split('|')))
        """
        unpacked = unpack_dean_edwards(sample_packed)
        self.assertIn("https://example.com/hls/master.m3u8", unpacked)

    def test_parse_desicinemas_content(self):
        sample_html = """
        <header><h1 class="Title">Auron Mein Kahan Dum Tha (HD)</h1></header>
        <div class="Description"><p>Two lovers are separated by fate.</p></div>
        <p class="Director"><span>Director:</span> <tt class="tt-at"><a href="https://example.com/dir">Neeraj Pandey</a></tt></p>
        <p class="Cast"><span>Cast:</span> <a href="https://example.com/c1">Ajay Devgn</a>, <a href="https://example.com/c2">Tabu</a></p>
        <p class="Genre"><span>Genre:</span> <a href="https://example.com/g1">Drama</a>, <a href="https://example.com/g2">Romance</a></p>
        <img data-src="//image.tmdb.org/t/p/original/jlnnwItfF1DsItXvAFJGRF6d985.jpg" />
        <img data-src="//image.tmdb.org/t/p/w1280/backdrop123.jpg" />
        <a href="https://www.imdb.com/title/tt1234567/">IMDb</a>
        <iframe src="https://www.desicinemas.pk/?trembed=0&#038;trid=1387&trtype=1"></iframe>
        """
        imdb_id, tmdb_id, poster, backdrop, synopsis, director, cast_names, genres, trembed_urls, direct_iframes, year = parse_desicinemas_content(
            sample_html, "https://www.desicinemas.pk/movies/auron-mein-kahan-dum-tha/"
        )
        self.assertEqual(imdb_id, "tt1234567")
        self.assertIn("jlnnwItfF1DsItXvAFJGRF6d985.jpg", poster)
        self.assertIn("backdrop123.jpg", backdrop)
        self.assertEqual(synopsis, "Two lovers are separated by fate.")
        self.assertEqual(director, "Neeraj Pandey")
        self.assertIn("Ajay Devgn", cast_names)
        self.assertIn("Drama", genres)
        self.assertEqual(len(trembed_urls), 1)
        self.assertIn("trembed=0", trembed_urls[0])
        self.assertEqual(len(direct_iframes), 0)
        # No <span class="Date"> in this fixture: no page year.
        self.assertIsNone(year)

    def test_parse_desicinemas_content_reads_date_span_year(self):
        # Live proof (DB checkup fix #9): "Next Goal Wins (HD)" carries no
        # year in its <h1>, but the DooPlay meta block does —
        # <span class="Date">2023</span> beside <span class="Time">.
        sample_html = """
        <a href="javascript:void(0)"><h1 class="Title">Next Goal Wins (HD)</h1></a>
        <img data-src="//image.tmdb.org/t/p/original/riuTxOEKQ9lfvSan2vwaOPipwtr.jpg" />
        <span class="Date">2023</span>
        <span class="Time">1h 44m</span>
        <div class="Description"><p>Next Goal Wins watch online full movie download.</p></div>
        """
        *_, year = parse_desicinemas_content(
            sample_html, "https://www.desicinemas.pk/movies/awnext-goal-wins-n-t/"
        )
        self.assertEqual(year, 2023)

    def test_parse_desicinemas_content_rejects_bad_date_years(self):
        # 1899 is not a 19xx/20xx token for the regex; 2099 matches the
        # pattern but fails the 1900..current-year range check.
        for date_year in ("1899", "2099"):
            sample_html = (
                '<h1 class="Title">Some Film (HD)</h1>'
                f'<span class="Date">{date_year}</span>'
            )
            *_, year = parse_desicinemas_content(
                sample_html, "https://www.desicinemas.pk/movies/some-film/"
            )
            self.assertIsNone(year, f"Date {date_year} must not become a year")

    def test_scrape_post_item_year_falls_back_to_date_span(self):
        # The 4,719 NULL-year desicinemas rows: the title has no year, the
        # Date span does. The scrape must carry it into the post.
        html = """
        <a href="javascript:void(0)"><h1 class="Title">Next Goal Wins (HD)</h1></a>
        <span class="Date">2023</span>
        <span class="Time">1h 44m</span>
        <div class="Description"><p>Next Goal Wins watch online.</p></div>
        """

        class StubClient:
            def get_text(self, loc, referer=None, timeout=None):
                return (200, None, html, None)

        result = scrape_post_item(
            ("https://www.desicinemas.pk/movies/awnext-goal-wins-n-t/",
             None, "awnext-goal-wins-n-t"),
            StubClient(), unwrap_bridges=False)
        self.assertTrue(result["success"])
        self.assertEqual(result["post"]["year"], 2023)

    def test_scrape_post_item_title_year_wins_over_date_span(self):
        # When the <h1> itself carries a year, it wins over the Date span.
        html = """
        <a href="javascript:void(0)"><h1 class="Title">Pind Aala School (Punjabi) (HD) 2024</h1></a>
        <span class="Date">2023</span>
        <div class="Description"><p>A school comedy.</p></div>
        """

        class StubClient:
            def get_text(self, loc, referer=None, timeout=None):
                return (200, None, html, None)

        result = scrape_post_item(
            ("https://www.desicinemas.pk/movies/pind-aala-school/",
             None, "pind-aala-school"),
            StubClient(), unwrap_bridges=False)
        self.assertTrue(result["success"])
        self.assertEqual(result["post"]["year"], 2024)

    def test_db_init_and_save(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = Path(tf.name)

        try:
            init_staging_db(db_path)

            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 0);",
                    ("https://www.desicinemas.pk/movies/test-film/", "test-film"),
                )

            res = {
                "loc": "https://www.desicinemas.pk/movies/test-film/",
                "success": True,
                "post": {
                    "canonical_key": "test-film-2024",
                    "title": "Test Film (HD)",
                    "clean_title": "Test Film",
                    "year": 2024,
                    "media_type": "movie",
                    "imdb_id": "tt9876543",
                    "tmdb_id": "1083590",
                    "poster_url": "https://image.tmdb.org/t/p/original/poster.jpg",
                    "backdrop_url": "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
                    "synopsis": "A test synopsis.",
                },
                "releases": [
                    {
                        "label": "Test Film [HD]",
                        "quality": "HD",
                        "resolution": "720p",
                        "size_bytes": None,
                        "codec": None,
                        "season_number": None,
                        "episode_number": None,
                        "audio_languages": "Hindi",
                        "bridge_url": "https://www.desicinemas.pk/?trembed=0&trid=99&trtype=1",
                        "sources": [
                            {
                                "source_name": "⚡ Peytonepre Direct HLS Stream",
                                "service": "peytonepre_hls",
                                "resource_id": "sample123",
                                "source_url": "https://peytonepre.com/embed/sample123",
                                "final_url": "https://cdn.example.com/stream/master.m3u8",
                                "is_temporary": 1,
                            }
                        ],
                    }
                ],
            }

            save_post_to_staging(db_path, res)

            with sqlite3.connect(str(db_path)) as conn:
                p_row = conn.execute(
                    "SELECT clean_title, year, imdb_id, media_type, url, slug, source_site"
                    " FROM posts WHERE canonical_key = 'test-film-2024';"
                ).fetchone()
                self.assertIsNotNone(p_row)
                self.assertEqual(p_row[0], "Test Film")
                self.assertEqual(p_row[1], 2024)
                self.assertEqual(p_row[2], "tt9876543")
                self.assertEqual(p_row[3], "movie")
                # D1: provenance columns are filled even when the caller only
                # knows the page URL.
                self.assertEqual(p_row[4], "https://www.desicinemas.pk/movies/test-film/")
                self.assertEqual(p_row[5], "movies/test-film")
                self.assertEqual(p_row[6], SITE)
                self.assertIn(p_row[3], LEGAL_MEDIA_TYPES)

                rel_row = conn.execute("SELECT quality, bridge_url FROM releases WHERE post_canonical_key = 'test-film-2024';").fetchone()
                self.assertIsNotNone(rel_row)
                self.assertEqual(rel_row[0], "HD")

                src_row = conn.execute("SELECT source_name, service, final_url FROM sources;").fetchone()
                self.assertIsNotNone(src_row)
                self.assertIn("Direct HLS Stream", src_row[0])
                self.assertEqual(src_row[1], "peytonepre_hls")
                self.assertIn("master.m3u8", src_row[2])

                cache_row = conn.execute("SELECT scraped FROM sitemap_cache WHERE loc = 'https://www.desicinemas.pk/movies/test-film/';").fetchone()
                self.assertEqual(cache_row[0], 1)
        finally:
            if os.path.exists(str(db_path)):
                os.remove(str(db_path))


class TestDesiCinemasProvenance(unittest.TestCase):
    """D1: legacy staging rows must gain site, url, slug, and a legal media type."""

    LEGACY_SCHEMA = """
    CREATE TABLE posts (
        canonical_key TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        clean_title TEXT NOT NULL,
        year INTEGER,
        media_type TEXT,
        poster_url TEXT,
        backdrop_url TEXT,
        imdb_id TEXT,
        tmdb_id TEXT,
        synopsis TEXT,
        is_18_plus INTEGER DEFAULT 0,
        scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        raw_meta TEXT
    );
    """

    def _legacy_db(self, db_path: Path):
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sitemap_cache ("
                "loc TEXT PRIMARY KEY, lastmod TEXT, slug TEXT, scraped INTEGER DEFAULT 0,"
                "raw_json TEXT, error_count INTEGER DEFAULT 0);"
            )
            conn.execute(self.LEGACY_SCHEMA)
            conn.execute(
                "INSERT INTO posts (canonical_key, title, clean_title, year, media_type, raw_meta)"
                " VALUES (?, ?, ?, ?, ?, ?);",
                (
                    "24-india-s02e10", "24 India Season 2 Episode 10", "24 India", None, "episode",
                    json.dumps({"loc": "https://www.desicinemas.pk/episode/24-india-season-2-episode-10/"}),
                ),
            )
            conn.commit()

    def test_legacy_rows_are_repaired_and_read(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = Path(tf.name)
        try:
            self._legacy_db(db_path)
            init_staging_db(db_path)  # additive migration

            with sqlite3.connect(str(db_path)) as conn:
                cols = [r[1] for r in conn.execute("PRAGMA table_info(posts);").fetchall()]
                for needed in ("url", "slug", "source_site"):
                    self.assertIn(needed, cols)
                row = conn.execute(
                    "SELECT url, slug, source_site, media_type, canonical_key FROM posts;"
                ).fetchone()
                self.assertEqual(row[0], "https://www.desicinemas.pk/episode/24-india-season-2-episode-10/")
                self.assertEqual(row[1], "episode/24-india-season-2-episode-10")
                self.assertEqual(row[2], SITE)
                self.assertEqual(row[3], "series")
                self.assertIn(row[3], LEGAL_MEDIA_TYPES)
                # Zero data loss: the identity key and raw_meta survived.
                self.assertEqual(row[4], "24-india-s02e10")
                self.assertIn(
                    "24-india-season-2-episode-10",
                    conn.execute("SELECT raw_meta FROM posts;").fetchone()[0],
                )

                # Idempotent: a second migration changes nothing.
                before = conn.execute(
                    "SELECT url, slug, source_site, media_type FROM posts;"
                ).fetchone()
            init_staging_db(db_path)
            with sqlite3.connect(str(db_path)) as conn:
                after = conn.execute(
                    "SELECT url, slug, source_site, media_type FROM posts;"
                ).fetchone()
            self.assertEqual(before, after)

            # The importer can still read its own (now migrated) table.
            save_post_to_staging(db_path, {
                "loc": "https://www.desicinemas.pk/episode/24-india-season-2-episode-10/",
                "success": True,
                "post": {
                    "canonical_key": "24-india-s02e10",
                    "title": "24 India Season 2 Episode 10",
                    "clean_title": "24 India",
                    "year": None,
                    "media_type": "series",
                },
                "releases": [],
            })
            with sqlite3.connect(str(db_path)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM posts;").fetchone()[0], 1)
        finally:
            if os.path.exists(str(db_path)):
                os.remove(str(db_path))


class TestDesiCinemasScrapeState(unittest.TestCase):
    """D4: the retired scraped=2 state is never written and never strands a page."""

    def test_skip_marks_needs_review_and_legacy_two_is_drained(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = Path(tf.name)
        try:
            init_staging_db(db_path)
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 0);",
                    ("https://www.desicinemas.pk/movies/skipped-film/", "skipped-film"),
                )
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 2);",
                    ("https://www.desicinemas.pk/movies/legacy-parked/", "legacy-parked"),
                )
                conn.commit()

            save_post_to_staging(db_path, {
                "loc": "https://www.desicinemas.pk/movies/skipped-film/",
                "skipped": True,
            })

            with sqlite3.connect(str(db_path)) as conn:
                state = conn.execute(
                    "SELECT scraped FROM sitemap_cache WHERE loc = ?;",
                    ("https://www.desicinemas.pk/movies/skipped-film/",),
                ).fetchone()[0]
                self.assertEqual(state, -1)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 2;").fetchone()[0], 1
                )
                drained = [
                    row[0]
                    for row in conn.execute(PENDING_SELECT, QUEUED_SCRAPE_STATES).fetchall()
                ]
                self.assertIn("https://www.desicinemas.pk/movies/legacy-parked/", drained)
                self.assertNotIn("https://www.desicinemas.pk/movies/skipped-film/", drained)
        finally:
            if os.path.exists(str(db_path)):
                os.remove(str(db_path))


class TestDesiCinemasPoisonUrlAndSitemaps(unittest.TestCase):
    """23 Nov 2026: the live sitemap carries a malformed loc that failed
    every fleet run and was re-queued forever; and the audit's '1 post vs
    1,001 sitemap URLs' assumed the importer sees one sitemap file, while
    the live index carries numbered movies/episodes sitemaps too."""

    POISON_LOC = "https://www.desicinemas.pk/movies/sound-of-%20AndyDay%20tvdom/"

    def _db(self):
        tf = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db_path = Path(tf.name)
        self.addCleanup(lambda: os.path.exists(str(db_path)) and os.remove(str(db_path)))
        init_staging_db(db_path)
        return db_path

    def test_repeated_failure_parks_poison_url(self):
        db_path = self._db()
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 0);",
                (self.POISON_LOC, "sound-of-%20AndyDay%20tvdom"),
            )
            conn.commit()
        failed = {"loc": self.POISON_LOC, "success": False, "reason": "http_404"}
        for attempt in (1, 2):
            save_post_to_staging(db_path, failed)
            with sqlite3.connect(str(db_path)) as conn:
                scraped, errors = conn.execute(
                    "SELECT scraped, error_count FROM sitemap_cache WHERE loc = ?;",
                    (self.POISON_LOC,),
                ).fetchone()
            self.assertEqual(scraped, 0, f"attempt {attempt} must stay queued")
            self.assertEqual(errors, attempt)
        save_post_to_staging(db_path, failed)
        with sqlite3.connect(str(db_path)) as conn:
            scraped, errors = conn.execute(
                "SELECT scraped, error_count FROM sitemap_cache WHERE loc = ?;",
                (self.POISON_LOC,),
            ).fetchone()
            self.assertEqual(errors, 3)
            self.assertEqual(scraped, -1)
            drained = [row[0] for row in conn.execute(PENDING_SELECT, QUEUED_SCRAPE_STATES).fetchall()]
        self.assertNotIn(self.POISON_LOC, drained)

    def test_sync_discovers_numbered_sitemaps(self):
        index_xml = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.desicinemas.pk/page-sitemap.xml</loc><lastmod>2025-01-11T20:09:41+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/movies-sitemap.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/movies-sitemap2.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/movies-sitemap3.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/series-sitemap.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/episodes-sitemap.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/episodes-sitemap2.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/cast-sitemap.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
<sitemap><loc>https://www.desicinemas.pk/seasons-sitemap.xml</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></sitemap>
</sitemapindex>"""

        def urlset(*locs):
            body = "".join(
                f"<url><loc>{loc}</loc><lastmod>2026-11-22T18:22:23+00:00</lastmod></url>"
                for loc in locs)
            return f'<?xml version="1.0" encoding="UTF-8"?><urlset>{body}</urlset>'

        pages = {
            "https://www.desicinemas.pk/movies-sitemap.xml": urlset(
                "https://www.desicinemas.pk/movies/film-one/",
                "https://www.desicinemas.pk/movies/film-two/"),
            "https://www.desicinemas.pk/movies-sitemap2.xml": urlset(
                "https://www.desicinemas.pk/movies/film-three/"),
            "https://www.desicinemas.pk/movies-sitemap3.xml": urlset(
                "https://www.desicinemas.pk/movies/film-four/"),
            "https://www.desicinemas.pk/series-sitemap.xml": urlset(
                "https://www.desicinemas.pk/series/show-one/"),
            "https://www.desicinemas.pk/episodes-sitemap.xml": urlset(
                "https://www.desicinemas.pk/episode/show-one-episode-1/"),
            "https://www.desicinemas.pk/episodes-sitemap2.xml": urlset(
                "https://www.desicinemas.pk/episode/show-one-episode-2/"),
        }

        class StubClient:
            def get_text(self, url, referer=None, timeout=None):
                if url.endswith("/sitemap_index.xml"):
                    return (200, url, index_xml, {})
                return (200, url, pages.get(url, ""), {})

        db_path = self._db()
        queued = sync_sitemaps(StubClient(), db_path,
                               base_url="https://www.desicinemas.pk")
        self.assertEqual(queued, 7)
        with sqlite3.connect(str(db_path)) as conn:
            locs = {row[0] for row in conn.execute("SELECT loc FROM sitemap_cache;").fetchall()}
        self.assertEqual(locs, {
            "https://www.desicinemas.pk/movies/film-one/",
            "https://www.desicinemas.pk/movies/film-two/",
            "https://www.desicinemas.pk/movies/film-three/",
            "https://www.desicinemas.pk/movies/film-four/",
            "https://www.desicinemas.pk/series/show-one/",
            "https://www.desicinemas.pk/episode/show-one-episode-1/",
            "https://www.desicinemas.pk/episode/show-one-episode-2/",
        })


#: Live Dalimb post shape (2026-12-09, Frankfurt): 3 groundbanks bridges,
#: text "Click Here", NO trembed iframe, NO tvlogy string, trailer embed.
DALIMB_GROUNDBANKS_HTML = """
<h1 class="Title">Dalimb (HD)</h1>
<div class="Description"><p>A village drama.</p></div>
<p><a href="https://groundbanks.net/cinemas.php?id=2852032">Click Here</a></p>
<p><a href="https://groundbanks.net/cinemas.php?id=2852033">Click Here</a></p>
<p><a href="https://groundbanks.net/cinemas.php?id=2852034">Click Here</a></p>
<p><a href="https://groundbanks.net/cinemas.php?id=2852032">Click Here</a></p>
<iframe src="https://www.youtube.com/embed/hrJ6pXLE4Ro" allowfullscreen></iframe>
"""


class TestGroundbanksChain(unittest.TestCase):
    """The current groundbanks -> tvlogy chain (B4 rank 14, 2026-12-09)."""

    def test_extract_groundbanks_links_dedupes_in_page_order(self):
        links = extract_groundbanks_links(DALIMB_GROUNDBANKS_HTML)
        self.assertEqual([l["resource_id"] for l in links],
                         ["2852032", "2852033", "2852034"])
        self.assertEqual(links[0]["url"],
                         "https://groundbanks.net/cinemas.php?id=2852032")
        self.assertEqual(links[2]["url"],
                         "https://groundbanks.net/cinemas.php?id=2852034")

    def test_extract_groundbanks_links_accepts_articles_php(self):
        html = ('<a href="https://groundbanks.net/articles.php?id=771">Click Here</a>'
                '<a href="https://groundbanks.net/cinemas.php?id=772">Click Here</a>')
        self.assertEqual([l["resource_id"] for l in extract_groundbanks_links(html)],
                         ["771", "772"])

    def test_extract_groundbanks_links_empty_without_bridges(self):
        self.assertEqual(extract_groundbanks_links(None), [])
        self.assertEqual(extract_groundbanks_links("<p>no links</p>"), [])
        self.assertEqual(
            extract_groundbanks_links('<a href="https://example.com/x">x</a>'), [])

    def test_extract_trailer_youtube_id(self):
        self.assertEqual(extract_trailer_youtube_id(DALIMB_GROUNDBANKS_HTML),
                         "hrJ6pXLE4Ro")
        self.assertEqual(
            extract_trailer_youtube_id('<a href="https://youtu.be/dQw4w9WgXcQ">t</a>'),
            "dQw4w9WgXcQ")
        self.assertIsNone(extract_trailer_youtube_id("<p>no trailer</p>"))
        self.assertIsNone(extract_trailer_youtube_id(None))

    def test_scrape_post_item_stores_groundbanks_bridges_and_trailer(self):
        class StubClient:
            def get_text(self, loc, referer=None, timeout=None):
                return (200, None, DALIMB_GROUNDBANKS_HTML, None)

        result = scrape_post_item(
            ("https://desicinemas.online/movies/dalimb-hd/", None, "dalimb-hd"),
            StubClient(), unwrap_bridges=False)
        self.assertTrue(result["success"])
        self.assertEqual(result["post"]["trailer_youtube_id"], "hrJ6pXLE4Ro")
        services = [s["service"] for s in result["releases"][0]["sources"]]
        self.assertEqual(services, ["groundbanks", "groundbanks", "groundbanks"])
        first = result["releases"][0]["sources"][0]
        self.assertEqual(first["resource_id"], "2852032")
        self.assertEqual(first["final_url"],
                         "https://groundbanks.net/cinemas.php?id=2852032")
        self.assertEqual(first["is_temporary"], 0)
        # No trembed exists, so the bridge is the first groundbanks link.
        self.assertEqual(result["releases"][0]["bridge_url"],
                         "https://groundbanks.net/cinemas.php?id=2852032")

    def test_save_stores_trailer_in_raw_meta(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = Path(tf.name)
        try:
            init_staging_db(db_path)
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 0);",
                    ("https://desicinemas.online/movies/dalimb-hd/", "dalimb-hd"),
                )
            save_post_to_staging(db_path, {
                "loc": "https://desicinemas.online/movies/dalimb-hd/",
                "success": True,
                "post": {
                    "canonical_key": "dalimb",
                    "title": "Dalimb (HD)",
                    "clean_title": "Dalimb",
                    "year": None,
                    "media_type": "movie",
                    "trailer_youtube_id": "hrJ6pXLE4Ro",
                },
                "releases": [],
            })
            with sqlite3.connect(str(db_path)) as conn:
                raw_meta = conn.execute(
                    "SELECT raw_meta FROM posts WHERE canonical_key = 'dalimb'"
                ).fetchone()[0]
            self.assertEqual(json.loads(raw_meta),
                             {"loc": "https://desicinemas.online/movies/dalimb-hd/",
                              "trailer": {"youtube_id": "hrJ6pXLE4Ro"}})
        finally:
            os.unlink(db_path)


if __name__ == "__main__":
    unittest.main()
