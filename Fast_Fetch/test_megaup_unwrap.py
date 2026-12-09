#!/usr/bin/env python3
"""Offline tests for the megaup resolver — no live socket, no database,
no pip.

The chain under test is the one measured live from the hatch egress on
2026-11-21/22 and re-confirmed in the 2026-12-09 host re-crack report
§10: GET the file page with browser-like headers, read the download
link the page already carries in its static HTML
(``https://download.megaup.net/?url=<token>`` — minted server-side per
page load, no JS run and no click needed), follow the token link
(302 to the real file, or the file itself) and Range-probe it. The
token values below are placeholders (FAKE...) — never a real token.
Only the shapes are asserted on.

What the suite pins, in one line each:

  * the resolver is registered: resolve_service('megaup', ...) no
    longer answers no_unwrapper, and resolve_url routes a megaup.net
    file page to it;
  * a 302 token hop to a real file is Range-probed and only a 206
    with real video bytes is "active";
  * a 200/206 token hop (the link IS the file) is probed the same way;
  * a 403 on the token link is "blocked" with the token link kept as
    final_url for a client-side fetch — never "dead";
  * a 404/410 at any hop is "dead"; a 429 is "blocked";
  * a file page that says the file is no longer available, or lands
    on error.html, is "dead";
  * a page with no download link is "unknown" — never a failure verdict;
  * verify=False stops after extraction (status "unverified").

The one thing this suite cannot pin is the live hop: from the server
egresses the token endpoint is fingerprint-gated (403 on plain fetches
from both hatch and Oracle, measured 2026-11-21/22), while the same
link works in a real browser. The "blocked" verdict above is the
honest server-side answer until egress clears.
"""

from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "importers"))

import host_resolvers as hr  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *a, **k):
        raise AssertionError("test attempted a live socket")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]

FILE_ID = "a9b888e90d7a58aaf7009c10df72ad71"
FILE_NAME = "Girl_Interrupted_(1999)_720p_BluRay_x264.mkv"
PAGE_URL = f"https://megaup.net/{FILE_ID}/{FILE_NAME}"
BARE_PAGE_URL = f"https://megaup.net/{FILE_ID}"
TOKEN = ("RkFLRV9UT0tFTi9hYmNkZWYxMjM0NTY3ODkrLz09QUJDREVGR0hJSktM"
         "TU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5Ky89PQ==")
TOKEN_URL = f"https://download.megaup.net/?url={TOKEN}"
FILE_URL = "https://f01.megaup.net/d/AbCdEf12/Girl_Interrupted_(1999)_720p_BluRay_x264.mkv"
MP4_206_BODY = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 500
MP4_206_HEADERS = {"content-type": "video/mp4",
                   "content-range": "bytes 0-511/1432132599"}


def file_page(token_url: str = TOKEN_URL) -> bytes:
    """A minimal faithful copy of the live file page: the DOWNLOAD FILE
    button is a JS countdown trigger with no href, and the token link
    sits in inline JS in the static HTML."""
    return (
        b"<html><head><title>" + FILE_NAME.encode() + b" - MegaUp</title></head>"
        b"<body><a href=\"#\" onclick=\"triggerFreeDownload(); return false;\" "
        b"class=\"btn btn--primary\">DOWNLOAD FILE</a>"
        b"<script>function display(){document.getElementById('dl').innerHTML="
        b"'<a href=\"" + token_url.encode() + b"\">DOWNLOAD / VIEW NOW</a>';}"
        b"</script></body></html>"
    )


class _StubFetch:
    """Route by URL; the token hop honours follow=False (returns the 302)."""

    def __init__(self, page=(200, None, {}, PAGE_URL),
                 hop=(302, b"", {"location": FILE_URL}, TOKEN_URL),
                 probe=(206, MP4_206_BODY, MP4_206_HEADERS, FILE_URL)):
        self.page = page
        self.hop = hop
        self.probe = probe
        self.calls = []

    def __call__(self, url, headers=None, timeout=15, method="GET",
                 follow=True, data=None):
        self.calls.append((method, url, follow, dict(headers or {})))
        if url in (PAGE_URL, BARE_PAGE_URL):
            status, body, hdrs, final = self.page
            return (status, file_page() if body is None else body,
                    hdrs, final)
        if url == TOKEN_URL:
            if not follow:
                return self.hop
            return self.probe
        if url == FILE_URL:
            return self.probe
        return (404, b"", {}, url)


