#!/usr/bin/env python3
"""Offline tests for import_4khdhub.py (no network, no live DB).

Fixtures are shaped from the real 4khdHub pages probed live from Frankfurt
on 2026-12-09: the homepage pagination (`/?pagex=N`, 18 post links/page)
and the 1917 post with its download-header rows (size/language/print
badges + greenmotors.club buttons).
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_4khdhub as hk

POST_URL = "https://4khdhub.one/1917-movie-1742/"
HOME_HTML = """
<html><body>
<a href="/1917-movie-1742/">1917</a>
<a href="/christy-movie-4819/">Christy</a>
<a href="/dark-series-8713/">Dark</a>
<a href="/?pagex=2">Next</a>
</body></html>
"""

POST_HTML = """
<html><head><title>1917 (2019) - 4K-HDHub</title></head><body>
<h2>Download Links</h2>
<div class="download-header px-4 py-3" data-file-id="file27860">
  <div class="flex-1">1917 (2160p BluRay REMUX DV HDR HEVC)<br>
  <code><span class="badge">68.09 GB</span>
  <span class="badge">Hindi, English</span>
  <span class="badge">BluRay</span></code></div>
</div>
<div class="download-body">
  <a target="_blank" href="https://greenmotors.club/?id=QUJDMTIz"> Download HubCloud&nbsp;</a>
  <a target="_blank" href="https://greenmotors.club/?id=REVGNDU2"> Download HubDrive&nbsp;</a>
</div>
<div class="download-header px-4 py-3" data-file-id="file27861">
  <div class="flex-1">1917 (1080p BluRay x264)<br>
  <code><span class="badge">15.41 GB</span>
  <span class="badge">Hindi, English</span>
  <span class="badge">BluRay</span></code></div>
</div>
<div class="download-body">
  <a target="_blank" href="https://greenmotors.club/?id=R0hJNzE5"> Download HubCloud&nbsp;</a>
</div>
</body></html>
"""


class ParseTests(unittest.TestCase):
    def test_post_links(self):
        self.assertEqual(hk.post_links(HOME_HTML), [
            "https://4khdhub.one/1917-movie-1742/",
            "https://4khdhub.one/christy-movie-4819/",
            "https://4khdhub.one/dark-series-8713/",
        ])

    def test_download_rows(self):
        rows = hk.download_rows(POST_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["quality"], "2160p")
        self.assertEqual(rows[0]["size_bytes"], int(68.09 * 1024 ** 3))
        self.assertEqual(rows[0]["languages"], ["Hindi", "English"])
        self.assertEqual(len(rows[0]["links"]), 2)
        self.assertEqual(rows[0]["links"][0]["label"], "Download HubCloud")
        self.assertEqual(rows[1]["quality"], "1080p")
        self.assertEqual(rows[1]["size_bytes"], int(15.41 * 1024 ** 3))
        self.assertEqual(len(rows[1]["links"]), 1)

    def test_slug_from(self):
        self.assertEqual(hk.slug_from(POST_URL), "1917-movie-1742")
        self.assertEqual(hk.slug_from("https://4khdhub.one/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_record(self):
        record = hk.build_record(POST_URL, POST_HTML)
        self.assertEqual(record["title"], "1917")
        self.assertEqual(record["year"], 2019)
        self.assertEqual(record["media_type"], "movie")
        self.assertEqual(len(record["releases"]), 2)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "2160p")
        self.assertEqual(rel["codec"], "HEVC")
        self.assertEqual(rel["size_bytes"], int(68.09 * 1024 ** 3))
        self.assertEqual(len(rel["sources"]), 2)
        src = rel["sources"][0]
        self.assertEqual(src["service"], "greenmotors")
        self.assertIsNone(src["final_url"])
        self.assertEqual(src["status"], "unverified")
        self.assertIn("greenmotors_note", rel["raw_meta"])
        self.assertEqual(json.loads(record["languages"]), ["English", "Hindi"])


class FetchRecordTests(unittest.TestCase):
    def test_fetch_record_full_chain(self):
        with patch.object(
                hk, "http_get",
                return_value=(200, POST_URL, POST_HTML, {})):
            record, failure = hk.fetch_record(POST_URL, "1917-movie-1742")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 2)
        self.assertEqual(sum(len(r["sources"]) for r in record["releases"]), 3)

    def test_fetch_record_no_rows(self):
        with patch.object(
                hk, "http_get",
                return_value=(200, POST_URL, "<html><title>x</title></html>", {})):
            record, failure = hk.fetch_record(POST_URL, "1917-movie-1742")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-content")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_paginates_until_empty(self):
        def fake_get(url, **_kw):
            if "pagex=1" in url or url == "https://4khdhub.one/":
                return 200, url, HOME_HTML, {}
            return 200, url, "<html><body>no posts</body></html>", {}
        with patch.object(hk, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "hk.db"
                count = hk.sync_catalog(db_path=db)
                self.assertEqual(count, 3)
                conn = hk.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(len(rows), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
