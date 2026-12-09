#!/usr/bin/env python3
"""Offline tests for import_eonmovies.py (no network, no live DB).

Fixtures are shaped from the real EonMovies pages probed live from Frankfurt
on 2026-12-09: the Reminders of Him post (5 plain /dl/ rows with quality +
size in the row text) and the /links/ file page (filename, size, type, date,
TMBCLOUD + DOTFLIX buttons).
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_eonmovies as eo

POST_URL = "https://new4.eonmovies.click/reminders-of-him-2026-3810"
# Real live markup (from the 9 Dec probe page): rows are dl-row divs with
# a data-dlname attribute — there is no <tr> on the page at all.
POST_HTML = """
<html><head><title>Reminders of Him - EonMovies</title></head><body>
<div class="dl-wrap"><div class="dl-header"><span class="dl-count-badge">5 Links</span></div>
<div class="dl-rows">
<div class="dl-row" data-dlname="480p"><div class="dl-row-info"><div class="dl-row-name">480p</div></div>
<span class="dl-size-chip">509.55 MB</span>
<a href="/dl/39944" target="_blank" class="dl-btn">Download</a></div>
<div class="dl-row" data-dlname="720p HEVC"><div class="dl-row-info"><div class="dl-row-name">720p HEVC</div></div>
<span class="dl-size-chip">899.57 MB</span>
<a href="/dl/39945" target="_blank" class="dl-btn">Download</a></div>
<div class="dl-row" data-dlname="720p"><div class="dl-row-info"><div class="dl-row-name">720p</div></div>
<span class="dl-size-chip">1.10 GB</span>
<a href="/dl/39946" target="_blank" class="dl-btn">Download</a></div>
<div class="dl-row" data-dlname="1080p HEVC"><div class="dl-row-info"><div class="dl-row-name">1080p HEVC</div></div>
<span class="dl-size-chip">1.80 GB</span>
<a href="/dl/39947" target="_blank" class="dl-btn">Download</a></div>
<div class="dl-row" data-dlname="1080p"><div class="dl-row-info"><div class="dl-row-name">1080p</div></div>
<span class="dl-size-chip">2.40 GB</span>
<a href="/dl/39948" target="_blank" class="dl-btn">Download</a></div>
</div></div>
</body></html>
"""
LINKS_HTML = """
<html><head><title>
Reminders.of.Him.2026.480p.JHS.WEB-DL.DUAL.AAC2.0.H.264-EonMovies.Com.mkv - EonMovies.Com
</title></head><body>
<div>File Size 509.55 MB</div>
<div>File Type video/x-matroska</div>
<div>Date 2026-11-15 08:16:19</div>
<a href="/dl/39934" target="_blank" class="dl-btn-brand dl-btn-host">TMBCLOUD</a>
<a href="/dl/39935" target="_blank" class="dl-btn-brand dl-btn-host">DOTFLIX</a>
</body></html>
"""
SITEMAP_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>{POST_URL}</loc></url>
<url><loc>https://new4.eonmovies.click/some-listing-page</loc></url></urlset>"""


class ParseTests(unittest.TestCase):
    def test_dl_rows_quality_and_size_from_row(self):
        rows = eo.dl_rows(POST_HTML)
        self.assertEqual([r["dl_id"] for r in rows],
                         ["39944", "39945", "39946", "39947", "39948"])
        self.assertEqual([r["quality"] for r in rows],
                         ["480p", "720p", "720p", "1080p", "1080p"])
        self.assertEqual(rows[0]["size_bytes"], int(509.55 * 1024 ** 2))
        self.assertEqual(rows[1]["codec"], "HEVC")
        self.assertIsNone(rows[2]["codec"])

    def test_links_page_meta(self):
        meta = eo.links_page_meta(LINKS_HTML)
        self.assertEqual(
            meta["filename"],
            "Reminders.of.Him.2026.480p.JHS.WEB-DL.DUAL.AAC2.0.H.264-EonMovies.Com.mkv")
        self.assertEqual(meta["size_bytes"], int(509.55 * 1024 ** 2))
        self.assertEqual(meta["file_type"], "video/x-matroska")
        self.assertEqual(meta["file_date"], "2026-11-15 08:16:19")

    def test_host_buttons(self):
        buttons = eo.host_buttons(LINKS_HTML)
        self.assertEqual([b["host"] for b in buttons], ["TMBCLOUD", "DOTFLIX"])
        self.assertEqual([b["dl_id"] for b in buttons], ["39934", "39935"])

    def test_slug_from(self):
        self.assertEqual(eo.slug_from(POST_URL), "reminders-of-him-2026-3810")
        self.assertEqual(eo.slug_from("https://new4.eonmovies.click/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record(self):
        rows = eo.dl_rows(POST_HTML)
        for row in rows:
            row["links_url"] = "https://new4.eonmovies.click/links/3n4drXUW6v"
            row["links_meta"] = eo.links_page_meta(LINKS_HTML)
            row["host_buttons"] = eo.host_buttons(LINKS_HTML)
        record = eo.build_record(POST_URL, POST_HTML, rows)
        self.assertEqual(record["title"], "Reminders of Him")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(len(record["releases"]), 5)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "480p")
        self.assertEqual(rel["size_bytes"], int(509.55 * 1024 ** 2))
        self.assertEqual(len(rel["sources"]), 3)
        services = [s["service"] for s in rel["sources"]]
        self.assertEqual(services, ["eonmovies-dl", "tmbcloud", "dotflix"])
        self.assertTrue(all(s["status"] == "unverified" for s in rel["sources"]))
        self.assertTrue(all(s["final_url"] is None for s in rel["sources"][1:]))
        self.assertIn("DOTFLIX", rel["sources"][2]["label"])


class FetchRecordTests(unittest.TestCase):
    def _http_get(self, url, **_kw):
        if url == POST_URL:
            return 200, url, POST_HTML, {}
        if url.startswith("https://new4.eonmovies.click/dl/"):
            return 200, "https://new4.eonmovies.click/links/3n4drXUW6v", LINKS_HTML, {}
        return 404, url, "", {}

    def test_fetch_record_full_chain(self):
        with patch.object(eo, "http_get", side_effect=self._http_get):
            record, failure = eo.fetch_record(POST_URL, "reminders-of-him-2026-3810")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 5)
        self.assertEqual(
            sum(len(r["sources"]) for r in record["releases"]), 15)

    def test_fetch_record_no_rows(self):
        with patch.object(
                eo, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = eo.fetch_record(POST_URL, "x")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_detail_posts_only(self):
        with patch.object(
                eo, "http_get",
                return_value=(200, "u", SITEMAP_XML, {})):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "eo.db"
                count = eo.sync_catalog(db_path=db)
                self.assertEqual(count, 1)
                conn = eo.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0], POST_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
