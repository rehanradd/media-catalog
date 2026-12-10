#!/usr/bin/env python3
"""Offline tests for import_topmovies.py (no network, no live DB).

Fixtures are shaped from the real TopMovies data probed live from Frankfurt
on 2026-12-09: the Vakeel Saab 2021 post (leechpro bridges, sizes in the
title, WEB-DL print) and the leechpro five-button hub (same family as
MoviesMod's modpro hub).
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_topmovies as tm

POST_URL = "https://moviesleech.help/download-vakeel-saab-2021-hindi-dubbed/"
SID_A = ("THpveVRFRjJpV3pwVUxzNUZOQk5KN2ZKdDNxWFRHZnpaZjdqZDYyUzliWFcwRkJK"
         "K2dGcENBR1lXYzVaTXZZWWVqNDNnd2FndGVBN2lCR09ZYWdzSk9UaS9WanJnTTFI"
         "eDZzTVNwUkJHNFEySFpCVEYwWUM1d1VNZEYrWnBSUzJBM0ZHMEo3Ky9DWThVU0Z6"
         "NjJpRVo4MlYxbGxRVUlJSDc1OFhDUnlB")
SID_B = "VEhwdmVEUkYyRjJpV3pwVUxzNUZOQk5KN2ZKdDNxWFRHZnpaZjdqZDYyUzliWFcw"
URLFLIX_ID = "QWxpMTIzNDU2"
VIEW_HTML = """
<html><body><h1>Download Files</h1>
<a href="https://anonfiles.com/abc/file1.mkv">file1.mkv</a>
<a href="https://bayfiles.com/def/file2.mkv">file2.mkv</a>
<a href="https://dropapk.to/ghi/file3.mkv">file3.mkv</a>
<a href="https://gofile.io/d/aEoRiB">gofile folder</a>
<a href="https://racaty.io/jkl/file5.mkv">file5.mkv</a>
<a href="https://urlflix.xyz/login.php">Login</a>
</body></html>
"""
POST_HTML = f"""
<html><head><title>Download Vakeel Saab (2021) Hindi Dubbed 720p [800MB] ||
1080p [2.7GB] WEB-DL - TopMovies</title></head><body>
<p>Download 720p [800MB] <a href="https://leechpro.blog/archives/91001">
Download 720p</a></p>
<p>Download 1080p [2.7GB] <a href="https://leechpro.blog/archives/91002">
Download 1080p</a></p>
<p><a href="https://www.imdb.com/title/tt1234567/">IMDb</a></p>
</body></html>
"""
HUB_HTML = f"""
<html><body>
<a class="maxbutton-1" title="&#10004; Fast Google Drive Links"
   href="https://en.thenaukriadda.in/?sid={SID_A}">G-Drive</a>
<a class="maxbutton-2" title="&#10004; Fast Google Drive Links"
   href="https://thenaukriadda.com/?sid={SID_B}">G-Drive 2</a>
<a class="maxbutton-3" title="&#10004; G-Drive Direct Links"
   href="https://gdrivepro.xyz/d/GD123">G-Drive Direct</a>
<a class="maxbutton-4" title="&#10004; OneDrive Direct Download"
   href="https://en.thenaukriadda.in/?sid={SID_A}">OneDrive</a>
<a class="maxbutton-5" title="&#10004; Other Storage Server Links"
   href="https://urlflix.xyz/gets/{URLFLIX_ID}">Other Storage</a>
