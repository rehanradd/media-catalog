#!/usr/bin/env python3
"""
Offline tests for the Uploadever resolver — no live socket, no
database, no pip.

Two live flows, measured from the Frankfurt egress 2026-12-08 (clean
egress; the Mumbai egress is 429 rate-limited on this host):

JOKEN (uploadever.com — the real file host):
  * hop 0: 200, a 482 B shell (Server: Cowboy, title Loading...) whose
    only script is location.replace('https://<host>/d/<id>?ch=1&js=<JWT>&sid=<uuid>');
  * hop 1: 302 to ww<N>/?tkn=<8-char> (the ww number varies per visit:
    ww547 answers, ww80 times out);
  * hop 2: the ww<N> host (Express) answers 401 Forbidden to a
    stdlib/curl navigation even with the session cookie carried and a
    full browser header set + Referer, on HTTP/1.1 and HTTP/2.

PARKLOGIC (uploadever.in — a PARKED domain; this is where the stored
links live):
  * hop 0: 200, a 5,594 B "Redirecting..." page (Server: openresty)
    whose JS fingerprints the browser and POSTs it to
    router.parklogic.com/d/<id>;
  * hop 1: the router answers 200 with a redirect URL;
  * hop 2: the redirect lands on a news portal (HeadlineLogic), not a
    file. Three .in file ids (3fAl, 3fAu, 3fAt) all redirect to the
    same news portal, so a .in link is "dead" with a parked-domain
    note. The fingerprint POST itself works from stdlib (the router
    accepted a fabricated fingerprint live), so the "dead" verdict is
    proven, not assumed.

The JWT/sid/tkn/uuid values below are placeholders (FAKEJWT, a zero
uuid, an 8-char fake token) — never a real token. Only the shapes are
asserted on.

TLS (2026-12-08): the stored links are on uploadever.in, whose leaf is
signed by the Let's Encrypt YE1 intermediate (chain leaf <- YE1 <-
Root YE <- ISRG Root X2). The server sends only leaf + YE1 and Root YE
is not yet in the system CA store, so the default context fails it
(verify code 20). `_build_ssl_context` loads the bundled LE Y-hierarchy
chain (certs/le-y-chain.pem) as additional trust anchors; the suite pins
that the bundle exists, parses as four certificates, and loads without
error. The live verify (return code 0 for both uploadever.in and
uploadever.com with the bundle) was measured with openssl, not here —
a live socket is barred in this suite.

Every request goes through an injected `fetch`, so the network code is
covered by calling the real functions with a fake transport, never by
monkey-patching a call away. `socket.socket` is replaced with a raiser
so an accidental live request fails the run instead of passing it.

What the suite pins, in one line each:

  * the resolver is registered: resolve_service('uploadever', ...) no
    longer answers no_unwrapper, and resolve_url routes /d/<id> to it;
  * a hop-2 401 is "blocked" with a joken_challenge note — never "dead",
    never "no_unwrapper";
  * a hop-2 200 carrying a media link is Range-probed and only a 206
    with real video bytes is "active";
  * a ParkLogic redirect to a page with no media link is "dead" with a
    parked-domain note; a redirect to a page WITH a media link is
    Range-probed and "active";
  * a 404/410 at any hop is "dead"; a 429 is "blocked";
  * a page with no Joken challenge and no ParkLogic payload is
    "unknown" — never a failure verdict.
"""

from __future__ import annotations

import base64
import json
import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import host_resolvers as hr  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *a, **k):
        raise AssertionError("test attempted a live socket")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]

COM_FILE_URL = "https://uploadever.com/d/3fAl"
IN_FILE_URL = "https://uploadever.in/d/3fAl"
CH1_URL = ("https://uploadever.com/d/3fAl?ch=1&js=FAKEJWT"
           "&sid=00000000-0000-0000-0000-000000000000")
WW_URL = "http://ww547.uploadever.com/?tkn=AbCdEf12"
ROUTER_URL = "https://router.parklogic.com/d/3fAl"
NEWS_URL = "https://headlinelogic.com/?a=1&brand=x&d=1&pcid=1&uuid=1"
MEDIA_URL = "https://cdn.example-01.net/v/abc123/Film.mp4?t=deadbeef"
MP4_206_BODY = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 500
MP4_206_HEADERS = {"content-type": "video/mp4",
                   "content-range": "bytes 0-511/1432132599"}

