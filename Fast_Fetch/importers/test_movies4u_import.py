#!/usr/bin/env python3
"""Offline tests for import_movies4u.py (no network, no live DB).

Fixtures are shaped from the real Movies4U / Movies4U data probed live from
Frankfurt on 2026-12-09: WP-JSON posts, an mdrive.sbs/mdisk hub page with
`-- Episode NN --` headings and ziobox.net links, and a post content block
with mdrive anchors under quality labels.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_movies4u as m4u

GAZE_POST = {
    "id": 1001,
    "slug": "bigg-boss-s20",
    "link": "https://movies4u.fly/bigg-boss-s20/",
    "date": "2026-12-09T02:00:00",
    # Real live title shape (probed 9 Dec 2026): season in parens, the
    # episode-added marker with SxxEyy, TV-Show shelf label, quality list.
    "title": {"rendered": "Bigg Boss (Season 20) Hindi TV-Show [S20E94 Added] 1080p | 720p | 480p"},
    "content": {
        "rendered": """
<p>Bigg Boss S20 Hindi TV Show - storyline paragraph long enough to be a
synopsis for the show and its contestants and house drama.</p>
<h3>720p Download Links</h3>
<p><a href="https://mdrive.sbs/mdisk/910011">Download 720p</a></p>
<h3>480p Download Links</h3>
<p><a href="https://mdrive.sbs/mdisk/910012">Download 480p</a></p>
<p><a href="https://www.imdb.com/title/tt1234567/">IMDb</a> 8.2/10</p>
<h3>Screenshots</h3>
<p><img src="https://movies4u.fly/wp-content/uploads/shot1.jpg" /></p>
<p><img src="https://movies4u.fly/wp-content/uploads/shot2.jpg" /></p>
""",
    },
    "yoast_head_json": {
        "og_image": [{"url": "https://movies4u.fly/wp-content/uploads/poster.jpg"}],
    },
}

MOVIE_POST = {
    "id": 1002,
    "slug": "bigg-boss-movie-2026",
    "link": "https://movies4u.fly/bigg-boss-movie-2026/",
    "date": "2026-12-08T02:00:00",
    "title": {"rendered": "Bigg Boss Movie (2026) Hindi Dubbed 1080p | 720p | 480p"},
    "content": {
        "rendered": """
