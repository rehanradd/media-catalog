#!/usr/bin/env python3
"""
test_dramadog_import.py — offline unit tests for the DramaDog importer.

No test touches the network: every fetch/probe is a fake and every fixture
is shaped from pages measured live on this host on 2026-11-10 (the probe
run in the batch-1 checkpoint). The rules this suite keeps, and the measured
fact each one exists because of:

* the sitemapindex holds 30 child sitemaps, one per platform, plus a
  static-pages sitemap that must be skipped — it carries no dramas.
* a drama page ships JSON-LD TVSeries with ``numberOfEpisodes`` (66 for
  the sample title) and ``data-ep`` buttons; the count comes from the
  JSON-LD first, data-ep max second.
* the .m3u8 pattern is ``v.dramadog.app/hls/<platform>/<id>/ep<N>.m3u8``:
  ep1/ep30/ep60 answer 206 with a real #EXTM3U, ep80 404s — the pattern
  holds exactly to the declared count and no further, so episode 1 and
  the last episode are probed per title and the middle episodes are
  stored active-by-pattern with raw_meta.pattern_derived set.
* a title whose ep1 does not probe is skipped entirely — a series with
  no playable first episode stages nothing.
* when the last episode 404s but data-ep says fewer, the count falls
  back to the data-ep max instead of staging episodes that do not exist.
* platforms with no ``v.dramadog.app`` stream on the page (dramawave,
  yourchannel, reelshort, …) resolve through ``GET /api/eps/<drama_id>``,
  which answers one .m3u8 per episode in order (count == numberOfEpisodes,
  verified live 2026-11-10); the drama id is the poster ``/c/<id>``.
  Ep1 + last are probed, middle episodes are active-by-pattern, and an
  empty/failed API response stages nothing.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_dramadog as dd  # noqa: E402

INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://dramadog.app/sitemap-pages.xml</loc></sitemap>
<sitemap><loc>https://dramadog.app/sitemap-goodshort.xml</loc></sitemap>
<sitemap><loc>https://dramadog.app/sitemap-reelshort.xml</loc></sitemap>
</sitemapindex>"""

GOODSHORT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten</loc></url>
<url><loc>https://dramadog.app/drama/reborn-to-freeze-them-all</loc></url>
<url><loc>https://dramadog.app/drama/her-vengeance</loc></url>
</urlset>"""

REELSHORT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://dramadog.app/drama/eight-years-no-longer-his</loc></url>
<url><loc>https://dramadog.app/drama/f-rank-tamer-s-rank-monster</loc></url>
</urlset>"""

DRAMA_HTML = """<!DOCTYPE html><html><head>
<title>After Divorce, My Three Brothers Spoil Me Rotten Full Episodes Free | DramaDog</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"TVSeries","name":"After Divorce, My Three Brothers Spoil Me Rotten","url":"https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten","image":"https://dramadog.app/c/21758.webp","description":"Emily, the only heiress of the powerful Ashford family, elopes for love.","genre":["Secret Baby & Pregnancy","Revenge"],"numberOfEpisodes":66}</script>
</head><body>
<div class="episodes">
<button data-ep="1">Episode 1</button><button data-ep="2">Episode 2</button>
<button data-ep="65">Episode 65</button><button data-ep="66">Episode 66</button>
</div>
<video><source src="https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8" type="application/x-mpegURL"></video>
<span>Episode <b>1</b> of 66</span>
</body></html>"""

DRAMA_HTML_NO_LD = """<!DOCTYPE html><html><head>
<title>Her Vengeance Full Episodes Free | DramaDog</title>
</head><body>
<button data-ep="1">Episode 1</button><button data-ep="2">Episode 2</button>
<button data-ep="3">Episode 3</button>
<video><source src="https://v.dramadog.app/hls/reelshort/777/ep1.m3u8"></video>
</body></html>"""

# Live 2026-11-10: blinkdrama/flickreels carry the drama SLUG as the stream
# id (…/hearts-under-fire/ep1.m3u8), not a number — and the slug form
# generalizes to epN (ep2/ep30 → 206, ep51 → 404 at 51 eps).
DRAMA_HTML_SLUG_ID = """<!DOCTYPE html><html><head>
<title>Hearts Under Fire Full Episodes Free | DramaDog</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"TVSeries","name":"Hearts Under Fire","url":"https://dramadog.app/drama/hearts-under-fire","image":"https://dramadog.app/c/11223.webp","description":"A firefighter falls for the arson investigator.","genre":["Romance"],"numberOfEpisodes":51}</script>
</head><body>
<div class="episodes">
<button data-ep="1">Episode 1</button><button data-ep="51">Episode 51</button>
</div>
<video><source src="https://v.dramadog.app/hls/blinkdrama/hearts-under-fire/ep1.m3u8" type="application/x-mpegURL"></video>
</body></html>"""


def probe_ok(url):
    return {"ok": True, "status": 206, "is_playlist": True}


def probe_fail(url):
    return {"ok": False, "status": 404, "is_playlist": False}


def probe_upto(ep_max):
    def _probe(url):
        import re
        m = re.search(r"/ep(\d+)\.m3u8", url)
        n = int(m.group(1)) if m else 0
        if 1 <= n <= ep_max:
            return {"ok": True, "status": 206, "is_playlist": True}
        return {"ok": False, "status": 404, "is_playlist": False}
    return _probe


def probe_all_ok(url):
    return {"ok": True, "status": 206, "is_playlist": True}


def probe_fail_urls(failing):
    def _probe(url):
        if url in failing:
            return {"ok": False, "status": 404, "is_playlist": False}
        return {"ok": True, "status": 206, "is_playlist": True}
    return _probe