#: The Joken shell shape (minimal faithful copy: the only script is the
#: location.replace; the surrounding HTML is not asserted on).
SHELL = (
    b"<!DOCTYPE html><html><head><title>Loading...</title></head><body>"
    b"<script>window.location.replace('"
    + CH1_URL.encode()
    + b"');</script></body></html>"
)

WW_PAGE = (
    b"<html><head><title>File</title></head><body>"
    b'<a href="'
    + MEDIA_URL.encode()
    + b'">Download</a></body></html>'
)

NEWS_PAGE = (
    b"<!DOCTYPE html><html><head><title>HeadlineLogic News Portal</title>"
    b"</head><body>Search on topics you are interested in.</body></html>"
)


def _parklogic_page():
    """A minimal ParkLogic "Redirecting..." page (payload + router URL)."""
    payload = {"parameters": {
        "uuid": "00000000-0000-0000-0000-000000000000",
        "ipOrig": "203.0.113.1", "country": "DE", "path": "/d/3fAl",
        "tenant": "faisal", "domainFull": "uploadever.in",
        "timezoneGeo": "Europe/Berlin"}}
    b64 = base64.b64encode(json.dumps(payload).encode()).decode()
    return (
        b"<html><head><title>Redirecting...</title></head><body>"
        b"<script>async function P(){const t=await f(\""
        + b64.encode()
        + b"\");(async function(e,t){const o=new XMLHttpRequest;"
        b"o.open(\"POST\",e,!0),o.send(t)})(\""
        + ROUTER_URL.encode()
        + b"\",t)}</script></body></html>"
    )


class _StubFetch:
    """Route by (method, URL); hop 1 honours follow=False (returns the 302)."""

    def __init__(self, hop2=(200, WW_PAGE, {}, WW_URL),
                 hop0=(200, SHELL, {}, COM_FILE_URL),
                 router=(200, NEWS_URL.encode(), {}, ROUTER_URL),
                 landing=(200, NEWS_PAGE, {}, NEWS_URL)):
        self.hop2 = hop2
        self.hop0 = hop0
        self.router = router
        self.landing = landing
        self.calls = []

    def __call__(self, url, headers=None, timeout=15, method="GET",
                 follow=True, data=None):
        self.calls.append((method, url, follow))
        if method == "POST" and url == ROUTER_URL:
            return self.router
        if url == COM_FILE_URL:
            return self.hop0
        if url == IN_FILE_URL:
            return (200, _parklogic_page(), {}, IN_FILE_URL)
        if url == CH1_URL:
            if follow:
                return self.hop2
            return (302, b"", {"location": WW_URL}, CH1_URL)
        if url == WW_URL:
            return self.hop2
        if url == NEWS_URL:
            return self.landing
        if url == MEDIA_URL:
            return (206, MP4_206_BODY, MP4_206_HEADERS, MEDIA_URL)
        return (404, b"", {}, url)


