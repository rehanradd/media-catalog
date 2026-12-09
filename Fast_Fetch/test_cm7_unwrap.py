#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the cm7.online / MovCloud unwrapper (repo-learnings
item 2, 2026-12-09): ``host_resolvers.unwrap_cm7`` + its dispatcher
wiring (``SERVICE_RESOLVERS`` / ``RESOLVER_BY_SERVICE``) + the
``host_classifier`` entries.

Live shape the fixtures reproduce (Oracle VM egress, 2026-12-09, bolly4u
Bloodlines S01E01 720p, host-recrack report §3.5): GET
``cm7.online/download/<id>`` (200, the page offers "Fast Cloud Download
?source=f1"), then ``?source=f1&go=1`` 302s straight to the file — a
Cloudflare R2 presigned URL
(``<acct>.r2.cloudflarestorage.com/cm8/1/<file>?X-Amz-Expires=3600``),
which Range-probes 206 video/x-matroska with a real byte count. The
signature lives one hour, so the URL is minted fresh per play and never
stored; nothing here forges a signature — the presigned URL is harvested
from the redirect.

No network, no production DB: every fetch goes through a scripted fake
with the ``http_request`` shape, keyed on exact URLs — a stray fetch
raises instead of silently 404ing. The R2 account id, file name and
signature below are synthetic shapes, never the recorded live values.

    python3 -S Fast_Fetch/test_cm7_unwrap.py
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "importers"))

import host_resolvers as hr  # noqa: E402

FILE_ID = "fz9LJFcq0pL"
PAGE_URL = f"https://cm7.online/download/{FILE_ID}"
GO_URL = f"{PAGE_URL}?source=f1&go=1"
FILENAME = "Bloodlines.S01.%5BBolly4u.org%5D%20WEB-DL%20Hindi%20720p%20950MB.mkv"

R2_HOST = "0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com"


def _presigned_url(issued_ago: int = 10, lifetime: int = 3600) -> str:
    """The live R2 presigned shape, minted just now (or long ago)."""
    issued = datetime.fromtimestamp(time.time() - issued_ago,
                                    tz=timezone.utc)
    stamp = issued.strftime("%Y%m%dT%H%M%SZ")
    return (
        f"https://{R2_HOST}/cm8/1/2abd0b0a6806773f-{FILENAME}"
        "?response-content-disposition=attachment"
        "&X-Amz-Content-Sha256=UNSIGNED-PAYLOAD"
        "&X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=0123456789abcdef0123456789abcdef%2F20261209%2Fauto%2Fs3%2Faws4_request"
        f"&X-Amz-Date={stamp}&X-Amz-SignedHeaders=host"
        f"&X-Amz-Expires={lifetime}"
        "&X-Amz-Signature=" + "a" * 64)


def _page_html() -> str:
    return (
        "<html><head><title>cm7 — Download</title></head><body>"
        "<h1>Bloodlines S01E01 WEB-DL Hindi 720p</h1>"
        f"<a href=\"/download/{FILE_ID}?source=f1\">Fast Cloud Download</a>"
        f"<a href=\"/download/{FILE_ID}?source=f2\">Instant Download 10Gbps</a>"
        f"<a href=\"/download/{FILE_ID}?source=f3\">Direct Download</a>"
        "</body></html>")


class ScriptedHttp:
    """Exact-URL fake for ``http_request``: any URL outside the script
    raises, so a stray fetch fails the test instead of silently 404ing."""

    def __init__(self, script: dict):
        self.script = script
        self.calls: list = []

    def __call__(self, url, headers=None, timeout=None, method="GET",
                 follow=True, data=None, **_kw):
        self.calls.append((url, dict(headers or {}), method, follow))
        if url in self.script:
            status, body, extra = self.script[url]
            return status, body, extra, url
        raise AssertionError("unexpected HTTP fetch: %s" % url)


def _live_script(r2_url: str, probe_status: int = 206) -> dict:
    """The live chain: page 200, go=1 302 to R2, R2 Range-probes 206."""
    probe_headers = {"content-type": "video/x-matroska",
                     "content-range": "bytes 0-0/998579456",
                     "content-length": "998579456"}
    return {
        PAGE_URL: (200, _page_html(), {}),
        GO_URL: (302, b"", {"Location": r2_url}),
        r2_url: (probe_status, b"", probe_headers),
    }


class PredicateTests(unittest.TestCase):
    def test_download_page_matches(self):
        self.assertTrue(hr.is_cm7_url(PAGE_URL))
        self.assertTrue(hr.is_cm7_url(GO_URL))
        self.assertTrue(hr.is_cm7_url(PAGE_URL + "/"))

    def test_file_id_extracted(self):
        self.assertEqual(hr._cm7_file_id(PAGE_URL), FILE_ID)
        self.assertEqual(hr._cm7_file_id(GO_URL), FILE_ID)
        self.assertEqual(hr._cm7_file_id(""), "")

    def test_other_hosts_and_paths_do_not_match(self):
        self.assertFalse(hr.is_cm7_url(
            "https://new4.movcloud.click/s/4f229a7dcf1db1a6"))
        self.assertFalse(hr.is_cm7_url(
            f"https://cm7.online/watch.php?t={FILE_ID}"))
        self.assertFalse(hr.is_cm7_url("https://cm7.online/download/"))
        self.assertFalse(hr.is_cm7_url("https://example.com/download/abc"))
        self.assertFalse(hr.is_cm7_url(""))


