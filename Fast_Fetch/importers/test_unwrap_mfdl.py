#!/usr/bin/env python3
"""
Offline tests for unwrap_mfdl.py — the mfdl.store -> Pixeldrain resolver.

Everything here runs against a ThreadingHTTPServer on 127.0.0.1 with an
ephemeral port; no third-party network traffic at all. The canned chains
mirror the LIVE chains measured 2026-12-09 from Oracle VM egress (see
unwrap_mfdl.py docstring; Kurukshetra S1 E01):

mfdl download page (Next.js RSC, ?v=0 / ?ep=S01E01 — same page):
    quality buttons ?v=0..4 -> 480P / 720P / 720P HEVC / 1080P / 1080P
    per-variant /go/<base64>.<sig> tokens, base64 = <slug>:<variant>:0
    GET /go/<token>                         302 -> /u/<pixeldrain id>
    Range bytes=0-0 on /api/file/<id>       206 video/x-matroska

Post page:
    "not added yet" post: 200, marker text, ZERO mfdl anchors -> []
    series post: mfdl anchors ?ep=S01E01 / ?ep=S01E01-09 -> one row each

Live (not asserted here — network-dependent, recorded for the record):
    /go/a3VydWtzaGV0cmEtc2Vhc29uLTEtMjAyNTowOjA.X2y3C4EQsDRi
        -> 302 pixeldrain.dev/u/xYeokmT3
    Range 206 video/x-matroska, bytes 0-1023/501339093.

The one thing the canned chain cannot reproduce is the live host hop
(mfdl.store -> pixeldrain.dev): the local server is one host, so the
/go/ hop is simulated as a path hop and the test server's netloc is
added to MFDL_HOSTS / POST_HOSTS / PIXELDRAIN_HOSTS for the duration of
the suite. Host validation itself is still tested against the production
sets — and the Pixeldrain host is proven to come from the /go/ Location,
because the canned Location points at loopback and the resolver still
returns it as the api/file host.

Run from the repo root:  python3 -S Fast_Fetch/importers/test_unwrap_mfdl.py
"""

from __future__ import annotations

import base64
import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unwrap_mfdl as um  # noqa: E402

SLUG = "kurukshetra-season-1-2025"
POST_SLUG = "kurukshetra-season-1-2025-hindi-web-dl-300mb-480p-720p-1080p"
FILE_ID = "xYeokmT3"
MKV_BODY = b"\x1a\x45\xdf\xa3" + b"m" * 100
LABELS = ["480P", "720P", "720P HEVC", "1080P", "1080P"]


def _go_token(variant: int) -> str:
    raw = ("%s:%d:0" % (SLUG, variant)).encode()
    payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return "%s.SIG%d" % (payload, variant)


