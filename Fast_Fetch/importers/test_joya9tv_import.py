#!/usr/bin/env python3
"""Offline tests for import_joya9tv.py (no network, no live DB).

Fixtures are shaped from the real Joya9tv pages probed live from Frankfurt
on 2026-12-09: the Anbil Avan post mirror table (<tr id='link-N'> rows with
/links/<slug>/ + quality/language/size) and the joya9links.com/view/<id>
mirror list (gdxfiles, multicloudlinks, gdflix, filepress).
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_joya9tv as j9

POST_URL = "https://joya9tv1.com/movies/anbil-avan-2026-bengali-dubbed/"
POST_HTML = """
<html><head><title>Anbil Avan (2026) Bengali HQ Dubbed Sonyliv WEB-DL H264 AAC
1080p 720p 480p Download | Joya9tv</title></head><body>
<table>
<tr id='link-76359'><td><a href='https://joya9tv1.com/links/uvzblskfzz/'>Download</a></td>
<td>HD 720p</td><td>Bengali</td><td>1.7GB</td></tr>
<tr id='link-76360'><td><a href='https://joya9tv1.com/links/lk8erbamt8/'>Download</a></td>
<td>SD 480p</td><td>Bengali</td><td>650MB</td></tr>
<tr id='link-76361'><td><a href='https://joya9tv1.com/links/qw9zxcvbnm/'>Download</a></td>
<td>HD 1080p</td><td>Bengali</td><td>3.1GB</td></tr>
</table>
</body></html>
"""
VIEW_HTML = """
<html><body>
<a href="https://gdxfiles.com/file/5uiucz53weak">GDXFiles</a>
<a href="https://new3.multicloudlinks.com/view/jkoshb">MultiCloud</a>
<a href="https://gdflix.vip/file/wp2VSFIjXmhqd2H">GDFlix</a>
<a href="https://new4.filepress.lat/file/6b17a764a0bf5b5cf46f56e5">FilePress</a>
<a href="https://joya9links.com/view/123">Back</a>
</body></html>
"""
INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex>
<sitemap><loc>https://joya9tv1.com/movies-sitemap1.xml</loc></sitemap>
<sitemap><loc>https://joya9tv1.com/series-sitemap1.xml</loc></sitemap>
</sitemapindex>"""
MOVIE_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url></urlset>"""


class ParseTests(unittest.TestCase):
    def test_mirror_rows(self):
        rows = j9.mirror_rows(POST_HTML)
        self.assertEqual([r["links_slug"] for r in rows],
                         ["uvzblskfzz", "lk8erbamt8", "qw9zxcvbnm"])
        self.assertEqual([r["quality"] for r in rows],
                         ["720p", "480p", "1080p"])
        self.assertEqual(rows[0]["size_bytes"], int(1.7 * 1024 ** 3))
        self.assertEqual(rows[1]["size_bytes"], int(650 * 1024 ** 2))
        self.assertEqual(rows[0]["languages"], ["Bengali"])

    def test_view_mirrors(self):
        mirrors = j9.view_mirrors(VIEW_HTML)
        self.assertEqual([m["host"] for m in mirrors], [
            "gdxfiles.com", "new3.multicloudlinks.com",
            "gdflix.vip", "new4.filepress.lat",
        ])

    def test_resolve_host_link_is_a_stub(self):
        kind, final, note = j9.resolve_host_link("https://gdxfiles.com/file/abc")
        self.assertEqual(kind, "stub")
        self.assertIsNone(final)
        self.assertIn("B-8", note)

    def test_slug_from(self):
        self.assertEqual(j9.slug_from(POST_URL),
                         "anbil-avan-2026-bengali-dubbed")
        self.assertEqual(j9.slug_from("https://joya9tv1.com/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record(self):
        rows = j9.mirror_rows(POST_HTML)
        for row in rows:
            row["view_url"] = "https://joya9links.com/view/123"
            row["mirrors"] = j9.view_mirrors(VIEW_HTML)
        record = j9.build_record(POST_URL, POST_HTML, rows)
        self.assertEqual(record["title"], "Anbil Avan")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(len(record["releases"]), 3)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "720p")
        # 1 links bridge + 4 mirrors.
        self.assertEqual(len(rel["sources"]), 5)
        self.assertEqual(rel["sources"][0]["service"], "joya9tv-links")
        self.assertTrue(all(s["final_url"] is None for s in rel["sources"][1:]))
        self.assertTrue(all(s["status"] == "unverified"
                            for s in rel["sources"]))
        self.assertIn("stub_note", rel["raw_meta"])
        self.assertEqual(rel["raw_meta"]["mirror_hosts"], [
            "gdflix.vip", "gdxfiles.com", "new3.multicloudlinks.com",
            "new4.filepress.lat",
        ])

    def test_season_episode_title_is_series(self):
        # Live shape 2026-12-10: "Dance Deewane (2024) S04E14 Hindi JC WEB-DL".
        html = POST_HTML.replace(
            "Anbil Avan (2026) Bengali HQ Dubbed Sonyliv WEB-DL H264 AAC\n"
            "1080p 720p 480p Download | Joya9tv",
            "Dance Deewane (2024) S04E14 Hindi JC WEB-DL H264 AAC 1080p 720p Download | Joya9tv")
        rows = j9.mirror_rows(html)
        record = j9.build_record(POST_URL, html, rows)
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(record["seasons"], "[4]")
        rel = record["releases"][0]
        self.assertEqual(rel["season_number"], 4)
        self.assertEqual(rel["episode_number"], 14)
        self.assertEqual(rel["label"], "Dance Deewane S04E14 [720p]")


class FetchRecordTests(unittest.TestCase):
    def _http_get(self, url, **_kw):
        if url == POST_URL:
            return 200, url, POST_HTML, {}
        if "/links/" in url:
            return 200, "https://joya9links.com/view/123", VIEW_HTML, {}
        return 404, url, "", {}

    def test_fetch_record_full_chain(self):
        with patch.object(j9, "http_get", side_effect=self._http_get):
            record, failure = j9.fetch_record(
                POST_URL, "anbil-avan-2026-bengali-hq-dubbed")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 3)
        self.assertEqual(
            sum(len(r["sources"]) for r in record["releases"]), 15)

    def test_fetch_record_no_rows(self):
        with patch.object(
                j9, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = j9.fetch_record(POST_URL, "x")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_movie_sitemaps_only(self):
        def fake_get(url, **_kw):
            if url == "https://joya9tv1.com/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "movies-sitemap" in url:
                return 200, url, MOVIE_SITEMAP_XML, {}
            return 404, url, "", {}
        with patch.object(j9, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "j9.db"
                count = j9.sync_catalog(db_path=db)
                self.assertEqual(count, 1)
                conn = j9.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0], POST_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
