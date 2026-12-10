#!/usr/bin/env python3
"""
test_mp4moviez_live_import.py — offline unit tests for the NEW live mp4moviez
harvester (import_mp4moviez_live.py).

No test touches the network: the socket is replaced with a raiser for the
whole module, and http_get is monkeypatched per test. Fixtures follow the
shapes measured live from Frankfurt on 2026-12-09:

* robots.txt on mp4moviez.si names the sitemap index; the index names two
  sub-sitemaps on mp4moviez.locker (30,000 + 2,966 locs). Detail posts are
  `/c<digits>/<slug>.html`; listing pages (`/352/latest-...`) are dropped.
  Slugs carry punctuation and non-ASCII (`:`, full-width `＋`, accented and
  small-caps letters) and must still queue — the Phase C fix widens the
  detail filter from `[A-Za-z0-9._()-]` to any non-`/` slug.
* A detail post page is nearly empty (7.6 kB, category links only) and links
  its `-hd-<id>.html` variant; the variant page carries one `dl.php` anchor
  per quality (240/360/480/720, single-quoted hrefs) with the filename and
  `[71 Mb]` size in the anchor text.
* The 1080p route (links4mad) is DNS-dead — no 1080p source is ever stored.
* `dl.php` is the site's own redirect endpoint: stored unfollowed, resolved
  at play time; `final_url` stays NULL.
"""

from __future__ import annotations

import contextlib
import io
import json
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_mp4moviez_live as mm  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *args, **kwargs):
        raise AssertionError("offline suite attempted a live connection")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]


@contextlib.contextmanager
def silenced():
    buf = io.StringIO()
    with contextlib.ExitStack() as stack:
        for stream in ("stdout", "stderr"):
            stack.enter_context(mock.patch.object(sys, stream, buf))
        yield buf


ROBOTS = "User-agent: *\nSitemap: https://mp4moviez.si/sitemap.xml\n"
INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://www.mp4moviez.locker/sitemap-movies-1.xml</loc></sitemap>
  <sitemap><loc>https://www.mp4moviez.locker/sitemap-movies-2.xml</loc></sitemap>
</sitemapindex>"""
SUB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://www.mp4moviez.locker/c60944/marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series.html</loc><lastmod>2026-12-08T10:00:00+00:00</lastmod></url>
  <url><loc>https://www.mp4moviez.locker/c60943/angel-and-the-badman-(2026)-english-movie.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/c60944/marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/352/latest-hollywood-hindi-dubbed-tv-series-(2026).html</loc></url>
  <url><loc>https://www.mp4moviez.locker/</loc></url>
</urlset>"""

POST_URL = ("https://www.mp4moviez.locker/c60944/marshals-(2026)-season-2-"
            "(episode-2)-hindi-dubbed-tv-series.html")
HD_URL = ("https://www.mp4moviez.locker/marshals-(2026)-season-2-(episode-2)-"
          "hindi-dubbed-tv-series-hd-60944.html")
