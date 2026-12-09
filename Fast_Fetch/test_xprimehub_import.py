#!/usr/bin/env python3
"""
test_xprimehub_import.py — Unit tests for the XprimeHub importer (Session 104).

Tests:
  1. Post parsing: nexdrive bridge extracted, quality from the title.
  2. Adult flag: EVERY row is_18_plus = 1, even for a title with no adult token
     (site authority via fast_fetch.ADULT_SOURCE_SITES + the importer's own assert).
  3. Save path: a saved row in a temp staging DB carries the flag.
  4. Sitemap sync: index -> post-sitemap1..5 locs land in sitemap_cache.
  5. Registry: the xprimehub entry exists with the live base and the 18+ note.

100% Python Standard Library. Zero external dependencies. Offline — temp SQLite
files only, no network, no catalog read.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import fast_fetch
import import_xprimehub

SAMPLE_XP_POST_HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Stuck Analphoria 2026 English Adult Short Film 720p Download - XprimeHub</title>
    <meta property="og:image" content="https://xprimehub.pics/wp-content/uploads/2026/11/stuck-analphoria-poster.jpg">
</head>
<body>
    <h1>Stuck Analphoria 2026 English Adult Short Film 720p Download</h1>
    <div class="entry-content">
        <p><strong>Storyline:</strong> A short adult drama.</p>
        <p><a href="https://nexdrive.beer/genxfm_xp_001/">\u26a1 Download Now \u26a1</a></p>
    </div>
</body>
</html>
"""

SAMPLE_XP_NEUTRAL_HTML = """
<!DOCTYPE html>
<html>
<head><title>Midnight Web Series S01 2026 Hindi 720p Download - XprimeHub</title></head>
<body>
    <h1>Midnight Web Series S01 2026 Hindi 720p Download</h1>
    <div class="entry-content">
        <p><a href="https://nexdrive.beer/genxfm_xp_002/">\u26a1 Download Now \u26a1</a></p>
    </div>
</body>
</html>
"""


class TestXprimeHubExtract(unittest.TestCase):
    def test_post_parses_nexdrive_bridge(self):
        data = import_xprimehub.extract_post_data_xprimehub(
            "https://xprimehub.pics/stuck-analphoria-2026-english-adult-short-film-720p-download/",
            SAMPLE_XP_POST_HTML,
            resolve_bridges=False,
        )
        self.assertIsNotNone(data)
        self.assertEqual(data["source_site"], "xprimehub")
        self.assertEqual(len(data["releases"]), 1)
        rel = data["releases"][0]
        self.assertEqual(rel["quality"], "720p")
        self.assertEqual(rel["sources"][0]["service"], "nexdrive")
        self.assertEqual(rel["sources"][0]["source_url"], "https://nexdrive.beer/genxfm_xp_001/")

    def test_every_row_flagged_adult_even_without_adult_token(self):
        # The neutral title carries NO adult token: only site authority may flag it.
        self.assertEqual(fast_fetch.is_adult_title("Midnight Web Series S01 2026 Hindi"), 0)
        data = import_xprimehub.extract_post_data_xprimehub(
            "https://xprimehub.pics/midnight-web-series-s01-2026-hindi-720p-download/",
            SAMPLE_XP_NEUTRAL_HTML,
            resolve_bridges=False,
        )
        self.assertIsNotNone(data)
        self.assertEqual(data["is_18_plus"], 1)

    def test_site_authority_flags_neutral_title(self):
        self.assertEqual(
            fast_fetch.is_adult_title("Midnight Web Series S01", source_site="xprimehub"), 1)
        self.assertEqual(
            fast_fetch.is_adult_title("Midnight Web Series S01", source_site="rogmovies"), 0)