<p>Movie storyline paragraph that is long enough to count as a synopsis
for this imaginary title used only as a test fixture.</p>
<h3>1080p Download Links</h3>
<p><a href="https://mdrive.sbs/mdisk/920001">Download 1080p</a></p>
""",
    },
    "yoast_head_json": {"og_image": [{"url": "https://movies4u.fly/x.jpg"}]},
}

MDRIVE_HUB_HTML = """
<html><head><title>Download Bigg Boss S20 - mdrive</title></head><body>
<h3>Episode 27</h3>
<p><a href="https://ziobox.net/zbAAA111">Watch / Download Episode 27</a></p>
<h3>Episode 28</h3>
<p><a href="https://ziobox.net/zbBBB222">Watch / Download Episode 28</a></p>
<h3>Episode 29</h3>
<p><a href="https://ziobox.net/zbCCC333">Watch / Download Episode 29</a></p>
<p><a href="https://mdrive.sbs/mdisk/910011">Back to mdrive</a></p>
</body></html>
"""

WP_PAGE_1 = json.dumps([GAZE_POST, MOVIE_POST])
WP_PAGE_2 = json.dumps([])


class ParseTests(unittest.TestCase):
    def test_mdrive_links_quality_from_context(self):
        links = m4u.mdrive_links(GAZE_POST["content"]["rendered"])
        self.assertEqual([l["mdisk_id"] for l in links], ["910011", "910012"])
        self.assertEqual([l["quality"] for l in links], ["720p", "480p"])

    def test_ziobox_links_with_episode(self):
        links = m4u.ziobox_links(MDRIVE_HUB_HTML)
        self.assertEqual([l["code"] for l in links],
                         ["zbAAA111", "zbBBB222", "zbCCC333"])
        self.assertEqual([l["episode"] for l in links], [27, 28, 29])

    def test_ziobox_links_plain_heading_fallback(self):
        html = ("<p>-- Episode 03 --</p>"
                '<a href="https://ziobox.net/zbX1">Watch</a>')
        self.assertEqual(m4u.ziobox_links(html)[0]["episode"], 3)

    def test_slug_from(self):
        self.assertEqual(m4u.slug_from("https://movies4u.fly/bigg-boss-s20/"),
                         "bigg-boss-s20")
        self.assertEqual(m4u.slug_from("https://movies4u.fly/"), "")


class BuildRecordTests(unittest.TestCase):
    def test_series_record(self):
        bridges = [{
            "url": "https://mdrive.sbs/mdisk/910011", "mdisk_id": "910011",
            "quality": "720p", "label_text": "Download 720p",
            "ziobox": m4u.ziobox_links(MDRIVE_HUB_HTML),
        }]
        record = m4u.build_record(GAZE_POST["link"], GAZE_POST, bridges)
        self.assertEqual(record["title"], "Bigg Boss")
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(record["poster_url"],
                         "https://movies4u.fly/wp-content/uploads/poster.jpg")
        self.assertEqual(record["imdb_id"], "tt1234567")
        self.assertEqual(record["imdb_rating"], "8.2")
        self.assertEqual(len(record["releases"]), 1)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "720p")
        # 1 mdrive bridge + 3 ziobox links.
        self.assertEqual(len(rel["sources"]), 4)
        self.assertEqual(
            [s["service"] for s in rel["sources"]],
            ["mdrive", "ziobox", "ziobox", "ziobox"])
        self.assertEqual(rel["raw_meta"]["ziobox_episodes"], [27, 28, 29])
        self.assertIn("mdrive_note", rel["raw_meta"])
        self.assertEqual(len(json.loads(record["backdrop_urls"])), 2)

    def test_movie_record(self):
        bridges = [{
            "url": "https://mdrive.sbs/mdisk/920001", "mdisk_id": "920001",
            "quality": "1080p", "label_text": "Download 1080p", "ziobox": [],
        }]
        record = m4u.build_record(MOVIE_POST["link"], MOVIE_POST, bridges)
        self.assertEqual(record["title"], "Bigg Boss")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(record["media_type"], "movie")
        self.assertEqual(len(record["releases"][0]["sources"]), 1)


class FetchRecordTests(unittest.TestCase):
    def _http_get(self, url, **_kw):
        if "slug=bigg-boss-s20" in url:
            return 200, url, json.dumps([GAZE_POST]), {}
        if url == "https://mdrive.sbs/mdisk/910011":
            return 200, url, MDRIVE_HUB_HTML, {}
        if url == "https://mdrive.sbs/mdisk/910012":
            return 200, url, MDRIVE_HUB_HTML, {}
        return 404, url, "", {}

    def test_fetch_record_full_chain(self):
        with patch.object(m4u, "http_get", side_effect=self._http_get):
            record, failure = m4u.fetch_record(GAZE_POST["link"], "bigg-boss-s20")
        self.assertIsNone(failure)
        self.assertEqual(len(record["releases"]), 2)
        # Both bridges share the same hub fixture: 3 ziobox each.
        self.assertEqual(len(record["releases"][0]["sources"]), 4)
        self.assertEqual(len(record["releases"][1]["sources"]), 4)

    def test_fetch_record_no_mdrive(self):
        post = dict(GAZE_POST)
        post["content"] = {"rendered": "<p>No links here at all.</p>"}
        with patch.object(
                m4u, "http_get",
                return_value=(200, "u", json.dumps([post]), {})):
            record, failure = m4u.fetch_record(GAZE_POST["link"], "bigg-boss-s20")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")


class SyncCrawlTests(unittest.TestCase):
    def test_sync_queues_wp_posts(self):
        def fake_get(url, **_kw):
            if "page=1" in url:
                return 200, url, WP_PAGE_1, {"X-WP-Total": "10993"}
            return 200, url, WP_PAGE_2, {}
        with patch.object(m4u, "http_get", side_effect=fake_get):
            with patch("tempfile.NamedTemporaryFile", side_effect=Exception("no")):
                pass
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "m4u.db"
                count = m4u.sync_catalog(db_path=db)
                self.assertEqual(count, 2)
                conn = m4u.sqlite3.connect(db)
                rows = conn.execute("SELECT loc FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(sorted(r[0] for r in rows),
                         sorted([GAZE_POST["link"], MOVIE_POST["link"]]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
