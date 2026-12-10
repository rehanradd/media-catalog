#!/usr/bin/env python3
"""
test_world4ufree_import.py — Comprehensive unit tests for World4uFree dedicated scraper.
Tests cover:
  1. Title cleaning and canonical key generation.
  2. Strict zero adult content safety filter.
  3. HTML content parser (extracts IMDb ID, high-res s1600 poster, and w4links releases).
  4. Dedicated SQLite staging database initialization & foreign key cascade.
  5. Atomic post, release, and multi-source persistence.
  6. Hidden /action JSON API photolinx mock unwrapping.
  7. Session-negotiated fastilinks multi-mirror unwrapping.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import import_world4ufree


class TestWorld4uFreeImport(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_world4ufree.db"
        import_world4ufree.init_staging_db(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_clean_world4ufree_title(self):
        raw = "Street Fighter 2026 Hindi (Line) Movie 1080p 720p 480p HDTC"
        title, year, m_type = import_world4ufree.clean_world4ufree_title(raw)
        self.assertEqual(title, "Street Fighter")
        self.assertEqual(year, 2026)
        self.assertEqual(m_type, "movie")

        raw2 = "Avengers: Infinity War 2018 IMAX Dual Audio [Hindi – Eng] BluRay 1080p 720p 480p HEVC"
        title2, year2, m_type2 = import_world4ufree.clean_world4ufree_title(raw2)
        self.assertEqual(title2, "Avengers Infinity War")
        self.assertEqual(year2, 2018)
        self.assertEqual(m_type2, "movie")

        raw_series = "Bigg Boss (Season 20) 2026 Hindi 1080p 720p 480p HEVC WEBRip x264 [E43]"
        title3, year3, m_type3 = import_world4ufree.clean_world4ufree_title(raw_series)
        self.assertEqual(title3, "Bigg Boss")
        self.assertEqual(year3, 2026)
        self.assertEqual(m_type3, "series")

    def test_is_adult_content(self):
        self.assertTrue(import_world4ufree.is_adult_content("HotShots Web Series 720p"))
        self.assertTrue(import_world4ufree.is_adult_content("Ullu Charmsukh 2026 Complete S01"))
        self.assertTrue(import_world4ufree.is_adult_content("Sensual Lust 2025 Hindi 18+ Movie"))
        # Clean titles
        self.assertFalse(import_world4ufree.is_adult_content("Street Fighter 2026 Hindi Line HDTC"))
        self.assertFalse(import_world4ufree.is_adult_content("Avengers Endgame 2019 Dual Audio"))

    def test_parse_world4ufree_content(self):
        sample_html = """
        <p><a href="https://www.imdb.com/title/tt27419420/"><img src="imdb.png" /></a></p>
        <p><img src="https://blogger.googleusercontent.com/img/b/123/s501/Street.Fighter.2026.jpg" /></p>
        <p><strong><a href="https://w4links.space/115615/">1080p x264</a></strong></p>
        <p><strong><a href="https://w4links.space/115615/">720p HEVC</a></strong></p>
        <p><strong><a href="https://w4links.space/115615/">480p x264</a></strong></p>
        """
        imdb_id, poster_url, releases = import_world4ufree.parse_world4ufree_content(
            sample_html, "Street Fighter 2026 Hindi Line Movie 1080p 720p 480p HDTC"
        )
        self.assertEqual(imdb_id, "tt27419420")
        self.assertIn("/s1600/", poster_url)
        self.assertEqual(len(releases), 3)

        self.assertEqual(releases[0]["quality"], "1080P")
        self.assertEqual(releases[0]["codec"], "x264")
        self.assertEqual(releases[0]["bridge_url"], "https://w4links.space/115615/")

        self.assertEqual(releases[1]["quality"], "720P")
        self.assertEqual(releases[1]["codec"], "hevc")

        self.assertEqual(releases[2]["quality"], "480P")

    def test_database_initialization_and_schema(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table';")
            tables = {row[0] for row in cur.fetchall()}
            self.assertIn("sitemap_cache", tables)
            self.assertIn("posts", tables)
            self.assertIn("releases", tables)
            self.assertIn("sources", tables)

    def test_save_post_to_staging(self):
        sample_result = {
            "loc": "https://world4ufree.garden/street-fighter-2026-hindi-line-hdtc/",
            "success": True,
            "post": {
                "canonical_key": "street-fighter_2026",
                "title": "Street Fighter",
                "original_title": "Street Fighter 2026 Hindi Line HDTC",
                "year": 2026,
                "media_type": "movie",
                "imdb_id": "tt27419420",
                "poster_url": "https://blogger.googleusercontent.com/img/b/123/s1600/poster.jpg",
                "synopsis": None,
                "genres": None,
                "site": "world4ufree",
                "post_url": "https://world4ufree.garden/street-fighter-2026-hindi-line-hdtc/",
            },
            "releases": [
                {
                    "label": "1080p x264",
                    "quality": "1080P",
                    "resolution": "1080p",
                    "size_bytes": 2197267669,
                    "season_number": None,
                    "episode_number": None,
                    "audio_languages": "Hindi",
                    "codec": "x264",
                    "bridge_url": "https://w4links.space/115615/",
                    "sources": [
                        {
                            "source_name": "⚡ Cloudflare Worker [10Gbps Direct Stream]",
                            "service": "cloudflare_worker",
                            "resource_id": "Dc2bYdZzkrC",
                            "source_url": "https://photolinx.beauty/download/Dc2bYdZzkrC",
                            "final_url": "https://winter-silence-9c49.ejohnsoncraig.workers.dev/download/Dc2bYdZzkrC",
                            "is_temporary": 1,
                        },
                        {
                            "source_name": "⚡ Mediafire [Direct Download]",
                            "service": "mediafire",
                            "resource_id": "yu73s0q86tzisx9",
                            "source_url": "https://www.mediafire.com/file/yu73s0q86tzisx9/file.mkv",
                            "final_url": "https://www.mediafire.com/file/yu73s0q86tzisx9/file.mkv",
                            "is_temporary": 0,
                        },
                        {
                            "source_name": "⚡ GDFlix [Google Drive Fast Server]",
                            "service": "gdflix",
                            "resource_id": "j8Fp2VRK3AzEz3n",
                            "source_url": "https://gdflix.dev/file/j8Fp2VRK3AzEz3n",
                            "final_url": "https://gdflix.dev/file/j8Fp2VRK3AzEz3n",
                            "is_temporary": 0,
                        },
                    ],
                }
            ],
        }

        # Seed cache
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO sitemap_cache (loc, slug, scraped, site) VALUES (?, ?, 0, 'world4ufree');",
                (sample_result["loc"], "street-fighter-2026-hindi-line-hdtc"),
            )
            conn.commit()

        import_world4ufree.save_post_to_staging(self.db_path, sample_result)

        with sqlite3.connect(str(self.db_path)) as conn:
            cur = conn.cursor()
            cur.execute("SELECT scraped FROM sitemap_cache WHERE loc = ?;", (sample_result["loc"],))
            self.assertEqual(cur.fetchone()[0], 1)

            cur.execute("SELECT id, title, canonical_key, imdb_id FROM posts WHERE canonical_key = 'street-fighter_2026';")
            p_row = cur.fetchone()
            self.assertIsNotNone(p_row)
            self.assertEqual(p_row[1], "Street Fighter")
            self.assertEqual(p_row[3], "tt27419420")
            post_id = p_row[0]

            cur.execute("SELECT id, label, quality FROM releases WHERE post_id = ?;", (post_id,))
            rel_row = cur.fetchone()
            self.assertIsNotNone(rel_row)
            self.assertEqual(rel_row[1], "1080p x264")
            rel_id = rel_row[0]

            cur.execute("SELECT count(*) FROM sources WHERE release_id = ?;", (rel_id,))
            src_count = cur.fetchone()[0]
            self.assertEqual(src_count, 3)

    def test_unwrap_photolinx_mock(self):
        client = import_world4ufree.World4uFreeClient()

        landing_html = """
        <section id="generate_url" data-uid="Dc2bYdZzkrC" data-token="MOCK_TOKEN_W4U"></section>
        """
        api_response_json = {
            "status": True,
            "download_url": "https://test.workers.dev/download/Dc2bYdZzkrC"
        }

        with patch.object(client, "get_text") as mock_get_text:
            mock_get_text.return_value = (200, "https://photolinx.beauty/download/Dc2bYdZzkrC", landing_html, {})

            mock_resp_api = MagicMock()
            mock_resp_api.__enter__.return_value = mock_resp_api
            mock_resp_api.read.return_value = json.dumps(api_response_json).encode("utf-8")

            with patch.object(client.opener, "open") as mock_open:
                mock_open.return_value = mock_resp_api

                results = client.unwrap_photolinx("https://photolinx.beauty/download/Dc2bYdZzkrC")

                self.assertEqual(len(results), 1)
                self.assertEqual(results[0]["service"], "cloudflare_worker")
                self.assertEqual(results[0]["resource_id"], "Dc2bYdZzkrC")
                self.assertEqual(results[0]["final_url"], "https://test.workers.dev/download/Dc2bYdZzkrC")
                self.assertEqual(results[0]["is_temporary"], 1)



class Session104World4uFreeTests(unittest.TestCase):
    """Session 104: the w4links gateway rotated .space -> .cfd (any TLD now)."""

    def test_w4links_any_tld_parsed(self):
        html = (
            '<p><a href="https://w4links.cfd/115368/">Jailer 2 1080p [2.5GB]</a>'
            '<a href="https://w4links.xyz/999/">Jailer 2 720p [1.2GB]</a></p>'
        )
        _imdb, _poster, rels = import_world4ufree.parse_world4ufree_content(
            html, "Jailer 2 2026 Hindi Movie"
        )
        urls = [r["bridge_url"] for r in rels]
        self.assertIn("https://w4links.cfd/115368/", urls)
        self.assertIn("https://w4links.xyz/999/", urls)

    def test_unwrap_fastilinks_accepts_referer(self):
        import inspect

        params = inspect.signature(import_world4ufree.World4uFreeClient.unwrap_fastilinks).parameters
        self.assertIn("referer", params)
        self.assertIsNone(params["referer"].default)


class Session20261123WatchMoveTests(unittest.TestCase):
    """23 Nov 2026: the catalog moved to new4.world4ufree.watch.

    world4ufree.gay/.men are now a static portal (WP REST 404s there);
    the live WordPress catalog is new4.world4ufree.watch (WP REST 200,
    X-WP-Total 24,875, sitemap generated 2026-11-23 01:00, verified from
    Oracle VM egress). The sync must target the new domain. Fixtures
    only, no live network.
    """

    WATCH_POST = {
        "title": {"rendered": "Mayookha 2026 Dual Audio [Hindi \u2013 Telugu] WEB-DL 1080p 720p 480p HEVC"},
        "link": "https://new4.world4ufree.watch/mayookha-2026-dual-audio/",
        "slug": "mayookha-2026-dual-audio",
        "modified": "2026-11-23T01:20:09",
        "content": {"rendered": (
            '<p><img src="https://blogger.googleusercontent.com/img/b/ABC/s501/Mayookha.jpg" /></p>'
            '<p><strong><a href="https://w4links.space/115615/">1080p x264</a></strong></p>'
            '<p><strong><a href="https://w4links.space/115615/">720p HEVC</a></strong></p>'
        )},
    }

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_world4ufree.db"
        import_world4ufree.init_staging_db(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_default_base_url_is_watch(self):
        self.assertEqual(
            import_world4ufree.DEFAULT_BASE_URL,
            "https://new4.world4ufree.watch")

    def test_client_resolves_to_registry_watch(self):
        # The shipped registry is the source of truth; the client must
        # resolve to it, not the dead .gay portal. Read the expected
        # base from the registry itself — the live domain moves
        # (new4 -> new5 -> new6) and a pinned value drifts.
        reg = json.loads(
            (Path(__file__).parent / "domain_registry.json").read_text())
        expected = reg["sites"]["world4ufree"]["active_base_url"]
        self.assertRegex(expected, r"^https://new\d+\.world4ufree\.watch$")
        self.assertEqual(
            import_world4ufree.World4uFreeClient().base_url, expected)

    def test_scrape_post_item_watch_fixture(self):
        class StubClient:
            # No live unwrapping in tests: the gateway fallback still
            # banks the release, which is what the offline path proves.
            def unwrap_w4links(self, url):
                return []

            def unwrap_fastilinks(self, url, referer=None):
                return []

        item = (
            "https://new4.world4ufree.watch/mayookha-2026-dual-audio/",
            "2026-11-23T01:20:09",
            "mayookha-2026-dual-audio",
            json.dumps(self.WATCH_POST),
        )
        result = import_world4ufree.scrape_post_item(item, StubClient())
        self.assertTrue(result["success"])
        self.assertEqual(result["post"]["title"], "Mayookha")
        self.assertEqual(result["post"]["year"], 2026)
        self.assertEqual(
            result["post"]["post_url"],
            "https://new4.world4ufree.watch/mayookha-2026-dual-audio/")
        self.assertIn("/s1600/", result["post"]["poster_url"])
        self.assertEqual(len(result["releases"]), 2)

    def test_sync_queues_watch_posts_offline(self):
        # The sync takes its client as a parameter: stub it and prove
        # the sync builds {base}/wp-json/wp/v2/posts on the new domain.
        requested = []
        post = self.WATCH_POST

        class StubClient:
            base_url = "https://new4.world4ufree.watch"

            def get_json(self, url, timeout=15):
                requested.append(url)
                return 200, [post], {"x-wp-total": "24875",
                                     "x-wp-totalpages": "249"}

        new_count = import_world4ufree.sync_api_catalog(
            StubClient(), self.db_path, max_pages=1)
        self.assertEqual(new_count, 1)
        self.assertTrue(requested)
        self.assertIn(
            "https://new4.world4ufree.watch/wp-json/wp/v2/posts",
            requested[0])
        with sqlite3.connect(str(self.db_path)) as conn:
            row = conn.execute(
                "SELECT loc, scraped FROM sitemap_cache;").fetchone()
        self.assertEqual(
            row[0], "https://new4.world4ufree.watch/mayookha-2026-dual-audio/")
        self.assertEqual(row[1], 0)


class LlmsTxtEnumerationTests(unittest.TestCase):
    """2026-12-09 robots re-check §2 F9: llms.txt = 1,027 posts in one GET.

    Live file verified from the VM this session: new6.world4ufree.watch
    /llms.txt, 200, 280,045 B, 1,027 `- [` lines. Fixtures below reuse
    the live file's real first lines. No live network in tests.
    """

    SAMPLE = (
        "\ufeff# World4UFree\n"
        "\n"
        "> Download HD Movies, Web Series & TV Shows Free\n"
        "\n"
        "## Posts\n"
        "\n"
        "- [Download Cross (Season 01, 02) Dual Audio (Hindi 5.1 \u2013 English) WEB Series (E08) WEB-DL 1080p 720p 480p HEVC](https://new6.world4ufree.watch/download-cross-season-01-02-dual-audio/): Download Cross (Season 01, 02) (Hindi \u2013 English) , Hindi Dubbed web series Download\n"
        "- [Download Sting 2024 Dual Audio (Hindi ORG 5.1-Eng) BluRay Movie 1080p 720p 480p HEVC](https://new6.world4ufree.watch/download-sting-2024-dual-audio-movie/): Download Sting 2024 Dual Audio Movie\n"
        "- [Download Sting 2024 Dual Audio (Hindi ORG 5.1-Eng) BluRay Movie 1080p 720p 480p HEVC](https://new6.world4ufree.watch/download-sting-2024-dual-audio-movie/): duplicate line, same URL\n"
        "- not a link line at all\n"
        "- [No URL here]()\n"
        "\n"
        "## Pages\n"
        "\n"
        "- [Top IMDb](https://new6.world4ufree.watch/top-imdb/): Top IMDb rated movies\n"
    )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_world4ufree.db"
        import_world4ufree.init_staging_db(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_llms_txt_live_shape(self):
        entries = import_world4ufree.parse_llms_txt(self.SAMPLE)
        self.assertEqual(len(entries), 3)  # 2 posts + 1 page; dup + junk skipped
        posts = [e for e in entries if e["kind"] == "post"]
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["title"], "Download Cross (Season 01, 02) Dual Audio (Hindi 5.1 \u2013 English) WEB Series (E08) WEB-DL 1080p 720p 480p HEVC")
        self.assertEqual(posts[0]["url"], "https://new6.world4ufree.watch/download-cross-season-01-02-dual-audio/")
        self.assertIn("Hindi Dubbed web series Download", posts[0]["tags"])
        self.assertEqual(posts[0]["section"], "Posts")
        page = [e for e in entries if e["kind"] == "page"]
        self.assertEqual(len(page), 1)
        self.assertEqual(page[0]["url"], "https://new6.world4ufree.watch/top-imdb/")

    def test_parse_llms_txt_empty(self):
        self.assertEqual(import_world4ufree.parse_llms_txt(""), [])
        self.assertEqual(import_world4ufree.parse_llms_txt("\ufeff# World4UFree\n"), [])

    def test_sync_llms_txt_queues_posts_only_offline(self):
        requested = []

        class StubClient:
            base_url = "https://new6.world4ufree.watch"

            def get_text(self, url, timeout=15):
                requested.append(url)
                return 200, url, LlmsTxtEnumerationTests.SAMPLE, {}

        count = import_world4ufree.sync_llms_txt(StubClient(), self.db_path)
        self.assertEqual(count, 2)
        self.assertEqual(requested, ["https://new6.world4ufree.watch/llms.txt"])
        with sqlite3.connect(str(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT loc, slug, scraped FROM sitemap_cache ORDER BY loc;"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "download-cross-season-01-02-dual-audio")
        self.assertEqual(rows[0][2], 0)
        self.assertEqual(rows[1][1], "download-sting-2024-dual-audio-movie")
        # The Pages entry is navigation, not catalog: never queued.
        self.assertFalse(any("top-imdb" in r[0] for r in rows))

    def test_sync_llms_txt_skips_existing(self):
        class StubClient:
            base_url = "https://new6.world4ufree.watch"

            def get_text(self, url, timeout=15):
                return 200, url, LlmsTxtEnumerationTests.SAMPLE, {}

        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO sitemap_cache (loc, slug, scraped, site) VALUES (?, ?, 1, 'world4ufree');",
                ("https://new6.world4ufree.watch/download-cross-season-01-02-dual-audio/",
                 "download-cross-season-01-02-dual-audio"),
            )
            conn.commit()
        count = import_world4ufree.sync_llms_txt(StubClient(), self.db_path)
        self.assertEqual(count, 1)

    def test_sync_llms_txt_http_error_returns_zero(self):
        class StubClient:
            base_url = "https://new6.world4ufree.watch"

            def get_text(self, url, timeout=15):
                return 404, url, "", {}

        self.assertEqual(import_world4ufree.sync_llms_txt(StubClient(), self.db_path), 0)
        with sqlite3.connect(str(self.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sitemap_cache;").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
