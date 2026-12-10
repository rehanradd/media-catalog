#!/usr/bin/env python3
"""Offline tests for import_moviezwap.py (no network, no live DB).

Fixtures are shaped from the real MoviezWap data probed live from Frankfurt
on 2026-12-09: the Modern Missamma 2026 post (/dwload.php?file=<id> per
quality, sizes in the surrounding text) and the sitemap enumeration.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_moviezwap as mz

POST_URL = "https://www.moviezwap.tours/movie/modern-missamma-2026-telugu-org.html"
POST_HTML = """
<html><head><title>Modern Missamma (2026) Telugu ORG 480p 720p 1080p - MoviezWap</title></head><body>
<p>Genre : Comedy, Drama &nbsp; Audio : Telugu Original &nbsp; Quality : HDRip</p>
<p>Starring : Krishna Madupu, Phani Sharma &nbsp; Runtime : 1hr 43min &nbsp; Desc/Plot : "A light comedy about a modern miss." &nbsp; Format : H.264/HDMp4</p>
<p>480p 309 MB <a href="/dwload.php?file=85224">Download 480p</a></p>
<p>720p 426 MB <a href="/dwload.php?file=85225">Download 720p</a></p>
<p>1080p 594 MB <a href="/dwload.php?file=85226">Download 1080p</a></p>
</body></html>
"""
SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url>
<url><loc>https://www.moviezwap.tours/movie/some-listing.html</loc></url>
<url><loc>https://www.moviezwap.tours/category/telugu.html</loc></url></urlset>"""


class ParseTests(unittest.TestCase):
    def test_dwload_links(self):
        links = mz.dwload_links(POST_HTML)
        self.assertEqual([l["file_id"] for l in links],
                         ["85224", "85225", "85226"])
        self.assertEqual([l["quality"] for l in links],
                         ["480p", "720p", "1080p"])
        self.assertEqual(links[0]["size_bytes"], int(309 * 1024 ** 2))
        self.assertEqual(links[2]["size_bytes"], int(594 * 1024 ** 2))

    def test_slug_from(self):
        self.assertEqual(mz.slug_from(POST_URL),
                         "movie/modern-missamma-2026-telugu-org.html")
        self.assertEqual(mz.slug_from("https://www.moviezwap.tours/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record(self):
        record = mz.build_record(POST_URL, POST_HTML, mz.dwload_links(POST_HTML))
        self.assertEqual(record["title"], "Modern Missamma")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(len(record["releases"]), 3)
        rel = record["releases"][2]
        self.assertEqual(rel["quality"], "1080p")
        self.assertEqual(rel["size_bytes"], int(594 * 1024 ** 2))
        src = rel["sources"][0]
        self.assertEqual(src["service"], "moviezwap-dwload")
        self.assertEqual(src["resource_id"], "85226")
        self.assertIsNone(src["final_url"])
        self.assertIn("dwload_note", rel["raw_meta"])

    def test_meta_block_parsed(self):
        # Live shape 2026-12-10: Genre/Audio/Quality/Starring/Runtime/Desc/Plot.
        record = mz.build_record(POST_URL, POST_HTML, mz.dwload_links(POST_HTML))
        self.assertEqual(record["cast_names"], '["Krishna Madupu", "Phani Sharma"]')
        self.assertEqual(record["genres"], '["Comedy", "Drama"]')
        self.assertEqual(record["duration"], "1hr 43min")
        self.assertEqual(record["synopsis"],
                         "A light comedy about a modern miss.")
        self.assertEqual(record["languages"], '["Telugu"]')

    def test_se01_episode_range_is_series(self):
        # Live shape 2026-12-10: "Dead End Job (2026) (KDrama) Telugu Dubbed
        # ORG SE01 Eps (01 to 08) HDRip ..." — 17/352 posts use SE01.
        html = POST_HTML.replace(
            "Modern Missamma (2026) Telugu ORG 480p 720p 1080p - MoviezWap",
            "Dead End Job (2026) (KDrama) Telugu Dubbed ORG SE01 Eps (01 to 08) HDRip - MoviezWap")
        record = mz.build_record(POST_URL, html, mz.dwload_links(html))
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(record["seasons"], "[1]")
        rel = record["releases"][0]
        self.assertEqual(rel["season_number"], 1)
        self.assertEqual(rel["episode_number"], 1)
        self.assertEqual(rel["label"], "Dead End Job S01E01 [480p]")


class FetchRecordTests(unittest.TestCase):
    def test_fetch_record_full_chain(self):
        with patch.object(
                mz, "http_get",
                return_value=(200, POST_URL, POST_HTML, {})):
            record, failure = mz.fetch_record(
                POST_URL, "movie/modern-missamma-2026-telugu-org.html")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 3)

    def test_fetch_record_no_links(self):
        with patch.object(
                mz, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = mz.fetch_record(POST_URL, "x")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_movie_posts_only(self):
        with patch.object(
                mz, "http_get",
                return_value=(200, "u", SITEMAP_XML, {})):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "mz.db"
                count = mz.sync_catalog(db_path=db)
                self.assertEqual(count, 2)
                conn = mz.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
