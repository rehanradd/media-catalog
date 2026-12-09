#!/usr/bin/env python3
"""
test_katmoviehd_import.py — Comprehensive unit tests for KatMovieHD staging importer.
Zero external dependencies. 100% Python standard library.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import import_katmoviehd


class TestTitleCleaning(unittest.TestCase):
    def test_movie_with_year(self):
        raw = "The Campaign (2012) Hindi Dubbed (ORG) &amp; English [Dual Audio] BluRay 1080p 720p 480p HD [Full Movie]"
        clean, year, season, ckey = import_katmoviehd.clean_katmoviehd_title(raw)
        self.assertEqual(clean, "The Campaign")
        self.assertEqual(year, 2012)
        self.assertIsNone(season)
        self.assertEqual(ckey, "the-campaign_2012")

    def test_series_with_season(self):
        raw = "The Punisher (Season 2) Hindi Dubbed (DD 5.1) &amp; English [Dual Audio] | WEB-DL 1080p 720p 480p HD [2017–2019 Marvel Series] [Episode 04 Added]"
        clean, year, season, ckey = import_katmoviehd.clean_katmoviehd_title(raw)
        self.assertEqual(clean, "The Punisher")
        self.assertEqual(year, 2017)
        self.assertEqual(season, 2)
        self.assertEqual(ckey, "the-punisher_s2")

    def test_multi_audio_and_4k(self):
        raw = "Colony (2026) Hindi Dubbed (ORG) &amp; Korean [Dual Audio] BluRay 4K 2160p 1080p 720p 480p SDR [Full Movie]"
        clean, year, season, ckey = import_katmoviehd.clean_katmoviehd_title(raw)
        self.assertEqual(clean, "Colony")
        self.assertEqual(year, 2026)
        self.assertIsNone(season)
        self.assertEqual(ckey, "colony_2026")


class TestDevalueChunkParsing(unittest.TestCase):
    def test_valid_chunk_parsing(self):
        chunk_line = json.dumps({
            "type": "chunk",
            "id": 1,
            "data": [
                {"success": 1, "data": 2},
                True,
                {"items": 3, "page": 10, "perPage": 11, "totalItems": 12, "totalPages": 12},
                [4],
                {"categories": 5, "created": 7, "id": 8, "post_status": 9, "post_title": 10, "slug": 11, "thumbnail_image": 12},
                [6],
                "action",
                "2026-10-18T12:00:00Z",
                "12345",
                "publish",
                "Test Movie (2026)",
                "test-movie-2026",
                "https://image.tmdb.org/t/p/w500/test.jpg"
            ]
        })
        items = import_katmoviehd.parse_sveltekit_chunk(chunk_line)
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["slug"], "test-movie-2026")
        self.assertEqual(it["id"], "12345")
        self.assertEqual(it["post_title"], "Test Movie (2026)")
        self.assertEqual(it["categories"], ["action"])
        self.assertEqual(it["thumbnail_image"], "https://image.tmdb.org/t/p/w500/test.jpg")

    def test_empty_or_non_chunk(self):
        items = import_katmoviehd.parse_sveltekit_chunk('{"type":"data"}\n\n{"type":"skip"}')
        self.assertEqual(items, [])


class TestContentParsing(unittest.TestCase):
    def test_movie_releases_parsing(self):
        html_content = """
        <div>
          <a href="https://www.imdb.com/title/tt1790886/">IMDb Rating:-6.1/10</a>
          <h2>: DOWNLOAD LINKS :</h2>
          <a href="https://links.kmhd.me/file/The_4ea27398">480p Links [383MB]</a>
          <a href="https://links.kmhd.me/file/The_802fa3b8">720p Links [821MB]</a>
          <a href="https://links.kmhd.me/file/The_49a7402c">1080p 10bit Links [1.57GB]</a>
        </div>
        """
        releases = import_katmoviehd.parse_katmoviehd_releases(html_content)
        self.assertEqual(len(releases), 3)
        self.assertEqual(releases[0]["quality"], "480p")
        self.assertEqual(releases[0]["file_id"], "The_4ea27398")
        self.assertEqual(releases[1]["quality"], "720p")
        self.assertEqual(releases[1]["file_id"], "The_802fa3b8")
        self.assertEqual(releases[2]["quality"], "1080p")
        self.assertEqual(releases[2]["file_id"], "The_49a7402c")

    def test_series_episode_releases_parsing(self):
        html_content = """
        <div>
          <p class="p1"><b>Episode 1 - </b></p>
          <a href="https://links.kmhd.me/file/Marv_af24180c">1080p 10bit</a>
          <a href="https://links.kmhd.me/file/Marv_f0c22ba8">480p</a>
          <hr />
          <p class="p1"><b>Episode 2 - </b></p>
          <a href="https://links.kmhd.me/file/Marv_de55b0b9">1080p 10bit</a>
          <a href="https://links.kmhd.me/file/Marv_19f316fc">480p</a>
        </div>
        """
        releases = import_katmoviehd.parse_katmoviehd_releases(html_content, default_season=2)
        self.assertEqual(len(releases), 4)
        self.assertEqual(releases[0]["episode_number"], 1)
        self.assertEqual(releases[0]["season_number"], 2)
        self.assertEqual(releases[0]["file_id"], "Marv_af24180c")
        self.assertEqual(releases[2]["episode_number"], 2)
        self.assertEqual(releases[2]["season_number"], 2)
        self.assertEqual(releases[2]["file_id"], "Marv_de55b0b9")


class TestStagingDatabase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "katmoviehd.db"
        import_katmoviehd.init_staging_db(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_schema_created(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            self.assertIn("sitemap_cache", tables)
            self.assertIn("posts", tables)
            self.assertIn("releases", tables)
            self.assertIn("sources", tables)

    def test_save_and_retrieve_post(self):
        post_data = {
            "canonical_key": "the-campaign_2012",
            "title": "The Campaign",
            "original_title": "The Campaign (2012)",
            "year": 2012,
            "media_type": "movie",
            "imdb_id": "tt1790886",
            "poster_url": "https://image.tmdb.org/t/p/w500/test.jpg",
            "synopsis": None,
            "genres": json.dumps(["comedy"]),
            "rating": 6.1,
            "site": "katmoviehd",
            "post_url": "https://new.katmoviehd.top/the-campaign-2012-hindi",
            "releases": [
                {
                    "label": "720p Links [821MB]",
                    "quality": "720p",
                    "resolution": "720p",
                    "size_bytes": 861150158,
                    "season_number": None,
                    "episode_number": None,
                    "audio_languages": json.dumps(["Hindi", "English"]),
                    "codec": "x264",
                    "bridge_url": "https://links.kmhd.me/file/The_802fa3b8",
                    "sources": [
                        {
                            "source_name": "⚡ HubCloud [FSL Cloudflare R2]",
                            "service": "fsl_r2",
                            "resource_id": "le9qbqhol77qush",
                            "source_url": "https://hubcloud.ist/drive/le9qbqhol77qush",
                            "final_url": "https://r2.cloudflarestorage.com/test",
                            "is_temporary": 0,
                            "quality": "720p",
                        },
                        {
                            "source_name": "⚡ PixelDrain [Direct CDN]",
                            "service": "pixeldrain",
                            "resource_id": "negn6f",
                            "source_url": "https://pixeldrain.com/u/negn6f",
                            "final_url": "https://pixeldrain.com/api/file/negn6f",
                            "is_temporary": 0,
                            "quality": "720p",
                        },
                    ],
                }
            ],
        }

        ok = import_katmoviehd.save_post_to_staging_db(self.db_path, post_data)
        self.assertTrue(ok)

        with sqlite3.connect(str(self.db_path)) as conn:
            cur = conn.cursor()
            p_row = cur.execute("SELECT id, title, imdb_id, rating FROM posts WHERE canonical_key = 'the-campaign_2012'").fetchone()
            self.assertIsNotNone(p_row)
            self.assertEqual(p_row[1], "The Campaign")
            self.assertEqual(p_row[2], "tt1790886")
            self.assertEqual(p_row[3], 6.1)

            rel_row = cur.execute("SELECT id, label, quality, size_bytes FROM releases WHERE post_id = ?", (p_row[0],)).fetchone()
            self.assertIsNotNone(rel_row)
            self.assertEqual(rel_row[3], 861150158)

            src_rows = cur.execute("SELECT source_name, service, final_url FROM sources WHERE release_id = ?", (rel_row[0],)).fetchall()
            self.assertEqual(len(src_rows), 2)
            self.assertEqual(src_rows[0][1], "fsl_r2")
            self.assertEqual(src_rows[1][1], "pixeldrain")


LEGACY_CONTENT = """
<p>: DOWNLOAD LINKS ::</p>
<a href="magnet:?xt=urn:btih:E5913B225017BBB677335D7F3BCA71D74FA2CCC6&amp;dn=Lyod.2.2020.720p.HDRip.mkv">Magnet</a> |
<a href="https://ww.torrentshub.xyz/torrents/Rams.2020.720p.WEBRip.Hindi.Dub.mkv">Torrent</a>
<a href="https://new.gdtot.eu/file/2249188511">G-Drive- 1</a>
<a href="https://anonfiles.com/J3XaV4Uap5">Anon-File</a>
<a href="https://ninjastream.to/download/2KGZ9JB3Mm4Bn">Direct Link</a>
<a href="https://www.imdb.com/title/tt1234567/">IMDb</a>
<a href="https://en.wikipedia.org/wiki/Rams">Wiki</a>
<a href="https://1xcinema.com/movie/rams">Watch on 1XCinema</a>
<a href="https://lordhd.dad/post/rams">LordHD</a>
<a href="https://katmoviehd.fit/other">sister site</a>
"""


class LegacyLayoutTests(unittest.TestCase):
    """The pre-2022 download block (6,135 rows booked as failures on 2026-10-23)."""

    def test_legacy_block_yields_releases(self):
        rels = import_katmoviehd.parse_katmoviehd_legacy_releases(LEGACY_CONTENT)
        types = sorted(r["source_type"] for r in rels)
        self.assertEqual(types, ["anonfiles", "gdtot", "magnet", "ninjastream", "torrent"])
        self.assertTrue(all(r["bridge_url"] for r in rels))

    def test_legacy_block_ignores_nav_and_promo_links(self):
        urls = " ".join(r["bridge_url"] for r in
                        import_katmoviehd.parse_katmoviehd_legacy_releases(LEGACY_CONTENT))
        for host in ("imdb.com", "wikipedia", "1xcinema", "lordhd", "katmoviehd.fit"):
            self.assertNotIn(host, urls)

    def test_magnet_hash_and_quality_are_kept(self):
        rels = import_katmoviehd.parse_katmoviehd_legacy_releases(LEGACY_CONTENT)
        mag = next(r for r in rels if r["source_type"] == "magnet")
        self.assertEqual(mag["file_id"], "e5913b225017bbb677335d7f3bca71d74fa2ccc6")
        self.assertEqual(mag["quality"], "720p")

    def test_fallback_only_runs_when_modern_patterns_find_nothing(self):
        # Modern content keeps its own answer untouched.
        modern = import_katmoviehd.parse_katmoviehd_releases(
            '<a href="https://hubcloud.foo/drive/abc">1080p</a>')
        self.assertEqual([r["source_type"] for r in modern], ["hubcloud"])
        # Content with both layouts reports the modern links only.
        both = import_katmoviehd.parse_katmoviehd_releases(
            '<a href="https://hubcloud.foo/drive/abc">1080p</a>' + LEGACY_CONTENT)
        self.assertEqual([r["source_type"] for r in both], ["hubcloud"])

    def test_legacy_sources_are_stored_verbatim_without_api_lookup(self):
        calls = []

        class NoNetworkClient:
            def get_text(self, *a, **k):
                raise AssertionError("legacy links must not be resolved over HTTP")

            def get_api_json(self, url, timeout=12):
                calls.append(url)
                return None

        for r in import_katmoviehd.parse_katmoviehd_legacy_releases(LEGACY_CONTENT):
            size, sources = import_katmoviehd.resolve_file_sources(
                client=NoNetworkClient(), file_id=r["file_id"],
                bridge_url=r["bridge_url"], source_type=r["source_type"])
            self.assertEqual(size, None)
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["service"], r["source_type"])
            self.assertEqual(sources[0]["final_url"], r["bridge_url"])
        self.assertEqual(calls, [], "the KatDrive REST API has no legacy records")


#: The rendered Sinners post page's download library, verbatim shape from the
#: live page (2026-12-09, Frankfurt): 1 watch variant + 5 download variants,
#: every button a /go/<slug>/ vidxone gateway, quality + size in the title.
SINNERS_DL_LIB_HTML = """
<div class="fe-dl-lib fe-dl-lib--movie" aria-label="Download library">
<section class="fe-dl-lib__group fe-dl-lib__group--watch"><h3 class="fe-dl-lib__group-title">Watch Online</h3>
<div class="fe-dl-lib__variants"><div class="fe-dl-lib__variant">
<div class="fe-dl-lib__variant-head"><span class="fe-dl-lib__variant-title">Watch Online</span>
<span class="fe-dl-lib__variant-meta">WATCH ONLINE</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn fe-dl-lib__btn--watch"
href="https://katmoviehd.mom/go/kmhd-279196-watch-online/">Watch Online</a></div></div></div></section>
<section class="fe-dl-lib__group fe-dl-lib__group--quality_set"><h3 class="fe-dl-lib__group-title">Download Links</h3>
<div class="fe-dl-lib__variants">
<div class="fe-dl-lib__variant"><div class="fe-dl-lib__variant-head">
<span class="fe-dl-lib__variant-title">480p [647MB]</span><span class="fe-dl-lib__variant-meta">647MB</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn"
href="https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/">Download</a></div></div>
<div class="fe-dl-lib__variant"><div class="fe-dl-lib__variant-head">
<span class="fe-dl-lib__variant-title">720p 10bit [944MB]</span><span class="fe-dl-lib__variant-meta">944MB</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn"
href="https://katmoviehd.mom/go/kmhd-279196-720p-10bit-links-944mb/">Download</a></div></div>
<div class="fe-dl-lib__variant"><div class="fe-dl-lib__variant-head">
<span class="fe-dl-lib__variant-title">720p [1.28GB]</span><span class="fe-dl-lib__variant-meta">1.28GB</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn"
href="https://katmoviehd.mom/go/kmhd-279196-720p-links-1-28gb/">Download</a></div></div>
<div class="fe-dl-lib__variant"><div class="fe-dl-lib__variant-head">
<span class="fe-dl-lib__variant-title">1080p 10bit 5.1 [2.31GB]</span><span class="fe-dl-lib__variant-meta">2.31GB</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn"
href="https://katmoviehd.mom/go/kmhd-279196-1080p-10bit-5-1-links-2-31gb/">Download</a></div></div>
<div class="fe-dl-lib__variant"><div class="fe-dl-lib__variant-head">
<span class="fe-dl-lib__variant-title">2160p HDR DV [6.07GB]</span><span class="fe-dl-lib__variant-meta">6.07GB</span></div>
<div class="fe-dl-lib__entries"><a class="fe-dl-lib__btn"
href="https://katmoviehd.mom/go/kmhd-279196-2160p-hdr-dv-links-6-07gb/">Download</a></div></div>
</div></section></div>
"""

#: Post content as the SvelteKit detail chunk carries it (2026-12-09): the
#: info block as a <ul> list, but ZERO /go/ anchors — the library lives
#: only in the page. (The rendered intro paragraph is the same text plain;
#: the chunk's list form is what the extractor's <strong> regexes read.)
SINNERS_CHUNK_CONTENT = (
    "<p>Download Sinners (2025) BluRay 1080p 720p 480p Dual Audio "
    "[Hindi Studio Dubbed &amp; English] , Watch Sinners Full Movie in Hindi "
    "Online Free on KatMovieHD . Movie Name: Sinners (2025)</p>"
    "<ul><li><strong><a href=\"https://www.imdb.com/title/tt31193180/\">"
    "IMDb Rating:-7.5/10</a></strong></li>"
    "<li><strong>Director:</strong> Ryan Coogler</li>"
    "<li><strong>Stars:</strong> Michael B. Jordan, Jack O'Connell, Hailee Steinfeld</li>"
    "<li><strong>Genres: </strong>Action, Drama, Horror</li></ul>"
    "<a href=\"/category/dubbed-movie/\">Hindi</a> G-Direct Links"
)


class DownloadLibraryTests(unittest.TestCase):
    """The /go/ vidxone gateway library (B4 rank 10, 2026-12-09)."""

    def test_sinners_library_yields_six_vidxone_releases(self):
        rels = import_katmoviehd.parse_katmoviehd_download_library(SINNERS_DL_LIB_HTML)
        self.assertEqual(len(rels), 6)
        self.assertEqual([r["quality"] for r in rels],
                         ["HD", "480p", "720p", "720p", "1080p", "2160p"])
        self.assertTrue(all(r["source_type"] == "vidxone" for r in rels))
        self.assertEqual(rels[0]["label"], "Watch Online")
        self.assertEqual(rels[0]["bridge_url"],
                         "https://katmoviehd.mom/go/kmhd-279196-watch-online/")
        self.assertEqual(rels[1]["file_id"], "kmhd-279196-480p-links-647mb")
        self.assertEqual(rels[1]["size_bytes"], 647 * 1024 ** 2)
        self.assertEqual(rels[4]["label"], "1080p 10bit 5.1 [2.31GB]")
        self.assertEqual(rels[4]["size_bytes"], int(2.31 * 1024 ** 3))
        self.assertEqual(rels[5]["resolution"], "2160p")
        self.assertEqual(rels[5]["size_bytes"], int(6.07 * 1024 ** 3))

    def test_empty_or_library_free_page_yields_nothing(self):
        self.assertEqual(import_katmoviehd.parse_katmoviehd_download_library(None), [])
        self.assertEqual(import_katmoviehd.parse_katmoviehd_download_library("<p>no library</p>"), [])

    def test_size_labels_parse(self):
        self.assertEqual(import_katmoviehd._parse_kmhd_size_bytes("647MB"), 647 * 1024 ** 2)
        self.assertEqual(import_katmoviehd._parse_kmhd_size_bytes("1.28GB"), int(1.28 * 1024 ** 3))
        self.assertIsNone(import_katmoviehd._parse_kmhd_size_bytes("Watch Online"))
        self.assertIsNone(import_katmoviehd._parse_kmhd_size_bytes(None))


class VidxoneResolveTests(unittest.TestCase):
    """The gateway is stored verbatim — no session is ever minted at harvest."""

    def test_vidxone_gateway_stored_verbatim_without_network(self):
        class NoNetworkClient:
            def get_text(self, *a, **k):
                raise AssertionError("a vidxone gateway must not be resolved over HTTP")

            def get_api_json(self, url, timeout=12):
                raise AssertionError("a vidxone gateway must not call the KatDrive API")

        size, sources = import_katmoviehd.resolve_file_sources(
            client=NoNetworkClient(), file_id="kmhd-279196-480p-links-647mb",
            bridge_url="https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/",
            source_type="vidxone")
        self.assertIsNone(size)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "vidxone")
        self.assertEqual(sources[0]["final_url"],
                         "https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/")
        self.assertEqual(sources[0]["is_temporary"], 0)


class WpJsonTests(unittest.TestCase):
    """WP-JSON fallback enumeration (probed live 200, 2026-12-09)."""

    def test_normalize_wp_post(self):
        item = import_katmoviehd.normalize_wp_post({
            "slug": "sinners-2025-hindi",
            "title": {"rendered": "Sinners (2025) Hindi Dubbed &amp; English [Dual Audio]"},
            "content": {"rendered": "<p>Download Sinners</p>"},
            "date": "2026-12-01T10:00:00",
            "categories": [12, 34],
        })
        self.assertIsNotNone(item)
        self.assertEqual(item["slug"], "sinners-2025-hindi")
        self.assertEqual(item["post_title"], "Sinners (2025) Hindi Dubbed & English [Dual Audio]")
        self.assertEqual(item["categories"], [])
        self.assertEqual(item["content_rendered"], "<p>Download Sinners</p>")

    def test_normalize_wp_post_rejects_missing_slug_or_title(self):
        self.assertIsNone(import_katmoviehd.normalize_wp_post({"slug": "", "title": {"rendered": "x"}}))
        self.assertIsNone(import_katmoviehd.normalize_wp_post({"slug": "x", "title": {"rendered": ""}}))
        self.assertIsNone(import_katmoviehd.normalize_wp_post("not-a-dict"))

    def test_wpjson_sync_stores_rows(self):
        fixture = json.dumps([
            {"slug": "sinners-2025-hindi", "title": {"rendered": "Sinners (2025)"},
             "content": {"rendered": "<p>hi</p>"}, "date": "2026-12-01T10:00:00", "categories": []},
            {"slug": "dark-s1-hindi", "title": {"rendered": "Dark S1 Hindi"},
             "content": {"rendered": "<p>hi</p>"}, "date": "2026-12-01T09:00:00", "categories": []},
        ])
        calls = []

        def fake_get_text(self, url, headers=None, timeout=15, retries=3):
            calls.append(url)
            return 200, {}, fixture

        tmp = tempfile.TemporaryDirectory()
        try:
            db_path = Path(tmp.name) / "katmoviehd.db"
            orig = import_katmoviehd.KatMovieHDClient.get_text
            import_katmoviehd.KatMovieHDClient.get_text = fake_get_text
            try:
                total = import_katmoviehd.sync_wpjson_api_to_db(db_path, max_pages=1)
            finally:
                import_katmoviehd.KatMovieHDClient.get_text = orig
            self.assertEqual(total, 2)
            self.assertTrue(all("/wp-json/wp/v2/posts" in u for u in calls))
            with sqlite3.connect(str(db_path)) as conn:
                rows = conn.execute(
                    "SELECT slug, site FROM sitemap_cache ORDER BY slug").fetchall()
            self.assertEqual(rows, [("dark-s1-hindi", "katmoviehd"),
                                    ("sinners-2025-hindi", "katmoviehd")])
        finally:
            tmp.cleanup()


class SveltekitHostTests(unittest.TestCase):
    """__data.json is fetched from the SvelteKit host, never the registry base."""

    def test_sveltekit_api_base_is_the_top_host(self):
        self.assertEqual(import_katmoviehd.SVELTEKIT_API_BASE, "https://new.katmoviehd.top")
        self.assertNotEqual(import_katmoviehd.SVELTEKIT_API_BASE,
                            "https://katmoviehd.mom")

    def test_sveltekit_sync_queries_the_top_host(self):
        chunk_line = json.dumps({
            "type": "chunk", "id": 1,
            "data": [
                {"success": 1, "data": 2}, True,
                {"items": 3, "page": 10, "perPage": 11, "totalItems": 12, "totalPages": 12},
                [4],
                {"categories": 5, "created": 7, "id": 8, "post_status": 9,
                 "post_title": 10, "slug": 11, "thumbnail_image": 12},
                [6], "action", "2026-10-18T12:00:00Z", "12345", "publish",
                "Test Movie (2026)", "test-movie-2026",
                "https://image.tmdb.org/t/p/w500/test.jpg",
            ],
        })
        calls = []

        def fake_get_text(self, url, headers=None, timeout=15, retries=3):
            calls.append(url)
            return 200, {}, chunk_line

        tmp = tempfile.TemporaryDirectory()
        try:
            db_path = Path(tmp.name) / "katmoviehd.db"
            orig = import_katmoviehd.KatMovieHDClient.get_text
            import_katmoviehd.KatMovieHDClient.get_text = fake_get_text
            try:
                total = import_katmoviehd.sync_sveltekit_api_to_db(db_path, max_pages=1)
            finally:
                import_katmoviehd.KatMovieHDClient.get_text = orig
            self.assertEqual(total, 1)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0].startswith("https://new.katmoviehd.top/__data.json?page=1"))
        finally:
            tmp.cleanup()


class DetailExtractorLibraryTests(unittest.TestCase):
    """The detail extractor reads metadata from the chunk and links from the page."""

    def test_sinners_detail_uses_chunk_for_info_and_page_for_links(self):
        chunk_line = json.dumps({
            "type": "chunk", "id": 1,
            "data": [{}, True, {}, SINNERS_CHUNK_CONTENT],
        })

        class StubClient:
            def get_text(self, url, headers=None, timeout=15, retries=3):
                if "__data.json" in url:
                    self.chunk_url = url
                    return 200, {}, chunk_line
                self.page_url = url
                return 200, {}, SINNERS_DL_LIB_HTML

        client = StubClient()
        cached = {
            "post_title": "Sinners (2025) Hindi Dubbed (Studio Dub 5.1) & English "
                          "[Dual Audio] BluRay 4k 2160p 1080p 720p 480p HD [Full Movie]",
            "thumbnail_image": "https://image.tmdb.org/t/p/w500/sinners.jpg",
            "categories": ["dubbed-movie"],
        }
        data, cause = import_katmoviehd.extract_post_data_katmoviehd_detailed(
            client, "https://katmoviehd.mom/sinners-2025-hindi",
            "sinners-2025-hindi", cached, resolve_direct=False)
        self.assertEqual(cause, "ok", data)
        self.assertIsNotNone(data)
        self.assertEqual(data["title"], "Sinners")
        self.assertEqual(data["year"], 2025)
        self.assertEqual(data["rating"], 7.5)
        self.assertEqual(data["director"], "Ryan Coogler")
        # The chunk carries no /go/ links; the page library supplies all six.
        self.assertEqual(len(data["releases"]), 6)
        self.assertTrue(all(r["sources"][0]["service"] == "vidxone"
                            for r in data["releases"]))
        self.assertEqual(data["releases"][1]["size_bytes"], 647 * 1024 ** 2)
        # The chunk — not the registry base — was fetched from the SvelteKit host.
        self.assertTrue(client.chunk_url.startswith("https://new.katmoviehd.top/"))
        self.assertTrue(client.page_url.startswith("https://katmoviehd.mom/"))


if __name__ == "__main__":
    unittest.main()