class UploadeverResolverTests(unittest.TestCase):
    def test_registered_by_service(self):
        self.assertIs(hr.resolver_for_service("uploadever"),
                      hr.unwrap_uploadever)
        verdict = hr.resolve_service("uploadever", COM_FILE_URL, verify=False)
        self.assertNotEqual(verdict.get("reason"), "no_unwrapper")

    def test_resolve_url_routes_by_shape(self):
        verdict = hr.resolve_url(COM_FILE_URL, verify=False)
        self.assertEqual(verdict.get("service"), "uploadever")
        verdict = hr.resolve_url(IN_FILE_URL, verify=False)
        self.assertEqual(verdict.get("service"), "uploadever")

    def test_is_uploadever_url(self):
        self.assertTrue(hr.is_uploadever_url(IN_FILE_URL))
        self.assertTrue(hr.is_uploadever_url("https://uploadever.com/d/abc"))
        self.assertTrue(hr.is_uploadever_url("https://www.uploadever.in/d/abc"))
        self.assertFalse(hr.is_uploadever_url("https://example.com/d/3fAl"))
        self.assertFalse(hr.is_uploadever_url("not a url"))

    def test_hop2_401_is_blocked_joken_challenge(self):
        fetch = _StubFetch(hop2=(401, b"Forbidden",
                                 {"content-type": "text/html; charset=utf-8"},
                                 WW_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertTrue(any("joken_challenge" in n for n in verdict["notes"]))
        self.assertEqual(verdict["final_url"], "")

    def test_hop2_200_with_link_is_active_after_206_probe(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], MEDIA_URL)
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["content_type"], "video/mp4")

    def test_hop2_200_without_link_is_unknown(self):
        fetch = _StubFetch(hop2=(200, b"<html><body>no link here</body></html>",
                                 {}, WW_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")

    def test_hop2_404_is_dead(self):
        fetch = _StubFetch(hop2=(404, b"Not Found", {}, WW_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_hop0_404_is_dead(self):
        fetch = _StubFetch(hop0=(404, b"Not Found", {}, COM_FILE_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_hop0_429_is_blocked(self):
        fetch = _StubFetch(hop0=(429, b"Too Many Requests", {}, COM_FILE_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")

    def test_hop0_no_challenge_is_unknown(self):
        fetch = _StubFetch(
            hop0=(200, b"<html><body>plain page</body></html>", {}, COM_FILE_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_hop1_no_location_is_unknown(self):
        class _NoLocation(_StubFetch):
            def __call__(self, url, headers=None, timeout=15, method="GET",
                         follow=True, data=None):
                if url == CH1_URL and not follow:
                    return (302, b"", {}, CH1_URL)
                return super().__call__(url, headers, timeout, method,
                                        follow, data)

        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=_NoLocation())
        self.assertEqual(verdict["status"], "unknown")

    def test_hop1_429_is_blocked(self):
        class _Hop1RateLimited(_StubFetch):
            def __call__(self, url, headers=None, timeout=15, method="GET",
                         follow=True, data=None):
                if url == CH1_URL and not follow:
                    return (429, b"Too Many Requests", {}, CH1_URL)
                return super().__call__(url, headers, timeout, method,
                                        follow, data)

        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=_Hop1RateLimited())
        self.assertEqual(verdict["status"], "blocked")

    def test_hop2_timeout_is_unknown_not_dead(self):
        fetch = _StubFetch(hop2=(0, "timed out", {}, WW_URL))
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_not_an_uploadever_url(self):
        verdict = hr.unwrap_uploadever("https://example.com/d/3fAl",
                                       fetch=_StubFetch())
        self.assertEqual(verdict["status"], "unknown")

    def test_verify_false_stops_after_unpack(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_uploadever(COM_FILE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["final_url"], MEDIA_URL)
        self.assertEqual(verdict["status"], "unverified")

    def test_parklogic_redirect_to_news_portal_is_dead(self):
        fetch = _StubFetch()
        verdict = hr.unwrap_uploadever(IN_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertTrue(any("parked" in n for n in verdict["notes"]))
        self.assertEqual(verdict["final_url"], "")

    def test_parklogic_redirect_to_file_is_active_after_206_probe(self):
        landing = (200, WW_PAGE, {}, NEWS_URL)
        fetch = _StubFetch(landing=landing)
        verdict = hr.unwrap_uploadever(IN_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], MEDIA_URL)
        self.assertEqual(verdict["http_status"], 206)

    def test_parklogic_router_html_without_link_is_unknown(self):
        fetch = _StubFetch(router=(200, b"<html><body>no link</body></html>",
                                   {}, ROUTER_URL))
        verdict = hr.unwrap_uploadever(IN_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_parklogic_router_500_is_unknown(self):
        fetch = _StubFetch(router=(500, b"Server Error", {}, ROUTER_URL))
        verdict = hr.unwrap_uploadever(IN_FILE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_parklogic_posts_fingerprint_json(self):
        fetch = _StubFetch()
        hr.unwrap_uploadever(IN_FILE_URL, fetch=fetch)
        posts = [c for c in fetch.calls if c[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][1], ROUTER_URL)

    def test_le_y_chain_bundle_loads(self):
        import re as _re

        bundle = Path(hr.__file__).resolve().parent / "certs" / "le-y-chain.pem"
        self.assertTrue(bundle.is_file())
        text = bundle.read_text()
        blocks = _re.findall(
            r"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)-----END CERTIFICATE-----",
            text)
        self.assertEqual(len(blocks), 4)
        # The subject CNs live inside the DER (base64), not in the PEM
        # text: decode each block and read the ASCII CN values.
        ders = b"".join(base64.b64decode(b) for b in blocks)
        for name in (b"YE1", b"YR1", b"Root YE", b"Root YR"):
            self.assertIn(name, ders)
        # The context builds without error with the bundle present.
        ctx = hr._build_ssl_context()
        self.assertIsNotNone(ctx)


if __name__ == "__main__":
    unittest.main()
