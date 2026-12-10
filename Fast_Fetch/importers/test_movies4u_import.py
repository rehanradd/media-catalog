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

# Real live shape (Frankfurt, 2026-12-10, hub mdisk/112016): the hub
# rotated from ziobox-only to direct known-host links — vcloud, vegadrive,
# hubcloud, gdflix, zero ziobox. Host families rotate TLDs/subdomains
# (filebee.live, hubcloud.mov, one.vegadrive.app), so matching is by
# family label, not exact host.
MDRIVE_HUB_DIRECT_HTML = """
<html><head><title>23:23 Season 1 Hindi ORG Dubbed 720p</title></head><body>
<h3>23:23 Season 1 Hindi ORG Dubbed 720p</h3>
<p><a href="https://vcloud.my/pcxtxiy1juvyjvh">V-Cloud [Resumable]</a></p>
<p><a href="https://filebee.live/file/69d54c2e426bf3dc7a5ad75d">Filepress [G-Drive]</a></p>
<p><a href="https://fastdl.beer/dl/abc123">FastDL [G-Drive]</a></p>
<p><a href="https://hubcloud.mov/dl/def456">HubCloud [G-Drive]</a></p>
<p><a href="https://gdflix.vip/dl/ghi789">GDFlix [G-Drive]</a></p>
<p><a href="https://one.vegadrive.app/dl/jkl012">VegaDrive [G-Drive]</a></p>
<p><a href="https://example.com/ads/banner">Sponsored</a></p>
<p><a href="https://mdrive.sbs/mdisk/112016">Back to mdrive</a></p>
</body></html>
"""

WP_PAGE_1 = json.dumps([GAZE_POST, MOVIE_POST])
WP_PAGE_2 = json.dumps([])

# Real live shape (Frankfurt census, 2026-12-10): a post whose slug carries
# percent-encoded octets (Devanagari in the title). The old DETAIL_RE
# dropped this post from sync entirely.
PERCENT_SLUG = ("always-home-season-1-%e0%a4%b9%e0%a4%bf%e0%a4%a8%e0%a5%8d"
                "%e0%a4%a6%e0%a5%80-dubbed-chinese-drama-series-480p-720p-1080p")
