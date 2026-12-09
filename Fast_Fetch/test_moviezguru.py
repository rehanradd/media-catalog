#!/usr/bin/env python3
"""
test_moviezguru.py — Offline Unit Tests for MoviezGuru Importer & Google CDN Resolver
"""

import json
import os
import sqlite3
import tempfile
import unittest
import urllib.parse
from pathlib import Path

import import_moviezguru
from import_moviezguru import (
    clean_moviezguru_title,
    fetch_wpjson_page,
    harvest_bridges,
    harvest_bridges_from_post,
    init_staging_db,
    is_adult_content,
    iter_wpjson_posts,
    parse_moviezguru_content,
    parse_size_string,
    save_post_to_staging,
    scrape_post_item,
    sync_api_catalog,
)


class TestMoviezGuruImporter(unittest.TestCase):
    def test_clean_moviezguru_title_movie(self):
        raw = "Romanchakam (2026) Full Movie NETFLIX ORG. Hindi Dubbed WEBRip ESubs 720p 480p Download"
        title, year, season, mtype, key = clean_moviezguru_title(raw)
        self.assertIn("Romanchakam", title)
        self.assertEqual(year, 2026)
        self.assertIsNone(season)
        self.assertEqual(mtype, "movie")
        self.assertEqual(key, "romanchakam-2026")

    def test_clean_moviezguru_title_series(self):
        raw = "Mirzapur S03 (2024) Hindi Complete Web Series 720p HDRip"
        title, year, season, mtype, key = clean_moviezguru_title(raw)
        self.assertIn("Mirzapur", title)
        self.assertEqual(year, 2024)
        self.assertEqual(season, 3)
        self.assertEqual(mtype, "series")
        self.assertIn("s3", key)

    def test_parse_size_string(self):
        self.assertEqual(parse_size_string("450 MB"), int(450 * 1024**2))
        self.assertEqual(parse_size_string("1.3 GB"), int(1.3 * 1024**3))
        self.assertIsNone(parse_size_string("invalid"))
        self.assertIsNone(parse_size_string(None))

    def test_adult_filter(self):
        self.assertTrue(is_adult_content("Hotshots 18+ Sensual Web Series"))
        self.assertTrue(is_adult_content("Ullu Erotic Hindi Movie"))
        self.assertFalse(is_adult_content("Romanchakam (2026) Full Movie"))

    def test_parse_moviezguru_content(self):
        sample_html = """
        <p><img src="https://moviezguru.guru/wp-content/uploads/2026/10/poster.jpg" /></p>
        <p>IMDb: <a href="https://www.imdb.com/title/tt2527338/">tt2527338</a></p>
        <p>Romanchakam (2026) – [ORG. Hindi Dubbed] – 480p WEBRip (450 MB): <a href="https://mzgserver.shop/file/PAR67eDVwySa8vF">Download</a></p>
        <p>Romanchakam (2026) – [ORG. Hindi Dubbed] – 720p WEBRip (1.3 GB): <a href="https://mzgserver.shop/file/onI5f0F8nrURb7G">Download</a></p>
        """
        imdb_id, poster, releases = parse_moviezguru_content(
            sample_html, "Romanchakam (2026) 720p"
        )
        self.assertEqual(imdb_id, "tt2527338")
        self.assertIsNotNone(poster)
        self.assertEqual(len(releases), 2)

        q_list = [r["quality"] for r in releases]
        self.assertIn("480P", q_list)
        self.assertIn("720P", q_list)

        r720 = [r for r in releases if r["quality"] == "720P"][0]
        self.assertEqual(r720["bridge_url"], "https://mzgserver.shop/file/onI5f0F8nrURb7G")
        self.assertEqual(r720["size_bytes"], int(1.3 * 1024**3))

    def test_db_init_and_save(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = Path(tf.name)

        try:
            init_staging_db(db_path)

            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 0);",
                    ("https://moviezguru.guru/test-movie/", "test-movie"),
                )

            res = {
                "loc": "https://moviezguru.guru/test-movie/",
                "success": True,
                "post": {
                    "canonical_key": "test-movie-2026",
                    "title": "Test Movie",
                    "original_title": "Test Movie 2026",
                    "year": 2026,
                    "media_type": "movie",
                    "imdb_id": "tt1234567",
                    "poster_url": "https://moviezguru.guru/poster.jpg",
                    "synopsis": "A great test movie.",
                    "genres": "Action",
                    "site": "moviezguru",
                    "post_url": "https://moviezguru.guru/test-movie/",
                },
                "releases": [
                    {
                        "label": "720P WEBRip 1.3 GB",
                        "quality": "720P",
                        "resolution": "720p",
                        "size_bytes": 1395864371,
                        "codec": "x264",
                        "season_number": None,
                        "episode_number": None,
                        "audio_languages": "Hindi",
                        "bridge_url": "https://mzgserver.shop/file/testfile",
                        "sources": [
                            {
                                "source_name": "⚡ Google CDN 10Gbps Direct",
                                "service": "google_drive",
                                "resource_id": "1fbNEX328pgWXE2W3vj83550DYSNaindJ",
                                "source_url": "https://drive.usercontent.google.com/download?id=1fbNEX328pgWXE2W3vj83550DYSNaindJ&export=download",
                                "final_url": "https://drive.usercontent.google.com/download?id=1fbNEX328pgWXE2W3vj83550DYSNaindJ&export=download",
                                "is_temporary": 0,
                            }
                        ],
                    }
                ],
            }

            save_post_to_staging(db_path, res)

            with sqlite3.connect(str(db_path)) as conn:
                cur = conn.cursor()
                p_row = cur.execute(
                    "SELECT title, year, imdb_id FROM posts WHERE canonical_key = 'test-movie-2026';"
                ).fetchone()
                self.assertIsNotNone(p_row)
                self.assertEqual(p_row[0], "Test Movie")
                self.assertEqual(p_row[1], 2026)

                r_row = cur.execute(
                    "SELECT quality, bridge_url FROM releases WHERE post_canonical_key = 'test-movie-2026';"
                ).fetchone()
                self.assertIsNotNone(r_row)
                self.assertEqual(r_row[0], "720P")

                s_row = cur.execute(
                    "SELECT source_name, service FROM sources;"
                ).fetchone()
                self.assertIsNotNone(s_row)
                self.assertEqual(s_row[1], "google_drive")

                scraped = cur.execute(
                    "SELECT scraped FROM sitemap_cache WHERE loc = 'https://moviezguru.guru/test-movie/';"
                ).fetchone()[0]
                self.assertEqual(scraped, 1)

        finally:
            if db_path.exists():
                os.remove(db_path)