# Live 2026-11-10 (dramawave): the drama page carries NO v.dramadog.app
# stream. It ships a JSON-LD VideoObject with ep1's contentUrl on the
# platform CDN, a poster /c/22262.webp (the drama id), an /api/eps/22262
# link, and data-ep buttons 1..30 twice over (desktop + mobile lists).
DRAMA_HTML_API = """<!DOCTYPE html><html><head>
<title>The Heir&#039;s Captive Full Episodes Free | DramaDog</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"TVSeries","name":"The Heir's Captive","url":"https://dramadog.app/drama/the-heirs-captive","image":"https://dramadog.app/c/22262.webp","description":"The Heir's Captive is an English short drama in 30 episodes, originally released on DramaWave.","numberOfEpisodes":30,"genre":["Heir & Heiress"],"inLanguage":"en"}</script>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"VideoObject","name":"The Heir's Captive — Episode 1","description":"Episode 1","thumbnailUrl":"https://dramadog.app/c/22262.webp","uploadDate":"2026-11-09T10:54:20Z","contentUrl":"https://video-v1.mydramawave.com/vt/ee35958d-eae6-41d4-9a76-6d29c031236b/h264-70acfa19-8260-49ce-86a5-55e0673f9c94.m3u8","url":"https://dramadog.app/drama/the-heirs-captive","isAccessibleForFree":true,"inLanguage":"en","genre":["Heir & Heiress"]}</script>
<link rel="preload" href="/api/eps/22262">
</head><body>
<div class="episodes">
<button type="button" class="ep" data-ep="1">1</button><button type="button" class="ep" data-ep="30">30</button>
</div>
<div class="episodes">
<button type="button" class="ep" data-ep="1">1</button><button type="button" class="ep" data-ep="30">30</button>
</div>
<video playsinline preload="none" poster="/c/22262.webp"></video>
</body></html>"""

# Live 2026-11-10: GET /api/eps/22262 answers
# [{"host": "video-v1.mydramawave.com", "urls": [ep1, …, ep30]}] — one
# .m3u8 per episode, in order, count == numberOfEpisodes.
def api_eps_json(n=30, host="video-v1.mydramawave.com"):
    urls = ["https://%s/vt/id%03d/h264-x%03d.m3u8" % (host, i, i)
            for i in range(1, n + 1)]
    return json.dumps([{"host": host, "urls": urls}])


API_EPS_URLS = json.loads(api_eps_json())[0]["urls"]


def relay_url(u):
    # The /px/ relay form for a PX-host manifest (player.js: '/px/' + u.slice(8)).
    return "https://dramadog.app/px/" + u[len("https://"):]