class TestXprimeHubNexdriveBridge(unittest.TestCase):
    """Lane B retry §1.3 (2026-12-09): the nexdrive bridge carries 5 host
    links in static HTML — fastdl, vcloud, vegadrive, filebee, vglist.
    vglist.cv sits OUTSIDE the download <p> block (bookmark div) and is a
    redirect to 1vegamovies.pics, not a file host: it must be recorded as
    a redirect, never resolved. Old bridges add dgdrive.pro (DNS-dead)
    and gdtot (JS-driven): both recorded as-is, never resolved.
    Fixtures model the live bridge pages (post 29146 newest, post 11835
    oldest); all fetches are mocked — no live network in tests."""

    BRIDGE_POST_HTML = """
<!DOCTYPE html>
<html>
<head><title>Sample Title 2026 English Adult Short Film 720p Download - XprimeHub</title></head>
<body>
    <h1>Sample Title 2026 English Adult Short Film 720p Download</h1>
    <div class="entry-content">
        <p><a href="https://nexdrive.beer/genxfm_xp_bridge/">\u26a1 Download Now \u26a1</a></p>
    </div>
</body>
</html>
"""

    BRIDGE_NEW_HTML = """
<html><head><title>Sample Title (2026) English WEB-DL Movie 720p [920MB] - Nexdrive.Beer</title></head>
<body>
<div class="entry-inner">
<div class="fittextedtextn2">Please Bookmark Our Websites <span><a href="https://vglist.cv">VgList.cv</a></span></div>
<p style="text-align: center;"><a href="https://fastdl.beer/embed.php?download=XPNEW123" target="_blank"><button>\u26a1 G-Direct [Instant]</button></a>
<a href="https://vcloud.my/afuumbg-55-wknh" target="_blank"><button>\u26a1 V-Cloud [Resumable]</button></a>
<a href="https://one.vegadrive.app/s/UrXEFfYUMRSY" target="_blank"><button>\u26a1 V-Drive [Multi]</button></a>
<a href="https://filebee.live/file/6b1707ca687b1ded0272945b" target="_blank"><button>\u26a1 Filepress [G-Drive]</button></a></p>
</div>
</body></html>
"""

    BRIDGE_OLD_HTML = """
<html><head><title>Sample Old Title (2024) Hindi 720p [170MB] - Nexdrive.Beer</title></head>
<body>
<div class="entry-inner">
<div class="fittextedtextn2">Please Bookmark Our Websites <span><a href="https://vglist.cv">VgList.cv</a></span></div>
<p style="text-align: center;"><a href="https://dgdrive.pro/t0tw1huc8hhm" target="_blank"><button>DropGalaxy</button></a>
<a href="https://fastdl.beer/embed?download=XPOLD456" target="_blank"><button>\u26a1 G-Direct [Instant]</button></a>
<a href="https://filebee.xyz/file/65bfe17f9a09a5c511c1c123" target="_blank"><button>\u26a1 Filepress [G-Drive]</button></a>
<a href="https://new26.gdtot.dad/file/182221831" target="_blank"><button>\u26a1 GDToT [G-Drive]</button></a>
<a href="https://vcloud.my/fjcjuv1vmn0jf_j" target="_blank"><button>\u26a1 V-Cloud [Resumable]</button></a></p>
</div>
</body></html>
"""

    FASTDL_EMBED_HTML = """
<html><head><title>redirecting ...</title></head><body>
<script>
var reurl = "https://fastdl.beer/dl.php?link=https://video-downloads.googleusercontent.com/ADGPM2testTOKEN123";
</script>
</body></html>
"""

    def _extract(self, bridge_html):
        class FakeClient:
            def get_text(self, url, referer=None, timeout=15):
                return 200, url, bridge_html

        def fake_http_get(url, timeout=10, max_retries=1, clearance=None):
            if "fastdl.beer" in url:
                return 200, url, self.FASTDL_EMBED_HTML
            return 0, url, ""

        with patch.object(fast_fetch, "http_get", side_effect=fake_http_get):
            return import_xprimehub.extract_post_data_xprimehub(
                "https://xprimehub.pics/sample-title-2026-english-adult-short-film-720p-download/",
                self.BRIDGE_POST_HTML,
                client=FakeClient(), resolve_bridges=True)

    def test_new_bridge_extracts_all_five_hosts(self):
        data = self._extract(self.BRIDGE_NEW_HTML)
        self.assertIsNotNone(data)
        self.assertEqual(data["is_18_plus"], 1)
        self.assertEqual(len(data["releases"]), 1)
        sources = data["releases"][0]["sources"]
        self.assertEqual([s["service"] for s in sources],
                         ["fastdl", "vcloud", "vegadrive", "filepress", "vglist"])

    def test_new_bridge_fastdl_resolves_to_googleusercontent(self):
        data = self._extract(self.BRIDGE_NEW_HTML)
        fastdl = data["releases"][0]["sources"][0]
        self.assertEqual(fastdl["service"], "fastdl")
        self.assertEqual(fastdl["final_url"],
                         "https://video-downloads.googleusercontent.com/ADGPM2testTOKEN123")
        self.assertEqual(fastdl["playback_type"], "direct")

    def test_new_bridge_vglist_is_a_redirect_not_a_file(self):
        data = self._extract(self.BRIDGE_NEW_HTML)
        vglist = data["releases"][0]["sources"][-1]
        self.assertEqual(vglist["service"], "vglist")
        self.assertEqual(vglist["source_name"], "VgList [Redirect]")
        self.assertEqual(vglist["final_url"], "https://vglist.cv")
        self.assertEqual(vglist["playback_type"], "url")
        self.assertNotIn("1vegamovies", vglist["final_url"])

    def test_old_bridge_records_dead_and_js_hosts_as_is(self):
        data = self._extract(self.BRIDGE_OLD_HTML)
        sources = data["releases"][0]["sources"]
        by_service = {s["service"]: s for s in sources}
        self.assertEqual(by_service["dgdrive"]["final_url"],
                         "https://dgdrive.pro/t0tw1huc8hhm")
        self.assertEqual(by_service["dgdrive"]["playback_type"], "url")
        self.assertEqual(by_service["new26"]["final_url"],
                         "https://new26.gdtot.dad/file/182221831")
        self.assertEqual(by_service["new26"]["playback_type"], "url")
        self.assertIn("vglist", by_service)
        self.assertEqual(by_service["vglist"]["playback_type"], "url")

    def test_old_bridge_fastdl_old_embed_form_resolves(self):
        data = self._extract(self.BRIDGE_OLD_HTML)
        fastdl = [s for s in data["releases"][0]["sources"]
                  if s["service"] == "fastdl"][0]
        self.assertEqual(fastdl["final_url"],
                         "https://video-downloads.googleusercontent.com/ADGPM2testTOKEN123")
        self.assertEqual(fastdl["playback_type"], "direct")


