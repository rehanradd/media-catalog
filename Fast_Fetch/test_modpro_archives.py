#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the ModPro/LeechPro archives bridge resolver
(get-everything §2B items 1–2, 2026-12-09):
``fast_fetch.extract_modpro_archives_urls``,
``fast_fetch.extract_archives_outbound_links`` and
``fast_fetch.unwrap_modpro_archives``.

Live shape the fixtures reproduce (Mumbai VM curl, 2026-12-09):
a MoviesMod post carries one ``links.modpro.blog/archives/<id>``
link per quality (4 on the "How to Rob a Bank" post) and a
TopMovies/MoviesLeech post carries ``leechpro.blog/archives/<id>``
links (3 on the "Vakeel Saab" post). The archives page is a plain
WordPress page whose content anchors are the next hop: on a fresh
post 3 ``en.thenaukriadda.in/?sid=<double-base64>`` links (2 server
links titled "Fast Google Drive Links ..." + 1 report-broken link);
on older posts 1 ``urlflix.xyz/gets/<code>`` + 1
``gdrivepro.xyz/r.php?id=<base64>`` + thenaukriadda links. The page
also carries internal links (its own archives URL, wp-json, feeds)
and ad-network script URLs (pubonrace, adsboosters) that are NOT
anchors and must be skipped.

