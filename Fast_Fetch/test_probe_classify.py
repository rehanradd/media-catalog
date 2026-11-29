#!/usr/bin/env python3
"""Fast_Fetch/test_probe_classify.py — offline tests for the probe gate.

Covers ``current_hosts.classify_probe`` and ``_video_mime_from_magic``:
a 206 ``application/octet-stream`` on an extension-less URL passes when
the first bytes prove a video container, and still fails ``unverified``
when they do not.

The fixtures are the measured live shape (Phase C lane E, hubcdn,
2026-11-20): hubcdn R2 assets answer 206, ``application/octet-stream``,
EBML magic ``1a45dfa3`` on an extension-less
``pub-*.r2.dev/<hex>`` URL — the gate called them ``unverified`` and the
press failed ``no_playable_source`` until the magic was read. No
network, stdlib only.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import current_hosts
from current_hosts import FetchResult, classify_probe

R2_URL = ("https://pub-5703108c07374cf4bf82a6a6e2041364.r2.dev/"
          "f67a6cd2ba8d4be51a6e5530be7edb7c")
EBML_BODY = b"\x1a\x45\xdf\xa3\xa3\x42\x86\x81\x01\x42\xf7\x81\x01\x42\xf2\x81" + b"\x00" * 496
MP4_BODY = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 500
AVI_BODY = b"RIFF\x00\x00\x00\x00AVI " + b"\x00" * 500
RANDOM_BODY = b"\x89PNG\r\n\x1a\n" + b"\x00" * 504


def _result(status=206, content_type="application/octet-stream",
            body=RANDOM_BODY, headers=None):
    return FetchResult(
        status=status, content_type=content_type, body=body,
        headers=headers or {"content-range": "bytes 0-511/999872522"},
        final_url=R2_URL)


class MagicSniffTests(unittest.TestCase):
    def test_ebml_is_matroska(self):
        self.assertEqual(
            current_hosts._video_mime_from_magic(EBML_BODY),
            "video/x-matroska")

    def test_ftyp_is_mp4(self):
        self.assertEqual(
            current_hosts._video_mime_from_magic(MP4_BODY), "video/mp4")

    def test_riff_avi_is_msvideo(self):
        self.assertEqual(
            current_hosts._video_mime_from_magic(AVI_BODY),
            "video/x-msvideo")

    def test_random_bytes_are_not_video(self):
        self.assertIsNone(
            current_hosts._video_mime_from_magic(RANDOM_BODY))

    def test_short_and_empty_bodies_do_not_crash(self):
        self.assertIsNone(current_hosts._video_mime_from_magic(b"\x1a\x45"))
        self.assertIsNone(current_hosts._video_mime_from_magic(b""))
        self.assertIsNone(current_hosts._video_mime_from_magic(None))


class ClassifyProbeOctetStreamTests(unittest.TestCase):
    def test_ebml_octet_stream_extensionless_passes(self):
        """The hubcdn R2 shape: 206 octet-stream, EBML magic, no suffix."""
        verdict = classify_probe(_result(body=EBML_BODY), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["mime"], "video/x-matroska")
        self.assertTrue(verdict["resumable"])
        self.assertIsNone(verdict["failure"])

    def test_ftyp_octet_stream_passes_as_mp4(self):
        verdict = classify_probe(_result(body=MP4_BODY), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["mime"], "video/mp4")

    def test_avi_octet_stream_passes_as_msvideo(self):
        verdict = classify_probe(_result(body=AVI_BODY), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["mime"], "video/x-msvideo")

    def test_octet_stream_without_magic_stays_unverified(self):
        verdict = classify_probe(_result(body=RANDOM_BODY), R2_URL)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "unverified")

    def test_empty_octet_stream_stays_unverified(self):
        verdict = classify_probe(_result(body=b""), R2_URL)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "unverified")

    def test_suffix_rule_still_passes_without_magic(self):
        """The pre-existing rule is preserved: octet-stream + .mkv suffix
        passes even when the bytes prove nothing."""
        verdict = classify_probe(
            _result(body=RANDOM_BODY), "https://cdn.example/film.mkv")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["mime"], "application/octet-stream")

    def test_video_mime_still_passes_without_magic(self):
        verdict = classify_probe(
            _result(content_type="video/mkv", body=RANDOM_BODY), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["mime"], "video/mkv")

    def test_html_shell_still_refused(self):
        verdict = classify_probe(
            _result(status=200, content_type="text/html",
                    body=b"<html><body>nope</body></html>"), R2_URL)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "html_shell")

    def test_404_is_dead_file_not_unverified(self):
        verdict = classify_probe(_result(status=404, body=b""), R2_URL)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "dead_file")

    def test_403_with_magic_is_blocked_not_a_file(self):
        verdict = classify_probe(_result(status=403, body=EBML_BODY), R2_URL)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "blocked")

    def test_200_with_magic_and_accept_ranges_is_resumable(self):
        verdict = classify_probe(
            _result(status=200, body=EBML_BODY,
                    headers={"accept-ranges": "bytes"}), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertTrue(verdict["resumable"])


class ClassifyProbeLyingMimeTests(unittest.TestCase):
    """bbupload (2026-11-21): superduperload answers 200 ``image/png``
    on genuine Matroska bytes (EBML magic ``1a45dfa3``, DocType
    matroska, measured from Oracle egress). The bytes prove the
    container whatever the header claims — except an HTML page, which
    the shell check below must still catch."""

    def test_image_png_with_ebml_passes_as_matroska(self):
        verdict = classify_probe(
            _result(status=200, content_type="image/png", body=EBML_BODY,
                    headers={}),
            "https://superduperload.site/get/9f8e7d6c5b4a")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["mime"], "video/x-matroska")
        # The host honors ranges only via a ?range= query param, never
        # via the Range header: a plain 200 is not resumable.
        self.assertFalse(verdict["resumable"])
        self.assertIsNone(verdict["failure"])

    def test_image_png_with_ftyp_passes_as_mp4(self):
        verdict = classify_probe(
            _result(status=200, content_type="image/png", body=MP4_BODY,
                    headers={}),
            "https://superduperload.site/get/9f8e7d6c5b4a")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["mime"], "video/mp4")

    def test_image_png_with_real_png_bytes_stays_unverified(self):
        # A genuine PNG is not a video: the magic sniff must not bless
        # every image/png answer, only one whose bytes prove a container.
        verdict = classify_probe(
            _result(status=200, content_type="image/png", body=RANDOM_BODY,
                    headers={}),
            "https://superduperload.site/get/9f8e7d6c5b4a")
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "unverified")

    def test_text_html_with_ebml_is_still_html_shell(self):
        verdict = classify_probe(
            _result(status=200, content_type="text/html", body=EBML_BODY,
                    headers={}),
            "https://superduperload.site/get/9f8e7d6c5b4a")
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "html_shell")


class ProbeMediaWiringTests(unittest.TestCase):
    def test_probe_media_accepts_ebml_octet_stream_file(self):
        """The function the resolver actually calls: a Range probe of the
        hubcdn R2 shape returns an ok file verdict."""
        def fake_fetch(url, referer=None, range_bytes=None, **_kw):
            self.assertEqual(range_bytes, (0, 512))
            return FetchResult(
                status=206, content_type="application/octet-stream",
                body=EBML_BODY,
                headers={"content-range": "bytes 0-511/999872522"},
                final_url=url)

        verdict = current_hosts.probe_media(
            R2_URL, kind_hint="file", fetch=fake_fetch)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["mime"], "video/x-matroska")

    def test_probe_media_refuses_random_octet_stream_file(self):
        def fake_fetch(url, referer=None, range_bytes=None, **_kw):
            return FetchResult(
                status=206, content_type="application/octet-stream",
                body=RANDOM_BODY,
                headers={"content-range": "bytes 0-511/999872522"},
                final_url=url)

        verdict = current_hosts.probe_media(
            R2_URL, kind_hint="file", fetch=fake_fetch)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["failure"], "unverified")

    def test_probe_media_accepts_image_png_ebml_file(self):
        """The bbupload file shape the resolver actually probes: a
        Range probe of a superduperload URL answers 200 image/png on
        EBML bytes and must pass as a non-resumable file."""
        def fake_fetch(url, referer=None, range_bytes=None, **_kw):
            self.assertEqual(range_bytes, (0, 512))
            return FetchResult(
                status=200, content_type="image/png",
                body=EBML_BODY, headers={}, final_url=url)

        verdict = current_hosts.probe_media(
            "https://superduperload.site/get/9f8e7d6c5b4a",
            kind_hint="file", fetch=fake_fetch)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["mime"], "video/x-matroska")
        self.assertFalse(verdict["resumable"])


class ClassifyProbeFileSizeTests(unittest.TestCase):
    """Data flag 4 (2026-11-29): 26 live pixeldrain rows banked 513.

    A "file" probe asks for ``Range: bytes=0-512``, so a Range-honoring
    host answers 206 with ``Content-Length: 513`` — the slice — and
    ``Content-Range: bytes 0-512/<true total>``. ``classify_probe`` took
    Content-Length at face value, and the resolver banked the slice
    length as ``file_size_bytes`` (513 for 208 MB–2.7 GB files). The
    size must come from the Content-Range total, a 206 without one
    reports unknown, and a video file smaller than 1 MiB is never a
    real file — it reports unknown too, never a bogus count.

    The pixeldrain shape below is the measured one: 206,
    ``video/x-matroska``, ``Content-Length: 513``,
    ``Content-Range: bytes 0-512/218103808`` (208 MB).
    """

    PIXELDRAIN_206 = {
        "content-length": "513",
        "content-range": "bytes 0-512/218103808",
    }

    def test_206_range_slice_reports_total_not_slice_length(self):
        verdict = classify_probe(
            _result(status=206, content_type="video/x-matroska",
                    body=EBML_BODY, headers=dict(self.PIXELDRAIN_206)),
            "https://pixeldrain.com/api/file/6TL9SGfr")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["size"], 218103808)

    def test_206_without_content_range_reports_unknown(self):
        verdict = classify_probe(
            _result(status=206, content_type="video/x-matroska",
                    body=EBML_BODY, headers={"content-length": "513"}),
            "https://pixeldrain.com/api/file/6TL9SGfr")
        self.assertTrue(verdict["ok"], verdict)
        self.assertIsNone(verdict["size"], "513 is the slice, not the file")

    def test_206_with_tiny_total_is_floored_to_unknown(self):
        verdict = classify_probe(
            _result(status=206, content_type="video/x-matroska",
                    body=EBML_BODY,
                    headers={"content-length": "513",
                             "content-range": "bytes 0-512/513"}),
            "https://pixeldrain.com/api/file/6TL9SGfr")
        self.assertTrue(verdict["ok"], verdict)
        self.assertIsNone(verdict["size"], "a 513-byte video is not a file")

    def test_200_tiny_content_length_is_floored_to_unknown(self):
        verdict = classify_probe(
            _result(status=200, content_type="video/mp4",
                    body=EBML_BODY, headers={"content-length": "513"}),
            "https://cdn.example/film.mkv")
        self.assertTrue(verdict["ok"], verdict)
        self.assertIsNone(verdict["size"])

    def test_200_plausible_content_length_passes_through(self):
        verdict = classify_probe(
            _result(status=200, content_type="video/mp4",
                    body=EBML_BODY,
                    headers={"content-length": "2000000000"}),
            "https://cdn.example/film.mkv")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["size"], 2000000000)

    def test_206_plausible_total_passes_through(self):
        # The shared fixture's Content-Range total (999872522) with no
        # Content-Length: the total is the size.
        verdict = classify_probe(_result(body=EBML_BODY), R2_URL)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["size"], 999872522)

    def test_playlist_manifest_size_is_not_floored(self):
        """Only the file branch is floored: a manifest is legitimately
        small, and its length is the playlist's size, not a file size
        claim. The floor must not rewrite it."""
        verdict = classify_probe(
            _result(status=200,
                    content_type="application/vnd.apple.mpegurl",
                    body=b"#EXTM3U\n#EXTINF:10,\nseg.ts\n",
                    headers={"content-length": "513"}),
            "https://cdn.example/master.m3u8")
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "playlist")
        self.assertEqual(verdict["size"], 513)

    def test_floor_constant_is_one_mib(self):
        self.assertEqual(current_hosts.MIN_PLAUSIBLE_FILE_BYTES, 1048576)

    def test_probe_media_banks_the_total_for_the_pixeldrain_shape(self):
        """The function the resolver actually calls: the pixeldrain 206
        shape must come back with the total, so the stage-1 bank stores
        218103808 — never 513 — in download_sources.file_size_bytes."""
        def fake_fetch(url, referer=None, range_bytes=None, **_kw):
            self.assertEqual(range_bytes, (0, 512))
            return FetchResult(
                status=206, content_type="video/x-matroska",
                body=EBML_BODY,
                headers=dict(self.PIXELDRAIN_206),
                final_url=url)

        verdict = current_hosts.probe_media(
            "https://pixeldrain.com/api/file/6TL9SGfr",
            kind_hint="file", fetch=fake_fetch)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["kind"], "file")
        self.assertEqual(verdict["size"], 218103808)


if __name__ == "__main__":
    unittest.main()