class TestXprimeHubSave(unittest.TestCase):
    def test_saved_row_carries_flag_in_staging_db(self):
        data = import_xprimehub.extract_post_data_xprimehub(
            "https://xprimehub.pics/midnight-web-series-s01-2026-hindi-720p-download/",
            SAMPLE_XP_NEUTRAL_HTML,
            resolve_bridges=False,
        )
        self.assertIsNotNone(data)
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            fast_fetch.DB_PATH = db_path
            fast_fetch.init_db()
            post_id = import_xprimehub.save_post_record(data, db_path)
            self.assertGreater(post_id, 0)
            with sqlite3.connect(str(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT is_18_plus, source_site FROM posts WHERE id = ?", (post_id,)
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["is_18_plus"], 1)
            self.assertEqual(row["source_site"], "xprimehub")


class TestXprimeHubSitemap(unittest.TestCase):
    def test_sync_reads_index_then_sub_sitemaps(self):
        index_xml = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex><sitemap><loc>https://xprimehub.pics/post-sitemap1.xml</loc></sitemap>
<sitemap><loc>https://xprimehub.pics/post-sitemap2.xml</loc></sitemap></sitemapindex>"""
        sub_xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>https://xprimehub.pics/midnight-web-series-s01-2026-hindi-720p-download/</loc></url>
<url><loc>https://xprimehub.pics/category/adult/</loc></url></urlset>"""
        client = MagicMock()
        client.base_url = "https://xprimehub.pics"
        client.get_text.side_effect = [
            (200, "https://xprimehub.pics/sitemap.xml", index_xml),
            (200, "https://xprimehub.pics/post-sitemap1.xml", sub_xml),
            (200, "https://xprimehub.pics/post-sitemap2.xml", sub_xml),
        ]
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            n = import_xprimehub.sync_sitemap_to_db(client, db_path)
            self.assertEqual(n, 1)
            with sqlite3.connect(str(db_path)) as conn:
                rows = conn.execute(
                    "SELECT loc, site FROM sitemap_cache WHERE site = 'xprimehub'"
                ).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("midnight-web-series", rows[0][0])


REST_PAGE_1 = json.dumps([
    {"id": 9002, "date": "2026-11-23T01:58:45",
     "slug": "midnight-web-series-s01-2026-hindi-720p-download",
     "link": "https://xprimehub.pics/midnight-web-series-s01-2026-hindi-720p-download/"},
    {"id": 9001, "date": "2026-11-22T10:00:00",
     "slug": "stuck-analphoria-2026-english-adult-short-film-720p-download",
     "link": "https://xprimehub.pics/stuck-analphoria-2026-english-adult-short-film-720p-download/"},
])
# Poisoned cross-page variant: page 1's body served for page 2.
REST_PAGE_1_AGAIN = REST_PAGE_1
REST_PAGE_2 = json.dumps([
    {"id": 9000, "date": "2026-11-21T09:00:00",
     "slug": "neon-nights-2026-hindi-720p-download",
     "link": "https://xprimehub.pics/neon-nights-2026-hindi-720p-download/"},
    {"id": 8999, "date": "2026-11-21T08:00:00",
     "slug": "velvet-dreams-2026-hindi-720p-download",
     "link": "https://xprimehub.pics/velvet-dreams-2026-hindi-720p-download/"},
])
REST_PAGE_3 = json.dumps([
    {"id": 8998, "date": "2026-11-20T09:00:00",
     "slug": "crimson-hour-2026-hindi-720p-download",
     "link": "https://xprimehub.pics/crimson-hour-2026-hindi-720p-download/"},
    {"id": 8997, "date": "2026-11-20T09:00:00", "slug": "adult",
     "link": "https://xprimehub.pics/category/adult/"},
])
REST_HDRS = {"x-wp-total": "5", "x-wp-totalpages": "3"}


def _rest_resp(text):
    return (200, "https://xprimehub.pics/wp-json/wp/v2/posts", text, REST_HDRS)


class TestXprimeHubRest(unittest.TestCase):
    def test_sync_pages_rest_and_rejects_poisoned_variant(self):
        client = MagicMock()
        client.base_url = "https://xprimehub.pics"
        client.get_with_headers.side_effect = [
            _rest_resp(REST_PAGE_1),        # probe: page 1
            _rest_resp(REST_PAGE_1_AGAIN),  # page 2, attempt 1: poisoned (page-1 body)
            _rest_resp(REST_PAGE_2),        # page 2, attempt 2: clean
            _rest_resp(REST_PAGE_3),        # page 3 (last): 1 post + 1 category link
        ]
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            n = import_xprimehub.sync_wp_rest_to_db(client, db_path, per_page=2)
            self.assertEqual(n, 5)  # the /category/ link is excluded
            with sqlite3.connect(str(db_path)) as conn:
                rows = conn.execute(
                    "SELECT loc, lastmod, slug, site FROM sitemap_cache"
                    " WHERE site = 'xprimehub' ORDER BY loc"
                ).fetchall()
            self.assertEqual(len(rows), 5)
            by_slug = {r[2]: r for r in rows}
            midnight = by_slug["midnight-web-series-s01-2026-hindi-720p-download"]
            self.assertEqual(midnight[1], "2026-11-23T01:58:45")  # WP date -> lastmod
            self.assertTrue(all(r[3] == "xprimehub" for r in rows))
            urls = [c.args[0] for c in client.get_with_headers.call_args_list]
            self.assertEqual(len(urls), 4)  # the poisoned page cost one retry
            self.assertTrue(all("wp-json/wp/v2/posts" in u for u in urls))
            self.assertIn("per_page=2", urls[0])
            self.assertIn("page=2", urls[1])

    def test_unverifiable_page_is_skipped_not_truncating(self):
        client = MagicMock()
        client.base_url = "https://xprimehub.pics"
        client.get_with_headers.side_effect = [
            _rest_resp(REST_PAGE_1),        # probe: page 1
            _rest_resp(REST_PAGE_1_AGAIN),  # page 2, attempt 1: poisoned
            _rest_resp(REST_PAGE_1_AGAIN),  # page 2, attempt 2: poisoned again
            _rest_resp(REST_PAGE_3),        # page 3: clean (ids below the floor)
        ]
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            n = import_xprimehub.sync_wp_rest_to_db(client, db_path, per_page=2,
                                                    max_page_retries=2)
            self.assertEqual(n, 3)  # pages 1 + 3; page 2 skipped, not truncating
            with sqlite3.connect(str(db_path)) as conn:
                locs = [r[0] for r in conn.execute(
                    "SELECT loc FROM sitemap_cache WHERE site = 'xprimehub'")]
            self.assertTrue(any("crimson-hour-2026-hindi-720p-download" in loc for loc in locs))
            self.assertEqual(len(locs), 3)

    def test_rest_non_200_stops_with_zero(self):
        client = MagicMock()
        client.base_url = "https://xprimehub.pics"
        client.get_with_headers.return_value = (403, "https://xprimehub.pics/wp-json/wp/v2/posts", "", {})
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            self.assertEqual(import_xprimehub.sync_wp_rest_to_db(client, db_path), 0)

    def test_rest_non_json_stops_with_zero(self):
        client = MagicMock()
        client.base_url = "https://xprimehub.pics"
        client.get_with_headers.return_value = (200, "https://xprimehub.pics/wp-json/wp/v2/posts", "not json", {})
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "xprimehub.db"
            self.assertEqual(import_xprimehub.sync_wp_rest_to_db(client, db_path), 0)


class TestXprimeHubRegistry(unittest.TestCase):
    def test_registry_entry_is_adult_scrape_only(self):
        reg_path = Path(__file__).parent / "domain_registry.json"
        reg = json.loads(reg_path.read_text())
        entry = reg["sites"]["xprimehub"]
        self.assertEqual(entry["active_base_url"], "https://xprimehub.rest")
        self.assertEqual(entry["api_type"], "wp_rest_api")
        self.assertIn("/wp-json/wp/v2/posts", entry.get("api_endpoint", ""))
        self.assertIn("18+", entry.get("notes", ""))
        self.assertIn("never publish", entry.get("notes", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