PERCENT_POST = {
    "id": 1003,
    "slug": PERCENT_SLUG,
    "link": f"https://movies4u.fly/{PERCENT_SLUG}/",
    "date": "2026-12-09T02:00:00",
    "title": {"rendered": "Always Home (Season 1) Hindi Dubbed Chinese Drama 480p | 720p | 1080p"},
    "content": {
        "rendered": """
<p>A Chinese drama storyline paragraph long enough to count as a synopsis
for this imaginary title used only as a test fixture.</p>
<h3>720p Download Links</h3>
<p><a href="https://mdrive.sbs/mdisk/930001">Download 720p</a></p>
""",
    },
    "yoast_head_json": {"og_image": [{"url": "https://movies4u.fly/x.jpg"}]},
}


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

    def test_detail_re_percent_encoded_slug(self):
        # Live 10 Dec 2026 census: 5 real posts carry %XX octets in the slug.
        self.assertTrue(m4u.DETAIL_RE.match(PERCENT_POST["link"]))
        self.assertEqual(m4u.slug_from(PERCENT_POST["link"]), PERCENT_SLUG)
        # A bare % (not a %XX octet) still fails, and trashed posts stay out.
        self.assertIsNone(m4u.DETAIL_RE.match(
            "https://movies4u.fly/bad-%zz-slug/"))
        self.assertIsNone(m4u.DETAIL_RE.match(
            "https://movies4u.fly/__trashed-8/"))

    def test_hub_host_links_direct_hosts(self):
        # Live 10 Dec 2026: hubs link the 6 known host families directly,
        # zero ziobox. Family match survives TLD/subdomain rotation.
        links = m4u.hub_host_links(MDRIVE_HUB_DIRECT_HTML)
        self.assertEqual([l["host"] for l in links],
                         ["vcloud.my", "filebee.live", "fastdl.beer",
                          "hubcloud.mov", "gdflix.vip", "one.vegadrive.app"])
        # Unknown hosts (ads) and the hub itself are not captured.
        self.assertNotIn("example.com", [l["host"] for l in links])
        self.assertNotIn("mdrive.sbs", [l["host"] for l in links])

    def test_hub_host_links_filebee_tld_variants(self):
        html = ('<a href="https://filebee.xyz/file/a">Filepress</a>'
                '<a href="https://filebee.top/file/b">Filepress</a>'
                '<a href="https://new26.gdtot.dad/file/c">GDTot</a>')
        self.assertEqual([l["host"] for l in m4u.hub_host_links(html)],
                         ["filebee.xyz", "filebee.top", "new26.gdtot.dad"])

    def test_mdrive_links_size_from_context(self):
        # Live post shape: the batch size sits in the text before the
        # anchor ("720p WEB-DL x264 [3.6GB]"); the LAST size in the window
        # is this bridge's (the window also holds the previous quality).
        content = """
<h3>1080p Download Links</h3>
<p>Season 1 Hindi ORG Dubbed 1080p WEB-DL x264 [7.5GB]<br />
<a href="https://mdrive.sbs/mdisk/910011">Download 1080p</a></p>
<h3>720p Download Links</h3>
<p>Season 1 Hindi ORG Dubbed 720p WEB-DL x264 [3.6GB]<br />
<a href="https://mdrive.sbs/mdisk/910012">Download 720p</a></p>
"""
        links = m4u.mdrive_links(content)
        self.assertEqual([l["quality"] for l in links], ["1080p", "720p"])
        self.assertEqual(links[0]["size_bytes"], int(7.5 * 1024 ** 3))
        self.assertEqual(links[1]["size_bytes"], int(3.6 * 1024 ** 3))

    def test_rest_url_keeps_percent_encoding(self):
        url = m4u.rest_url(PERCENT_SLUG)
        # The slug must travel verbatim: %25e0.. would make WP-JSON answer
        # rest-empty for these posts.
        self.assertIn(f"slug={PERCENT_SLUG}", url)
        self.assertNotIn("%25", url)
        # Plain ASCII slugs are byte-identical to before.
        self.assertIn("slug=bigg-boss-s20", m4u.rest_url("bigg-boss-s20"))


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

    def test_hub_host_record(self):
        bridges = [{
            "url": "https://mdrive.sbs/mdisk/910011", "mdisk_id": "910011",
            "quality": "720p", "label_text": "Download 720p",
            "size_bytes": int(3.6 * 1024 ** 3),
            "ziobox": [],
            "host_links": m4u.hub_host_links(MDRIVE_HUB_DIRECT_HTML),
        }]
        record = m4u.build_record(GAZE_POST["link"], GAZE_POST, bridges)
        rel = record["releases"][0]
        # 1 mdrive bridge + 6 direct host links; ziobox absent on live hubs.
        self.assertEqual(len(rel["sources"]), 7)
        self.assertEqual(
            [s["service"] for s in rel["sources"]],
            ["mdrive", "vcloud.my", "filebee.live", "fastdl.beer",
             "hubcloud.mov", "gdflix.vip", "one.vegadrive.app"])
        self.assertEqual(rel["size_bytes"], int(3.6 * 1024 ** 3))
        self.assertEqual(rel["raw_meta"]["hub_host_links"], 6)
        self.assertEqual(rel["raw_meta"]["ziobox_links"], 0)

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

    def test_fetch_record_direct_host_hub(self):
        # Live 10 Dec 2026 hub shape: no ziobox, 6 direct host links.
        def fake_get(url, **_kw):
            if "slug=bigg-boss-s20" in url:
                return 200, url, json.dumps([GAZE_POST]), {}
            if url == "https://mdrive.sbs/mdisk/910011":
                return 200, url, MDRIVE_HUB_DIRECT_HTML, {}
            if url == "https://mdrive.sbs/mdisk/910012":
                return 404, url, "", {}
            return 404, url, "", {}
        with patch.object(m4u, "http_get", side_effect=fake_get):
            record, failure = m4u.fetch_record(GAZE_POST["link"], "bigg-boss-s20")
        self.assertIsNone(failure)
        # First bridge: 1 mdrive + 6 host sources; second bridge failed
        # (hub 404) so it keeps the bridge alone.
        self.assertEqual(len(record["releases"][0]["sources"]), 7)
        self.assertEqual(len(record["releases"][1]["sources"]), 1)

    def test_fetch_record_no_mdrive(self):
        post = dict(GAZE_POST)
        post["content"] = {"rendered": "<p>No links here at all.</p>"}
        with patch.object(
                m4u, "http_get",
                return_value=(200, "u", json.dumps([post]), {})):
            record, failure = m4u.fetch_record(GAZE_POST["link"], "bigg-boss-s20")
        self.assertIsNone(record)
        self.assertEqual(failure["kind"], "no-links")

    def test_fetch_record_percent_encoded_slug(self):
        def fake_get(url, **_kw):
            # The slug query must carry the %XX octets verbatim, not %25.
            if f"slug={PERCENT_SLUG}" in url:
                return 200, url, json.dumps([PERCENT_POST]), {}
            if url == "https://mdrive.sbs/mdisk/930001":
                return 200, url, MDRIVE_HUB_HTML, {}
            return 404, url, "", {}
        with patch.object(m4u, "http_get", side_effect=fake_get):
            record, failure = m4u.fetch_record(PERCENT_POST["link"], PERCENT_SLUG)
        self.assertIsNone(failure)
        self.assertEqual(record["slug"], PERCENT_SLUG)
        self.assertEqual(len(record["releases"]), 1)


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

    def test_sync_queues_percent_encoded_post(self):
        def fake_get(url, **_kw):
            if "page=1" in url:
                return 200, url, json.dumps([PERCENT_POST]), {"X-WP-Total": "1"}
            return 200, url, json.dumps([]), {}
        with patch.object(m4u, "http_get", side_effect=fake_get):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "m4u.db"
                self.assertEqual(m4u.sync_catalog(db_path=db), 1)
                conn = m4u.sqlite3.connect(db)
                rows = conn.execute("SELECT loc, slug FROM sitemap_cache").fetchall()
                conn.close()
        self.assertEqual(rows[0][0], PERCENT_POST["link"])
        self.assertEqual(rows[0][1], PERCENT_SLUG)


if __name__ == "__main__":
    unittest.main(verbosity=2)