POST_HTML = (
    "<html><head><title>Marshals (2026) Season 2 (Episode 2) Hindi Dubbed "
    "TV Series Free Download Mp4Moviez</title></head><body>"
    '<a href="/352/latest-hollywood-hindi-dubbed-tv-series-(2026).html">Latest</a>'
    '<a href="/marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series-hd-60944.html">HD</a>'
    "</body></html>"
)
HD_HTML = (
    "<html><head><title>Free Download Marshals (2026) Season 2 (Episode 2) "
    "Hindi Dubbed TV Series HD Mp4Moviez</title></head><body>"
    "<a rel='nofollow' href='dl.php?id=60944&q=240&title=Marshals-(2026)-Season-2-(Episode-2)-Hindi-Dubbed-TV-Series'>"
    "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HDRip Low Quality.mp4</a> [71 Mb]"
    "<a rel='nofollow' href='dl.php?id=60944&q=360&title=Marshals-(2026)-Season-2-(Episode-2)-Hindi-Dubbed-TV-Series'>"
    "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HDRip HD.mp4</a> [107 Mb]"
    "<a rel='nofollow' href='dl.php?id=60944&q=480&title=Marshals-(2026)-Season-2-(Episode-2)-Hindi-Dubbed-TV-Series'>"
    "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HDRip Full HD 480p.mp4</a> [127 Mb]"
    "<a rel='nofollow' href='dl.php?id=60944&q=720&title=Marshals-(2026)-Season-2-(Episode-2)-Hindi-Dubbed-TV-Series'>"
    "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HDRip Full PC HD 720p.mp4</a> [230 Mb]"
    "</body></html>"
)
EMPTY_POST_HTML = (
    "<html><head><title>Angel and the Badman (2026) English Movie "
    "Free Download Mp4Moviez</title></head><body>"
    '<a href="/352/latest-hollywood-hindi-dubbed-tv-series-(2026).html">Latest</a>'
    '<a href="/c/contact-us.htm">Contact</a>'
    "</body></html>"
)
HD_NO_LINKS = "<html><head><title>Empty HD</title></head><body>no links</body></html>"

MOVIE_URL = ("https://www.mp4moviez.locker/c60943/angel-and-the-badman-"
             "(2026)-english-movie.html")


def fake_http(mapping):
    """http_get stub: mapping URL -> (status, final, body, headers)."""
    def _get(url, timeout=60, retries=2, follow_redirects=True, referer=None):
        if url in mapping:
            status, final, body = mapping[url]
            return status, final, body, {}
        return 404, url, "", {}
    return _get


class SitemapTests(unittest.TestCase):
    def test_quote_url_encodes_non_ascii_and_leaves_ascii_alone(self):
        # Phase C dry run (2026-12-10): 67 of 100 newly-queued posts failed
        # as transport errors because their slugs carry non-ASCII and
        # urllib encodes Request URLs as ASCII. Quoting must fix the fetch
        # without touching an already-valid URL.
        self.assertEqual(mm._quote_url(POST_URL), POST_URL)
        self.assertEqual(
            mm._quote_url("https://www.mp4moviez.locker/dl.php?id=60944&q=720&title=Marshals-(2026)-Season-2"),
            "https://www.mp4moviez.locker/dl.php?id=60944&q=720&title=Marshals-(2026)-Season-2")
        quoted = mm._quote_url(
            "https://www.mp4moviez.locker/c60918/(18＋)-lipas-oras-(2026)-philippines-tbonx-movie.html")
        self.assertTrue(all(ord(ch) < 128 for ch in quoted))
        self.assertIn("%EF%BC%8B", quoted)
        self.assertEqual(
            mm._quote_url("https://www.mp4moviez.locker/c17173/la-Última-cena-(2021)-hindi-(voice-over)-dubbed-camrip.html"),
            "https://www.mp4moviez.locker/c17173/la-%C3%9Altima-cena-(2021)-hindi-(voice-over)-dubbed-camrip.html")
        req = mm._request(
            "https://www.mp4moviez.locker/c60918/(18＋)-lipas-oras-(2026)-philippines-tbonx-movie.html",
            referer="https://www.mp4moviez.locker/c60918/(18＋)-lipas-oras-(2026)-philippines-tbonx-movie.html")
        self.assertTrue(all(ord(ch) < 128 for ch in req.full_url))
        self.assertTrue(all(ord(ch) < 128 for ch in req.get_header("Referer")))

    def test_parse_sitemap_keeps_only_detail_posts_and_dedupes(self):
        rows = mm.parse_sitemap(SUB_XML)
        self.assertEqual([loc for loc, _ in rows], [
            "https://www.mp4moviez.locker/c60944/marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series.html",
            "https://www.mp4moviez.locker/c60943/angel-and-the-badman-(2026)-english-movie.html",
        ])
        self.assertEqual(rows[0][1], "2026-12-08T10:00:00+00:00")
        self.assertIsNone(rows[1][1])

    def test_parse_sitemap_keeps_punctuated_and_non_ascii_slugs(self):
        # Phase C dry run (2026-12-10): the live sitemap carries 2,183 /c posts
        # whose slugs the old [A-Za-z0-9._()-] charset rejected — colons,
        # full-width +, accented and small-caps letters. They are real posts
        # (2,036 of them new to the catalog) and must queue.
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://www.mp4moviez.locker/c60806/marvels-the-punisher:-one-last-kill-(2026)-seaon-1-(episode-13)-hindi-dubbed-series.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/c60918/(18＋)-lipas-oras-(2026)-philippines-tbonx-movie.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/c60789/unicorn-academy:-secrets-revealed-(2026)-season-1-hindi-dubbed-complete-series.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series-hd-60944.html</loc></url>
  <url><loc>https://www.mp4moviez.locker/88/hot-web-series.html&amp;p=16</loc></url>