class UnwrapTests(unittest.TestCase):
    def test_f1_chain_resolves_to_presigned_r2(self):
        r2_url = _presigned_url()
        http = ScriptedHttp(_live_script(r2_url))
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "active", res)
        self.assertEqual(res["final_url"], r2_url)
        self.assertEqual(res["service"], "cm7")
        self.assertTrue(res["is_temporary"])
        self.assertEqual(res["http_status"], 206)
        self.assertEqual(res["content_type"], "video/x-matroska")
        self.assertEqual(res["size_bytes"], 998579456)
        # One-hour presigned life, minted just now.
        self.assertIsNotNone(res["expires_in"])
        self.assertTrue(3500 <= res["expires_in"] <= 3600, res)
        self.assertEqual(res["sources"][0]["url"], r2_url)
        self.assertIn("Bloodlines", res["sources"][0]["label"])
        # Page first, then the go=1 hop with redirects disabled, then
        # the Range probe of the R2 URL.
        self.assertEqual(http.calls[0][0], PAGE_URL)
        self.assertEqual(http.calls[1][0], GO_URL)
        self.assertFalse(http.calls[1][3])
        self.assertEqual(http.calls[2][0], r2_url)
        self.assertIn("Range", http.calls[2][1])

    def test_verify_false_unpacks_without_probing(self):
        r2_url = _presigned_url()
        http = ScriptedHttp(_live_script(r2_url))
        res = hr.unwrap_cm7(PAGE_URL, fetch=http, verify=False)
        self.assertEqual(res["status"], "unverified", res)
        self.assertEqual(res["final_url"], r2_url)
        # The R2 URL was fetched once (the follow hop) — never probed.
        self.assertEqual([c[0] for c in http.calls], [PAGE_URL, GO_URL, r2_url])

    def test_go_url_given_directly_still_resolves(self):
        r2_url = _presigned_url()
        http = ScriptedHttp(_live_script(r2_url))
        res = hr.unwrap_cm7(GO_URL, fetch=http)
        self.assertEqual(res["status"], "active", res)
        self.assertEqual(res["final_url"], r2_url)

    def test_page_404_is_dead(self):
        http = ScriptedHttp({PAGE_URL: (404, b"", {})})
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "dead", res)
        self.assertEqual([c[0] for c in http.calls], [PAGE_URL])

    def test_page_403_is_blocked(self):
        http = ScriptedHttp({PAGE_URL: (403, b"", {})})
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "blocked", res)

    def test_page_500_is_unknown(self):
        http = ScriptedHttp({PAGE_URL: (500, b"", {})})
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "unknown", res)

    def test_go_hop_without_location_is_unknown(self):
        http = ScriptedHttp({
            PAGE_URL: (200, _page_html(), {}),
            GO_URL: (302, b"", {}),
        })
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "unknown", res)
        self.assertIn("did not redirect", " ".join(res["notes"]))

    def test_go_hop_404_is_dead(self):
        # The go hop itself answers 404 (no such file on cm7): the
        # probe names it dead, not unknown.
        http = ScriptedHttp({
            PAGE_URL: (200, _page_html(), {}),
            GO_URL: (404, b"", {}),
        })
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "dead", res)
        self.assertEqual(res["final_url"], GO_URL)

    def test_expired_presigned_url_probes_blocked(self):
        # Minted two hours ago with a one-hour life: the window is
        # closed, so the R2 probe 403s and the verdict is blocked.
        r2_url = _presigned_url(issued_ago=7200, lifetime=3600)
        http = ScriptedHttp({
            PAGE_URL: (200, _page_html(), {}),
            GO_URL: (302, b"", {"Location": r2_url}),
            r2_url: (403, b"", {}),
        })
        res = hr.unwrap_cm7(PAGE_URL, fetch=http)
        self.assertEqual(res["status"], "blocked", res)
        self.assertIsNotNone(res["expires_in"])
        self.assertLess(res["expires_in"], 0, res)

    def test_non_cm7_url_never_fetches(self):
        http = ScriptedHttp({})
        res = hr.unwrap_cm7("https://new4.movcloud.click/s/abc", fetch=http)
        self.assertEqual(res["status"], "unknown", res)
        self.assertEqual(http.calls, [])


class DispatchTests(unittest.TestCase):
    def test_resolve_url_routes_cm7_by_shape_with_fake_fetch(self):
        r2_url = _presigned_url()
        http = ScriptedHttp(_live_script(r2_url))
        orig = hr.http_request
        hr.http_request = http
        try:
            res = hr.resolve_url(PAGE_URL)
        finally:
            hr.http_request = orig
        self.assertEqual(res["status"], "active", res)
        self.assertEqual(res["service"], "cm7")
        self.assertEqual(res["final_url"], r2_url)

    def test_resolver_for_service_cm7(self):
        self.assertIs(hr.resolver_for_service("cm7"), hr.unwrap_cm7)
        self.assertIs(hr.resolver_for_service("CM7"), hr.unwrap_cm7)

    def test_resolve_service_cm7(self):
        r2_url = _presigned_url()
        http = ScriptedHttp(_live_script(r2_url))
        orig = hr.http_request
        hr.http_request = http
        try:
            res = hr.resolve_service("cm7", PAGE_URL)
        finally:
            hr.http_request = orig
        self.assertEqual(res["status"], "active", res)
        self.assertEqual(res["final_url"], r2_url)

    def test_movcloud_click_has_no_headless_unwrapper(self):
        # The successor front's /s/ page is JS-gated; it must stay
        # "no_unwrapper" (unproven), never silently routed to cm7.
        self.assertIsNone(hr.resolver_for_service("movcloud"))
        res = hr.resolve_service("movcloud",
                                 "https://new4.movcloud.click/s/abc")
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(res["reason"], "no_unwrapper")


if __name__ == "__main__":
    unittest.main(verbosity=2)
