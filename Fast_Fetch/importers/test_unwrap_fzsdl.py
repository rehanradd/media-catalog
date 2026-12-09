#!/usr/bin/env python3
"""
Offline tests for unwrap_fzsdl.py — the fzsdl.xyz -> R2 + fffast ->
Google Drive resolver.

Everything here runs against a ThreadingHTTPServer on 127.0.0.1 with an
ephemeral port; no third-party network traffic at all. The canned chains
mirror the LIVE chains measured 2026-12-09 from Oracle VM egress (see
unwrap_fzsdl.py docstring; How to Rob a Bank 2026, 480p-HEVC):

Cloud page (fzsdl.xyz/cloud/<id>):
    <a href="<R2 URL>">Cloud Direct - (442.38 MB)</a>
    <a href="<fffast zdownload URL>">Direct Download (10Gbps) - ...</a>
    <a href="<hubcloud>">Download - HubCloud</a>   (decoy, ignored)
    Range bytes=0-0 on the R2 URL        206 video/x-matroska
    GET /zdownload.php?id=...           302 -> /gdrive/<token>
    Range bytes=0-0 on the target       200 video/mkv (googleusercontent
                                        ignores Range; probe reads 1 byte)

Post page (mfilmyzilla.in):
    <div class="dlink dl"><a href=".../cloud/<id>">
        <div class="dll">Download 440Mb {480p-HEVC}</div></a></div>
    one anchor per quality; the {tag} is the quality.

Live (not asserted here — network-dependent, recorded for the record):
    R2: Range 206 video/x-matroska, bytes 0-1023/463874399.
    fffast: 301 -> video-downloads.googleusercontent.com; Range probe
        200 video/mkv, content-length 463874399 (same file).

The one thing the canned chain cannot reproduce is the live host hop
(fzsdl.xyz -> pub-*.r2.dev / video-downloads.googleusercontent.com):
the local server is one host, so the downstream hops are simulated as
path hops and the test server's netloc is added to FZSDL_HOSTS /
POST_HOSTS / FFFAST_TARGET_HOSTS for the duration of the suite. Host
validation itself is still tested against the production sets — and the
R2 host is proven to come from the cloud page's own href, because the
canned href points at loopback and the resolver still returns it.

Run from the repo root:  python3 -S Fast_Fetch/importers/test_unwrap_fzsdl.py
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

import unwrap_fzsdl as uf  # noqa: E402

CLOUD_ID = "7OMzuVp1qE"
CLOUD_ID_2 = "taIE1tHa1a"
MKV_NAME = ("(FilmyFly.CA) How to Rob a Bank (2026) (Hindi + English) "
            "Dual Audio Hollywood Movie HEVC 480p ESub.mkv")
MKV_BODY = b"\x1a\x45\xdf\xa3" + b"m" * 100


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

    def _serve_media(self, content_type="video/x-matroska", total=463874399):
        if self.headers.get("Range") == "bytes=0-0":
            self.send_response(206)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Range", "bytes 0-0/%d" % total)
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(MKV_BODY[:1])
            return
        self._send(200, MKV_BODY, content_type)


class ChainHandler(_CountingHandler):
    """Both live routes, canned on one host."""

    def _base(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def _cloud_page(self, cloud_id):
        base = self._base()
        r2 = (base + "/r2/yq79bs/" + urllib.parse.quote(MKV_NAME)
              + "?expired=X.1&amp;userid=2&amp;vaid=X.2")
        ff = base + "/zdownload.php?id=TOKEN123&amp;token=TOK"
        return ('<html><body><div class="info">File Size: '
                "<strong>442.38 MB</strong></div>"
                '<a href="%s" class="button">Cloud Direct - (442.38 MB)</a>'
                '<a href="%s" class="button">Direct Download (10Gbps) - '
                "(442.38 MB)</a>"
                '<a href="%s/hubcloud/x" class="button">Download - '
                "HubCloud</a></body></html>" % (r2, ff, base)).encode()

    def do_GET(self):  # noqa: N802 - handler name is the http.server contract
        self._record()
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        path = parts.path
        if path in ("/cloud/%s" % CLOUD_ID, "/cloud/%s" % CLOUD_ID_2):
            cloud_id = path.split("/")[-1]
            self._send(200, self._cloud_page(cloud_id))
        elif path.startswith("/r2/"):
            self._serve_media()
        elif path == "/zdownload.php":
            self._redirect("/gdrive/TOKEN123")
        elif path == "/gdrive/TOKEN123":
            # googleusercontent ignores Range and answers 200.
            if self.headers.get("Range") == "bytes=0-0":
                self.send_response(200)
                self.send_header("Content-Type", "video/mkv")
                self.send_header("Content-Length", "463874399")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="%s"' % MKV_NAME)
                self.end_headers()
                self.wfile.write(MKV_BODY[:1])
                return
            self._send(200, MKV_BODY, "video/mkv")
        elif path == "/how-to-rob-a-bank-2026.html":
            base = self._base()
            body = ('<html><body><div class="download-area">'
                    '<div class="dlink dl"><a href="%s/cloud/%s">'
                    '<div class="dll">Download 440Mb {480p-HEVC}</div></a>'
                    "</div>"
                    '<div class="dlink dl"><a href="%s/cloud/%s">'
                    '<div class="dll">Download 730Mb {720p-HEVC}</div></a>'
                    "</div></div></body></html>"
                    % (base, CLOUD_ID, base, CLOUD_ID_2)).encode()
            self._send(200, body)
        elif path == "/no-links.html":
            self._send(200, b"<html><body>no download links here</body></html>")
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
    # The canned chain runs on loopback, not fzsdl.xyz / R2 /
    # googleusercontent: admit this one test netloc so the follow logic
    # is exercised end to end.
    for _srv, base in SERVERS.values():
        netloc = urllib.parse.urlsplit(base).netloc
        uf.FZSDL_HOSTS = uf.FZSDL_HOSTS | {netloc}
        uf.POST_HOSTS = uf.POST_HOSTS | {netloc}
        uf.FFFAST_HOSTS = uf.FFFAST_HOSTS | {netloc}
        uf.FFFAST_TARGET_HOSTS = uf.FFFAST_TARGET_HOSTS | {netloc}


def tearDownModule():
    for srv, _base in SERVERS.values():
        srv.shutdown()
        srv.server_close()


def _cloud_url(base, cloud_id=CLOUD_ID):
    return base + "/cloud/" + cloud_id


class ParseTests(unittest.TestCase):
    def test_valid_cloud_url(self):
        parsed = uf.parse_fzsdl_url("https://fzsdl.xyz/cloud/%s" % CLOUD_ID)
        self.assertEqual(parsed, {"kind": "cloud", "cloud_id": CLOUD_ID,
                                  "slug": None, "host": "fzsdl.xyz",
                                  "scheme": "https"})

    def test_valid_fffast_r2_and_post_urls(self):
        self.assertEqual(
            uf.parse_fzsdl_url(
                "https://fffast.filesdl.in/zdownload.php?id=X")["kind"],
            "fffast")
        parsed = uf.parse_fzsdl_url(
            "https://pub-35244532857443728bcd0ba8811fde5e.r2.dev/yq79bs/"
            "file.mkv?expired=1")
        self.assertEqual(parsed["kind"], "r2")
        parsed = uf.parse_fzsdl_url(
            "https://mfilmyzilla.in/how-to-rob-a-bank-2026.html")
        self.assertEqual((parsed["kind"], parsed["slug"]),
                         ("post", "how-to-rob-a-bank-2026"))

    def test_all_live_hosts_accepted(self):
        for host in ("fzsdl.xyz", "mfilmyzilla.in", "thefilmyzilla.in"):
            url = ("https://%s/cloud/%s" % (host, CLOUD_ID)
                   if "fzsdl" in host else
                   "https://%s/how-to-rob-a-bank-2026.html" % host)
            self.assertTrue(uf.is_fzsdl_url(url), host)

    def test_cloud_mirror_labels(self):
        body = ('<a href="https://x.r2.dev/f.mkv">Cloud Direct - (1 MB)</a>'
                '<a href="https://fffast.filesdl.in/zdownload.php?id=1">'
                "Direct Download (10Gbps) - (1 MB)</a>"
                '<a href="https://hubcloud.mov/drive/x">Download - HubCloud</a>')
        mirrors = uf._cloud_mirrors(body, "https://fzsdl.xyz/cloud/abc")
        self.assertEqual(set(mirrors), {"r2", "fffast"})
        self.assertIn("r2.dev", mirrors["r2"])
        self.assertIn("zdownload.php", mirrors["fffast"])

    def test_wrong_host_path_and_garbage_rejected(self):
        self.assertIsNone(uf.parse_fzsdl_url(
            "https://example.com/cloud/%s" % CLOUD_ID))
        self.assertIsNone(uf.parse_fzsdl_url(
            "https://fzsdl.xyz/other/%s" % CLOUD_ID))
        self.assertIsNone(uf.parse_fzsdl_url(
            "https://pub-abc.r2.dev/yq79bs/file.txt"))
        self.assertIsNone(uf.parse_fzsdl_url(""))
        self.assertIsNone(uf.parse_fzsdl_url(None))
        self.assertIsNone(uf.parse_fzsdl_url("not a url"))


class ResolveTests(unittest.TestCase):
    def setUp(self):
        ChainHandler.requests_seen = []

    def test_cloud_url_resolves_both_routes_fastest_first(self):
        base = SERVERS["chain"][1]
        rows = uf.unwrap_fzsdl(_cloud_url(base))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["service"] for r in rows}, {"fzsdl", "gdrive"})
        self.assertEqual(rows[0]["resource_id"], CLOUD_ID)
        self.assertEqual(rows[0]["is_temporary"], 1)

    def test_r2_row_comes_from_cloud_page_href(self):
        # The canned R2 href points at loopback, not an r2.dev host, and
        # the resolver still returns it as the file.
        base = SERVERS["chain"][1]
        rows = uf.unwrap_fzsdl(_cloud_url(base))
        r2_rows = [r for r in rows if r["service"] == "fzsdl"]
        self.assertEqual(len(r2_rows), 1)
        self.assertTrue(r2_rows[0]["final_url"].startswith(base))
        self.assertTrue(r2_rows[0]["final_url"].endswith(".mkv?expired=X.1&userid=2&vaid=X.2"))

    def test_fffast_row_lands_on_google_drive(self):
        base = SERVERS["chain"][1]
        rows = uf.unwrap_fzsdl(_cloud_url(base))
        gd_rows = [r for r in rows if r["service"] == "gdrive"]
        self.assertEqual(len(gd_rows), 1)
        self.assertTrue(gd_rows[0]["final_url"].startswith(base + "/gdrive/"))

    def test_fffast_url_direct(self):
        base = SERVERS["chain"][1]
        rows = uf.unwrap_fzsdl(base + "/zdownload.php?id=TOKEN123&token=TOK")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["service"], "gdrive")

    def test_bare_r2_url_needs_r2_dev_host(self):
        base = SERVERS["chain"][1]
        r2_url = (base + "/r2/yq79bs/"
                  + urllib.parse.quote(MKV_NAME) + "?expired=X.1")
        # A bare R2 file URL needs an r2.dev host to parse; the canned
        # one is loopback, so it is refused — the cloud page is the entry.
        self.assertEqual(uf.unwrap_fzsdl(r2_url), [])

    def test_post_url_resolves_one_row_per_quality(self):
        base = SERVERS["chain"][1]
        rows = uf.unwrap_fzsdl(base + "/how-to-rob-a-bank-2026.html")
        self.assertEqual(len(rows), 2)
        self.assertIn("480p-HEVC", rows[0]["source_name"])
        self.assertIn("720p-HEVC", rows[1]["source_name"])

    def test_post_without_cloud_anchors_returns_empty(self):
        base = SERVERS["chain"][1]
        self.assertEqual(uf.unwrap_fzsdl(base + "/no-links.html"), [])

    def test_dead_site_returns_empty(self):
        base = SERVERS["dead"][1]
        self.assertEqual(uf.unwrap_fzsdl(_cloud_url(base)), [])
        self.assertEqual(
            uf.unwrap_fzsdl(base + "/how-to-rob-a-bank-2026.html"), [])

    def test_garbage_input_returns_empty_without_raising(self):
        for bad in ("", None, "not a url",
                    "https://example.com/cloud/%s" % CLOUD_ID):
            self.assertEqual(uf.unwrap_fzsdl(bad), [])


if __name__ == "__main__":
    unittest.main()
