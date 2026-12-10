#!/usr/bin/env python3
"""Offline tests for import_uhdmovies.py (no network, no live DB).

Fixtures are shaped from the real UHDMovies data probed live from Frankfurt
on 2026-12-09: the Captain America Trilogy post (thenaukriadda links with
HDR/Atmos/HEVC/10Bit labels) and the post-sitemap enumeration.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_uhdmovies as uh

POST_URL = ("https://uhdmovies.ceo/download-captain-america-hindi-1080p-10bit-"
            "2160p-4k-hevc-bluray/")
POST_HTML = """
<html><head><title>Download Captain America Trilogy (2011-2016) Dual Audio
{Hindi-English} 1080p 10Bit || 2160p 4k HEVC Bluray Esubs - UHDMovies - 4k
Dual Audio Movies</title></head><body>
<p>1080p 10Bit HEVC [2.5GB] Bluray Esubs</p>
<p><a href="https://en.thenaukriadda.in/?sid=U0lEMTA4MA==">Download 1080p</a></p>
<p><a href="https://thenaukriadda.com/?sid=U0lEMTA4MUI=">Download 1080p Mirror</a></p>
<p>2160p 4k HEVC HDR Atmos [8.2GB] Bluray Esubs</p>
<p><a href="https://en.thenaukriadda.in/?sid=U0lEMjE2MA==">Download 2160p</a></p>
<p><a href="https://www.imdb.com/title/tt0458339/">IMDb</a></p>
</body></html>
"""

INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex><sitemap><loc>https://uhdmovies.ceo/post-sitemap.xml</loc></sitemap>
<sitemap><loc>https://uhdmovies.ceo/page-sitemap.xml</loc></sitemap></sitemapindex>"""
POST_SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url>
<url><loc>https://uhdmovies.ceo/download-dune-part-two-2024-hindi-1080p/</loc></url>
</urlset>"""


class ParseTests(unittest.TestCase):
    def test_thenaukriadda_links_quality_from_context(self):
        links = uh.thenaukriadda_links(POST_HTML)
        self.assertEqual(len(links), 3)
        self.assertEqual([l["quality"] for l in links],
                         ["1080p", "1080p", "2160p"])
        self.assertEqual(links[0]["size_bytes"], int(2.5 * 1024 ** 3))
        self.assertIn("HEVC", links[2]["flags"])
        self.assertIn("Atmos", links[2]["flags"])

    def test_title_sizes(self):
        self.assertEqual(
            uh.title_sizes("1080p 10Bit [2.5GB] || 2160p 4k [8.2GB]"),
            {"1080p": int(2.5 * 1024 ** 3), "2160p": int(8.2 * 1024 ** 3)})

    def test_slug_from(self):
        self.assertEqual(
            uh.slug_from(POST_URL),
            "download-captain-america-hindi-1080p-10bit-2160p-4k-hevc-bluray")
        self.assertEqual(uh.slug_from("https://uhdmovies.ceo/"), "")
        # Census 2026-12-10: the flagship alt family the old `download-`
        # pattern dropped (~30 posts: 1080p/2160p Remux / HDR / DV).
        self.assertEqual(
            uh.slug_from("https://uhdmovies.ceo/1080p-bluray-movie-download-anaconda-3-offspring-2008-dual-audio-hindi-english-1080p-10bit-1080p-x264-remux-bluray-esubs/"),
            "1080p-bluray-movie-download-anaconda-3-offspring-2008-dual-audio-hindi-english-1080p-10bit-1080p-x264-remux-bluray-esubs")
        self.assertEqual(
            uh.slug_from("https://uhdmovies.ceo/2160p-bluray-movie-download-bumblebee-2018-dual-audio-hindi-english-2160p-4k-dv-hdr-1080p-remux-1080p-x264-1080p-10bit-hevc-blu-ray-esubs/"),
            "2160p-bluray-movie-download-bumblebee-2018-dual-audio-hindi-english-2160p-4k-dv-hdr-1080p-remux-1080p-x264-1080p-10bit-hevc-blu-ray-esubs")
        self.assertEqual(
            uh.slug_from("https://uhdmovies.ceo/1080p-web-dl-series-download-big-mistakes-2026-season-01-dual-audio-hindi-english-tamil-telugu-1080p-x264-hevc-hdr-dovi-web-dl-esubs/"),
            "1080p-web-dl-series-download-big-mistakes-2026-season-01-dual-audio-hindi-english-tamil-telugu-1080p-x264-hevc-hdr-dovi-web-dl-esubs")
        self.assertEqual(uh.slug_from("https://uhdmovies.ceo/__trashed-4/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record_groups_by_quality(self):
        record = uh.build_record(POST_URL, POST_HTML)
        self.assertEqual(record["title"], "Captain America Trilogy")
        self.assertEqual(record["year"], 2011)
        self.assertEqual(record["imdb_id"], "tt0458339")
        self.assertEqual(len(record["releases"]), 2)
        by_quality = {r["quality"]: r for r in record["releases"]}
        self.assertEqual(len(by_quality["1080p"]["sources"]), 2)
        self.assertEqual(len(by_quality["2160p"]["sources"]), 1)
        self.assertEqual(by_quality["2160p"]["codec"], "HEVC")
        src = by_quality["1080p"]["sources"][0]
        self.assertEqual(src["service"], "thenaukriadda")
        self.assertIsNone(src["final_url"])
        self.assertEqual(src["status"], "unverified")
        self.assertIn("thenaukriadda_note",
                      by_quality["1080p"]["raw_meta"])


class FetchRecordTests(unittest.TestCase):
    def test_fetch_record_full_chain(self):
        with patch.object(
                uh, "http_get",
                return_value=(200, POST_URL, POST_HTML, {})):
            record, failure = uh.fetch_record(
                POST_URL, "download-captain-america-hindi-1080p-10bit-2160p-4k-hevc-bluray")
        self.assertIsNone(failure)
        self.assertEqual(sum(len(r["sources"]) for r in record["releases"]), 3)

    def test_fetch_record_no_links(self):
        with patch.object(
                uh, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = uh.fetch_record(POST_URL, "x")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-content")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_alt_family_posts(self):
        # The alt-family slugs are queued, the homepage and __trashed- are not.
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>https://uhdmovies.ceo/</loc></url>
<url><loc>https://uhdmovies.ceo/1080p-bluray-movie-download-anaconda-3-offspring-2008-dual-audio-hindi-english-1080p-10bit-1080p-x264-remux-bluray-esubs/</loc></url>
<url><loc>https://uhdmovies.ceo/__trashed-4/</loc></url></urlset>"""

        def fake_get(url, **_kw):
            if url == "https://uhdmovies.ceo/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "post-sitemap" in url:
                return 200, url, xml, {}
            return 404, url, "", {}
        with patch.object(uh, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "uh.db"
                count = uh.sync_catalog(db_path=db)
                self.assertEqual(count, 1)
                conn = uh.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0],
                         "https://uhdmovies.ceo/1080p-bluray-movie-download-anaconda-3-offspring-2008-dual-audio-hindi-english-1080p-10bit-1080p-x264-remux-bluray-esubs/")

    def test_sync_queues_post_sitemaps_only(self):
        def fake_get(url, **_kw):
            if url == "https://uhdmovies.ceo/sitemap_index.xml":
                return 200, url, INDEX_XML, {}
            if "post-sitemap" in url:
                return 200, url, POST_SITEMAP_XML, {}
            return 404, url, "", {}
        with patch.object(uh, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "uh.db"
                count = uh.sync_catalog(db_path=db)
                self.assertEqual(count, 2)
                conn = uh.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