# --- WP REST adoption tests (2026-11-23) -----------------------------------
# Live moviezguru fixture: post 34631 "The Odyssey (2026) ...", fetched
# from the Oracle VM 2026-11-23. The "Details:" block carries Genres:,
# Cast:, Quality:, Size:, Language:, Subtitles: and a Storyline: label;
# the excerpt is SEO prose (never a synopsis); featured media carries the
# poster; categories carry real genres plus industry/quality buckets.

ODYSSEY_POSTER = (
    "https://moviezguru.host/wp-content/uploads/2026/11/"
    "The-Odyssey-2026-Full-Movie-IMAX-Original-Dual-Audio-Hindi-English-"
    "WEBRip-ESubs-1080p-720p-480p-HEVC-Download.jpg")

ODYSSEY_POST = {
    "id": 34631,
    "slug": "the-odyssey-2026-full-movie-imax-org-dual-audio-hindi-english-bluray-esubs-1080p-720p-480p-hevc-download",
    "link": "https://moviezguru.host/the-odyssey-2026-full-movie-imax-org-dual-audio-hindi-english-bluray-esubs-1080p-720p-480p-hevc-download/",
    "title": {"rendered": "The Odyssey (2026) Full Movie IMAX ORG. Dual Audio "
              "[Hindi-English] BluRay ESubs 1080p 720p 480p HEVC Download"},
    "content": {"rendered": """
        <p>The Odyssey 2026 Movie is based on Adventure. This Movie is available in Hindi Dubbed and 1080p, 720p, 480p qualities of Original IMAX BluRay &amp; Original AAC-5.1 Audio.</p>
        <p><img src="https://moviezguru.host/wp-content/uploads/2026/11/The-Odyssey-2026-Full-Movie-IMAX-Original-Dual-Audio-Hindi-English-WEBRip-ESubs-1080p-720p-480p-HEVC-Download.jpg" /></p>
        <p>The Odyssey (2026) Full Movie in Hindi Dubbed Download ~ [MoviezGuru] Details: Name: The Odyssey (2026) Genres: Action, Adventure, Fantasy Cast: Matt Damon, Tom Holland, Anne Hathaway Quality: IMAX Original BluRay &amp; AAC-5.1 Audio Size: 1080p | 720p | 480p Language: ORG. Dual Audio (Hindi, English) Subtitles: English Subtitles Storyline: Odysseus, the legendary King of Ithaca, embarks on a long and perilous journey home following the Trojan War. Throughout his voyage, he is forced to confront the whims of gods, mythological monsters, and trials that stretch both his cunning and his humanity to the breaking point. Screenshots:</p>
        <p>The Odyssey (2026) \u2013 ORG. [Hindi + English] \u2013 480p IMAX BluRay (650 MB): <a href="https://mzgserver.test/file/odyssey480">Download</a></p>
        <p>The Odyssey (2026) \u2013 ORG. [Hindi + English] \u2013 720p \u201cHEVC 10bit\u201d IMAX BluRay (1.2 GB): <a href="https://mzgserver.test/file/odyssey720">Download</a></p>
        <p>The Odyssey (2026) \u2013 ORG. [Hindi + English] \u2013 1080p IMAX BluRay AAC-5.1 (3.5 GB): <a href="https://mzgserver.test/file/odyssey1080">Download</a></p>
    """},
    "excerpt": {"rendered": "<p>The Odyssey 2026 Movie is based on Adventure. This Movie is available in Hindi Dubbed and 1080p, 720p, 480p qualities of Original IMAX BluRay &amp; Original AAC-5.1 Audio. MoviezGuru is a Free Downloading and Online Streaming Website. [\u2026]</p>"},
    "_embedded": {
        "wp:featuredmedia": [{
            "id": 34634,
            "source_url": ODYSSEY_POSTER,
            "media_type": "image",
            "mime_type": "image/jpeg",
        }],
        "wp:term": [[
            {"id": 1, "name": "1080p Movies", "taxonomy": "category"},
            {"id": 2, "name": "2026", "taxonomy": "category"},
            {"id": 3, "name": "Action", "taxonomy": "category"},
            {"id": 4, "name": "Adventure", "taxonomy": "category"},
            {"id": 5, "name": "Drama", "taxonomy": "category"},
            {"id": 6, "name": "Dual Audio", "taxonomy": "category"},
            {"id": 7, "name": "Fantasy", "taxonomy": "category"},
            {"id": 8, "name": "Hindi Dubbed", "taxonomy": "category"},
            {"id": 9, "name": "Hollywood", "taxonomy": "category"},
        ]],
    },
    "date": "2026-11-20T10:00:00",
}