</body></html>
"""
INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex><sitemap><loc>https://moviesleech.help/post-sitemap.xml</loc></sitemap>
<sitemap><loc>https://moviesleech.help/page-sitemap.xml</loc></sitemap></sitemapindex>"""
POST_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url></urlset>"""


class ParseTests(unittest.TestCase):
    def test_slug_from_typo_prefixes(self):
        # Census 2026-12-10: 9 real posts carry typo prefixes the old
        # `download-` pattern dropped (ownload- x8, mdownload- x1).
        self.assertEqual(
            tm.slug_from("https://moviesleech.help/ownload-qala-2022-hindi-netflix-movie-web-dl/"),
            "ownload-qala-2022-hindi-netflix-movie-web-dl")
        self.assertEqual(
            tm.slug_from("https://moviesleech.help/mdownload-tumbbad-2018-hindi-movie-bluray-480p-500mb-720p-800mb-1080p-1-5gb/"),
            "mdownload-tumbbad-2018-hindi-movie-bluray-480p-500mb-720p-800mb-1080p-1-5gb")
        self.assertEqual(tm.slug_from("https://moviesleech.help/"), "")
        self.assertEqual(tm.slug_from("https://moviesleech.help/__trashed-2/"), "")

    def test_parse_sitemap_keeps_typo_posts(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>https://moviesleech.help/</loc></url>
<url><loc>https://moviesleech.help/ownload-dhokha-2022-hindi-movie/</loc></url>
<url><loc>https://moviesleech.help/download-vakeel-saab-2021-hindi-dubbed/</loc></url>
<url><loc>https://moviesleech.help/__trashed-2/</loc></url></urlset>"""
        # sync_catalog filters through DETAIL_RE; parse via a sync run.
        def fake_get(url, **_kw):
            if url == "https://moviesleech.help/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "post-sitemap" in url:
                return 200, url, xml, {}
            return 404, url, "", {}
        with patch.object(tm, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "tm.db"
                count = tm.sync_catalog(db_path=db)
                self.assertEqual(count, 2)
                conn = tm.sqlite3.connect(db)
                rows = conn.execute(
                    "SELECT loc FROM sitemap_cache ORDER BY loc").fetchall()
                conn.close()
        self.assertEqual([r[0] for r in rows], [
            "https://moviesleech.help/download-vakeel-saab-2021-hindi-dubbed/",
            "https://moviesleech.help/ownload-dhokha-2022-hindi-movie/",
        ])


class LeechproParseTests(unittest.TestCase):
    def test_leechpro_links_with_quality_from_context(self):
        links = tm.leechpro_links(POST_HTML)
        self.assertEqual([l["archive_id"] for l in links], ["91001", "91002"])
        self.assertEqual([l["quality"] for l in links], ["720p", "1080p"])
        self.assertEqual(links[0]["size_bytes"], int(800 * 1024 ** 2))
        self.assertEqual(links[1]["size_bytes"], int(2.7 * 1024 ** 3))

    def test_leechpro_servers_five_buttons(self):
        servers = tm.leechpro_servers(HUB_HTML)
        self.assertEqual(len(servers["thenaukriadda"]), 3)
        self.assertEqual(len(servers["urlflix"]), 1)
        self.assertEqual(len(servers["gdrivepro"]), 1)
        self.assertEqual(servers["urlflix"][0]["id"], URLFLIX_ID)

    def test_urlflix_files(self):
        self.assertEqual(len(tm.urlflix_files(VIEW_HTML)), 5)


class BuildRecordTests(unittest.TestCase):
    def _record(self):
        bridges = [{
            "url": "https://leechpro.blog/archives/91001", "archive_id": "91001",
            "quality": "720p", "size_bytes": int(800 * 1024 ** 2),
            "servers": {
                "thenaukriadda": [{"url": f"https://en.thenaukriadda.in/?sid={SID_A}",
                                   "sid": SID_A, "label": "G-Drive"}],
                "urlflix": [{"url": f"https://urlflix.xyz/gets/{URLFLIX_ID}",
                             "id": URLFLIX_ID, "label": "Other Storage",
                             "files": tm.urlflix_files(VIEW_HTML)}],
                "gdrivepro": [{"url": "https://gdrivepro.xyz/d/GD123",
                               "id": "GD123", "label": "G-Drive Direct"}],
            },
        }]
        return tm.build_record(POST_URL, POST_HTML, bridges)

    def test_record(self):
        record = self._record()
        self.assertEqual(record["title"], "Vakeel Saab")
        self.assertEqual(record["year"], 2021)
        self.assertEqual(record["imdb_id"], "tt1234567")
        self.assertEqual(len(record["releases"]), 1)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "720p")
        self.assertEqual(rel["codec"], "WEB-DL")
        # 1 leechpro + 1 thenaukriadda + 5 urlflix files + 1 gdrivepro (dead).
        self.assertEqual(len(rel["sources"]), 8)
        by_service = {}
        for src in rel["sources"]:
            by_service.setdefault(src["service"], []).append(src)
        self.assertEqual(by_service["gdrivepro"][0]["status"], "dead")
        self.assertEqual(len(by_service["urlflix"]), 5)
        self.assertEqual(rel["raw_meta"]["urlflix_files"], 5)


class FetchRecordTests(unittest.TestCase):
    def _http_get(self, url, **_kw):
        if url == POST_URL:
            return 200, url, POST_HTML, {}
        if "leechpro.blog" in url:
            return 200, url, HUB_HTML, {}
        if url == f"https://urlflix.xyz/gets/{URLFLIX_ID}":
            return 302, url, "", {"Location": "https://urlflix.xyz/views/AbC123"}
        if "urlflix.xyz/views/" in url:
            return 200, url, VIEW_HTML, {}
        return 404, url, "", {}

    def test_fetch_record_full_chain(self):
        with patch.object(tm, "http_get", side_effect=self._http_get):
            record, failure = tm.fetch_record(
                POST_URL, "download-vakeel-saab-2021-hindi-dubbed")
        self.assertIsNone(failure)
        # 2 bridges x (1 leechpro + 3 thenaukriadda + 5 urlflix + 1 gdrivepro).
        self.assertEqual(len(record["releases"]), 2)
        self.assertEqual(
            sum(len(r["sources"]) for r in record["releases"]), 20)


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_post_sitemaps_only(self):
        def fake_get(url, **_kw):
            if url == "https://moviesleech.help/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "post-sitemap" in url:
                return 200, url, POST_SITEMAP_XML, {}
            return 404, url, "", {}
        with patch.object(tm, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "tm.db"
                count = tm.sync_catalog(db_path=db)
                self.assertEqual(count, 1)
                conn = tm.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0], POST_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
