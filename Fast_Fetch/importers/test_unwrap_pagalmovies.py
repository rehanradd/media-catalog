#!/usr/bin/env python3
"""
Offline tests for unwrap_pagalmovies.py — the pmfiles + VidCloud/md2stream
resolvers.

Everything here runs against a ThreadingHTTPServer on 127.0.0.1 with an
ephemeral port; no third-party network traffic at all. The canned chains
mirror the LIVE chains measured 2026-12-09 from Oracle VM egress (see
unwrap_pagalmovies.py docstring; file 22351, Cylender BTS 480p):

Route A (pmfiles):
    GET /file/22351/<slug>.mp4.html     200, <a href="/server/22351/...">
    GET /server/22351/<slug>.html      200
    GET /download/22351 (Referer: server page)
                                       302 -> /files/22351/<name>.mp4
    Range bytes=0-0 on the file        206 video/mp4
    GET /download/22351 (no Referer)   302 -> / (homepage bounce)

Route B (VidCloud -> md2stream R2):
    GET /download/22351/vidcloud (Referer: server page)
                                       302 -> /s/tC2gKD3o
    GET /s/tC2gKD3o                    200, /d/tC2gKD3o/watch_online href
    GET /d/tC2gKD3o/watch_online       302 -> /__vega_bridge/link/<token>
    GET /__vega_bridge/...             302 -> /online.php?file=<name>
    GET /online.php                    302 -> /nf/index.php?videoUrl=<file>
    Range bytes=0-0 on the videoUrl    206 video/mp4

Live (not asserted here — network-dependent, recorded for the record):
    pmfiles: Range 206 video/mp4, bytes 0-1023/188636572.
    R2: Range 206 video/mp4, bytes 0-1023/188638239.

The one thing the canned chain cannot reproduce is the live host hop
(pagalmovies.garden -> flash.pmfiles.vip / one.vidcloud.casa / R2 pub
host): the local server is one host, so the downstream hop is simulated
as a path hop and the test server's netloc is added to SITE_HOSTS for the
duration of the suite. Host validation itself is still tested against the
production set — and the R2 host is proven to come from the videoUrl
param, because the canned videoUrl points at loopback and the resolver
still returns it.

Run from the repo root:  python3 -S Fast_Fetch/importers/test_unwrap_pagalmovies.py
"""

from __future__ import annotations

import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unwrap_pagalmovies as up  # noqa: E402

FILE_ID = "22351"
SLUG = "Cylender-BTS-2026-MoodX-Original-Hindi-Short-Film-480p-HDRip"
FILE_PATH = f"/file/{FILE_ID}/{SLUG}.mp4.html"
SERVER_PATH = f"/server/{FILE_ID}/{SLUG}.html"
MP4_NAME = "Cylender BTS 2026 MoodX Original Hindi Short Film 480p HDRip.mp4"
MP4_PATH = "/files/22351/" + urllib.parse.quote(MP4_NAME)
R2_PATH = "/r2/" + urllib.parse.quote(
    "Cylender.BTS.2026.MoodX.Original.Hindi.Short.Film.480p.HDRip.mp4")
MP4_BODY = b"\x00\x00\x00\x18ftypmp42" + b"m" * 100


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
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Range", "bytes 0-0/188636572")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(MP4_BODY[:1])
            return
        self._send(200, MP4_BODY, "video/mp4")

    def _has_server_referer(self):
        referer = self.headers.get("Referer") or ""
        return f"/server/{FILE_ID}/" in referer


class ChainHandler(_CountingHandler):
    """Both live routes, canned on one host."""

    def do_GET(self):  # noqa: N802 - handler name is the http.server contract
        self._record()
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        path = parts.path
        if path == f"/file/{FILE_ID}/{SLUG}.mp4.html":
            body = ('<html><body><a href="%s">Download Via Server</a>'
                    "</body></html>" % SERVER_PATH).encode()
            self._send(200, body)
        elif path in (SERVER_PATH, f"/server/{FILE_ID}/"):
            self._send(200, b"<html><body>server page</body></html>")
        elif path == f"/download/{FILE_ID}":
            if not self._has_server_referer():
                self._redirect("/")
                return
            self._redirect(MP4_PATH)
        elif path == f"/download/{FILE_ID}/vidcloud":
            if not self._has_server_referer():
                self._redirect("/")
                return
            self._redirect("/s/tC2gKD3o")
        elif path == "/s/tC2gKD3o":
            body = ('<html><body><a href="/d/tC2gKD3o/watch_online">'
                    "Watch Online</a></body></html>").encode()
            self._send(200, body)
        elif path == "/d/tC2gKD3o/watch_online":
            self._redirect("/__vega_bridge/link/TOKEN123?provider=watch_online")
        elif path == "/__vega_bridge/link/TOKEN123":
            self._redirect("/online.php?file=" + urllib.parse.quote(MP4_NAME))
        elif path == "/online.php":
            base = "http://127.0.0.1:%d" % self.server.server_address[1]
            video_url = base + R2_PATH
            loc = "/nf/index.php?videoUrl=" + urllib.parse.quote(
                video_url, safe="")
            self._redirect(loc)
        elif path == "/nf/index.php":
            # The resolver reads videoUrl off this redirect and never
            # fetches the nf page itself; a 200 here is unreachable.
            self._send(200, b"nf page")
        elif path == "/":
            self._send(200, b"<html><body>homepage</body></html>")
        elif path in (MP4_PATH, R2_PATH):
            self._serve_media()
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
    # The canned chain runs on loopback, not a pagalmovies host: admit this
    # one test netloc so the follow logic is exercised end to end.
    for _srv, base in SERVERS.values():
        up.SITE_HOSTS = up.SITE_HOSTS | {urllib.parse.urlsplit(base).netloc}


