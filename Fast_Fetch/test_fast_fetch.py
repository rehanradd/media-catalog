#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Resolve-output validation core tests (self-healing Branch 1).

Covers the checker-only port in ``fast_fetch.py``:
  * ``verify_media_bytes`` — pure byte sniffing, ported from the
    movie-downloader script's ``is_video_bytes`` (same rules, same
    order).
  * ``probe_media_bytes`` — the Range probe, ported from the script's
    ``probe_bytes`` (first 4 KB, ``(ok, total_size_or_None)``).

Offline: no network — the probe tests fake ``urlopen``. No production
DB. The checker has no callers yet (Branch 2 hooks it into the
stage-2 probe, the resolved-cache bank and pool banking); this suite
proves the port before anything depends on it.
"""

from __future__ import annotations

import io
import pathlib
import sqlite3
import ssl
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fast_fetch as ff  # noqa: E402

# Real container heads (first bytes only — the checker never reads past
# the first 512 bytes for the HTML rules, and magic lives in the head).
MKV_HEAD = b"\x1a\x45\xdf\xa3\x42\x82\x84\x01\x02\x03\x04\x05\x06\x07"
MP4_HEAD = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
AVI_HEAD = b"RIFF\x24\x00\x00\x00AVI LIST\x00\x00\x00\x00"
HLS_HEAD = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n"
HTML_PAGE = (b"<!DOCTYPE html><html><head><title>404 Not Found</title>"
             b"</head><body><h1>Not Found</h1></body></html>")
HTML_NO_DOCTYPE = (b"<html><head><title>Error</title></head>"
                   b"<body>Something went wrong</body></html>")
HTML_TITLE_ONLY = b"\x00\x01\x02\x03<title>Gateway Timeout</title>" + b"x" * 64


class TestVerifyMediaBytes(unittest.TestCase):
    """Table-driven byte sniffing: magic wins, HTML loses, the
    Content-Type is only the first word, never the verdict alone."""

    def test_mkv_ebml_magic_accepted(self):
        self.assertTrue(ff.verify_media_bytes(MKV_HEAD, "video/x-matroska"))
        self.assertTrue(ff.verify_media_bytes(MKV_HEAD, "application/octet-stream"))
        # Magic beats a lying Content-Type: text/* is rejected first.
        self.assertFalse(ff.verify_media_bytes(MKV_HEAD, "text/html"))

    def test_mp4_ftyp_at_offset_4_accepted(self):
        self.assertTrue(ff.verify_media_bytes(MP4_HEAD, "video/mp4"))
        self.assertTrue(ff.verify_media_bytes(MP4_HEAD, "application/mp4"))
        # ftyp needs 8 bytes to be read; a truncated prefix is not magic.
        self.assertFalse(ff.verify_media_bytes(b"\x00\x00\x00\x18fty", ""))

    def test_avi_riff_accepted(self):
        self.assertTrue(ff.verify_media_bytes(AVI_HEAD, "video/avi"))
        # RIFF without the AVI marker at offset 8 is not an AVI.
        self.assertFalse(ff.verify_media_bytes(b"RIFF\x24\x00\x00\x00WAVE", ""))

    def test_hls_manifest_accepted(self):
        self.assertTrue(ff.verify_media_bytes(HLS_HEAD, "application/vnd.apple.mpegurl"))
        self.assertTrue(ff.verify_media_bytes(HLS_HEAD, "application/x-mpegURL"))
        # Leading whitespace is stripped before the #EXTM3U check.
        self.assertTrue(ff.verify_media_bytes(b"  \n" + HLS_HEAD, ""))

    def test_html_page_rejected_whatever_the_type_claims(self):
        # An error page with an honest text/html type.
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "text/html"))
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "text/html; charset=utf-8"))
        # The same page served with a video-ish type is still HTML: the
        # body check runs regardless of what the server claims.
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "video/mp4"))
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "application/octet-stream"))
        self.assertFalse(ff.verify_media_bytes(HTML_NO_DOCTYPE, "text/html"))

    def test_title_in_first_512_bytes_rejected(self):
        # No <html> start, but a <title> inside the first 512 bytes.
        self.assertFalse(ff.verify_media_bytes(HTML_TITLE_ONLY, "application/octet-stream"))
    def test_title_past_512_bytes_is_out_of_the_sniff_window(self):
        # A <title> past the first 512 bytes is not seen by the check,
        # so the generic octet-stream accept applies.
        self.assertTrue(ff.verify_media_bytes(
            b"x" * 600 + b"<title>late</title>", "application/octet-stream"))

    def test_html_as_mkv_regression(self):
        """v2.0.0 incident: an HTML bridge/landing page was saved as
        .mkv and reported success. The URL said .mkv; the bytes said
        HTML. The bytes win — this test must fail if the check is
        removed, and it pins the exact shape of the bug: a 200 + HTML
        body behind a video filename.
        """
        # The file the mirror served for "film-720p.mkv".
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "text/html"))
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, "video/x-matroska"))
        # And the same page served with no Content-Type at all.
        self.assertFalse(ff.verify_media_bytes(HTML_PAGE, ""))

    def test_empty_body_rejected(self):
        self.assertFalse(ff.verify_media_bytes(b"", "video/mp4"))
        self.assertFalse(ff.verify_media_bytes(b"", ""))
        self.assertFalse(ff.verify_media_bytes(None, "video/mp4"))

    def test_generic_octet_stream_without_magic_accepted(self):
        # Some hosts serve video with a generic type and no sniffable
        # header; the advertised-size check (Branch 2) is the backstop.
        self.assertTrue(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64,
                                              "application/octet-stream"))
        self.assertTrue(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64,
                                              "binary/octet-stream"))

    def test_unknown_type_without_magic_rejected(self):
        self.assertFalse(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64, ""))
        self.assertFalse(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64,
                                              "application/json"))

    def test_video_type_without_magic_accepted(self):
        self.assertTrue(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64, "video/mp4"))
        self.assertTrue(ff.verify_media_bytes(b"\x00\x01\x02\x03" * 64,
                                              "application/x-matroska"))

    def test_xhtml_rejected_like_text(self):
        self.assertFalse(ff.verify_media_bytes(MKV_HEAD, "application/xhtml+xml"))


class _FakeResp:
    """Minimal urlopen response: status, headers, a body, read(n)."""

    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self._body = io.BytesIO(body)

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen_factory(resp=None, exc=None, seen=None):
    def _open(req, timeout=None):
        if seen is not None:
            seen.append(req)
        if exc is not None:
            raise exc
        return resp
    return _open


class TestProbeMediaBytes(unittest.TestCase):
    """The Range probe, with urlopen faked — no network, ever."""

    def test_206_mkv_returns_ok_and_total(self):
        resp = _FakeResp(206, {"Content-Range": "bytes 0-4095/1432132599",
                               "Content-Type": "video/x-matroska",
                               "Accept-Ranges": "bytes"}, MKV_HEAD)
        seen = []
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp, seen=seen)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertTrue(ok)
        self.assertEqual(total, 1432132599)
        self.assertEqual(seen[0].get_header("Range"), "bytes=0-4095")

    def test_200_hls_manifest_returns_ok(self):
        resp = _FakeResp(200, {"Content-Type": "application/vnd.apple.mpegurl",
                               "Content-Length": "1180"}, HLS_HEAD)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/master.m3u8")
        self.assertTrue(ok)
        self.assertEqual(total, 1180)

    def test_probe_rejects_html_served_at_mkv_url(self):
        """The v2.0.0 incident at the probe level: the mirror answered
        HTTP 200 for a .mkv URL, but the first 4 KB were the site's
        homepage HTML. The probe must say no — the URL ending in .mkv
        proves nothing.
        """
        resp = _FakeResp(200, {"Content-Type": "text/html",
                               "Content-Length": str(len(HTML_PAGE))}, HTML_PAGE)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, total = ff.probe_media_bytes(
                "https://mirror.example.com/film-720p.mkv")
        self.assertFalse(ok)
        self.assertEqual(total, len(HTML_PAGE))

    def test_lying_content_type_still_rejected_by_bytes(self):
        resp = _FakeResp(200, {"Content-Type": "video/mp4",
                               "Content-Length": str(len(HTML_PAGE))}, HTML_PAGE)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, _total = ff.probe_media_bytes("https://cdn.example.com/f.mp4")
        self.assertFalse(ok)

    def test_non_200_206_status_is_not_video(self):
        resp = _FakeResp(302, {"Content-Type": "video/mp4"}, MKV_HEAD)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertFalse(ok)
        self.assertIsNone(total)

    def test_http_error_returns_false_with_total(self):
        err = urllib.error.HTTPError(
            "https://cdn.example.com/f.mkv", 404, "Not Found",
            {"Content-Range": "bytes */987654"}, io.BytesIO(b""))
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(exc=err)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertFalse(ok)
        self.assertEqual(total, 987654)

    def test_transport_failure_never_raises(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(
                            exc=urllib.error.URLError("conn refused"))):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertFalse(ok)
        self.assertIsNone(total)

    def test_garbage_content_length_gives_total_none_not_failure(self):
        resp = _FakeResp(206, {"Content-Range": "",
                               "Content-Length": "not-a-number",
                               "Content-Type": "video/x-matroska"}, MKV_HEAD)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertTrue(ok)
        self.assertIsNone(total)

    def test_unreadable_body_is_not_video(self):
        class _BadResp(_FakeResp):
            def read(self, n=-1):
                raise OSError("short read")
        resp = _BadResp(200, {"Content-Type": "video/x-matroska",
                              "Content-Length": "1432132599"}, MKV_HEAD)
        with mock.patch("urllib.request.urlopen",
                        side_effect=_fake_urlopen_factory(resp)):
            ok, total = ff.probe_media_bytes("https://cdn.example.com/f.mkv")
        self.assertFalse(ok)
        self.assertEqual(total, 1432132599)


class TestStage2MediaBytesGate(unittest.TestCase):
    """Hook 1 (Branch 2): the trusted-verdict gate refuses non-media.

    ``_verdict_from_unwrap`` maps a `verify=True` unwrapper's own verdict
    to a stage-2 verdict. The unwrapper already Range-probed the byte
    endpoint with the headers the host requires, so its verdict IS the
    gate evidence — but a text/* Content-Type is never media, and an
    HTML shell served with a video-ish type must not sail through on
    the unwrapper's "active" word alone. The named regression below is
    the v2.0.0 incident: HTML saved as .mkv and reported success.
    """

    def _verdict(self, **over):
        verdict = {"status": "active",
                   "final_url": "https://media.example.test/file.mkv",
                   "content_type": "video/mp4",
                   "http_status": 206, "size_bytes": 1432132599}
        verdict.update(over)
        return ff._verdict_from_unwrap(verdict)

    def test_html_as_mkv_regression(self):
        # v2.0.0: an HTML page at a .mkv URL was banked and served as a
        # file. An unwrapper that says "active" with a text/html
        # Content-Type is refused — the gate discards the candidate and
        # failover proceeds, instead of handing ExoPlayer a page.
        got = self._verdict(content_type="text/html")
        self.assertFalse(got["ok"])
        self.assertEqual(got["failure"], "html_shell")
        self.assertIsNone(got["kind"])

    def test_text_plain_refused(self):
        got = self._verdict(content_type="text/plain")
        self.assertFalse(got["ok"])
        self.assertEqual(got["failure"], "html_shell")

    def test_xhtml_refused(self):
        got = self._verdict(content_type="application/xhtml+xml")
        self.assertFalse(got["ok"])
        self.assertEqual(got["failure"], "html_shell")

    def test_html_at_m3u8_url_refused(self):
        # A .m3u8 suffix must not save an HTML error page: the refusal
        # runs before the playlist test.
        got = self._verdict(
            content_type="text/html; charset=utf-8",
            final_url="https://media.example.test/master.m3u8")
        self.assertFalse(got["ok"])
        self.assertEqual(got["failure"], "html_shell")

    def test_real_mp4_accepted(self):
        got = self._verdict()
        self.assertTrue(got["ok"])
        self.assertEqual(got["kind"], "file")
        self.assertTrue(got["resumable"])
        self.assertEqual(got["size"], 1432132599)

    def test_hls_master_accepted(self):
        got = self._verdict(
            content_type="application/vnd.apple.mpegurl",
            final_url="https://media.example.test/master.m3u8",
            http_status=200, size_bytes=None)
        self.assertTrue(got["ok"])
        self.assertEqual(got["kind"], "playlist")

    def test_octet_stream_file_accepted(self):
        # The unwrapper probed the bytes; a generic type with no
        # contradiction is still a file — the checker trusts it exactly
        # as Branch 1 does. Only a text/* type is refused here.
        got = self._verdict(content_type="application/octet-stream")
        self.assertTrue(got["ok"])
        self.assertEqual(got["kind"], "file")


class TestWinnerExpiry(unittest.TestCase):
    """``_winner_expiry`` (self-healing Branch 5): a Stage-1 sibling
    failover winner's freshness is derived off the winner URL itself —
    never inherited from the original row. A future derived expiry
    banks; a stillborn one clears as stale; a URL with no lifetime
    clears as no-directive."""

    NOW = 1795780800  # 2026-11-27T12:00:00Z
    R2_URL = ("https://pub-5703108c07374cf4bf82a6a6e2041364.r2.dev/abc123"
              "?X-Amz-Date=20261127T120000Z&X-Amz-Expires=28800")
    GOOGLE_URL = "https://video-downloads.googleusercontent.com/abc123"
    PERMANENT_URL = "https://pixeldrain.com/api/file/s2yMcLkb"

    def test_r2_winner_banks(self):
        out = ff._winner_expiry(self.R2_URL, now=self.NOW)
        self.assertEqual(out["action"], "bank")
        self.assertEqual(out["expires_at"], self.NOW + 28800)
        self.assertEqual(out["expires_in"], 28800.0)
        self.assertEqual(out["observed_via"], "signed_params")

    def test_google_winner_banks_measured_window(self):
        out = ff._winner_expiry(self.GOOGLE_URL, now=self.NOW)
        self.assertEqual(out["action"], "bank")
        self.assertEqual(out["expires_at"], self.NOW + 900)
        self.assertEqual(out["expires_in"], 900.0)
        self.assertEqual(out["observed_via"], "measured_window")

    def test_permanent_winner_clears_no_directive(self):
        out = ff._winner_expiry(self.PERMANENT_URL, now=self.NOW)
        self.assertEqual(out["action"], "clear_no_directive")
        self.assertIsNone(out["expires_at"])
        self.assertIsNone(out["expires_in"])

    def test_stillborn_winner_clears_stale(self):
        stale = ("https://pub-5703108c07374cf4bf82a6a6e2041364.r2.dev/abc123"
                 "?X-Amz-Date=20261127T000000Z&X-Amz-Expires=3600")
        out = ff._winner_expiry(stale, now=self.NOW)
        self.assertEqual(out["action"], "clear_stale")
        self.assertIsNone(out["expires_at"])
        self.assertIsNone(out["expires_in"])


class UnwrapPixeldrainTests(unittest.TestCase):
    """Item-15 follow-up: the pixeldrain resolver returns the ``?download``
    media URL. The bare ``/api/file/<id>`` form is served for inline
    rendering and the resolved-cache bank's media-bytes probe refuses it
    (item-15 pool re-run: 9 rows resolved, stored:false); ``?download``
    forces the attachment byte transfer — the same form CloudStream's
    HubCloud.kt rule uses for the PixelServer button."""

    def test_viewing_url_becomes_media_url(self):
        url, file_id, is_temp = ff.unwrap_pixeldrain(
            "https://pixeldrain.com/u/AbCdEf12")
        self.assertEqual(url, "https://pixeldrain.com/api/file/AbCdEf12?download")
        self.assertEqual(file_id, "AbCdEf12")
        self.assertEqual(is_temp, 0)

    def test_download_and_direct_forms_become_media_url(self):
        for shape in ("https://pixeldrain.com/d/AbCdEf12",
                      "https://pixeldrain.com/api/file/AbCdEf12",
                      "https://pixeldrain.dev/u/AbCdEf12"):
            with self.subTest(shape=shape):
                url, file_id, _ = ff.unwrap_pixeldrain(shape)
                self.assertEqual(
                    url, "https://pixeldrain.com/api/file/AbCdEf12?download")
                self.assertEqual(file_id, "AbCdEf12")

    def test_media_url_is_idempotent(self):
        url, file_id, _ = ff.unwrap_pixeldrain(
            "https://pixeldrain.com/api/file/AbCdEf12?download")
        self.assertEqual(url, "https://pixeldrain.com/api/file/AbCdEf12?download")
        self.assertEqual(file_id, "AbCdEf12")

    def test_media_url_classifies_direct_not_bridge(self):
        media_url = "https://pixeldrain.com/api/file/AbCdEf12?download"
        self.assertTrue(ff.is_direct_media_url(media_url))
        self.assertFalse(ff.is_bridge_url(media_url))

    def test_unmatched_url_passes_through(self):
        url, _file_id, _ = ff.unwrap_pixeldrain(
            "https://pixeldrain.com/l/someSharedList")
        self.assertEqual(url, "https://pixeldrain.com/l/someSharedList")


class FailoverSiblingIdsTests(unittest.TestCase):
    """`_failover_sibling_ids` (stream-slowness fix, 2026-12-03).

    A download picked one file — the pressed release at the pressed
    quality — so its cross-release ladder is empty: a cross-release
    sibling is a different file, and serving it would silently substitute
    the download (the 3 Dec re-test's 25.59 GB BluRay for a 720p pick).
    A watch caller keeps the full ladder, same quality first.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = pathlib.Path(self.tmp.name) / "siblings.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE releases (id INTEGER PRIMARY KEY,"
            " post_id INTEGER, quality TEXT)")
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " release_id INTEGER, playback_type TEXT, mime_type TEXT,"
            " status TEXT, service TEXT, is_temporary INTEGER,"
            " is_resumable INTEGER, last_checked_at TEXT, created_at TEXT)")
        # One post, three releases: the pressed 720p (1), a 1080p (2),
        # and another 720p (3).
        self.conn.executemany(
            "INSERT INTO releases (id, post_id, quality) VALUES (?, ?, ?)",
            [(1, 100, "720p"), (2, 100, "1080p"), (3, 100, "720p")])
        self.conn.executemany(
            "INSERT INTO download_sources (id, release_id, playback_type,"
            " mime_type, status, service, is_temporary, is_resumable,"
            " last_checked_at, created_at)"
            " VALUES (?, ?, 'direct', 'video/mp4', 'active',"
            " 'google_cdn', 0, 1, NULL, '2026-12-03')",
            [(10, 1), (11, 1), (12, 2), (13, 3)])
        self.conn.commit()
        self.src = {"id": 10, "release_id": 1}
        self.post_row = (100, "720p")

    def test_watch_keeps_same_quality_first_cross_release(self):
        same, cross = ff._failover_sibling_ids(
            self.conn, self.src, self.post_row, "watch")
        self.assertEqual(same, [11])
        self.assertEqual(cross, [13, 12],
                         "same quality first, then the other release")

    def test_download_gets_no_cross_release_siblings(self):
        same, cross = ff._failover_sibling_ids(
            self.conn, self.src, self.post_row, "download")
        self.assertEqual(same, [11],
                         "same-release siblings stay: same file, same quality")
        self.assertEqual(cross, [],
                         "a download must never fail over cross-release")

    def test_download_with_no_post_row_has_no_cross_release(self):
        same, cross = ff._failover_sibling_ids(
            self.conn, self.src, None, "download")
        self.assertEqual(same, [11])
        self.assertEqual(cross, [])


class FailoverIdentityTests(unittest.TestCase):
    """`_failover_identity` (stream-slowness fix, 2026-12-03).

    A failover answer must name whose file it is — the winner's release
    and quality — so the caller can tell a same-release sibling from a
    cross-release substitution.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = pathlib.Path(self.tmp.name) / "identity.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE releases (id INTEGER PRIMARY KEY,"
            " post_id INTEGER, quality TEXT)")
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " release_id INTEGER)")
        self.conn.execute(
            "INSERT INTO releases (id, post_id, quality) VALUES (2, 100,"
            " '1080p')")
        self.conn.execute(
            "INSERT INTO download_sources (id, release_id) VALUES (12, 2)")
        self.conn.commit()
        self._db_patch = mock.patch.object(ff, "DB_PATH", self.db_path)
        self._db_patch.start()
        self.addCleanup(self._db_patch.stop)

    def test_winner_identity_names_release_and_quality(self):
        self.assertEqual(ff._failover_identity(12),
                         {"failover_release_id": 2,
                          "failover_quality": "1080p"})

    def test_missing_row_returns_empty(self):
        self.assertEqual(ff._failover_identity(999), {})


class TlsContextBracketTests(unittest.TestCase):
    """_tls_context takes resolve URLs (stored/fetched) as targets; a
    bracket-in-netloc URL must not raise — it is simply not a host the
    policy can match, so the call gets the default context."""

    BRACKET_URL = (
        "http://Legend%20of%20the%20Naga%20Pearls%202017%20720p%20BluRay%20"
        "[Hindi%20DD%202.0%20-%20Chinese%202.0]%20[Dual%20Audio]%20x264%20E-Subs%20-%20DREDD")

    def test_bracket_netloc_returns_default_context(self):
        ctx = ff._tls_context(self.BRACKET_URL)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_bracket_target_among_plain_targets_is_skipped(self):
        ctx = ff._tls_context("https://example.com/x", self.BRACKET_URL)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)

    def test_plain_url_still_returns_default_context(self):
        ctx = ff._tls_context("https://example.com/x")
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
