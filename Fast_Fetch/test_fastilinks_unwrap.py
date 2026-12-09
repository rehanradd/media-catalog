#!/usr/bin/env python3
"""Offline tests for the standalone fastilinks bridge unwrapper
(repo-learnings item 4, 2026-12-09).

Stdlib only, zero network: every fetch goes through the ``fetch`` seam
(the ``_cookie_jar_fetch`` shape) and the photolinx expansion through
the module-global ``unwrap_photolinx``, so no test can knock on a third
party or slow a CI box.

The chain under test is the one the world4ufree importer proved live
on 2026-11-08 (Jailer 2 chain: unlock POST 200, 14 anchors) and that
``World4uFreeClient.unwrap_fastilinks`` already implements bound to
that client: GET the view page with a cookie jar (the landing sets the
session cookie the unlock POST must carry), read the page's form action
and hidden inputs, POST them back, parse the mirror anchors. The
standalone ``host_resolvers.unwrap_fastilinks`` generalises it to any
fastilinks view URL from any site, returning the mirror list for the
dispatcher to resolve further — like ``fast_fetch.unwrap_linkszilla``.
Fixtures below are small synthetic pages with the same structure as
the real pages — never a recorded page (it would carry a live session
token).

    python3 -S Fast_Fetch/test_fastilinks_unwrap.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

_TMPDIR = tempfile.mkdtemp(prefix="fastilinks-dispatch-")
_DB_PATH = os.path.join(_TMPDIR, "fastilinks.db")
os.environ["RADD_DB_PATH"] = _DB_PATH

sys.path.insert(0, str(Path(__file__).parent.resolve()))
sys.path.insert(0, str(Path(__file__).parent.resolve() / "importers"))

import fast_fetch  # noqa: E402
import host_resolvers as hr  # noqa: E402

VIEW_URL = "https://fastilinks.beauty/view/abc123"
VIEW_URL_OTHER_TLD = "https://fastilinks.xyz/view/xyz789"
GOFILE_LINK = "https://gofile.io/d/VrmvqV"
GDFLIX_LINK = "https://gdflix.example/file/AbCdEf123"
MEDIAFIRE_LINK = "https://www.mediafire.com/file/qwerty123/Movie_2024_720p.mkv"
DRIVEHUB_LINK = "https://drivehub.example/file/98765"
ONEFICHIER_LINK = "https://1fichier.com/?abc123&af=62851"
BUZZ_LINK = "https://buzzheavier.com/f/ghijklm"
SENDNOW_LINK = "https://send.now/ab12cd34"
VIKING_LINK = "https://vikingfile.com/f/zx9876"
USERSDRIVE_LINK = "https://usersdrive.com/aa11bb22"
PHOTOLINX_LINK = "https://photolinx.beauty/download/pl9876"
WORKERS_DIRECT = "https://abc123.workers.dev/file/Movie_2024_720p.mkv"
GOFILE_DIRECT = "https://store-xyz.gofile.io/download/abc/movie.mkv"


def landing_page(action: str = "/unlock/abc123",
                 token: str = "tok-9f8e7d6c5b4a") -> str:
    return (
        "<html><head><title>FastiLinks - Download</title></head><body>"
        "<h1>Unlock Links</h1>"
        f"<form action=\"{action}\" method=\"post\">"
        "<input type=\"hidden\" name=\"_csrf_token\" value=\"" + token + "\" />"
        "<input type=\"hidden\" name=\"id\" value=\"abc123\" />"
        "<button type=\"submit\">Unlock Links</button></form>"
        "</body></html>"
    )


def mirror_anchor(link: str, label: str = "Download") -> str:
    return f'<a href="{link}" class="btn btn-mirror">{label}</a>'


def mirror_page(anchors) -> str:
    body = "\n".join(anchors)
    return (
        "<html><head><title>Mirror links - FastiLinks</title></head><body>"
        "<h2>Download Links</h2>" + body + "</body></html>"
    )


ALL_MIRRORS = [
    mirror_anchor(GDFLIX_LINK, "GDFlix"),
    mirror_anchor(GOFILE_LINK, "GoFile"),
    mirror_anchor(MEDIAFIRE_LINK, "MediaFire"),
    mirror_anchor(DRIVEHUB_LINK, "DriveHub"),
    mirror_anchor(ONEFICHIER_LINK, "1fichier"),
    mirror_anchor(BUZZ_LINK, "BuzzHeavier"),
    mirror_anchor(SENDNOW_LINK, "Send.now"),
    mirror_anchor(VIKING_LINK, "VikingFile"),
    mirror_anchor(USERSDRIVE_LINK, "UsersDrive"),
]


class FakeFetch:
    """The ``fetch`` seam: canned (status, body, final_url) per method+URL."""

    def __init__(self, pages: dict):
        self.pages = pages
        self.calls: list = []

    def __call__(self, url, headers=None, timeout=10, method="GET",
                 follow=True, data=None):
        self.calls.append((method, url, data, dict(headers or {})))
        return self.pages.get((method, url), (404, "", {}, url))


def active_verdict(final_url: str) -> dict:
    return {"status": "active", "final_url": final_url, "is_temporary": 1,
            "service": "gofile", "notes": []}


class IsFastilinksUrlTests(unittest.TestCase):
    def test_view_urls_on_any_tld(self):
        self.assertTrue(hr.is_fastilinks_url(VIEW_URL))
        self.assertTrue(hr.is_fastilinks_url(VIEW_URL_OTHER_TLD))

    def test_homepage_and_other_paths_are_not(self):
        self.assertFalse(hr.is_fastilinks_url("https://fastilinks.beauty/"))
        self.assertFalse(hr.is_fastilinks_url(
            "https://fastilinks.beauty/money"))
        self.assertFalse(hr.is_fastilinks_url(
            "https://fastilinks.beauty/download/abc123"))

    def test_other_hosts_and_garbage_are_not(self):
        self.assertFalse(hr.is_fastilinks_url(
            "https://w4links.cfd/115368/"))
        self.assertFalse(hr.is_fastilinks_url(
            "https://notfastilinks.beauty/view/abc123"))
        self.assertFalse(hr.is_fastilinks_url(""))
        self.assertFalse(hr.is_fastilinks_url("not a url"))


class UnwrapTests(unittest.TestCase):
    def _fetch_for(self, anchors, action="/unlock/abc123",
                   token="tok-9f8e7d6c5b4a", landing_status=200,
                   post_status=200):
        post_url = "https://fastilinks.beauty" + action
        return FakeFetch({
            ("GET", VIEW_URL): (landing_status, landing_page(action, token),
                                {}, VIEW_URL),
            ("POST", post_url): (post_status, mirror_page(anchors), {},
                                 post_url),
        })

    def test_csrf_post_carries_form_inputs(self):
        fetch = self._fetch_for([mirror_anchor(GOFILE_LINK)])
        rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual(len(rows), 1)
        self.assertEqual([c[0] for c in fetch.calls], ["GET", "POST"])
        self.assertEqual(fetch.calls[0][1], VIEW_URL)
        self.assertEqual(fetch.calls[1][1],
                         "https://fastilinks.beauty/unlock/abc123")
        post_data = fetch.calls[1][2] or b""
        self.assertIn(b"_csrf_token=tok-9f8e7d6c5b4a", post_data)
        self.assertIn(b"id=abc123", post_data)
        # The POST rides the landing as Referer and the view origin.
        self.assertEqual(fetch.calls[1][3].get("Referer"), VIEW_URL)
        self.assertEqual(fetch.calls[1][3].get("Origin"),
                         "https://fastilinks.beauty")
        self.assertIn("application/x-www-form-urlencoded",
                      fetch.calls[1][3].get("Content-Type", ""))

    def test_mirror_list_parsing_in_page_order(self):
        fetch = self._fetch_for(ALL_MIRRORS)
        rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual(
            [r["service"] for r in rows],
            ["gdflix", "gofile", "mediafire", "drivehub", "1fichier",
             "buzzheavier", "sendnow", "vikingfile", "usersdrive"])
        self.assertEqual(
            [r["final_url"] for r in rows],
            [GDFLIX_LINK, GOFILE_LINK, MEDIAFIRE_LINK, DRIVEHUB_LINK,
             ONEFICHIER_LINK, BUZZ_LINK, SENDNOW_LINK, VIKING_LINK,
             USERSDRIVE_LINK])
        self.assertEqual(rows[0]["source_name"],
                         "⚡ GDFlix [Google Drive Fast Server]")
        self.assertEqual(rows[1]["resource_id"], "VrmvqV")
        # MediaFire keeps the file id (second-to-last segment of /file/).
        self.assertEqual(rows[2]["resource_id"], "qwerty123")
        # The send.now / vikingfile / usersdrive family shares one branch.
        self.assertEqual(rows[6]["source_name"], "⚡ Sendnow [Mirror]")
        self.assertEqual(rows[7]["source_name"], "⚡ Vikingfile [Mirror]")
        self.assertEqual(rows[8]["source_name"], "⚡ Usersdrive [Mirror]")

    def test_junk_anchors_skipped_but_fragment_links_kept(self):
        fetch = self._fetch_for([
            mirror_anchor("https://fastilinks.beauty/login", "Login"),
            mirror_anchor("https://fastilinks.beauty/faqs", "FAQs"),
            mirror_anchor("#", "Top"),
            mirror_anchor("javascript:void(0)", "Void"),
            mirror_anchor("/money", "Money"),
            mirror_anchor("https://example.com/file/x#key-part", "Other"),
            mirror_anchor(GOFILE_LINK, "GoFile"),
        ])
        rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        # Only the gofile mirror survives: the furniture anchors are
        # skipped, and the unknown host carries no resolver behind it.
        self.assertEqual([r["service"] for r in rows], ["gofile"])

    def test_unknown_hosts_are_left_out(self):
        fetch = self._fetch_for([
            mirror_anchor("https://some-random-host.example/f/123", "X"),
            mirror_anchor(GOFILE_LINK, "GoFile"),
        ])
        rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual([r["service"] for r in rows], ["gofile"])

    def test_photolinx_mirror_expanded_to_direct_file(self):
        fetch = self._fetch_for([mirror_anchor(PHOTOLINX_LINK, "PhotoLinx"),
                                 mirror_anchor(GOFILE_LINK, "GoFile")])
        photolinx_verdict = active_verdict(WORKERS_DIRECT)
        photolinx_verdict["service"] = "photolinx"
        with mock.patch.object(hr, "unwrap_photolinx",
                               return_value=photolinx_verdict) as stub:
            rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual(stub.call_count, 1)
        self.assertEqual(stub.call_args[0][0], PHOTOLINX_LINK)
        self.assertEqual(
            [r["service"] for r in rows], ["cloudflare_worker", "gofile"])
        self.assertEqual(rows[0]["final_url"], WORKERS_DIRECT)
        self.assertEqual(rows[0]["source_url"], PHOTOLINX_LINK)
        self.assertEqual(rows[0]["is_temporary"], 1)
        # The caller takes the already-probed file as gate evidence.
        self.assertIs(rows[0]["verdict"], photolinx_verdict)

    def test_photolinx_failure_is_skipped_not_banked(self):
        fetch = self._fetch_for([mirror_anchor(PHOTOLINX_LINK, "PhotoLinx")])
        with mock.patch.object(
                hr, "unwrap_photolinx",
                return_value={"status": "unknown", "final_url": "",
                              "service": "photolinx", "notes": ["no token"]}):
            rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual(rows, [])

    def test_landing_404_returns_empty_without_post(self):
        fetch = self._fetch_for([mirror_anchor(GOFILE_LINK)],
                                landing_status=404)
        self.assertEqual(hr.unwrap_fastilinks(VIEW_URL, fetch=fetch), [])
        self.assertEqual([c[0] for c in fetch.calls], ["GET"])

    def test_no_form_returns_empty_without_post(self):
        fetch = FakeFetch({
            ("GET", VIEW_URL): (
                200, "<html><body><p>no form here</p></body></html>", {},
                VIEW_URL),
        })
        self.assertEqual(hr.unwrap_fastilinks(VIEW_URL, fetch=fetch), [])
        self.assertEqual([c[0] for c in fetch.calls], ["GET"])

    def test_form_without_inputs_returns_empty_without_post(self):
        fetch = FakeFetch({
            ("GET", VIEW_URL): (
                200,
                "<html><body><form action=\"/unlock/abc123\"></form>"
                "</body></html>",
                {}, VIEW_URL),
        })
        self.assertEqual(hr.unwrap_fastilinks(VIEW_URL, fetch=fetch), [])
        self.assertEqual([c[0] for c in fetch.calls], ["GET"])

    def test_post_non_200_returns_empty(self):
        fetch = self._fetch_for([mirror_anchor(GOFILE_LINK)],
                                post_status=403)
        self.assertEqual(hr.unwrap_fastilinks(VIEW_URL, fetch=fetch), [])
        self.assertEqual([c[0] for c in fetch.calls], ["GET", "POST"])

    def test_non_fastilinks_url_never_fetches(self):
        fetch = FakeFetch({})
        self.assertEqual(
            hr.unwrap_fastilinks("https://gofile.io/d/VrmvqV", fetch=fetch),
            [])
        self.assertEqual(fetch.calls, [])

    def test_relative_action_resolves_against_final_url(self):
        # The GET 301s to a new front; the POST follows the form action
        # off the FINAL origin, never the input one (photojin precedent).
        moved_view = "https://fastilinks.xyz/view/abc123"
        fetch = FakeFetch({
            ("GET", VIEW_URL): (200, landing_page("/unlock/abc123"), {},
                                moved_view),
            ("POST", "https://fastilinks.xyz/unlock/abc123"): (
                200, mirror_page([mirror_anchor(GOFILE_LINK)]), {},
                "https://fastilinks.xyz/unlock/abc123"),
        })
        rows = hr.unwrap_fastilinks(VIEW_URL, fetch=fetch)
        self.assertEqual([r["service"] for r in rows], ["gofile"])
        self.assertEqual(fetch.calls[1][1],
                         "https://fastilinks.xyz/unlock/abc123")
        self.assertEqual(fetch.calls[1][3].get("Origin"),
                         "https://fastilinks.xyz")

    def test_service_constant_and_bridge_marker(self):
        self.assertEqual(hr.SERVICE_FASTILINKS, "fastilinks")
        self.assertIn("fastilinks", fast_fetch._BRIDGE_HOST_MARKERS)
        self.assertTrue(fast_fetch.is_bridge_url(VIEW_URL))


class DispatchTests(unittest.TestCase):
    """The serve-time dispatcher routes a stored fastilinks row through
    the new branch: unwrap the bridge, resolve the first mirror further,
    serve its proven direct file. No network, no production DB — the
    bridge unwrap and the mirror resolver are both stubbed, the temp
    SQLite file is the FIX1 harness's.
    """

    def setUp(self):
        if os.path.exists(_DB_PATH):
            os.remove(_DB_PATH)
        fast_fetch.init_db()
        with sqlite3.connect(_DB_PATH) as conn:
            conn.execute(
                "INSERT INTO posts (id, url, title, is_18_plus) "
                "VALUES (1, 'https://example.test/post-1', 'Example', 0)")
            conn.execute(
                "INSERT INTO releases (id, post_id, release_title, quality) "
                "VALUES (1, 1, 'Example 1080p', '1080p')")
            conn.execute(
                "INSERT INTO download_sources "
                "(id, release_id, service, source_name, source_url, "
                " final_url, is_temporary, status) "
                "VALUES (1, 1, 'fastilinks', 'fastilinks', ?, ?, 1, 'active')",
                (VIEW_URL, VIEW_URL))
            conn.commit()

    def _no_directive_ttl(self, url):
        return None, {"observed": False, "reason": "no_directive"}

    def test_fastilinks_row_serves_first_resolved_mirror(self):
        mirrors = [
            {"source_name": "⚡ GDFlix [Google Drive Fast Server]",
             "service": "gdflix", "resource_id": "AbCdEf123",
             "source_url": GDFLIX_LINK, "final_url": GDFLIX_LINK,
             "is_temporary": 0},
            {"source_name": "⚡ GoFile [Cloud High-Speed]",
             "service": "gofile", "resource_id": "VrmvqV",
             "source_url": GOFILE_LINK, "final_url": GOFILE_LINK,
             "is_temporary": 0},
        ]
        hr_mod = fast_fetch._embed_resolvers()
        self.assertIsNotNone(hr_mod)

        def fake_resolve_service(service, url, verify=True):
            if service == "gofile" and url == GOFILE_LINK:
                return active_verdict(GOFILE_DIRECT)
            return {"status": "unknown", "reason": "no_unwrapper",
                    "service": service, "url": url}

        def fake_http_get(url, timeout=12, **kwargs):
            return 404, url, ""

        with mock.patch.object(hr_mod, "unwrap_fastilinks",
                               return_value=mirrors), \
                mock.patch.object(hr_mod, "resolve_service",
                                  side_effect=fake_resolve_service), \
                mock.patch.object(fast_fetch, "unwrap_gdflix",
                                  return_value=(GDFLIX_LINK, "AbCdEf123", 0)), \
                mock.patch.object(fast_fetch, "http_get",
                                  side_effect=fake_http_get), \
                mock.patch.object(fast_fetch, "probe_url_ttl",
                                  side_effect=self._no_directive_ttl):
            res = fast_fetch.resolve_live_source(1, v2=True)
        # The gdflix mirror yields nothing, so the gofile mirror wins.
        self.assertTrue(res["success"], res)
        self.assertEqual(res["url"], GOFILE_DIRECT)
        self.assertTrue(res["refreshed"])
        self.assertFalse(res["cached"])

    def test_fastilinks_row_with_no_resolvable_mirror_is_honest_failure(self):
        hr_mod = fast_fetch._embed_resolvers()
        self.assertIsNotNone(hr_mod)

        def fake_http_get(url, timeout=12, **kwargs):
            return 404, url, ""

        with mock.patch.object(hr_mod, "unwrap_fastilinks",
                               return_value=[]), \
                mock.patch.object(fast_fetch, "http_get",
                                  side_effect=fake_http_get), \
                mock.patch.object(fast_fetch, "probe_url_ttl",
                                  side_effect=self._no_directive_ttl):
            res = fast_fetch.resolve_live_source(1, v2=True)
        self.assertFalse(res["success"])
        self.assertEqual(res.get("code"), "no_playable_source")
        self.assertFalse(res.get("unprobed"),
                         "a branch ran, so the failure is measured, not unprobed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