class TestMoviezguruRestScrape(unittest.TestCase):
    def test_scrape_post_item_full_metadata(self):
        item = (ODYSSEY_POST["link"], None, ODYSSEY_POST["slug"],
                json.dumps(ODYSSEY_POST, ensure_ascii=False))
        res = scrape_post_item(item, None, unwrap_bridges=False)
        self.assertIsNotNone(res)
        self.assertTrue(res["success"])
        post = res["post"]
        self.assertEqual(post["poster_url"], ODYSSEY_POSTER)
        # Synopsis is the Storyline: label, never the SEO excerpt.
        self.assertTrue(post["synopsis"].startswith(
            "Odysseus, the legendary King of Ithaca"))
        self.assertNotIn("Screenshots", post["synopsis"])
        self.assertNotIn("MoviezGuru is a Free Downloading",
                         post["synopsis"])
        self.assertEqual(json.loads(post["genres"]),
                         ["Action", "Adventure", "Fantasy"])
        self.assertEqual(post["cast_names"],
                         "Matt Damon, Tom Holland, Anne Hathaway")
        self.assertEqual(len(res["releases"]), 3)
        by_quality = {r["quality"]: r for r in res["releases"]}
        self.assertEqual(set(by_quality), {"480P", "720P", "1080P"})
        self.assertEqual(by_quality["480P"]["size_bytes"],
                         int(650 * 1024 ** 2))
        self.assertEqual(by_quality["1080P"]["bridge_url"],
                         "https://mzgserver.test/file/odyssey1080")
        # unwrap_bridges=False keeps the gateway as the source.
        self.assertEqual(
            by_quality["480P"]["sources"][0]["service"], "mzgserver")