class TestPxRelay(unittest.TestCase):
    def test_relay_url_for_each_px_host(self):
        # Live 2026-12-09: /api/eps/34670 ep1 on video-v6 relayed → 200,
        # 1,750 B #EXTM3U, byte-identical to the direct fetch; e050 was
        # on video-v81 — the relay covers the whole video-v<N> pool.
        self.assertEqual(
            dd.px_relay_url(
                "https://video-v6.mydramawave.com/vt/vision/35696/"
                "1_00880a2a0f9c211857fdf811138eeb56_h264.m3u8"),
            "https://dramadog.app/px/video-v6.mydramawave.com/vt/vision/35696/"
            "1_00880a2a0f9c211857fdf811138eeb56_h264.m3u8")
        self.assertEqual(
            dd.px_relay_url(
                "https://video-v81.mydramawave.com/vt/vision/35696/50_x.m3u8"),
            "https://dramadog.app/px/video-v81.mydramawave.com/vt/vision/35696/50_x.m3u8")
        self.assertEqual(
            dd.px_relay_url(
                "https://video-v10.mydramawave.com/vt/vision/35696/3_x.m3u8"),
            "https://dramadog.app/px/video-v10.mydramawave.com/vt/vision/35696/3_x.m3u8")
        self.assertEqual(
            dd.px_relay_url("https://video.toonshort.com/vt/a/b.m3u8"),
            "https://dramadog.app/px/video.toonshort.com/vt/a/b.m3u8")
        self.assertEqual(
            dd.px_relay_url("https://oss.sixthshort.com/vt/a/b.m3u8"),
            "https://dramadog.app/px/oss.sixthshort.com/vt/a/b.m3u8")

    def test_relay_url_rejects_non_px_hosts(self):
        # v.dramadog.app is the mirror, not a PX host; http is not https;
        # a lookalike suffix host must not match the anchored regex.
        for url in ("https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8",
                    "http://video-v1.mydramawave.com/vt/a/b.m3u8",
                    "https://video-v1.mydramawave.com.evil.com/vt/a/b.m3u8",
                    "https://video-v1.mydramawave.com.evil.com.m3u8",
                    "https://example.com/vt/a/b.m3u8",
                    "", None, 42):
            self.assertIsNone(dd.px_relay_url(url), url)

    def test_relayed_manifest_url_passes_non_px_through(self):
        plain = "https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8"
        self.assertEqual(dd.relayed_manifest_url(plain), plain)
        self.assertEqual(dd.relayed_manifest_url(API_EPS_URLS[0]),
                         relay_url(API_EPS_URLS[0]))

    def test_fetch_manifest_uses_relay_for_px_host(self):
        seen = []

        def fake_fetch(url):
            seen.append(url)
            return (200, "#EXTM3U\n#EXT-X-VERSION:6\n")

        result = dd.fetch_manifest(API_EPS_URLS[0], fetch=fake_fetch)
        self.assertEqual(seen, [relay_url(API_EPS_URLS[0])])
        self.assertTrue(result["via_relay"])
        self.assertTrue(result["is_playlist"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["url"], relay_url(API_EPS_URLS[0]))

    def test_fetch_manifest_fetches_non_px_direct(self):
        seen = []

        def fake_fetch(url):
            seen.append(url)
            return (200, "#EXTM3U\n")

        plain = "https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8"
        result = dd.fetch_manifest(plain, fetch=fake_fetch)
        self.assertEqual(seen, [plain])
        self.assertFalse(result["via_relay"])
        self.assertTrue(result["is_playlist"])

    def test_fetch_manifest_fails_closed(self):
        result = dd.fetch_manifest(
            API_EPS_URLS[0], fetch=lambda url: (404, ""))
        self.assertFalse(result["is_playlist"])
        self.assertEqual(result["status"], 404)
        result = dd.fetch_manifest(
            API_EPS_URLS[0], fetch=lambda url: (200, "<html>not a playlist</html>"))
        self.assertFalse(result["is_playlist"])

    def test_build_record_stages_relay_url_with_upstream_kept(self):
        page = dd.parse_drama_page(
            DRAMA_HTML_API, "https://dramadog.app/drama/the-heirs-captive")
        page["episode_urls"] = API_EPS_URLS
        record = dd.build_record(page, probe=probe_all_ok)
        first = record["releases"][0]["sources"][0]
        self.assertEqual(first["final_url"], relay_url(API_EPS_URLS[0]))
        self.assertTrue(first["raw_meta"]["via_relay"])
        self.assertEqual(first["raw_meta"]["upstream_url"], API_EPS_URLS[0])
        last = record["releases"][-1]["sources"][0]
        self.assertEqual(last["final_url"], relay_url(API_EPS_URLS[-1]))
        self.assertEqual(last["raw_meta"]["upstream_url"], API_EPS_URLS[-1])

    def test_build_record_pattern_path_is_not_relayed(self):
        page = dd.parse_drama_page(
            DRAMA_HTML,
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")
        record = dd.build_record(page, probe=probe_upto(66))
        first = record["releases"][0]["sources"][0]
        self.assertEqual(first["final_url"],
                         "https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8")
        self.assertFalse(first["raw_meta"]["via_relay"])
        self.assertNotIn("upstream_url", first["raw_meta"])


class TestSitemaps(unittest.TestCase):
    def test_index_lists_platform_sitemaps_and_skips_pages(self):
        children = dd.parse_sitemap_index(INDEX_XML)
        self.assertEqual(children, [
            "https://dramadog.app/sitemap-goodshort.xml",
            "https://dramadog.app/sitemap-reelshort.xml",
        ])

    def test_child_sitemap_yields_drama_urls(self):
        self.assertEqual(dd.parse_child_sitemap(GOODSHORT_XML), [
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten",
            "https://dramadog.app/drama/reborn-to-freeze-them-all",
            "https://dramadog.app/drama/her-vengeance",
        ])

    def test_child_sitemap_ignores_non_drama_locs(self):
        xml = GOODSHORT_XML.replace(
            "https://dramadog.app/drama/her-vengeance",
            "https://dramadog.app/about")
        self.assertEqual(len(dd.parse_child_sitemap(xml)), 2)


FLAT_INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://dramadog.app/</loc></url>
<url><loc>https://dramadog.app/trending</loc></url>
<url><loc>https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten</loc><lastmod>2026-11-22</lastmod></url>
<url><loc>https://dramadog.app/drama/reborn-to-freeze-them-all</loc><lastmod>2026-11-22</lastmod></url>
<url><loc>https://dramadog.app/drama/her-vengeance</loc><lastmod>2026-11-22</lastmod></url>
<url><loc>https://dramadog.app/platform/goodshort</loc></url>
</urlset>"""


class TestFlatSitemap(unittest.TestCase):
    def test_flat_index_has_no_children(self):
        # The site flattened /sitemap.xml 2026-11-23: the old per-platform
        # children 404 and the index is a flat urlset, not a sitemapindex.
        self.assertEqual(dd.parse_sitemap_index(FLAT_INDEX_XML), [])

    def test_flat_index_yields_drama_urls_directly(self):
        self.assertEqual(dd.parse_child_sitemap(FLAT_INDEX_XML), [
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten",
            "https://dramadog.app/drama/reborn-to-freeze-them-all",
            "https://dramadog.app/drama/her-vengeance",
        ])

    def test_sync_reads_flat_index_without_child_fetches(self):
        db = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
        fetched = []

        def fake_fetch(url):
            fetched.append(url)
            if url.endswith("/sitemap.xml"):
                return (200, FLAT_INDEX_XML)
            return (200, DRAMA_HTML)

        totals = dd.sync(db_path=db, limit=2, fetcher=fake_fetch,
                         prober=probe_upto(66), delay=0)
        self.assertEqual(totals["posts_written"], 2)
        # Only the index was fetched for enumeration — no child sitemaps exist.
        self.assertEqual([u for u in fetched if u.endswith(".xml")],
                         ["https://dramadog.app/sitemap.xml"])


class TestParsePage(unittest.TestCase):
    def test_json_ld_title_episodes_genres_poster(self):
        page = dd.parse_drama_page(
            DRAMA_HTML,
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")
        self.assertEqual(page["title"],
                         "After Divorce, My Three Brothers Spoil Me Rotten")
        self.assertEqual(page["episodes"], 66)
        self.assertEqual(page["max_data_ep"], 66)
        self.assertEqual(page["platform"], "goodshort")
        self.assertEqual(page["stream_id"], "31001925906")
        self.assertEqual(page["genres"], "Secret Baby & Pregnancy, Revenge")
        self.assertEqual(page["poster_url"], "https://dramadog.app/c/21758.webp")
        self.assertIn("Ashford family", page["synopsis"])
        self.assertEqual(page["is_18_plus"], 0)

    def test_no_json_ld_falls_back_to_title_and_data_ep(self):
        page = dd.parse_drama_page(
            DRAMA_HTML_NO_LD, "https://dramadog.app/drama/her-vengeance")
        self.assertEqual(page["title"], "Her Vengeance Full Episodes Free")
        self.assertEqual(page["episodes"], 3)
        self.assertEqual(page["platform"], "reelshort")
        self.assertEqual(page["stream_id"], "777")

    def test_non_drama_url_is_none(self):
        self.assertIsNone(dd.parse_drama_page(DRAMA_HTML, "https://dramadog.app/"))

    def test_episode_url_shape(self):
        self.assertEqual(
            dd.episode_url("goodshort", "31001925906", 30),
            "https://v.dramadog.app/hls/goodshort/31001925906/ep30.m3u8")

    def test_slug_stream_id_parses_and_generalizes(self):
        page = dd.parse_drama_page(
            DRAMA_HTML_SLUG_ID, "https://dramadog.app/drama/hearts-under-fire")
        self.assertEqual(page["platform"], "blinkdrama")
        self.assertEqual(page["stream_id"], "hearts-under-fire")
        self.assertEqual(page["episodes"], 51)
        record = dd.build_record(page, probe=probe_upto(51))
        self.assertEqual(len(record["releases"]), 51)
        self.assertEqual(record["releases"][29]["sources"][0]["final_url"],
                         "https://v.dramadog.app/hls/blinkdrama/hearts-under-fire/ep30.m3u8")

    def test_api_platform_page_yields_drama_id_and_video_object_url(self):
        page = dd.parse_drama_page(
            DRAMA_HTML_API, "https://dramadog.app/drama/the-heirs-captive")
        self.assertEqual(page["title"], "The Heir's Captive")
        self.assertEqual(page["episodes"], 30)
        self.assertIsNone(page["platform"])
        self.assertIsNone(page["stream_id"])
        self.assertEqual(page["drama_id"], "22262")
        self.assertEqual(
            page["video_object_url"],
            "https://video-v1.mydramawave.com/vt/ee35958d-eae6-41d4-9a76-6d29c031236b/"
            "h264-70acfa19-8260-49ce-86a5-55e0673f9c94.m3u8")
        self.assertEqual(page["poster_url"], "https://dramadog.app/c/22262.webp")

    def test_drama_id_falls_back_to_poster_id(self):
        html = DRAMA_HTML_API.replace(
            '<link rel="preload" href="/api/eps/22262">', "")
        page = dd.parse_drama_page(
            html, "https://dramadog.app/drama/the-heirs-captive")
        self.assertEqual(page["drama_id"], "22262")


class TestProbeReferer(unittest.TestCase):
    class _Resp:
        status = 206

        def __init__(self, body=b"#EXTM3U\n"):
            self._body = body
            self.headers = {"Content-Type": "application/vnd.apple.mpegurl"}

        def read(self, n=-1):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def test_probe_sends_dramadog_referer(self):
        # Measured live 2026-11-23: v.73920583.xyz 403s a bare Range probe
        # and 206s with Referer: https://dramadog.app/. Without this, every
        # title on a hotlink-gated CDN is wrongly skipped at build time.
        seen = {}

        def fake_open(req, timeout=None):
            seen["referer"] = req.get_header("Referer")
            return self._Resp()

        with mock.patch.object(dd.urllib.request, "urlopen", side_effect=fake_open):
            result = dd.probe_m3u8("https://v.73920583.xyz/pk/5140/e001/playlist.m3u8")
        self.assertTrue(result["ok"])
        self.assertEqual(seen["referer"], "https://dramadog.app/")

    def test_built_sources_carry_the_referer(self):
        page = dd.parse_drama_page(
            DRAMA_HTML,
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")
        record = dd.build_record(page, probe=probe_upto(66))
        self.assertEqual(
            record["releases"][0]["sources"][0]["raw_meta"]["referer"],
            "https://dramadog.app/")


class TestBuildRecord(unittest.TestCase):
    def _page(self):
        return dd.parse_drama_page(
            DRAMA_HTML,
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")

    def test_sixty_six_releases_first_and_last_probed(self):
        record = dd.build_record(self._page(), probe=probe_upto(66))
        self.assertEqual(record["canonical_key"],
                         "dramadog-after-divorce-my-three-brothers-spoil-me-rotten")
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(len(record["releases"]), 66)
        first = record["releases"][0]
        self.assertEqual((first["season"], first["episode"]), (1, 1))
        self.assertEqual(first["sources"][0]["final_url"],
                         "https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8")
        self.assertEqual(first["sources"][0]["playback_type"], "direct")
        self.assertTrue(first["sources"][0]["raw_meta"]["probed"])
        middle = record["releases"][29]
        self.assertEqual(middle["episode"], 30)
        self.assertTrue(middle["sources"][0]["raw_meta"]["pattern_derived"])
        self.assertFalse(middle["sources"][0]["raw_meta"]["probed"])
        last = record["releases"][-1]
        self.assertEqual(last["episode"], 66)
        self.assertTrue(last["sources"][0]["raw_meta"]["probed"])

    def test_ep1_probe_failure_stages_nothing(self):
        self.assertIsNone(dd.build_record(self._page(), probe=probe_fail))

    def test_last_episode_404_falls_back_to_data_ep_max(self):
        # JSON-LD says 66 but the CDN only serves to 60; data-ep agrees.
        page = dd.parse_drama_page(DRAMA_HTML,
                                   "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")
        page["episodes"] = 66
        page["max_data_ep"] = 60
        record = dd.build_record(page, probe=probe_upto(60))
        self.assertEqual(len(record["releases"]), 60)

    def test_no_stream_on_page_stages_nothing(self):
        page = self._page()
        page["platform"] = None
        self.assertIsNone(dd.build_record(page, probe=probe_ok))


class TestEpisodeApi(unittest.TestCase):
    def _page(self):
        return dd.parse_drama_page(
            DRAMA_HTML_API, "https://dramadog.app/drama/the-heirs-captive")

    def test_fetch_episode_urls_parses_api_list(self):
        urls = dd.fetch_episode_urls(
            "https://dramadog.app", "22262",
            fetch=lambda url: (200, api_eps_json(30)))
        self.assertEqual(len(urls), 30)
        self.assertEqual(urls[0], API_EPS_URLS[0])
        self.assertEqual(urls[-1], API_EPS_URLS[-1])

    def test_fetch_episode_urls_fails_closed(self):
        for fetch in (lambda url: (404, ""),
                      lambda url: (200, "not json"),
                      lambda url: (200, "[]"),
                      lambda url: (200, json.dumps([{"host": "x"}]))):
            self.assertEqual(
                dd.fetch_episode_urls("https://dramadog.app", "22262",
                                      fetch=fetch), [])

    def test_api_path_builds_one_release_per_url(self):
        page = self._page()
        page["episode_urls"] = API_EPS_URLS
        record = dd.build_record(page, probe=probe_all_ok)
        self.assertEqual(len(record["releases"]), 30)
        # PX-host manifests stage as their /px/ relay URL, upstream kept.
        self.assertEqual(record["releases"][0]["sources"][0]["final_url"],
                         relay_url(API_EPS_URLS[0]))
        self.assertEqual(record["releases"][29]["sources"][0]["final_url"],
                         relay_url(API_EPS_URLS[-1]))
        self.assertEqual(
            record["releases"][0]["sources"][0]["resource_id"],
            "api/22262/ep1")
        self.assertEqual(
            record["releases"][14]["sources"][0]["raw_meta"]["episode_source"],
            "api")
        self.assertTrue(
            record["releases"][14]["sources"][0]["raw_meta"]["pattern_derived"])
        self.assertTrue(record["releases"][0]["sources"][0]["raw_meta"]["probed"])
        self.assertTrue(record["releases"][29]["sources"][0]["raw_meta"]["probed"])
        # The API list is authoritative: the doubled data-ep buttons
        # (60 for 30 episodes) must not inflate the count.
        self.assertEqual(page["max_data_ep"], 30)

    def test_api_path_ep1_probe_failure_stages_nothing(self):
        page = self._page()
        page["episode_urls"] = API_EPS_URLS
        self.assertIsNone(dd.build_record(page, probe=probe_fail))

    def test_api_path_trims_trailing_dead_urls(self):
        page = self._page()
        page["episode_urls"] = API_EPS_URLS
        # The probe sees the staged (relayed) URLs, so the failing set
        # must be relay URLs too.
        failing = {relay_url(API_EPS_URLS[-1]), relay_url(API_EPS_URLS[-2])}
        record = dd.build_record(page, probe=probe_fail_urls(failing))
        self.assertEqual(len(record["releases"]), 28)
        self.assertEqual(record["releases"][-1]["sources"][0]["final_url"],
                         relay_url(API_EPS_URLS[-3]))

    def test_api_path_no_urls_stages_nothing(self):
        page = self._page()
        page["episode_urls"] = []
        self.assertIsNone(dd.build_record(page, probe=probe_all_ok))

    def test_the_app_mirror_wins_over_the_rotating_mirror(self):
        # Live 2026-12-09 (/api/eps/21726): the rotating xyz mirror is
        # listed first and its manifests are Cloudflare-gated even for a
        # headless browser; the v.dramadog.app mirror verifies. The
        # resolver must pick the app mirror by host, never by position.
        xyz = ["https://v.73920583.xyz/pk/2772/e%03d/playlist.m3u8" % i
               for i in range(1, 52)]
        app = ["https://v.dramadog.app/hls/blinkdrama/11302/ep%d.m3u8" % i
               for i in range(1, 52)]
        payload = json.dumps([{"host": "v.73920583.xyz", "urls": xyz},
                              {"host": "v.dramadog.app", "urls": app}])
        self.assertEqual(dd.prefer_api_mirror(json.loads(payload)), app)
        self.assertEqual(dd.fetch_episode_urls(
            "https://dramadog.app", "21726",
            fetch=lambda url: (200, payload)), app)
        # A single-mirror answer still resolves: the preference is a
        # preference, not a filter.
        self.assertEqual(dd.prefer_api_mirror(
            [{"host": "video-v1.mydramawave.com",
              "urls": ["https://video-v1.mydramawave.com/x/ep1.m3u8"]}]),
            ["https://video-v1.mydramawave.com/x/ep1.m3u8"])
        self.assertEqual(dd.prefer_api_mirror([]), [])
        self.assertEqual(dd.prefer_api_mirror(
            {"host": "v.dramadog.app",
             "urls": ["https://v.dramadog.app/hls/a/b/ep1.m3u8"]}),
            ["https://v.dramadog.app/hls/a/b/ep1.m3u8"])


class TestUnwrapDramadog(unittest.TestCase):
    """Play-time resolver: drama page -> per-episode playlist.m3u8."""

    def test_pattern_path_yields_every_episode_with_the_site_referer(self):
        result = dd.unwrap_dramadog(
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten",
            fetch=lambda url: (200, DRAMA_HTML))
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["title"],
                         "After Divorce, My Three Brothers Spoil Me Rotten")
        self.assertEqual(result["mirror_host"], "v.dramadog.app")
        self.assertEqual(len(result["episodes"]), 66)
        self.assertEqual(result["episodes"][0]["playlist_url"],
                         "https://v.dramadog.app/hls/goodshort/31001925906/ep1.m3u8")
        self.assertEqual(result["episodes"][65]["playlist_url"],
                         "https://v.dramadog.app/hls/goodshort/31001925906/ep66.m3u8")
        self.assertTrue(all(e["referer"] == dd.REFERER
                            for e in result["episodes"]))
        self.assertTrue(all(e["status"] == "unverified"
                            for e in result["episodes"]))

    def test_a_probe_marks_the_first_and_last_episodes_only(self):
        result = dd.unwrap_dramadog(
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten",
            fetch=lambda url: (200, DRAMA_HTML), probe=probe_all_ok)
        self.assertEqual(result["status"], "active")
        self.assertEqual(result["episodes"][0]["status"], "active")
        self.assertEqual(result["episodes"][65]["status"], "active")
        self.assertEqual(result["episodes"][32]["status"], "unverified")

    def test_api_path_prefers_the_app_mirror(self):
        xyz = ["https://v.73920583.xyz/pk/2772/e%03d/playlist.m3u8" % i
               for i in range(1, 31)]
        app = ["https://v.dramadog.app/hls/blinkdrama/11302/ep%d.m3u8" % i
               for i in range(1, 31)]
        payload = json.dumps([{"host": "v.73920583.xyz", "urls": xyz},
                              {"host": "v.dramadog.app", "urls": app}])

        def fetch(url):
            if "/api/eps/" in url:
                return (200, payload)
            return (200, DRAMA_HTML_API)

        result = dd.unwrap_dramadog(
            "https://dramadog.app/drama/the-heirs-captive", fetch=fetch)
        self.assertEqual(result["mirror_host"], "v.dramadog.app")
        self.assertEqual(len(result["episodes"]), 30)
        self.assertEqual(result["episodes"][0]["playlist_url"], app[0])
        self.assertEqual(result["episodes"][29]["playlist_url"], app[29])

    def test_a_cloudflare_gate_is_blocked_not_dead(self):
        seen = []
        result = dd.unwrap_dramadog(
            "https://dramadog.app/drama/the-fallen-elf-princess",
            fetch=lambda url: seen.append(url) or (403, ""))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["episodes"], [])
        self.assertTrue(any("CF-passing" in n for n in result["notes"]))

    def test_an_empty_api_answer_is_unknown_not_a_guess(self):
        def fetch(url):
            if "/api/eps/" in url:
                return (200, "[]")
            return (200, DRAMA_HTML_API)

        result = dd.unwrap_dramadog(
            "https://dramadog.app/drama/the-heirs-captive", fetch=fetch)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["episodes"], [])

    def test_a_non_drama_url_is_refused_without_a_request(self):
        seen = []
        result = dd.unwrap_dramadog(
            "https://dramadog.app/trending",
            fetch=lambda url: seen.append(url) or (200, ""))
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(seen, [])


class TestExportAndSync(unittest.TestCase):
    def _tmp_db(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        return tmp.name

    def test_export_round_trip_and_re_export_replaces(self):
        db = self._tmp_db()
        page = dd.parse_drama_page(
            DRAMA_HTML,
            "https://dramadog.app/drama/after-divorce-my-three-brothers-spoil-me-rotten")
        record = dd.build_record(page, probe=probe_upto(66))
        totals = dd.export_staging(db, posts=[record])
        self.assertEqual((totals["posts_written"], totals["releases_written"],
                          totals["sources_written"]), (1, 66, 66))
        ok, result = dd.verify_db(db)
        self.assertTrue(ok)
        self.assertEqual(result["posts"], 1)
        # Re-export the same record: releases/sources replaced, not doubled.
        dd.export_staging(db, posts=[record])
        ok, result = dd.verify_db(db)
        self.assertTrue(ok)
        self.assertEqual((result["releases"], result["sources"]), (66, 66))
        conn = sqlite3.connect(db)
        row = conn.execute(
            "SELECT title, media_type, source_site FROM posts").fetchone()
        self.assertEqual(row, ("After Divorce, My Three Brothers Spoil Me Rotten",
                               "series", "dramadog"))
        conn.close()

    def test_sync_round_robins_platforms_and_respects_limit(self):
        db = self._tmp_db()
        pages = {
            "https://dramadog.app/sitemap.xml": (200, INDEX_XML),
            "https://dramadog.app/sitemap-goodshort.xml": (200, GOODSHORT_XML),
            "https://dramadog.app/sitemap-reelshort.xml": (200, REELSHORT_XML),
            "after-divorce": (200, DRAMA_HTML),
            "her-vengeance": (200, DRAMA_HTML_NO_LD),
        }

        def fake_fetch(url):
            for key, value in pages.items():
                if key in url:
                    return value
            return (200, DRAMA_HTML_NO_LD.replace("her-vengeance", "x")
                    .replace("reelshort/777", "reelshort/778"))

        totals = dd.sync(db_path=db, limit=3, fetcher=fake_fetch,
                         prober=probe_upto(66), delay=0)
        # Round-robin: goodshort #1, reelshort #1, goodshort #2 — not 3
        # from the first sitemap alone.
        self.assertEqual(totals["posts_written"], 3)
        conn = sqlite3.connect(db)
        slugs = [r[0] for r in conn.execute(
            "SELECT slug FROM posts ORDER BY slug")]
        self.assertEqual(slugs, ["after-divorce-my-three-brothers-spoil-me-rotten",
                                 "eight-years-no-longer-his",
                                 "reborn-to-freeze-them-all"])
        conn.close()

    def test_sync_with_no_drama_urls_writes_nothing(self):
        db = self._tmp_db()
        totals = dd.sync(db_path=db, limit=5,
                         fetcher=lambda url: (200, INDEX_XML.replace(
                             "sitemap-goodshort", "sitemap-empty")
                             .replace("sitemap-reelshort", "sitemap-empty2")),
                         prober=probe_ok, delay=0)
        self.assertEqual(totals["posts_written"], 0)

    def test_sync_resolves_api_platforms_via_episode_api(self):
        db = self._tmp_db()
        index = INDEX_XML.replace(
            "sitemap-reelshort.xml", "sitemap-dramawave.xml")
        wave_xml = GOODSHORT_XML.replace(
            "after-divorce-my-three-brothers-spoil-me-rotten",
            "the-heirs-captive").replace(
            "reborn-to-freeze-them-all",
            "revenge-begins-with-a-broken-engagement").replace(
            "her-vengeance", "home-run-with-my-sons-crush")
        pages = {
            "https://dramadog.app/sitemap.xml": (200, index),
            "https://dramadog.app/sitemap-goodshort.xml": (200, GOODSHORT_XML),
            "https://dramadog.app/sitemap-dramawave.xml": (200, wave_xml),
            "after-divorce": (200, DRAMA_HTML),
            "the-heirs-captive": (200, DRAMA_HTML_API),
            "/api/eps/22262": (200, api_eps_json(30)),
        }

        def fake_fetch(url):
            for key, value in pages.items():
                if key in url:
                    return value
            return (200, DRAMA_HTML_NO_LD)

        totals = dd.sync(db_path=db, limit=2, fetcher=fake_fetch,
                         prober=probe_all_ok, delay=0)
        # Round-robin: goodshort #1 (pattern path), dramawave #1 (API).
        self.assertEqual(totals["posts_written"], 2)
        self.assertEqual(totals["api_resolved"], 1)
        conn = sqlite3.connect(db)
        row = conn.execute(
            "SELECT COUNT(*) FROM releases WHERE post_canonical_key = ?",
            ("dramadog-the-heirs-captive",)).fetchone()
        self.assertEqual(row[0], 30)
        src = conn.execute(
            "SELECT final_url FROM sources WHERE source_url LIKE ?",
            ("%the-heirs-captive",)).fetchone()
        self.assertEqual(src[0], relay_url(API_EPS_URLS[0]))
        conn.close()

    def test_sync_skips_api_title_when_api_is_empty(self):
        db = self._tmp_db()
        index = INDEX_XML.replace(
            "sitemap-goodshort.xml", "sitemap-dramawave.xml").replace(
            "sitemap-reelshort.xml", "sitemap-empty.xml")
        wave_xml = GOODSHORT_XML.replace(
            "after-divorce-my-three-brothers-spoil-me-rotten",
            "the-heirs-captive").replace(
            "reborn-to-freeze-them-all",
            "revenge-begins-with-a-broken-engagement").replace(
            "her-vengeance", "home-run-with-my-sons-crush")
        pages = {
            "https://dramadog.app/sitemap.xml": (200, index),
            "https://dramadog.app/sitemap-dramawave.xml": (200, wave_xml),
            "the-heirs-captive": (200, DRAMA_HTML_API),
            "/api/eps/22262": (200, "[]"),
        }

        def fake_fetch(url):
            for key, value in pages.items():
                if key in url:
                    return value
            # Every other drama URL serves the same API-platform page.
            return (200, DRAMA_HTML_API)

        totals = dd.sync(db_path=db, limit=3, fetcher=fake_fetch,
                         prober=probe_all_ok, delay=0)
        self.assertEqual(totals["posts_written"], 0)
        self.assertEqual(totals["skipped"], 3)
        self.assertEqual(totals["api_resolved"], 0)


# Live 2026-12-09: GET /search?q=test → 200; each result is
# <a href="/drama/<slug>"> holding a poster <div> and an
# <h3 class="card-title">Title</h3>. 12 unique slugs on the live page;
# the fixture keeps 3 + 1 duplicate + non-drama links.
SEARCH_HTML = """<!DOCTYPE html><html><head>
<title>&#8220;test&#8221; &mdash; Search | DramaDog</title>
</head><body>
<nav><a href="/">Home</a><a href="/new">New</a><a href="/tropes">Tropes</a></nav>
<div class="results">
<a href="/drama/the-ten-million-dollar-test">
    <div class="poster"><img src="/c/32510.webp" alt="The Ten-Million-Dollar Test" loading="lazy" decoding="async" width="300" height="400" data-fallback></div>
    <h3 class="card-title">The Ten-Million-Dollar Test</h3>
  </a>
<a href="/drama/he-demanded-a-dna-test-while-i-was-pregnant-with-his-baby">
    <div class="poster"><img src="/c/33147.webp" alt="He Demanded a DNA Test While I Was Pregnant With His Baby" loading="lazy" decoding="async" width="300" height="400" data-fallback></div>
    <h3 class="card-title">He Demanded a DNA Test While I Was Pregnant With His Baby</h3>
  </a>
<a href="/drama/blind-love-test">
    <div class="poster"><img src="/c/99999.webp" alt="Blind Love Test" loading="lazy"></div>
    <h3 class="card-title">Blind Love Test</h3>
  </a>
<a href="/drama/blind-love-test">
    <div class="poster"><img src="/c/99999.webp" alt="Blind Love Test" loading="lazy"></div>
    <h3 class="card-title">Blind Love Test</h3>
  </a>
<a href="/platform/goodshort">GoodShort</a>
</div>
</body></html>"""


class TestSearchClient(unittest.TestCase):
    def test_parse_search_results_yields_slugs_titles_urls(self):
        results = dd.parse_search_results(SEARCH_HTML)
        self.assertEqual([r["slug"] for r in results], [
            "the-ten-million-dollar-test",
            "he-demanded-a-dna-test-while-i-was-pregnant-with-his-baby",
            "blind-love-test",
        ])
        self.assertEqual(results[0]["title"], "The Ten-Million-Dollar Test")
        self.assertEqual(
            results[1]["title"],
            "He Demanded a DNA Test While I Was Pregnant With His Baby")
        self.assertEqual(
            results[0]["url"],
            "https://dramadog.app/drama/the-ten-million-dollar-test")

    def test_parse_search_results_dedupes_and_ignores_non_drama_links(self):
        results = dd.parse_search_results(SEARCH_HTML)
        # The blind-love-test card appears twice; /platform/ is not a drama.
        self.assertEqual(len(results), 3)
        self.assertEqual(len({r["slug"] for r in results}), 3)

    def test_parse_search_results_title_falls_back_to_slug(self):
        html = ('<a href="/drama/no-title-card"></a>'
                '<a href="/drama/plain-text-card">Just Some Words</a>')
        results = dd.parse_search_results(html)
        self.assertEqual(results[0]["title"], "no-title-card")
        self.assertEqual(results[1]["title"], "Just Some Words")

    def test_parse_search_results_empty_html_is_empty(self):
        self.assertEqual(dd.parse_search_results(""), [])
        self.assertEqual(dd.parse_search_results("<html></html>"), [])

    def test_search_dramas_builds_encoded_url_and_limits(self):
        seen = []

        def fake_fetch(url):
            seen.append(url)
            return (200, SEARCH_HTML)

        results = dd.search_dramas("dna test", fetch=fake_fetch, limit=2)
        self.assertEqual(seen, ["https://dramadog.app/search?q=dna+test"])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["slug"], "the-ten-million-dollar-test")

    def test_search_dramas_default_limit_covers_live_page(self):
        # Live 2026-12-09: 12 unique slugs for q=test; the default
        # limit of 10 covers the top ~10 the report promises.
        results = dd.search_dramas(
            "test", fetch=lambda url: (200, SEARCH_HTML))
        self.assertEqual(len(results), 3)

    def test_search_dramas_fails_closed(self):
        for fetch in (lambda url: (404, ""),
                      lambda url: (200, ""),
                      lambda url: (403, "blocked")):
            self.assertEqual(dd.search_dramas("test", fetch=fetch), [])
        self.assertEqual(dd.search_dramas("   "), [])
        self.assertEqual(dd.search_dramas(""), [])


SUGGEST_JSON = json.dumps([
    {"t": "My Prison Girlfriend", "s": "my-prison-girlfriend",
     "c": "/c/10001.webp", "e": 7},
    {"t": "Prison Love Story", "s": "prison-love-story",
     "c": "/c/10002.webp", "e": 12},
    {"t": "Behind Bars", "s": "behind-bars", "c": None, "e": 30},
])

# Netcap 2026-12-09: /api/eps/21726 → 2 host groups (v.73920583.xyz +
# v.dramadog.app); /api/eps/33475 → 1 group (video-v1.mydramawave.com).
# URL ids below are synthetic placeholders, not live manifest URLs.
EPS_TWO_HOST_JSON = json.dumps([
    {"host": "v.73920583.xyz",
     "urls": ["https://v.73920583.xyz/pk/21726/e001/playlist.m3u8",
              "https://v.73920583.xyz/pk/21726/e002/playlist.m3u8"]},
    {"host": "v.dramadog.app",
     "urls": ["https://v.dramadog.app/hls/blinkdrama/21726/ep1.m3u8",
              "https://v.dramadog.app/hls/blinkdrama/21726/ep2.m3u8"]},
])
EPS_ONE_HOST_JSON = json.dumps([
    {"host": "video-v1.mydramawave.com",
     "urls": ["https://video-v1.mydramawave.com/vt/aaaaaaaa-1111-1111-1111-111111111111/"
              "h264-bbbbbbbb-2222-2222-2222-222222222222.m3u8"]},
])

GEO_JSON = json.dumps({"tg": 1, "bot": "dramadog_app_bot", "low": 1})


class TestDramadogApis(unittest.TestCase):
    def test_parse_suggest_results_maps_t_s_c_e(self):
        results = dd.parse_suggest_results(SUGGEST_JSON)
        self.assertEqual([r["slug"] for r in results], [
            "my-prison-girlfriend", "prison-love-story", "behind-bars"])
        self.assertEqual(results[0]["title"], "My Prison Girlfriend")
        self.assertEqual(results[0]["episodes"], 7)
        self.assertEqual(results[0]["cover"], "/c/10001.webp")
        self.assertEqual(results[0]["url"],
                         "https://dramadog.app/drama/my-prison-girlfriend")
        self.assertIsNone(results[2]["cover"])

    def test_parse_suggest_results_accepts_a_wrapper_object(self):
        wrapped = json.dumps({"results": json.loads(SUGGEST_JSON)})
        self.assertEqual(len(dd.parse_suggest_results(wrapped)), 3)

    def test_parse_suggest_results_skips_slugless_and_bad_items(self):
        body = json.dumps([
            {"t": "No Slug", "e": 5},
            {"t": "Good One", "s": "good-one", "e": 2},
            "not a dict",
            {"t": "Bad Episodes", "s": "bad-episodes", "e": "n/a"},
        ])
        results = dd.parse_suggest_results(body)
        self.assertEqual([r["slug"] for r in results],
                         ["good-one", "bad-episodes"])
        self.assertIsNone(results[1]["episodes"])

    def test_parse_suggest_results_fails_closed(self):
        for body in ("", "not json", "[]", "{}", "null",
                     json.dumps({"results": "not a list"})):
            self.assertEqual(dd.parse_suggest_results(body), [], body)

    def test_suggest_dramas_builds_encoded_url_and_limits(self):
        seen = []

        def fake_fetch(url):
            seen.append(url)
            return (200, SUGGEST_JSON)

        results = dd.suggest_dramas("prison break", fetch=fake_fetch, limit=2)
        self.assertEqual(seen,
                         ["https://dramadog.app/api/suggest?q=prison+break"])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["slug"], "my-prison-girlfriend")

    def test_suggest_dramas_fails_closed(self):
        for fetch in (lambda url: (404, ""),
                      lambda url: (200, ""),
                      lambda url: (403, "blocked")):
            self.assertEqual(dd.suggest_dramas("prison", fetch=fetch), [])
        self.assertEqual(dd.suggest_dramas("   "), [])
        self.assertEqual(dd.suggest_dramas(""), [])

    def test_fetch_episode_groups_keeps_two_host_groups(self):
        groups = dd.fetch_episode_groups(
            "https://dramadog.app", "21726",
            fetch=lambda url: (200, EPS_TWO_HOST_JSON))
        self.assertEqual([g["host"] for g in groups],
                         ["v.73920583.xyz", "v.dramadog.app"])
        self.assertEqual(len(groups[0]["urls"]), 2)
        self.assertEqual(len(groups[1]["urls"]), 2)

    def test_fetch_episode_groups_keeps_one_host_group(self):
        groups = dd.fetch_episode_groups(
            "https://dramadog.app", "33475",
            fetch=lambda url: (200, EPS_ONE_HOST_JSON))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["host"], "video-v1.mydramawave.com")
        self.assertEqual(len(groups[0]["urls"]), 1)

    def test_fetch_episode_groups_fails_closed(self):
        for fetch in (lambda url: (404, ""),
                      lambda url: (200, "not json"),
                      lambda url: (200, "[]"),
                      lambda url: (200, json.dumps([{"host": "x"}]))):
            self.assertEqual(
                dd.fetch_episode_groups("https://dramadog.app", "21726",
                                        fetch=fetch), [])
        self.assertEqual(
            dd.fetch_episode_groups("https://dramadog.app", ""), [])

    def test_fetch_geo_returns_flags(self):
        self.assertEqual(
            dd.fetch_geo(fetch=lambda url: (200, GEO_JSON)),
            {"tg": 1, "bot": "dramadog_app_bot", "low": 1})

    def test_fetch_geo_fails_closed(self):
        for fetch in (lambda url: (404, ""),
                      lambda url: (200, "not json"),
                      lambda url: (200, "[1, 2]")):
            self.assertEqual(dd.fetch_geo(fetch=fetch), {})

    def test_post_telemetry_sends_uid_and_events_as_json(self):
        seen = {}

        def fake_post(url, payload):
            seen["url"] = url
            seen["payload"] = payload
            return (200, "ok")

        events = [{"type": "pageview", "path": "/drama/my-prison-girlfriend"},
                  {"type": "img", "src": "/c/10001.webp", "ms": 120}]
        result = dd.post_telemetry(events, "synthetic-test-uid-0001",
                                   post=fake_post)
        self.assertEqual(seen["url"], "https://dramadog.app/api/e")
        self.assertEqual(seen["payload"]["uid"], "synthetic-test-uid-0001")
        self.assertEqual(seen["payload"]["events"], events)
        self.assertEqual(result, {"status": 200, "body": "ok"})

    def test_post_telemetry_sends_nothing_without_uid_or_events(self):
        called = []

        def fake_post(url, payload):
            called.append(url)
            return (200, "ok")

        self.assertEqual(
            dd.post_telemetry([{"type": "pageview"}], "", post=fake_post),
            {"status": 0, "body": ""})
        self.assertEqual(
            dd.post_telemetry([], "synthetic-test-uid-0001", post=fake_post),
            {"status": 0, "body": ""})
        self.assertEqual(called, [])

if __name__ == "__main__":
    unittest.main()
