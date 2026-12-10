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
<html><head><title>1917 (2019) - 4K-HDHub</title>
<meta property="og:image" content="https://catimages.org/images/2026/12/02/poster_39244e35_labeled.jpg">
</head><body>
<button id="trailer-btn" data-trailer-url="https://www.youtube.com/embed/gZjQROMAh_s?autoplay=1&amp;enablejsapi=1">Trailer</button>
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
        # Poster + trailer captured from the post page (measured 2026-12-10).
        self.assertEqual(
            record["poster_url"],
            "https://catimages.org/images/2026/12/02/poster_39244e35_labeled.jpg")
        self.assertEqual(
            record["raw_meta"]["trailer_url"],
            "https://www.youtube.com/embed/gZjQROMAh_s?autoplay=1&enablejsapi=1")
        self.assertEqual(record["raw_meta"]["trailer_youtube_id"], "gZjQROMAh_s")

    def test_no_poster_no_trailer(self):
        record = hk.build_record(POST_URL, POST_HTML_NO_ART)
        self.assertIsNone(record["poster_url"])
        self.assertIsNone(record["raw_meta"]["trailer_url"])
        self.assertIsNone(record["raw_meta"]["trailer_youtube_id"])


SERIES_URL = "https://4khdhub.one/dark-series-8713/"
# Shaped from the live Dark series page (Frankfurt, 2026-12-10): per-quality
# groups under "Download Individual Episodes", episode-download-item blocks
# with file title + badge-size + two greenmotors buttons each. The
# "Download Complete Season" tab is empty in the served HTML.
SERIES_HTML = """
<html><head><title>Dark (2017) - 4K-HDHub</title>
<meta property="og:image" content="https://catimages.org/images/2026/12/01/poster_7baa636a_labeled.jpg">
</head><body>
<button id="trailer-btn" data-trailer-url="https://www.youtube.com/embed/ESEUoa-mz2c?autoplay=1">Watch Trailer</button>
<div class="series-tab-content" id="complete-pack">
<h2 class="section-title">Download Complete Season</h2>
<div class="space-y-4"></div>
</div>
<div class="series-tab-content" id="episodes">
<h2 class="section-title">Download Individual Episodes</h2>
<div class="episodes-list">
<div class="season-item episode-item">
<div class="episode-header"><div class="episode-number">S01</div>
<h3 class="episode-title">S01 2160p WEB-DL SDR HEVC</h3>
<div class="episode-meta"><span class="badge">Episodes 9</span>
<span class="badge">Hindi, English, German</span></div></div>
<div class="episode-download-item">
<div class="episode-file-title">Dark S01E09 2160p NF WEB-DL SDR 10bit HEVC [Hindi + English + German] x265 (DEV1L-4kHDHub.com).mkv</div>
<div class="episode-file-info"><span class="badge-psa">Episode-09</span>
<span class="badge-size">9.09 GB</span></div>
<div class="episode-links">
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTEx"> Download HubCloud&nbsp;</a>
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTIy"> Download HubDrive&nbsp;</a>
</div></div>
<div class="episode-download-item">
<div class="episode-file-title">Dark S01E08 2160p NF WEB-DL SDR 10bit HEVC [Hindi + English + German] x265 (DEV1L-4kHDHub.com).mkv</div>
<div class="episode-file-info"><span class="badge-psa">Episode-08</span>
<span class="badge-size">8.71 GB</span></div>
<div class="episode-links">
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTMz"> Download HubCloud&nbsp;</a>
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTQ0"> Download HubDrive&nbsp;</a>
</div></div>
</div>
<div class="season-item episode-item">
<div class="episode-header"><div class="episode-number">S01</div>
<h3 class="episode-title">S01 1080p WEB-DL x265 HEVC</h3>
<div class="episode-meta"><span class="badge">Episodes 9</span>
<span class="badge">Hindi, English, German</span></div></div>
<div class="episode-download-item">
<div class="episode-file-title">Dark S01E09 1080p NF WEB-DL 10bit HEVC [Hindi + English + German] x265 (DEV1L-4kHDHub.com).mkv</div>
<div class="episode-file-info"><span class="badge-psa">Episode-09</span>
<span class="badge-size">4.12 GB</span></div>
<div class="episode-links">
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTU1"> Download HubCloud&nbsp;</a>
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTY2"> Download HubDrive&nbsp;</a>
</div></div>
<div class="episode-download-item">
<div class="episode-file-title">Dark S01E08 1080p NF WEB-DL 10bit HEVC [Hindi + English + German] x265 (DEV1L-4kHDHub.com).mkv</div>
<div class="episode-file-info"><span class="badge-psa">Episode-08</span>
<span class="badge-size">3.98 GB</span></div>
<div class="episode-links">
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTc3"> Download HubCloud&nbsp;</a>
<a target="_blank" href="https://greenmotors.club/?id=QUJDMTg4"> Download HubDrive&nbsp;</a>
</div></div>
</div>
</div></div>
<h2>How to Download</h2>
</body></html>
"""

POST_HTML_NO_ART = """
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
</div>
</body></html>
"""


class SeriesTests(unittest.TestCase):
    def test_series_rows(self):
        rows = hk.series_rows(SERIES_HTML)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["season"], 1)
        self.assertEqual(rows[0]["episode"], 9)
        self.assertEqual(rows[0]["quality"], "2160p")
        self.assertEqual(rows[0]["size_bytes"], int(9.09 * 1024 ** 3))
        self.assertEqual(len(rows[0]["links"]), 2)
        self.assertEqual(rows[0]["links"][0]["id"], "QUJDMTEx")
        self.assertEqual(rows[2]["quality"], "1080p")
        self.assertEqual(rows[2]["episode"], 9)
        self.assertIn("German", rows[0]["languages"])
        # No series markup at all -> no rows (movie fixture).
        self.assertEqual(hk.series_rows(POST_HTML), [])

    def test_series_record(self):
        record = hk.build_record(SERIES_URL, SERIES_HTML)
        self.assertIsNotNone(record)
        self.assertEqual(record["title"], "Dark")
        self.assertEqual(record["year"], 2017)
        # Media type comes from the slug, not the title (titles are bare).
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(len(record["releases"]), 4)
        labels = [r["label"] for r in record["releases"]]
        self.assertIn("Dark S01E09 [2160p]", labels)
        self.assertIn("Dark S01E08 [1080p]", labels)
        rel = record["releases"][0]
        self.assertEqual(rel["season_number"], 1)
        self.assertEqual(rel["episode_number"], 9)
        self.assertEqual(rel["size_bytes"], int(9.09 * 1024 ** 3))
        self.assertEqual(len(rel["sources"]), 2)
        self.assertEqual(rel["sources"][0]["service"], "greenmotors")
        self.assertEqual(
            record["poster_url"],
            "https://catimages.org/images/2026/12/01/poster_7baa636a_labeled.jpg")
        self.assertEqual(record["raw_meta"]["trailer_youtube_id"], "ESEUoa-mz2c")
        self.assertIn("complete-season tab empty", record["raw_meta"]["link_source"])

    def test_series_record_fetch(self):
        with patch.object(
                hk, "http_get",
                return_value=(200, SERIES_URL, SERIES_HTML, {})):
            record, failure = hk.fetch_record(SERIES_URL, "dark-series-8713")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 4)

    def test_series_group_without_items_is_not_a_record(self):
        html = SERIES_HTML.replace("episode-download-item", "episode-download-none")
        self.assertIsNone(hk.build_record(SERIES_URL, html))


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