class TestMoviezguruSaveBackfill(unittest.TestCase):
    def _res(self, synopsis, genres, cast_names):
        return {
            "loc": "https://moviezguru.host/the-odyssey-2026/",
            "success": True,
            "post": {
                "canonical_key": "the-odyssey-2026",
                "title": "The Odyssey",
                "original_title": "The Odyssey (2026)",
                "year": 2026,
                "media_type": "movie",
                "imdb_id": None,
                "poster_url": ODYSSEY_POSTER,
                "synopsis": synopsis,
                "genres": genres,
                "cast_names": cast_names,
                "site": "moviezguru",
                "post_url": "https://moviezguru.host/the-odyssey-2026/",
            },
            "releases": [],
        }

    def test_resave_backfills_synopsis_genres_cast(self):
        # Regression: the upsert never touched synopsis/genres, so a
        # re-save could never fill the NULLs the old scraper banked.
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "moviezguru.db"
            import_moviezguru.init_staging_db(db_path)
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "INSERT INTO sitemap_cache (loc, slug, scraped) "
                    "VALUES (?, ?, 0);",
                    ("https://moviezguru.host/the-odyssey-2026/",
                     "the-odyssey-2026"),
                )
            save_post_to_staging(
                db_path, self._res(None, None, None))
            save_post_to_staging(
                db_path, self._res("Odysseus sails home.",
                                   '["Action", "Adventure"]',
                                   "Matt Damon, Tom Holland"))
            with sqlite3.connect(str(db_path)) as conn:
                row = conn.execute(
                    "SELECT synopsis, genres, cast_names FROM posts "
                    "WHERE canonical_key = 'the-odyssey-2026'"
                ).fetchone()
            self.assertEqual(row[0], "Odysseus sails home.")
            self.assertEqual(json.loads(row[1]), ["Action", "Adventure"])
            self.assertEqual(row[2], "Matt Damon, Tom Holland")
            # A later NULL re-save keeps the banked values.
            save_post_to_staging(
                db_path, self._res(None, None, None))
            with sqlite3.connect(str(db_path)) as conn:
                row = conn.execute(
                    "SELECT synopsis, genres, cast_names FROM posts "
                    "WHERE canonical_key = 'the-odyssey-2026'"
                ).fetchone()
            self.assertEqual(row[0], "Odysseus sails home.")


class TestMoviezguruSyncEmbed(unittest.TestCase):
    def test_sync_requests_embed(self):
        seen = {}

        class FakeClient:
            def get_json(self, url, timeout=15.0):
                seen["url"] = url
                post = {"link": "https://moviezguru.host/test/",
                        "modified": "2026-11-20T00:00:00", "slug": "test"}
                return 200, [post], {"x-wp-total": "1",
                                     "x-wp-totalpages": "1"}

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "moviezguru.db"
            n = sync_api_catalog(FakeClient(), db_path, max_pages=1)
            self.assertEqual(n, 1)
            self.assertIn("_embed=1", seen["url"])
            with sqlite3.connect(str(db_path)) as conn:
                raw = conn.execute(
                    "SELECT raw_json FROM sitemap_cache").fetchone()[0]
            self.assertEqual(json.loads(raw)["slug"], "test")