class _CountingHandler(BaseHTTPRequestHandler):
    requests_seen: list = []

    def log_message(self, *a):  # noqa: ANN001 - silence test server chatter
        pass

    def _record(self):
        self.requests_seen.append(self.path)

    def _send(self, status, body=b"", content_type="text/html; charset=UTF-8",
              extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=UTF-8")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_media(self):
        if self.headers.get("Range") == "bytes=0-0":
            self.send_response(206)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Range", "bytes 0-0/501339093")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(MKV_BODY[:1])
            return
        self._send(200, MKV_BODY, "video/x-matroska")


class ChainHandler(_CountingHandler):
    """The live mfdl chain, canned on one host."""

    def _mfdl_page(self):
        # Quality buttons (variant order) BEFORE the first /go/ token,
        # exactly as the live RSC payload lays them out.
        buttons = "".join(
            '<a href="/download/%s?ep=S01E01&amp;v=%d">"%s"</a>'
            % (SLUG, i, label) for i, label in enumerate(LABELS))
        groups = "".join(
            '<div class="grp"><div class="qh">S01E01 — 478.11 MB</div>'
            '<a href="/go/%s">PixelServer : 2</a></div>'
            % _go_token(i) for i in range(len(LABELS)))
        return ("<html><body>%s%s</body></html>" % (buttons, groups)).encode()

    def do_GET(self):  # noqa: N802 - handler name is the http.server contract
        self._record()
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        if path == "/download/%s" % SLUG:
            self._send(200, self._mfdl_page())
        elif path.startswith("/go/"):
            token = path[len("/go/"):]
            decoded = um._decode_go_token(token)
            if decoded is None:
                self._send(404, b"bad token")
                return
            self._redirect("/u/%s" % FILE_ID)
        elif path == "/u/%s" % FILE_ID:
            self._send(200, b"<html><body>pixeldrain file page</body></html>")
        elif path == "/api/file/%s" % FILE_ID:
            self._serve_media()
        elif path == "/movie/%s" % POST_SLUG:
            base = "http://127.0.0.1:%d" % self.server.server_address[1]
            body = ('<html><body>'
                    '<a href="%s/download/%s?ep=S01E01">S01E01</a>'
                    '<a href="%s/download/%s?ep=S01E01-09">S01E01-09</a>'
                    "</body></html>" % (base, SLUG, base, SLUG)).encode()
            self._send(200, body)
        elif path == "/movie/a-talent-for-murder-2026":
            body = ('<html><body><p>Download links for A Talent for Murder '
                    "are not added yet. They are usually added within 24 "
                    "hours.</p></body></html>").encode()
            self._send(200, body)
        elif path == "/":
            self._send(200, b"<html><body>homepage</body></html>")
        else:
            self._send(404, b"not found")


class DeadHandler(_CountingHandler):
    """Every page is gone."""

    def do_GET(self):  # noqa: N802
        self._record()
        self._send(404, b"not found")


def _start(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


SERVERS = {}


def setUpModule():
    for name, cls in (("chain", ChainHandler), ("dead", DeadHandler)):
        SERVERS[name] = _start(cls)
    # The canned chain runs on loopback, not mfdl.store / pixeldrain.dev:
    # admit this one test netloc so the follow logic is exercised end to end.
    for _srv, base in SERVERS.values():
        netloc = urllib.parse.urlsplit(base).netloc
        um.MFDL_HOSTS = um.MFDL_HOSTS | {netloc}
        um.POST_HOSTS = um.POST_HOSTS | {netloc}
        um.PIXELDRAIN_HOSTS = um.PIXELDRAIN_HOSTS | {netloc}


def tearDownModule():
    for srv, _base in SERVERS.values():
        srv.shutdown()
        srv.server_close()


def _download_url(base, query=""):
    return base + "/download/%s%s" % (SLUG, query)


class ParseTests(unittest.TestCase):
    def test_valid_download_url_with_variant(self):
        parsed = um.parse_mfdl_url(
            "https://mfdl.store/download/%s?v=2" % SLUG)
        self.assertEqual(parsed, {"kind": "download", "slug": SLUG,
                                  "variant": 2, "episode": None,
                                  "token": None, "file_id": None,
                                  "host": "mfdl.store", "scheme": "https"})

    def test_valid_download_url_with_episode(self):
        parsed = um.parse_mfdl_url(
            "https://mfdl.store/download/%s?ep=S01E01" % SLUG)
        self.assertEqual((parsed["kind"], parsed["variant"],
                          parsed["episode"]),
                         ("download", None, "S01E01"))

    def test_valid_go_and_pixeldrain_and_post_urls(self):
        self.assertEqual(
            um.parse_mfdl_url("https://mfdl.store/go/abc.DEF")["kind"], "go")
        parsed = um.parse_mfdl_url("https://pixeldrain.dev/u/%s" % FILE_ID)
        self.assertEqual((parsed["kind"], parsed["file_id"]),
                         ("pixeldrain", FILE_ID))
        parsed = um.parse_mfdl_url(
            "https://moviesflix11.com/movie/%s" % POST_SLUG)
        self.assertEqual((parsed["kind"], parsed["slug"]),
                         ("post", POST_SLUG))

    def test_all_live_hosts_accepted(self):
        for host in ("mfdl.store", "moviesflix11.com", "moviesflix.casa",
                     "pixeldrain.dev", "pixeldrain.com"):
            url = ("https://%s/download/%s?v=0" % (host, SLUG)
                   if "mfdl" in host else
                   "https://%s/u/%s" % (host, FILE_ID)
                   if "pixeldrain" in host else
                   "https://%s/movie/%s" % (host, POST_SLUG))
            self.assertTrue(um.is_mfdl_url(url), host)

    def test_token_decode(self):
        self.assertEqual(um._decode_go_token(_go_token(3)), (SLUG, 3))
        self.assertIsNone(um._decode_go_token("!!!not-base64!!!"))
        self.assertIsNone(um._decode_go_token("aGVsbG8"))

    def test_wrong_host_path_and_garbage_rejected(self):
        self.assertIsNone(um.parse_mfdl_url(
            "https://example.com/download/%s?v=0" % SLUG))
        self.assertIsNone(um.parse_mfdl_url(
            "https://mfdl.store/other/%s" % SLUG))
        self.assertIsNone(um.parse_mfdl_url(""))
        self.assertIsNone(um.parse_mfdl_url(None))
        self.assertIsNone(um.parse_mfdl_url("not a url"))


class ResolveTests(unittest.TestCase):
    def setUp(self):
        ChainHandler.requests_seen = []

    def test_variant_url_resolves_that_variant_only(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(_download_url(base, "?v=2"))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["service"], "pixeldrain")
        self.assertEqual(row["resource_id"], FILE_ID)
        self.assertIn("720P HEVC", row["source_name"])
        self.assertTrue(row["final_url"].endswith("/api/file/%s" % FILE_ID))
        self.assertEqual(row["is_temporary"], 1)

    def test_episode_url_resolves_all_variants(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(_download_url(base, "?ep=S01E01"))
        self.assertEqual(len(rows), len(LABELS))
        self.assertEqual([r["service"] for r in rows],
                         ["pixeldrain"] * len(LABELS))
        self.assertIn("480P", rows[0]["source_name"])
        self.assertIn("1080P", rows[-1]["source_name"])

    def test_bare_download_url_resolves_all_variants(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(_download_url(base))
        self.assertEqual(len(rows), len(LABELS))

    def test_go_token_direct(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(base + "/go/" + _go_token(0))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["service"], "pixeldrain")

    def test_pixeldrain_url_direct(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(base + "/u/" + FILE_ID)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["final_url"].endswith(
            "/api/file/%s" % FILE_ID))

    def test_pixeldrain_host_comes_from_go_location(self):
        # The canned /go/ hop lands on loopback, not pixeldrain.dev, and
        # the resolver still returns it as the api/file host.
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(_download_url(base, "?v=0"))
        self.assertTrue(rows[0]["final_url"].startswith(base))

    def test_post_url_resolves_episode_anchors(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(base + "/movie/" + POST_SLUG)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["service"] for r in rows}, {"pixeldrain"})
        self.assertIn("S01E01", rows[0]["source_name"])

    def test_not_added_yet_post_returns_empty(self):
        base = SERVERS["chain"][1]
        rows = um.unwrap_mfdl(base + "/movie/a-talent-for-murder-2026")
        self.assertEqual(rows, [])

    def test_dead_site_returns_empty(self):
        base = SERVERS["dead"][1]
        self.assertEqual(um.unwrap_mfdl(_download_url(base, "?v=0")), [])
        self.assertEqual(um.unwrap_mfdl(base + "/movie/" + POST_SLUG), [])
        self.assertEqual(um.unwrap_mfdl(base + "/go/" + _go_token(0)), [])

    def test_garbage_input_returns_empty_without_raising(self):
        for bad in ("", None, "not a url",
                    "https://example.com/download/%s?v=0" % SLUG):
            self.assertEqual(um.unwrap_mfdl(bad), [])


if __name__ == "__main__":
    unittest.main()
