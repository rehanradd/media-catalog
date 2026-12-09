#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the URLFlix link-protector unwrapper
(get-everything §2B item 4, 2026-12-09):
``fast_fetch.extract_urlflix_links`` and ``fast_fetch.unwrap_urlflix``.

Live shape the fixtures reproduce (Mumbai VM curl, 2026-12-09):
``GET urlflix.xyz/gets/<code>`` 302s to ``/views/<id>``; the views
page, when the link is unlocked, lists the protected links in plain
HTML inside ``<div id="text-url">`` — 8 links on both live samples
(Ultraviolet 2006, Triassic World 2018): anonfiles, bayfiles,
gofile, racaty, files.im, clicknupload, dosya.tc, 1fichier. No
captcha fired on either sample (the reCAPTCHA script loads but no
challenge renders). Final-host liveness on the first sample: gofile
HEAD 200, dosya.tc HEAD 301, 1fichier HEAD 404 (that file dead —
the host answers).

Codes below are fake but shaped like the live ones; the tests prove
parsing, never the live tokens. No network, no production DB: the
unwrap tests drive the real ``unwrap_urlflix`` with a canned
``_fetch`` seam.
"""

import os
import sys
import unittest

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_fetch  # noqa: E402

GETS_URL = "https://urlflix.xyz/gets/zqweSJy5hM"
VIEWS_URL = "https://urlflix.xyz/views/k5mG5jd5VD"

_LINKS = [
    ("https://anonfiles.com/31y8oeL7o9", "anonfiles"),
    ("https://bayfiles.com/55ybo9L3o9", "bayfiles"),
    ("https://gofile.io/?c=qtT62K", "gofile"),
    ("https://racaty.net/ldgauf4emzb6", "racaty"),
    ("https://files.im/9hz6mc1nfytl", "filesim"),
    ("https://clicknupload.co/sfixoq9ax7m6", "clicknupload"),
    ("https://s7.dosya.tc/server16/sisqdq/ltraviolet.2006.BRRip.480p.Hindi-Eng..MoviezFlix.In.mkv.html",
     "dosya"),
    ("https://1fichier.com/?zrh4d4al143wzokinc61", "1fichier"),
]


def _views_page_unlocked():
    anchors = "\n".join(
        f"<a href=\"{u}\" target=\"_blank\" title=\"{u}\">{u}</a>"
        for u, _ in _LINKS)
    return (
        "<!DOCTYPE html><html><head><title>URLFlix - Protect Your Link "
        "And Texet!</title>"
        "<script src='https://www.google.com/recaptcha/api.js'></script>"
        "</head><body>"
        "<div class=\"bg-green-light text-white px-4 py-2 text-center\">"
        "Unlocked</div>"
        "<form method=\"post\" action=\"\">"
        "<div class=\"view_tab\">"
        f"<div id=\"text-url\">\n{anchors}\n</div>"
        "</div></form></body></html>")


def _views_page_gated():
    return (
        "<!DOCTYPE html><html><head><title>URLFlix - Protect Your Link "
        "And Texet!</title>"
        "<script src='https://www.google.com/recaptcha/api.js'></script>"
        "</head><body>"
        "<form method=\"post\" action=\"\">"
        "<input type=\"password\" name=\"password\" "
        "placeholder=\"Enter Password\"/>"
        "<div class=\"g-recaptcha\" "
        "data-sitekey=\"6Lfaketestkey000000000000000000000\"></div>"
        "<input type=\"submit\" value=\"Unlock\"/>"
        "</form></body></html>")


def _views_page_empty():
    return (
        "<!DOCTYPE html><html><head><title>URLFlix</title></head><body>"
        "<div class=\"bg-green-light\">Unlocked</div>"
        "<div id=\"text-url\"></div>"
        "</body></html>")


def _fake_fetch(mapping):
    def _fetch(url, **kw):
        code, html = mapping.get(url, (404, ""))
        return code, url, html
    return _fetch


class ExtractUrlflixLinksTests(unittest.TestCase):
    def test_unlocked_page_eight_links_in_order(self):
        links = fast_fetch.extract_urlflix_links(_views_page_unlocked())
        self.assertEqual(links, [u for u, _ in _LINKS])

    def test_gated_page_yields_nothing(self):
        self.assertEqual(fast_fetch.extract_urlflix_links(
            _views_page_gated()), [])

    def test_empty_text_url_yields_nothing(self):
        self.assertEqual(fast_fetch.extract_urlflix_links(
            _views_page_empty()), [])

    def test_no_text_url_div_yields_nothing(self):
        self.assertEqual(fast_fetch.extract_urlflix_links(
            "<html><body><p>hello</p></body></html>"), [])
        self.assertEqual(fast_fetch.extract_urlflix_links(""), [])

    def test_duplicate_links_deduped(self):
        html = ("<div id=\"text-url\">"
                "<a href=\"https://gofile.io/?c=qtT62K\">a</a>"
                "<a href=\"https://gofile.io/?c=qtT62K\">a</a>"
                "<a href=\"https://1fichier.com/?zrh4d4al143wzokinc61\">b</a>"
                "</div>")
        self.assertEqual(fast_fetch.extract_urlflix_links(html), [
            "https://gofile.io/?c=qtT62K",
            "https://1fichier.com/?zrh4d4al143wzokinc61",
        ])


class UnwrapUrlflixTests(unittest.TestCase):
    def test_unwrap_gets_url_returns_eight_hosts(self):
        fetch = _fake_fetch({GETS_URL: (200, _views_page_unlocked())})
        out = fast_fetch.unwrap_urlflix(GETS_URL, _fetch=fetch)
        self.assertEqual(len(out), 8)
        self.assertEqual([r["service"] for r in out],
                         [s for _, s in _LINKS])
        self.assertTrue(all(r["source_url"] == GETS_URL for r in out))
        self.assertEqual(out[2]["final_url"], "https://gofile.io/?c=qtT62K")
        self.assertEqual(out[2]["resource_id"], "qtT62K")
        self.assertEqual(out[7]["resource_id"],
                         "zrh4d4al143wzokinc61")
        self.assertTrue(all(r["is_temporary"] == 0 for r in out))

    def test_unwrap_views_url_directly(self):
        fetch = _fake_fetch({VIEWS_URL: (200, _views_page_unlocked())})
        out = fast_fetch.unwrap_urlflix(VIEWS_URL, _fetch=fetch)
        self.assertEqual(len(out), 8)
        self.assertEqual(out[0]["service"], "anonfiles")

    def test_non_urlflix_url_refused_without_fetch(self):
        def _boom(url, **kw):
            raise AssertionError("no fetch expected")
        out = fast_fetch.unwrap_urlflix("https://example.test/gets/abc",
                                        _fetch=_boom)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "urlflix")
        self.assertEqual(out[0]["final_url"],
                         "https://example.test/gets/abc")

    def test_non_200_returns_bridge_row(self):
        fetch = _fake_fetch({GETS_URL: (404, "")})
        out = fast_fetch.unwrap_urlflix(GETS_URL, _fetch=fetch)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "urlflix")
        self.assertEqual(out[0]["final_url"], GETS_URL)

    def test_fetch_exception_returns_bridge_row(self):
        def _boom(url, **kw):
            raise ConnectionError("down")
        out = fast_fetch.unwrap_urlflix(GETS_URL, _fetch=_boom)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "urlflix")

    def test_gated_page_returns_bridge_row(self):
        fetch = _fake_fetch({GETS_URL: (200, _views_page_gated())})
        out = fast_fetch.unwrap_urlflix(GETS_URL, _fetch=fetch)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["service"], "urlflix")
        self.assertEqual(out[0]["final_url"], GETS_URL)

    def test_subdomain_host_maps_to_bare_service(self):
        self.assertEqual(
            fast_fetch._urlflix_service(
                "https://s7.dosya.tc/server16/x/f.mkv.html"), "dosya")
        self.assertEqual(
            fast_fetch._urlflix_service("https://example.test/f.bin"),
            "example")


if __name__ == "__main__":
    unittest.main()