class TestUnwrapMzgserver(unittest.TestCase):
    """Mocked unwrap_mzgserver: live chain is .sbs (2026-12-09), not .shop.

    Fixtures mirror the live VM probe: /file/<code> 302s to
    /download/?id=<hex32> whose page carries a /dl/<hex32> href and one
    vikingfile.com/f/<id> link; GET /dl/<hex32> follows to
    drive.usercontent.google.com/download?id=<id>.
    """

    def _client(self, pages, capped=None):
        class FakeClient(import_moviezguru.MoviezGuruClient):
            def __init__(self):
                self.requested = []
                self.capped_requested = []
                self._pages = pages
                self._capped = capped or {}

            def get_text(self, url, referer=None, timeout=12.0):
                self.requested.append(url)
                return self._pages[url]

            def get_text_capped(self, url, referer=None, timeout=12.0,
                                cap=65536):
                # Default: the file is served directly (small file, no
                # warning page), so the plain usercontent URL stands.
                self.capped_requested.append((url, cap))
                if url in self._capped:
                    return self._capped[url]
                return 200, url, "", {"Content-Type": "application/octet-stream"}

        return FakeClient()

    def test_sbs_chain_resolves_drive_and_vikingfile(self):
        hex32 = "53ef716a69c49edc77411b4d756cebb1"
        gdrive = "17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ"
        pages = {
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh": (
                200,
                f"https://mzgserver.sbs/download/?id={hex32}",
                f'<a href="../dl/{hex32}">Drive Download</a> '
                f'<a href="https://vikingfile.com/f/G4WM5Yeow2">VikingFile</a>',
                {},
            ),
            f"https://mzgserver.sbs/dl/{hex32}": (
                200,
                f"https://drive.usercontent.google.com/download?id={gdrive}&export=download",
                "",
                {},
            ),
        }
        client = self._client(pages)
        sources = client.unwrap_mzgserver("https://mzgserver.sbs/file/7TADevk9dFnb0uh")
        # The /dl/ request went to the LIVE host (.sbs), never hardcoded .shop.
        self.assertIn(f"https://mzgserver.sbs/dl/{hex32}", client.requested)
        self.assertNotIn(
            "https://mzgserver.shop/dl/" + hex32, " ".join(client.requested)
        )
        services = [s["service"] for s in sources]
        self.assertEqual(services, ["google_drive", "google_drive", "vikingfile"])
        self.assertEqual(sources[0]["resource_id"], gdrive)
        self.assertEqual(
            sources[2]["source_url"], "https://vikingfile.com/f/G4WM5Yeow2"
        )

    def test_shop_front_still_works_when_it_is_the_live_host(self):
        hex32 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        pages = {
            "https://mzgserver.shop/file/abcdef1234567890": (
                200,
                f"https://mzgserver.shop/download/?id={hex32}",
                f'<a href="/dl/{hex32}">Drive Download</a>',
                {},
            ),
            f"https://mzgserver.shop/dl/{hex32}": (
                200,
                "https://drive.usercontent.google.com/download?id=ZZZZZZZZZZZZZZZZZZZZZZ&export=download",
                "",
                {},
            ),
        }
        client = self._client(pages)
        sources = client.unwrap_mzgserver(
            "https://mzgserver.shop/file/abcdef1234567890"
        )
        self.assertIn(f"https://mzgserver.shop/dl/{hex32}", client.requested)
        self.assertEqual(len(sources), 2)
        self.assertEqual(sources[0]["service"], "google_drive")

    def test_vikingfile_only_when_no_dl_link(self):
        pages = {
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh": (
                200,
                "https://mzgserver.sbs/download/?id=53ef716a69c49edc77411b4d756cebb1",
                '<a href="https://vikingfile.com/f/G4WM5Yeow2">VikingFile</a>',
                {},
            ),
        }
        client = self._client(pages)
        sources = client.unwrap_mzgserver("https://mzgserver.sbs/file/7TADevk9dFnb0uh")
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "vikingfile")
        self.assertEqual(
            sources[0]["source_url"], "https://vikingfile.com/f/G4WM5Yeow2"
        )

    def test_no_links_returns_empty(self):
        pages = {
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh": (
                200,
                "https://mzgserver.sbs/download/?id=53ef716a69c49edc77411b4d756cebb1",
                "<html><body>No download here</body></html>",
                {},
            ),
        }
        client = self._client(pages)
        self.assertEqual(
            client.unwrap_mzgserver("https://mzgserver.sbs/file/7TADevk9dFnb0uh"), []
        )


