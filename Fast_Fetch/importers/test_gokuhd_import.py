#!/usr/bin/env python3
"""Offline tests for import_gokuhd.py (no network, no live DB).

Fixtures are shaped from the real GokuHD data probed live from Frankfurt
on 2026-12-09: sitemap-index enumeration (WP-JSON is 403-flaky) and a post
carrying a nexdrive.beer bridge plus direct known-host hrefs.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_gokuhd as gk

POST_URL = "https://gokuhd.my/dune-part-two-2026-hindi-dubbed/"
POST_HTML = """
<html><head><title>Dune Part Two (2026) Hindi Dubbed 720p - GokuHD</title></head><body>
<p>720p Download Links</p>
<p><a href="https://nexdrive.beer/genxfm12345/">Download 720p</a></p>
<p>1080p Download Links</p>
<p><a href="https://nexdrive.beer/genxfm67890/">Download 1080p</a></p>
<p><a href="https://fastdl.beer/file/abc123">FastDL 720p</a></p>
<p><a href="https://vcloud.my/file/def456">VCloud 1080p</a></p>
<p><a href="https://filebee.xyz/file/ghi789">FileBee</a></p>
</body></html>
"""
BRIDGE_HTML = """
<html><body>
<p><a href="https://new26.gdtot.dad/file/jkl012">GDTot</a></p>
<p><a href="https://dgdrive.pro/file/mno345">DGDrive</a></p>
</body></html>
"""
INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex>
<sitemap><loc>https://gokuhd.my/post-sitemap1.xml</loc></sitemap>
<sitemap><loc>https://gokuhd.my/post-sitemap2.xml</loc></sitemap>
<sitemap><loc>https://gokuhd.my/page-sitemap.xml</loc></sitemap>
</sitemapindex>"""
POST_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url></urlset>"""


class ParseTests(unittest.TestCase):
    def test_nexdrive_links(self):
        bridges = gk.nexdrive_links(POST_HTML)
        self.assertEqual([b["path"] for b in bridges],
                         ["genxfm12345/", "genxfm67890/"])
        self.assertEqual([b["quality"] for b in bridges], ["720p", "1080p"])

    def test_nexdrive_links_fit_rotation(self):
        # Live 10 Dec 2026: all 5 no-links failures carried ONLY
        # nexdrive.fit hrefs (16/16/4/6 fit, 0 beer); the .fit hub 302s
        # to the same genxfm path on .beer, so both TLDs must match.
        html = """
<p><a href="https://nexdrive.fit/genxfm784776512019/">Download S1-3</a></p>
<p><a href="https://nexdrive.beer/genxfm12345/">Download S1</a></p>
"""
        bridges = gk.nexdrive_links(html)
        self.assertEqual([b["path"] for b in bridges],
                         ["genxfm784776512019/", "genxfm12345/"])
        self.assertIn("nexdrive.fit", bridges[0]["url"])

    def test_known_host_links(self):
        links = gk.known_host_links(POST_HTML)
        self.assertEqual([l["host"] for l in links],
                         ["fastdl.beer", "vcloud.my", "filebee.xyz"])

    def test_known_host_links_filebee_tld_variants(self):
        # Live 10 Dec 2026 .fit hub: filebee.live x5, filebee.top x1,
        # filebee.xyz x4 — an exact-host list misses most filebee links.
        html = """
<p><a href="https://filebee.live/file/a">Filepress</a></p>
<p><a href="https://filebee.top/file/b">Filepress</a></p>
<p><a href="https://filebee.xyz/file/c">Filepress</a></p>
<p><a href="https://example.com/ads">Sponsored</a></p>
"""
        links = gk.known_host_links(html)
        self.assertEqual([l["host"] for l in links],
                         ["filebee.live", "filebee.top", "filebee.xyz"])

    def test_bridge_host_links(self):
        links = gk.bridge_host_links(BRIDGE_HTML)
        self.assertEqual([l["host"] for l in links],
                         ["new26.gdtot.dad", "dgdrive.pro"])

    def test_slug_from(self):
        self.assertEqual(gk.slug_from(POST_URL), "dune-part-two-2026-hindi-dubbed")
        self.assertEqual(gk.slug_from("https://gokuhd.my/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record(self):
        bridges = gk.nexdrive_links(POST_HTML)
        bridges[0]["host_links"] = gk.bridge_host_links(BRIDGE_HTML)
        bridges[1]["host_links"] = []
        host_links = gk.known_host_links(POST_HTML)
        record = gk.build_record(POST_URL, POST_HTML, bridges, host_links)
        self.assertEqual(record["title"], "Dune Part Two")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(len(record["releases"]), 2)
        by_quality = {r["quality"]: r for r in record["releases"]}
        # 720p: 1 nexdrive + 2 bridge hosts + 1 direct fastdl.
        self.assertEqual(len(by_quality["720p"]["sources"]), 4)
        # 1080p: 1 nexdrive + 1 direct vcloud + 1 filebee (window fallback).
        self.assertEqual(len(by_quality["1080p"]["sources"]), 3)
        services = {s["service"] for s in by_quality["720p"]["sources"]}
        self.assertIn("nexdrive", services)
        self.assertIn("new26.gdtot.dad", services)
        self.assertTrue(all(s["final_url"] is None
                            for r in record["releases"] for s in r["sources"]))


class FetchRecordTests(unittest.TestCase):
    def _http_get(self, url, **_kw):
        if url == POST_URL:
            return 200, url, POST_HTML, {}
        if "nexdrive.beer" in url:
            return 200, url, BRIDGE_HTML, {}
        return 404, url, "", {}

    def test_fetch_record_full_chain(self):
        with patch.object(gk, "http_get", side_effect=self._http_get):
            record, failure = gk.fetch_record(POST_URL, "dune-part-two-2026-hindi-dubbed")
        self.assertIsNone(failure)
        self.assertEqual(
            sum(len(r["sources"]) for r in record["releases"]), 9)

    def test_fetch_record_fit_bridge(self):
        # A .fit-only post (Ranma S1-3 shape) must fetch its hub and
        # attach the bridge hosts — it was a no-links failure before.
        fit_html = """
<html><head><title>Ranma 1/2 S1-3 - GokuHD</title></head><body>
<p><a href="https://nexdrive.fit/genxfm784776512019/">Download S1-3</a></p>
</body></html>
"""
        def fake_get(url, **_kw):
            if url == "https://gokuhd.my/ranma-s1-3/":
                return 200, url, fit_html, {}
            if "nexdrive.fit" in url or "nexdrive.beer" in url:
                return 200, url, BRIDGE_HTML, {}
            return 404, url, "", {}
        with patch.object(gk, "http_get", side_effect=fake_get):
            record, failure = gk.fetch_record(
                "https://gokuhd.my/ranma-s1-3/", "ranma-s1-3")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 1)
        services = {s["service"] for s in record["releases"][0]["sources"]}
        self.assertIn("nexdrive", services)
        self.assertIn("new26.gdtot.dad", services)

    def test_fetch_record_no_links(self):
        with patch.object(
                gk, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = gk.fetch_record(POST_URL, "x")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_post_sitemaps_only(self):
        def fake_get(url, **_kw):
            if url == "https://gokuhd.my/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "post-sitemap" in url:
                return 200, url, POST_SITEMAP_XML, {}
            return 404, url, "", {}
        with patch.object(gk, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "gk.db"
                count = gk.sync_catalog(db_path=db)
                self.assertEqual(count, 1)
                conn = gk.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0], POST_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