Token values below are fake but shaped like the live ones (short
base64-ish strings); the tests prove parsing, never the live tokens.
No network, no production DB: the unwrap tests drive the real
``unwrap_modpro_archives`` with a canned ``_fetch`` seam.
"""

import os
import sys
import unittest

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_fetch  # noqa: E402

POST_URL = ("https://moviesmod.free/download-how-to-rob-a-bank-2026-"
            "english-hindi-480p-720p-1080p/")
ARCHIVES_URL = "https://links.modpro.blog/archives/161521"
LEECHPRO_URL = "https://leechpro.blog/archives/7994"

_SID_A = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZn"
_SID_B = "aG9sYWRlZmdoaWprbG1ub3BxcnN0dXZ3eHl6MTIzNDU2"
_SID_C = "MTIzNDU2Nzg5MGFiY2RlZmdoaWprbG1ub3BxcnN0dXY"


def _post_page():
    return (
        "<html><head><title>Download How to Rob a Bank (2026)</title></head>"
        "<body><div class=\"entry-content\">"
        "<p>480p [410MB] <a href=\"https://links.modpro.blog/archives/161521\">"
        "Download 480p</a></p>"
        "<p>720p [1.1GB] <a href=\"https://links.modpro.blog/archives/161522\">"
        "Download 720p</a></p>"
        "<p>1080p [2.6GB] <a href=\"https://links.modpro.blog/archives/161523\">"
        "Download 1080p</a></p>"
        "<p>Also on our sister site: "
        "<a href=\"https://leechpro.blog/archives/7994\">LeechPro 720p</a></p>"
        "<p>More lists: <a href=\"https://mmodlist.org/?type=bollywood\">"
        "Bollywood list</a> <a href=\"https://modlist.in/?type=telegram\">"
        "Telegram list</a></p>"
        "<a href=\"https://links.modpro.blog/archives/161521\">dup 480p</a>"
        "</div></body></html>")


def _archives_page_fresh():
    return (
        "<html><head><title>Archives 161521</title></head><body>"
        "<div class=\"entry-content\">"
        "<a class=\"btn-gdrive\" title=\"\u2714 Fast Google Drive Links "
        "(No Login Required)\" "
        f"href=\"https://en.thenaukriadda.in/?sid={_SID_A}\">Server 1</a>"
        "<a class=\"btn-server-2\" title=\"\u2714 Fast Google Drive Links "
        "(No Need to Login)\" "
        f"href=\"https://en.thenaukriadda.in/?sid={_SID_B}\">Server 2</a>"
        "<p>Please report broken links: "
        f"<a rel=\"noreferrer noopener external\" href=\"https://en.thenaukriadda.in/?sid={_SID_C}\">"
        "Report</a></p>"
        "<a href=\"https://links.modpro.blog/archives/161521\">self</a>"
        "<a href=\"https://links.modpro.blog/wp-json/\">api</a>"
        "<a href=\"https://links.modpro.blog/feed\">feed</a>"
        "<script src=\"https://pubonrace.com/e/base36/2plie0buxhrpu07q7zuklsfnh4ghsad8cl74b71h0oba9m5amqnquzpg8574c7beggyzvg05lm8p2m3c612u7weddj\"></script>"
        "<script src=\"https://sads.adsboosters.xyz/d67555574256929b8a1d998467f29898.js\"></script>"
        "</div></body></html>")


def _archives_page_old():
    return (
        "<html><head><title>Archives 3700</title></head><body>"
        "<div class=\"entry-content\">"
        "<a class=\"btn-gdrive\" title=\"\u2714 Fast Google Drive Links\" "
        f"href=\"https://en.thenaukriadda.in/?sid={_SID_A}\">Server 1</a>"
        "<a href=\"https://urlflix.xyz/gets/zqweSJy5hM\">URLFlix</a>"
        "<a href=\"https://gdrivepro.xyz/r.php?id=TTJvRHQwQU9CU0xwYzNqTGExS0I2RlV1UHJTZERrRmpUQmFIcWM5ZElGR0lxTldTUWJPT3FJdVZkdHJ6MzU0MQ==\">"
        "GDrivePro</a>"
        "<a href=\"https://links.modpro.blog/archives/3700\">self</a>"
        "</div></body></html>")


def _archives_page_empty():
    return ("<html><head><title>Archives 9999</title></head><body>"
            "<div class=\"entry-content\">"
            "<a href=\"https://links.modpro.blog/archives/9999\">self</a>"
            "<a href=\"https://links.modpro.blog/wp-json/\">api</a>"
            "</div></body></html>")


def _fake_fetch(mapping):
    def _fetch(url, **kw):
        code, html = mapping.get(url, (404, ""))
        return code, url, html
    return _fetch


class ExtractArchivesUrlsTests(unittest.TestCase):
    def test_post_page_yields_both_hosts_deduped(self):
        urls = fast_fetch.extract_modpro_archives_urls(_post_page())
        self.assertEqual(urls, [
            "https://links.modpro.blog/archives/161521",
            "https://links.modpro.blog/archives/161522",
            "https://links.modpro.blog/archives/161523",
            "https://leechpro.blog/archives/7994",
        ])

    def test_hub_and_internal_links_ignored(self):
        html = ("<a href=\"https://mmodlist.org/?type=bollywood\">x</a>"
                "<a href=\"https://modlist.in/?type=telegram\">y</a>")
        self.assertEqual(fast_fetch.extract_modpro_archives_urls(html), [])

    def test_empty_html(self):
        self.assertEqual(fast_fetch.extract_modpro_archives_urls(""), [])
        self.assertEqual(fast_fetch.extract_modpro_archives_urls(None), [])


class ExtractOutboundLinksTests(unittest.TestCase):
    def test_fresh_page_three_thenaukriadda_with_titles(self):
        links = fast_fetch.extract_archives_outbound_links(
            _archives_page_fresh())
        self.assertEqual(len(links), 3)
        self.assertTrue(all(l["service"] == "thenaukriadda" for l in links))
        self.assertIn("Fast Google Drive Links (No Login Required)",
                      links[0]["title"])
        self.assertIn("Fast Google Drive Links (No Need to Login)",
                      links[1]["title"])
        self.assertEqual(links[2]["title"], "Report")
        self.assertTrue(all(l["url"].startswith(
            "https://en.thenaukriadda.in/?sid=") for l in links))

    def test_old_page_mixed_next_hops(self):
        links = fast_fetch.extract_archives_outbound_links(
            _archives_page_old())
        self.assertEqual([l["service"] for l in links],
                         ["thenaukriadda", "urlflix", "gdrivepro"])
        self.assertEqual(links[1]["url"],
                         "https://urlflix.xyz/gets/zqweSJy5hM")
        self.assertTrue(links[2]["url"].startswith(
            "https://gdrivepro.xyz/r.php?id="))

    def test_internal_and_ad_script_urls_skipped(self):
        links = fast_fetch.extract_archives_outbound_links(
            _archives_page_fresh())
        hosts = {l["url"] for l in links}
        self.assertFalse(any("modpro.blog" in u for u in hosts))
        self.assertFalse(any("pubonrace" in u or "adsboosters" in u
                             for u in hosts))

    def test_empty_page(self):
        self.assertEqual(fast_fetch.extract_archives_outbound_links(
            _archives_page_empty()), [])
        self.assertEqual(fast_fetch.extract_archives_outbound_links(""), [])


class UnwrapModproArchivesTests(unittest.TestCase):
    def test_unwrap_old_page_returns_next_hops(self):
        fetch = _fake_fetch({ARCHIVES_URL: (200, _archives_page_old())})
        out = fast_fetch.unwrap_modpro_archives(ARCHIVES_URL, _fetch=fetch)
        self.assertEqual(len(out), 3)
        self.assertEqual([r["service"] for r in out],
                         ["thenaukriadda", "urlflix", "gdrivepro"])
        self.assertTrue(all(r["source_url"] == ARCHIVES_URL for r in out))
        self.assertEqual(out[1]["final_url"],
                         "https://urlflix.xyz/gets/zqweSJy5hM")
        self.assertEqual(out[1]["resource_id"], "zqweSJy5hM")
        self.assertEqual(out[0]["resource_id"], _SID_A[:12])
        self.assertTrue(all(r["is_temporary"] == 0 for r in out))

    def test_unwrap_fresh_page_resource_ids(self):
        fetch = _fake_fetch({ARCHIVES_URL: (200, _archives_page_fresh())})
        out = fast_fetch.unwrap_modpro_archives(ARCHIVES_URL, _fetch=fetch)
        self.assertEqual(len(out), 3)
        self.assertEqual([r["resource_id"] for r in out],
                         [_SID_A[:12], _SID_B[:12], _SID_C[:12]])

    def test_non_200_returns_bridge_row(self):
        fetch = _fake_fetch({ARCHIVES_URL: (404, "")})
        out = fast_fetch.unwrap_modpro_archives(ARCHIVES_URL, _fetch=fetch)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "modpro")
        self.assertEqual(out[0]["final_url"], ARCHIVES_URL)
        self.assertEqual(out[0]["resource_id"], "161521")

    def test_fetch_exception_returns_bridge_row(self):
        def _boom(url, **kw):
            raise ConnectionError("down")
        out = fast_fetch.unwrap_modpro_archives(ARCHIVES_URL, _fetch=_boom)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "modpro")

    def test_no_next_hop_returns_bridge_row(self):
        fetch = _fake_fetch({ARCHIVES_URL: (200, _archives_page_empty())})
        out = fast_fetch.unwrap_modpro_archives(ARCHIVES_URL, _fetch=fetch)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "modpro")
        self.assertEqual(out[0]["final_url"], ARCHIVES_URL)

    def test_leechpro_archives_same_shape(self):
        fetch = _fake_fetch({LEECHPRO_URL: (200, _archives_page_old())})
        out = fast_fetch.unwrap_modpro_archives(LEECHPRO_URL, _fetch=fetch)
        self.assertEqual(len(out), 3)
        self.assertEqual([r["service"] for r in out],
                         ["thenaukriadda", "urlflix", "gdrivepro"])


if __name__ == "__main__":
    unittest.main()