class TestUnwrapMzgserverDlDrive(unittest.TestCase):
    """Drive confirm+uuid step (re-verify §2.2 / Lane D, live 2026-12-09).

    The plain usercontent URL answers the virus-scan warning page
    (200 text/html, ~2.5 KB) for large files, NOT the file. The page's
    download-form carries hidden confirm=t + uuid inputs; the confirmed
    URL serves the file (capped Range GET: 206, EBML/Matroska magic).
    The warning page is read with a capped fetch only — a googleusercontent
    URL must never be read unbounded (Range is ignored, full body streams).
    Fixture uuid/ids are expired probe values, kept only as parse fixtures.
    """

    WARN_HTML = (
        '<html><body><form id="download-form" '
        'action="https://drive.usercontent.google.com/download">'
        '<input type="hidden" name="id" '
        'value="17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ">'
        '<input type="hidden" name="confirm" value="t">'
        '<input type="hidden" name="uuid" '
        'value="8ae86ddd-d40e-480b-a82d-d6db5c4c9a7e">'
        "</form></body></html>"
    )

    def _client(self, pages, capped):
        outer = TestUnwrapMzgserver()
        return outer._client(pages, capped=capped)

    def _chain(self, hex32, gdrive, warn_html=None, warn_ctype="text/html"):
        pages = {
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh": (
                200,
                f"https://mzgserver.sbs/download/?id={hex32}",
                f'<a href="../dl/{hex32}">Drive Download</a> '
                '<a href="https://vikingfile.com/f/G4WM5Yeow2">VikingFile</a>',
                {},
            ),
            f"https://mzgserver.sbs/dl/{hex32}": (
                200,
                f"https://drive.usercontent.google.com/download?id={gdrive}&export=download",
                "",
                {},
            ),
        }
        uc = (
            "https://drive.usercontent.google.com/download"
            f"?id={gdrive}&export=download"
        )
        capped = {}
        if warn_html is not None:
            capped[uc] = (200, uc, warn_html, {"Content-Type": warn_ctype})
        return pages, capped

    def test_confirmed_url_is_the_first_drive_row(self):
        hex32 = "53ef716a69c49edc77411b4d756cebb1"
        gdrive = "17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ"
        pages, capped = self._chain(hex32, gdrive, warn_html=self.WARN_HTML)
        client = self._client(pages, capped)
        sources = client.unwrap_mzgserver(
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh"
        )
        self.assertEqual(
            sources[0]["final_url"],
            "https://drive.usercontent.google.com/download"
            "?id=17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ&export=download"
            "&confirm=t&uuid=8ae86ddd-d40e-480b-a82d-d6db5c4c9a7e",
        )
        self.assertEqual(sources[0]["service"], "google_drive")
        # The warning page was fetched capped, never unbounded.
        self.assertEqual(len(client.capped_requested), 1)
        url, cap = client.capped_requested[0]
        self.assertIn("drive.usercontent.google.com", url)
        self.assertLessEqual(cap, 65536)
        self.assertNotIn(url, client.requested)
        # vikingfile row still last.
        self.assertEqual(sources[-1]["service"], "vikingfile")

    def test_no_warning_page_keeps_plain_url(self):
        # Small file: usercontent serves the file directly (non-HTML).
        hex32 = "53ef716a69c49edc77411b4d756cebb1"
        gdrive = "17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ"
        pages, capped = self._chain(
            hex32, gdrive, warn_html="",
            warn_ctype="application/octet-stream",
        )
        client = self._client(pages, capped)
        sources = client.unwrap_mzgserver(
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh"
        )
        self.assertEqual(
            sources[0]["final_url"],
            "https://drive.usercontent.google.com/download"
            "?id=17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ&export=download",
        )

    def test_warning_without_uuid_falls_back_to_plain_url(self):
        hex32 = "53ef716a69c49edc77411b4d756cebb1"
        gdrive = "17VLajHmoJuCrNdVxTCedppzuAnGIeUfQ"
        html = (
            '<html><body><form id="download-form">'
            '<input type="hidden" name="confirm" value="t">'
            "</form></body></html>"
        )
        pages, capped = self._chain(hex32, gdrive, warn_html=html)
        client = self._client(pages, capped)
        sources = client.unwrap_mzgserver(
            "https://mzgserver.sbs/file/7TADevk9dFnb0uh"
        )
        self.assertNotIn("confirm=", sources[0]["final_url"])
        self.assertIn("download?id=", sources[0]["final_url"])

    def test_hidden_input_accepts_either_attribute_order(self):
        html = (
            '<input type="hidden" value="t" name="confirm">'
            '<input type="hidden" value="u-u-i-d" name="uuid">'
        )
        self.assertEqual(import_moviezguru._hidden_input(html, "confirm"), "t")
        self.assertEqual(import_moviezguru._hidden_input(html, "uuid"), "u-u-i-d")
        self.assertIsNone(import_moviezguru._hidden_input(html, "id"))