def tearDownModule():
    for srv, _base in SERVERS.values():
        srv.shutdown()
        srv.server_close()


def _file_url(base):
    return base + FILE_PATH


class ParseTests(unittest.TestCase):
    def test_valid_file_url(self):
        url = f"https://www.pagalmovies.garden/file/{FILE_ID}/{SLUG}.mp4.html"
        parsed = up.parse_pagalmovies_url(url)
        self.assertEqual(parsed, {"id": FILE_ID, "kind": "file",
                                  "route": None, "slug": SLUG,
                                  "host": "www.pagalmovies.garden",
                                  "scheme": "https"})

    def test_valid_server_and_download_urls(self):
        self.assertEqual(
            up.parse_pagalmovies_url(
                f"https://www.pagalmovies.fit/server/{FILE_ID}/{SLUG}.html")["kind"],
            "server")
        parsed = up.parse_pagalmovies_url(
            f"https://www.pagalmovies.garden/download/{FILE_ID}/vidcloud")
        self.assertEqual((parsed["kind"], parsed["route"]),
                         ("download", "vidcloud"))
        parsed = up.parse_pagalmovies_url(
            f"https://www.pagalmovies.casa/download/{FILE_ID}")
        self.assertEqual((parsed["kind"], parsed["route"]),
                         ("download", None))

    def test_all_live_hosts_accepted(self):
        for host in ("pagalmovies.garden", "www.pagalmovies.fit",
                     "www.pagalmovies.casa", "www.pagalmovies.com.co"):
            self.assertTrue(up.is_pagalmovies_url(
                f"https://{host}/download/{FILE_ID}"), host)

    def test_wrong_host_path_and_garbage_rejected(self):
        self.assertIsNone(up.parse_pagalmovies_url(
            "https://example.com/download/22351"))
        self.assertIsNone(up.parse_pagalmovies_url(
            "https://www.pagalmovies.garden/movie/22351/x.html"))
        self.assertIsNone(up.parse_pagalmovies_url(
            "https://www.pagalmovies.garden/download/abc"))
        self.assertIsNone(up.parse_pagalmovies_url(""))
        self.assertIsNone(up.parse_pagalmovies_url(None))
        self.assertIsNone(up.parse_pagalmovies_url("not a url"))


class ResolveTests(unittest.TestCase):
    def setUp(self):
        ChainHandler.requests_seen = []

    def test_pmfiles_route_from_file_url(self):
        base = SERVERS["chain"][1]
        rows = up.unwrap_pmfiles(_file_url(base))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["service"], "pmfiles")
        self.assertEqual(row["resource_id"], FILE_ID)
        self.assertEqual(row["source_url"], _file_url(base))
        self.assertTrue(urllib.parse.urlsplit(row["final_url"]).path.endswith(
            ".mp4"))
        self.assertEqual(row["is_temporary"], 1)

    def test_vidcloud_route_from_file_url(self):
        base = SERVERS["chain"][1]
        rows = up.unwrap_vidcloud(_file_url(base))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["service"], "vidcloud")
        self.assertEqual(row["resource_id"], FILE_ID)
        # The R2 host comes from the videoUrl param, not a constant: the
        # canned chain mints it on loopback and the resolver returns it.
        self.assertTrue(row["final_url"].startswith(base))
        self.assertTrue(urllib.parse.urlsplit(row["final_url"]).path.endswith(
            ".mp4"))
        self.assertEqual(row["is_temporary"], 1)

    def test_both_routes_from_download_url(self):
        base = SERVERS["chain"][1]
        rows = up.unwrap_pagalmovies(base + f"/download/{FILE_ID}")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["service"] for r in rows},
                         {"pmfiles", "vidcloud"})

    def test_vidcloud_route_from_vidcloud_url(self):
        base = SERVERS["chain"][1]
        rows = up.unwrap_vidcloud(base + f"/download/{FILE_ID}/vidcloud")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["service"], "vidcloud")

    def test_dead_site_returns_empty(self):
        base = SERVERS["dead"][1]
        self.assertEqual(up.unwrap_pmfiles(base + FILE_PATH), [])
        self.assertEqual(up.unwrap_vidcloud(base + FILE_PATH), [])
        self.assertEqual(up.unwrap_pagalmovies(base + FILE_PATH), [])

    def test_garbage_input_returns_empty_without_raising(self):
        for bad in ("", None, "not a url",
                    "https://example.com/download/22351"):
            self.assertEqual(up.unwrap_pmfiles(bad), [])
            self.assertEqual(up.unwrap_vidcloud(bad), [])
            self.assertEqual(up.unwrap_pagalmovies(bad), [])


class GateTests(unittest.TestCase):
    """The /download/ hop without an on-site Referer bounces to the
    homepage — the resolver must return [], never the homepage URL."""

    def test_download_without_referer_bounces(self):
        import urllib.request
        base = SERVERS["chain"][1]
        # Direct proof the canned gate behaves like the live one.
        req = urllib.request.Request(base + f"/download/{FILE_ID}")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.geturl(), base + "/")

    def test_bare_download_url_uses_server_page_referer(self):
        # A stored /download/<id> URL has no slug: the resolver fetches
        # /server/<id>/ itself and uses it as the Referer.
        base = SERVERS["chain"][1]
        rows = up.unwrap_pmfiles(base + f"/download/{FILE_ID}")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["service"], "pmfiles")


if __name__ == "__main__":
    unittest.main()