</urlset>"""
        rows = mm.parse_sitemap(xml)
        self.assertEqual([loc for loc, _ in rows], [
            "https://www.mp4moviez.locker/c60806/marvels-the-punisher:-one-last-kill-(2026)-seaon-1-(episode-13)-hindi-dubbed-series.html",
            "https://www.mp4moviez.locker/c60918/(18＋)-lipas-oras-(2026)-philippines-tbonx-movie.html",
            "https://www.mp4moviez.locker/c60789/unicorn-academy:-secrets-revealed-(2026)-season-1-hindi-dubbed-complete-series.html",
        ])

    def test_slug_from(self):
        self.assertEqual(
            mm.slug_from(POST_URL),
            "marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series")
        self.assertEqual(mm.slug_from("https://www.mp4moviez.locker/352/latest-x.html"), "")
        self.assertEqual(mm.slug_from(""), "")
        self.assertEqual(
            mm.slug_from("https://www.mp4moviez.locker/c60806/marvels-the-punisher:-one-last-kill-(2026)-seaon-1-(episode-13)-hindi-dubbed-series.html"),
            "marvels-the-punisher:-one-last-kill-(2026)-seaon-1-(episode-13)-hindi-dubbed-series")

    def test_clean_page_title(self):
        self.assertEqual(
            mm.clean_page_title("Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series Free Download Mp4Moviez"),
            "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series")
        self.assertEqual(
            mm.clean_page_title("Free Download Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HD Mp4Moviez"),
            "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series HD")


class DlLinkTests(unittest.TestCase):
    def test_dl_links_four_qualities_with_sizes(self):
        links = mm.dl_links(HD_HTML)
        self.assertEqual([l["quality"] for l in links],
                         ["240p", "360p", "480p", "720p"])
        self.assertEqual([l["dl_id"] for l in links], ["60944"] * 4)
        self.assertEqual([l["size_bytes"] for l in links],
                         [71 * 1024 ** 2, 107 * 1024 ** 2,
                          127 * 1024 ** 2, 230 * 1024 ** 2])
        self.assertNotIn("1080p", [l["quality"] for l in links])

    def test_dl_links_empty_page(self):
        self.assertEqual(mm.dl_links(HD_NO_LINKS), [])
        self.assertEqual(mm.dl_links(""), [])


class BuildRecordTests(unittest.TestCase):
    def test_series_record_four_releases_unfollowed_dl(self):
        record = mm.build_record(POST_URL, POST_HTML, HD_HTML, HD_URL)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["canonical_key"],
                         "marshals-(2026)-season-2-(episode-2)-hindi-dubbed-tv-series")
        self.assertEqual(record["title"], "Marshals")
        self.assertEqual(record["year"], 2026)
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(len(record["releases"]), 4)
        for rel in record["releases"]:
            self.assertEqual(rel["season_number"], 2)
            self.assertEqual(rel["episode_number"], 2)
            self.assertEqual(rel["bridge_url"], HD_URL)
            self.assertEqual(len(rel["sources"]), 1)
            src = rel["sources"][0]
            self.assertTrue(src["source_url"].startswith(
                "https://www.mp4moviez.locker/dl.php?id=60944&q="))
            self.assertIsNone(src["final_url"])
            self.assertEqual(src["status"], "unverified")
            self.assertEqual(src["service"], "mp4moviez-dl")
        self.assertEqual(record["releases"][0]["label"], "Marshals S02E02 [240p]")
        self.assertIn("1080p route dead", record["raw_meta"]["link_source"])

    def test_movie_record(self):
        movie_hd = HD_HTML.replace("60944", "60943").replace(
            "Marshals (2026) Season 2 (Episode 2) Hindi Dubbed TV Series",
            "Angel and the Badman (2026) English Movie")
        record = mm.build_record(MOVIE_URL, EMPTY_POST_HTML.replace(
            "Angel and the Badman (2026) English Movie Free Download Mp4Moviez",
            "Angel and the Badman (2026) English Movie Free Download Mp4Moviez"),
            movie_hd, HD_URL.replace("60944", "60943"))
        assert record is not None
        self.assertEqual(record["media_type"], "movie")
        self.assertIsNone(record["releases"][0]["season_number"])

    def test_adult_title_flagged(self):
        record = mm.build_record(POST_URL, POST_HTML.replace(
            "Marshals (2026)", "XXX Marshals (2026)"), HD_HTML, HD_URL)
        assert record is not None
        self.assertEqual(record["is_18_plus"], 1)

    def test_full_width_18_plus_title_flagged(self):
        # Phase C merge blocker (2026-12-10): 1,280 of the 2,183
        # newly-queued posts carry the site's (18＋) marker with a
        # FULL-WIDTH plus (U+FF0B), which the old ADULT_RE missed (77 of
        # 2,183 flagged). The full-width marker must flag exactly like
        # ASCII (18+).
        record = mm.build_record(POST_URL, POST_HTML.replace(
            "Marshals (2026)", "(18＋) Marshals (2026)"), HD_HTML, HD_URL)
        assert record is not None
        self.assertEqual(record["is_18_plus"], 1)
        record_ascii = mm.build_record(POST_URL, POST_HTML.replace(
            "Marshals (2026)", "(18+) Marshals (2026)"), HD_HTML, HD_URL)
        assert record_ascii is not None
        self.assertEqual(record_ascii["is_18_plus"], 1)

    def test_no_title_returns_none(self):
        self.assertIsNone(mm.build_record(POST_URL, "<html></html>", HD_HTML, HD_URL))


class FetchRecordTests(unittest.TestCase):
    def test_fetch_record_post_then_hd(self):
        mapping = {
            POST_URL: (200, POST_URL, POST_HTML),
            HD_URL: (200, HD_URL, HD_HTML),
        }
        with mock.patch.object(mm, "http_get", fake_http(mapping)):
            record, failure = mm.fetch_record(POST_URL, mm.slug_from(POST_URL))
        self.assertIsNone(failure)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(len(record["releases"]), 4)

    def test_fetch_record_emptied_page_is_no_links(self):
        mapping = {MOVIE_URL: (200, MOVIE_URL, EMPTY_POST_HTML)}
        with mock.patch.object(mm, "http_get", fake_http(mapping)):
            record, failure = mm.fetch_record(MOVIE_URL, mm.slug_from(MOVIE_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "no-links")

    def test_fetch_record_hd_without_links(self):
        mapping = {
            POST_URL: (200, POST_URL, POST_HTML),
            HD_URL: (200, HD_URL, HD_NO_LINKS),
        }
        with mock.patch.object(mm, "http_get", fake_http(mapping)):
            record, failure = mm.fetch_record(POST_URL, mm.slug_from(POST_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "no-links")

    def test_fetch_record_404_parks(self):
        mapping = {POST_URL: (404, POST_URL, "")}
        with mock.patch.object(mm, "http_get", fake_http(mapping)):
            record, failure = mm.fetch_record(POST_URL, mm.slug_from(POST_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "http-404")

    def test_fetch_record_429_rate_limits(self):
        mapping = {POST_URL: (429, POST_URL, "")}
        with mock.patch.object(mm, "http_get", fake_http(mapping)):
            record, failure = mm.fetch_record(POST_URL, mm.slug_from(POST_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "rate-limited")


class SyncCrawlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "mp4moviez_live.db"

    def test_sync_queues_detail_posts_from_both_sub_sitemaps(self):
        mapping = {
            mm.ROBOTS_URL: (200, mm.ROBOTS_URL, ROBOTS),
            mm.SITEMAP_URL: (200, mm.SITEMAP_URL, INDEX_XML),
            "https://www.mp4moviez.locker/sitemap-movies-1.xml": (200, "", SUB_XML),
            "https://www.mp4moviez.locker/sitemap-movies-2.xml": (200, "", SUB_XML),
        }
        with mock.patch.object(mm, "http_get", fake_http(mapping)), silenced():
            count = mm.sync_catalog(db_path=self.db)
        self.assertEqual(count, 2)
        conn = sqlite3.connect(self.db)
        rows = conn.execute("SELECT loc, scraped FROM sitemap_cache ORDER BY loc").fetchall()
        conn.close()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r[1] == 0 for r in rows))

    def test_crawl_writes_posts_releases_sources(self):
        mapping = {
            mm.ROBOTS_URL: (200, mm.ROBOTS_URL, ROBOTS),
            mm.SITEMAP_URL: (200, mm.SITEMAP_URL, INDEX_XML),
            "https://www.mp4moviez.locker/sitemap-movies-1.xml": (200, "", SUB_XML),
            "https://www.mp4moviez.locker/sitemap-movies-2.xml": (200, "", SUB_XML),
            POST_URL: (200, POST_URL, POST_HTML),
            HD_URL: (200, HD_URL, HD_HTML),
            MOVIE_URL: (200, MOVIE_URL, EMPTY_POST_HTML),
        }
        with mock.patch.object(mm, "http_get", fake_http(mapping)), silenced():
            self.assertEqual(mm.sync_catalog(db_path=self.db), 2)
            totals = mm.crawl_pending(db_path=self.db, workers=1, delay=0, verbose=False)
        self.assertEqual(totals["posts"], 1)
        self.assertEqual(totals["releases"], 4)
        self.assertEqual(totals["sources"], 4)
        self.assertEqual(totals["failed_rows"], 1)
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        post = conn.execute("SELECT * FROM posts").fetchone()
        self.assertEqual(post["clean_title"], "Marshals")
        self.assertEqual(post["media_type"], "series")
        srcs = conn.execute("SELECT source_url, final_url, status FROM sources").fetchall()
        self.assertEqual(len(srcs), 4)
        self.assertTrue(all(s["final_url"] is None or "dl.php" in s["final_url"] for s in srcs))
        self.assertTrue(all(s["status"] == "unverified" for s in srcs))
        self.assertTrue(all("dl.php?id=60944" in s["source_url"] for s in srcs))
        dead = conn.execute(
            "SELECT scraped FROM sitemap_cache WHERE loc = ?", (MOVIE_URL,)).fetchone()
        self.assertEqual(dead[0], 2)  # retryable, not parked: page may gain links
        conn.close()

    def test_export_staging_replaces_releases_on_reexport(self):
        record = mm.build_record(POST_URL, POST_HTML, HD_HTML, HD_URL)
        assert record is not None
        mm.export_staging(self.db, [record])
        smaller = dict(record)
        smaller["releases"] = record["releases"][:1]
        mm.export_staging(self.db, [smaller])
        conn = sqlite3.connect(self.db)
        n_rel = conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0]
        n_src = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        conn.close()
        self.assertEqual((n_rel, n_src), (1, 1))

    def test_stats(self):
        record = mm.build_record(POST_URL, POST_HTML, HD_HTML, HD_URL)
        assert record is not None
        mm.export_staging(self.db, [record])
        st = mm.stats(self.db)
        self.assertEqual((st["posts"], st["releases"], st["sources"]), (1, 4, 4))
        self.assertEqual(st["series"], 1)
        self.assertEqual(st["movies"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