class TestMoviezguruWpjsonHarvester(unittest.TestCase):
    """2026-12-09 robots re-check §2 F5 / §4 Q7: WP-JSON holds the bridge.

    Live-verified from the VM this session: per_page=1 → 200,
    X-WP-Total 3,460; 5/5 sampled posts carry mzgserver bridge links.
    The fixture post below is modeled on the live newest post 34663
    (Maatrubhumi, 2026-12-05) with its real bridge codes. No live
    network in tests.
    """

    LIVE_POST = {
        "id": 34663,
        "date": "2026-12-05T20:00:50",
        "slug": "maatrubhumi-may-war-rest-in-peace-2026-hindi-full-movie-prehd-esubs-1080p-720p-480p-download",
        "link": "https://moviezguru.host/maatrubhumi-may-war-rest-in-peace-2026-hindi-full-movie-prehd-esubs-1080p-720p-480p-download/",
        "title": {"rendered": "Maatrubhumi &#8211; May War Rest in Peace (2026) Hindi Full Movie HDTC [Cleaned] 1080p 720p 480p Download"},
        "content": {"rendered": (
            "<p>Maatrubhumi 2026 Movie is available in Hindi Language and "
            "1080p, 720p, 480p qualities.</p>"
            "<p><strong>1080p (1.2 GB)</strong> "
            "<a href=\"https://mzgserver.sbs/file/a4t0wwjvpo9VSgt\">Download 1080p</a></p>"
            "<p><strong>720p (750 MB)</strong> "
            "<a href=\"https://mzgserver.sbs/file/ig5rSjMRKDzIkvf\">Download 720p</a></p>"
            "<p><strong>480p (450 MB)</strong> "
            "<a href=\"https://mzgserver.sbs/file/vupLz47zdGtHbcJ\">Download 480p</a></p>"
        )},
    }

    def test_harvest_bridges_from_live_shape_post(self):
        bridges = harvest_bridges_from_post(self.LIVE_POST)
        self.assertEqual(len(bridges), 3)
        self.assertEqual(
            [b["bridge_url"] for b in bridges],
            ["https://mzgserver.sbs/file/a4t0wwjvpo9VSgt",
             "https://mzgserver.sbs/file/ig5rSjMRKDzIkvf",
             "https://mzgserver.sbs/file/vupLz47zdGtHbcJ"])
        self.assertEqual([b["quality"] for b in bridges], ["1080P", "720P", "480P"])
        self.assertEqual(bridges[0]["post_id"], 34663)
        self.assertEqual(bridges[0]["slug"], self.LIVE_POST["slug"])
        self.assertEqual(bridges[0]["date"], "2026-12-05T20:00:50")
        self.assertEqual(bridges[0]["size_bytes"], parse_size_string("1.2 GB"))

    def test_harvest_bridges_from_post_without_bridge(self):
        post = {"id": 1, "slug": "x", "date": "2026-12-09T00:00:00",
                "title": {"rendered": "No Links Here 2026"},
                "content": {"rendered": "<p>Nothing to download.</p>"}}
        self.assertEqual(harvest_bridges_from_post(post), [])
        self.assertEqual(harvest_bridges_from_post({"id": 2}), [])

    def test_fetch_wpjson_page_builds_url_and_reads_totals(self):
        seen = {}

        class FakeClient:
            def get_json(self, url, timeout=15.0):
                seen["url"] = url
                return 200, [TestMoviezguruWpjsonHarvester.LIVE_POST], {"x-wp-total": "3460",
                                               "x-wp-totalpages": "35"}

        posts, total, pages = fetch_wpjson_page(
            FakeClient(), 2, per_page=100, search="maatrubhumi", slug=None)
        self.assertEqual(len(posts), 1)
        self.assertEqual((total, pages), (3460, 35))
        self.assertIn("/wp-json/wp/v2/posts?per_page=100&page=2", seen["url"])
        self.assertIn("search=maatrubhumi", seen["url"])

    def test_fetch_wpjson_page_slug_filter_and_non_200(self):
        seen = {}

        class FakeClient:
            def get_json(self, url, timeout=15.0):
                seen["url"] = url
                return 400, {"code": "rest_post_invalid_page_number"}, {}

        posts, total, pages = fetch_wpjson_page(FakeClient(), 99, slug="maatrubhumi-x")
        self.assertEqual((posts, total, pages), ([], 0, 0))
        self.assertIn("slug=maatrubhumi-x", seen["url"])

    def test_iter_wpjson_posts_paginates_and_stops(self):
        requested = []
        page1 = [dict(self.LIVE_POST), dict(self.LIVE_POST, id=34662)]
        page2 = [dict(self.LIVE_POST, id=34661)]

        class FakeClient:
            def get_json(self, url, timeout=15.0):
                requested.append(url)
                page = int(urllib.parse.parse_qs(
                    urllib.parse.urlsplit(url).query).get("page", ["0"])[0])
                if page == 1:
                    return 200, page1, {"x-wp-total": "3", "x-wp-totalpages": "2"}
                if page == 2:
                    return 200, page2, {"x-wp-total": "3", "x-wp-totalpages": "2"}
                return 400, [], {}

        posts = list(iter_wpjson_posts(FakeClient(), per_page=2))
        self.assertEqual([p["id"] for p in posts], [34663, 34662, 34661])
        self.assertEqual(len(requested), 3)  # page 3 answers 400 -> stop

    def test_harvest_bridges_end_to_end_offline(self):
        class FakeClient:
            def get_json(self, url, timeout=15.0):
                if "page=1" in url:
                    return 200, [TestMoviezguruWpjsonHarvester.LIVE_POST], {"x-wp-total": "1",
                                                   "x-wp-totalpages": "1"}
                return 400, [], {}

        bridges = harvest_bridges(FakeClient(), max_pages=1)
        self.assertEqual(len(bridges), 3)
        self.assertTrue(all(b["bridge_url"].startswith("https://mzgserver.sbs/file/")
                            for b in bridges))

    def test_sync_api_catalog_accepts_search_and_slug(self):
        seen = {}

        class FakeClient:
            def get_json(self, url, timeout=15.0):
                seen["url"] = url
                post = {"link": "https://moviezguru.host/test/",
                        "modified": "2026-11-20T00:00:00", "slug": "test"}
                return 200, [post], {"x-wp-total": "1", "x-wp-totalpages": "1"}

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "moviezguru.db"
            n = sync_api_catalog(FakeClient(), db_path, max_pages=1,
                                 search="avengers", slug="avengers-2026")
            self.assertEqual(n, 1)
            self.assertIn("_embed=1", seen["url"])
            self.assertIn("search=avengers", seen["url"])
            self.assertIn("slug=avengers-2026", seen["url"])


if __name__ == "__main__":
    unittest.main()