class MegaupResolverTests(unittest.TestCase):
    def test_registered_by_service(self):
        self.assertIs(hr.resolver_for_service("megaup"), hr.unwrap_megaup)
        verdict = hr.resolve_service("megaup", PAGE_URL, verify=False)
        self.assertNotEqual(verdict.get("reason"), "no_unwrapper")

    def test_resolve_url_routes_by_shape(self):
        fetch = _StubFetch()
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url(PAGE_URL, verify=False)
        self.assertEqual(verdict.get("service"), "megaup")
        self.assertEqual(verdict.get("status"), "unverified")

    def test_is_megaup_url(self):
        self.assertTrue(hr.is_megaup_url(PAGE_URL))
        self.assertTrue(hr.is_megaup_url(BARE_PAGE_URL))
        self.assertTrue(hr.is_megaup_url(
            "https://www.megaup.net/cyC5T/The.It.Girl.Effect.2026.720p.rar"))
        self.assertFalse(hr.is_megaup_url("https://megaup.net/"))
        self.assertFalse(hr.is_megaup_url("https://megaup.net"))
        self.assertFalse(hr.is_megaup_url("https://megaup.mobi/abc123"))
        self.assertFalse(hr.is_megaup_url("https://example.com/abc123"))
        self.assertFalse(hr.is_megaup_url("not a url"))

    def test_token_link_extracted_whole(self):
        # The token carries + / = : the regex must not truncate it.
        fetch = _StubFetch()
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["final_url"], TOKEN_URL)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["sources"][0]["label"], FILE_NAME)

    def test_bare_page_url_has_no_filename_label(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_megaup(BARE_PAGE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["final_url"], TOKEN_URL)
        self.assertEqual(verdict["sources"][0]["label"], "")

    def test_page_fetch_carries_browser_headers(self):
        fetch = _StubFetch()
        hr.unwrap_megaup(PAGE_URL, fetch=fetch, verify=False)
        page_headers = fetch.calls[0][3]
        self.assertIn("Chrome/120.0.0.0", page_headers.get("User-Agent", ""))
        self.assertIn("text/html", page_headers.get("Accept", ""))

    def test_302_hop_to_file_is_active_after_206_probe(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], FILE_URL)
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["content_type"], "video/mp4")
        self.assertEqual(verdict["size_bytes"], 1432132599)
        # The hop is a no-follow Range request carrying the page as Referer.
        hop = [c for c in fetch.calls if c[1] == TOKEN_URL and not c[2]]
        self.assertEqual(len(hop), 1)
        self.assertEqual(hop[0][3].get("Range"), "bytes=0-0")
        self.assertEqual(hop[0][3].get("Referer"), PAGE_URL)
        # The probe carries the token link as Referer.
        probe = [c for c in fetch.calls if c[1] == FILE_URL]
        self.assertEqual(len(probe), 1)
        self.assertEqual(probe[0][3].get("Referer"), TOKEN_URL)

    def test_200_hop_means_token_link_is_the_file(self):
        fetch = _StubFetch(
            hop=(200, b"", {"content-type": "video/mp4"}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], TOKEN_URL)
        self.assertEqual(verdict["http_status"], 206)

    def test_403_hop_is_blocked_and_keeps_token_link(self):
        fetch = _StubFetch(hop=(403, b"Forbidden",
                                {"content-type": "text/html"}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["final_url"], TOKEN_URL)
        self.assertTrue(any("client-side" in n for n in verdict["notes"]))

    def test_429_hop_is_blocked(self):
        fetch = _StubFetch(hop=(429, b"Too Many Requests", {}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["final_url"], TOKEN_URL)

    def test_404_hop_is_dead(self):
        fetch = _StubFetch(hop=(404, b"Not Found", {}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_302_without_location_is_unknown(self):
        fetch = _StubFetch(hop=(302, b"", {}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], TOKEN_URL)

    def test_hop_timeout_is_unknown_not_dead(self):
        fetch = _StubFetch(hop=(0, "timed out", {}, TOKEN_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_page_404_is_dead(self):
        fetch = _StubFetch(page=(404, b"Error - MegaUp", {}, PAGE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["final_url"], "")

    def test_page_403_is_blocked(self):
        fetch = _StubFetch(page=(403, b"Forbidden", {}, PAGE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")

    def test_page_says_file_gone_is_dead(self):
        gone = (b"<html><body><h1>File Not Found</h1><p>The file you are "
                b"trying to download is no longer available!</p></body></html>")
        fetch = _StubFetch(page=(200, gone, {}, PAGE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["final_url"], "")

    def test_page_landing_on_error_html_is_dead(self):
        fetch = _StubFetch(
            page=(200, file_page(), {}, "https://megaup.net/error.html"))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_page_without_download_link_is_unknown(self):
        plain = b"<html><body><p>no link here</p></body></html>"
        fetch = _StubFetch(page=(200, plain, {}, PAGE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")

    def test_non_megaup_url_never_fetches(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_megaup("https://example.com/abc123", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_verify_false_stops_after_extraction(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["final_url"], TOKEN_URL)
        self.assertEqual(verdict["status"], "unverified")
        # Only the page fetch ran: no hop, no probe.
        self.assertEqual([c[1] for c in fetch.calls], [PAGE_URL])

    def test_probe_404_after_redirect_is_dead(self):
        fetch = _StubFetch(probe=(404, b"", {}, FILE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["final_url"], FILE_URL)

    def test_probe_403_after_redirect_is_blocked(self):
        fetch = _StubFetch(probe=(403, b"", {}, FILE_URL))
        verdict = hr.unwrap_megaup(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["final_url"], FILE_URL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
