#!/usr/bin/env python3
"""
test_protector_filename_match.py — Offline tests for the protector
filename-match gate (2026-12-09).

A protector page (linksddr / mobilejsr / linkskeep) holds whatever file was
uploaded to it, not necessarily the post's title: the host re-crack audit
(§10) unlocked one protector chain whose links were for a different title
than the post that pointed at it. ``host_resolvers.protector_filename_matches``
checks a mirror's filename against the post title, and the three protector
resolvers drop a mirror on a positive mismatch while keeping every mirror
with no filename at all.

100% Python Standard Library. Zero external dependencies. No live socket:
``socket.socket`` is replaced with a raiser, and every resolver test serves
its pages from fake transports.
"""

from __future__ import annotations

import re
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Fast_Fetch/ too: host_resolvers imports warp_proxy from there, and the
# wiring tests import the importer modules that live there.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import host_resolvers as hr  # noqa: E402
import fast_fetch  # noqa: E402
import import_9xmovies  # noqa: E402
import import_bolly4u  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *a, **k):
        raise AssertionError("test attempted a live socket")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]


class TestProtectorFilenameMatches(unittest.TestCase):
    def test_matching_title_different_quality_tags_and_punctuation(self):
        # (1) Same title, different quality tags / punctuation -> True.
        self.assertTrue(hr.protector_filename_matches(
            "Milky Boudi", "Milky.Boudi.2026.Hindi.720p.HDRip.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "Dune: Part Two", "dune-part-two_2024_1080p_bluray.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "Max (2025)", "Max.2025.Hindi.1080p.HDRip.mkv"))

    def test_chain1_chain2_mismatch(self):
        # (2) The audit §10 case: Chain 1's post is "Milky Boudi"; Chain 2's
        # protector page served links for a different title ("18 The It Girl
        # Effect 2026", the 7starhd post behind the 720p [336MB] bridge).
        # The gate must refuse the wrong title's file.
        self.assertFalse(hr.protector_filename_matches(
            "Milky Boudi", "18.The.It.Girl.Effect.2026.720p.HDRip.mkv"))
        self.assertFalse(hr.protector_filename_matches(
            "18 The It Girl Effect 2026", "Milky.Boudi.2026.720p.HDRip.mkv"))

    def test_filename_contains_title_plus_extra_words(self):
        # (3) A short title matches a filename containing it plus more.
        self.assertTrue(hr.protector_filename_matches(
            "Dune", "Dune.Part.Two.2024.1080p.BluRay.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "Bloodlines", "Bloodlines.2026.S01E01.720p.WEB-DL.mkv"))

    def test_case_and_punctuation_insensitive(self):
        # (4) Case and punctuation must not matter.
        self.assertTrue(hr.protector_filename_matches(
            "THE DARK KNIGHT", "the-dark-knight_2008_1080p_bluray.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "KPop Demon Hunters", "K-Pop.Demon.Hunters.2025.1080p.WEB-DL.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "Ocean's Eleven", "Oceans.Eleven.2001.1080p.BluRay.mkv"))

    def test_unrelated_title_does_not_match(self):
        self.assertFalse(hr.protector_filename_matches(
            "Dune", "Oppenheimer.2023.1080p.BluRay.mkv"))
        self.assertFalse(hr.protector_filename_matches(
            "Dune Part Two", "Dune.2021.1080p.BluRay.mkv"))

    def test_series_and_year_variations_match(self):
        self.assertTrue(hr.protector_filename_matches(
            "Bloodlines 2026 S01", "Bloodlines.S01E01.720p.WEB-DL.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "The Dark Knight", "Dark.Knight.2008.1080p.BluRay.mkv"))

    def test_live_spot_check_blackwater(self):
        # Audit §15/§16: a fresh linksddr unlock for the 9xmovies
        # "Blackwater 2007" post labelled its megaup mirror
        # "Blackwater 1080p BluRay mkv" — the gate must keep it.
        self.assertTrue(hr.protector_filename_matches(
            "Blackwater 2007", "Blackwater 1080p BluRay mkv"))

    def test_short_title_needs_a_whole_word(self):
        self.assertTrue(hr.protector_filename_matches(
            "It", "It.2017.720p.HDRip.mkv"))
        # "It" inside "With" is not a match: the compact fallback needs a
        # title of at least four characters.
        self.assertFalse(hr.protector_filename_matches(
            "It", "With.2024.1080p.BluRay.mkv"))

    def test_title_words_are_not_tags(self):
        # A work actually titled with a tag word ("Cam", "1917") still
        # compares on its own name instead of on nothing.
        self.assertTrue(hr.protector_filename_matches(
            "Cam", "Cam.2018.720p.HDRip.mkv"))
        self.assertFalse(hr.protector_filename_matches(
            "Cam", "Dune.2018.720p.HDRip.mkv"))
        self.assertTrue(hr.protector_filename_matches(
            "1917", "1917.2019.1080p.BluRay.mkv"))

    def test_empty_sides_do_not_match(self):
        self.assertFalse(hr.protector_filename_matches("", "Dune.2024.mkv"))
        self.assertFalse(hr.protector_filename_matches("Dune", ""))
        self.assertFalse(hr.protector_filename_matches("", ""))


class TestProtectorFilenameExtraction(unittest.TestCase):
    def test_from_url_needs_a_media_extension(self):
        self.assertEqual(
            hr.protector_filename_from_url(
                "https://megaup.net/abc123/Title.2026.1080p.mkv"),
            "Title.2026.1080p.mkv")
        # Id segments are not filenames, whatever the host.
        self.assertIsNone(hr.protector_filename_from_url(
            "https://hubcloud.mov/video/0ivuub3enedwlvl"))
        self.assertIsNone(hr.protector_filename_from_url(
            "https://gofile.io/d/v7tgsM6k"))
        self.assertIsNone(hr.protector_filename_from_url(
            "https://voe.sx/ezczdxtgovzk"))
        self.assertIsNone(hr.protector_filename_from_url(""))
        # A query string after the filename is not part of it.
        self.assertEqual(
            hr.protector_filename_from_url(
                "https://example.com/f/Dune.2024.720p.mp4?token=abc"),
            "Dune.2024.720p.mp4")

    def test_from_label_needs_a_media_extension_word(self):
        self.assertEqual(
            hr.protector_filename_from_label("Blackwater 1080p BluRay mkv"),
            "Blackwater 1080p BluRay mkv")
        self.assertIsNone(hr.protector_filename_from_label("MegaUp"))
        self.assertIsNone(hr.protector_filename_from_label("Download 720p"))
        self.assertIsNone(hr.protector_filename_from_label(""))
        self.assertIsNone(hr.protector_filename_from_label(None))


def _mirror(url, service="megaup", name=None):
    row = {"source_name": name or "⚡ Mirror",
           "service": service,
           "resource_id": url.rstrip("/").split("/")[-1],
           "source_url": url, "final_url": url, "is_temporary": 0}
    return row


class TestFilterProtectorMirrors(unittest.TestCase):
    def test_wiring_mismatched_dropped_matched_kept(self):
        # (5) Wiring test on a mocked protector mirror list.
        mirrors = [
            _mirror("https://megaup.net/x/Milky.Boudi.2026.720p.mkv"),
            _mirror("https://megaup.net/x/18.The.It.Girl.Effect.2026.720p.mkv"),
            _mirror("https://gofile.io/d/v7tgsM6k", service="gofile"),
        ]
        kept = hr.filter_protector_mirrors("Milky Boudi", mirrors)
        self.assertEqual(
            [m["source_url"] for m in kept],
            ["https://megaup.net/x/Milky.Boudi.2026.720p.mkv",
             "https://gofile.io/d/v7tgsM6k"])

    def test_no_filename_mirror_is_kept(self):
        mirrors = [_mirror("https://hubcloud.mov/video/0ivuub3enedwlvl",
                           service="hubcloud")]
        self.assertEqual(
            hr.filter_protector_mirrors("Milky Boudi", mirrors), mirrors)

    def test_tag_only_filename_is_kept(self):
        # A name made of nothing but tags proves neither a match nor a
        # different title, so it is kept, not dropped.
        mirrors = [_mirror("https://megaup.net/x/720p.mkv")]
        self.assertEqual(
            hr.filter_protector_mirrors("Milky Boudi", mirrors), mirrors)

    def test_no_title_keeps_everything(self):
        mirrors = [
            _mirror("https://megaup.net/x/18.The.It.Girl.Effect.2026.720p.mkv"),
            _mirror("https://gofile.io/d/v7tgsM6k", service="gofile"),
        ]
        self.assertEqual(hr.filter_protector_mirrors(None, mirrors), mirrors)
        self.assertEqual(hr.filter_protector_mirrors("", mirrors), mirrors)

    def test_label_filename_is_checked(self):
        # A filename printed as link text (not carried in the URL) is
        # checked through the labels map.
        mirrors = [
            _mirror("https://new3.drivehub.dad/file/abc", service="drivehub"),
            _mirror("https://new3.multicloudlinks.com/file/def",
                    service="multicloud"),
        ]
        labels = {
            "https://new3.drivehub.dad/file/abc": "Drishyam 2024 1080p mkv",
            "https://new3.multicloudlinks.com/file/def":
                "Wrong Title 2024 1080p mkv",
        }
        kept = hr.filter_protector_mirrors("Drishyam", mirrors, labels=labels)
        self.assertEqual([m["service"] for m in kept], ["drivehub"])


class _FakeResp:
    def __init__(self, body):
        self._body = body.encode("utf-8")

    def read(self):
        return self._body


class _FakeOpener:
    """Serves the landing page on GET and the unlocked page on POST."""

    def __init__(self, landing, unlocked):
        self.landing = landing
        self.unlocked = unlocked
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if getattr(request, "data", None):
            return _FakeResp(self.unlocked)
        return _FakeResp(self.landing)


class TestMobilejsrWiring(unittest.TestCase):
    def test_mismatched_mirror_dropped_in_unwrap(self):
        csrf = "0123456789abcdef" * 4
        landing = (
            '<html><body><form method="post" action="">'
            f'<input type="hidden" name="_csrf" value="{csrf}">'
            '<button>Unlock Links</button></form></body></html>'
        )
        unlocked = (
            '<html><body>'
            '<a href="https://megaup.net/abc123/Gana.2024.1080p.mkv">MegaUp</a>'
            '<a href="https://megaup.net/abc123/Other.Film.2024.720p.mkv">MegaUp</a>'
            '<a href="https://gofile.io/d/2spCqar7">GoFile</a>'
            '</body></html>'
        )
        fake = _FakeOpener(landing, unlocked)
        with patch("urllib.request.build_opener", return_value=fake):
            sources = fast_fetch.unwrap_mobilejsr(
                "https://mobilejsr.me/view/ZKAYys5rNC", post_title="Gana")
        self.assertEqual(
            {s["service"] for s in sources}, {"megaup", "gofile"})
        self.assertEqual(
            [s["final_url"] for s in sources if s["service"] == "megaup"],
            ["https://megaup.net/abc123/Gana.2024.1080p.mkv"])

    def test_no_title_keeps_every_mirror(self):
        csrf = "0123456789abcdef" * 4
        landing = (
            '<html><body><form method="post" action="">'
            f'<input type="hidden" name="_csrf" value="{csrf}">'
            '<button>Unlock Links</button></form></body></html>'
        )
        unlocked = (
            '<html><body>'
            '<a href="https://megaup.net/abc123/Title.2026.1080p.mkv">MegaUp</a>'
            '<a href="https://gofile.io/d/2spCqar7">GoFile</a>'
            '</body></html>'
        )
        fake = _FakeOpener(landing, unlocked)
        with patch("urllib.request.build_opener", return_value=fake):
            sources = fast_fetch.unwrap_mobilejsr(
                "https://mobilejsr.me/view/ZKAYys5rNC")
        self.assertEqual(
            {s["service"] for s in sources}, {"megaup", "gofile"})


class TestLinkskeepWiring(unittest.TestCase):
    def test_label_mismatch_dropped_in_unwrap(self):
        client = import_bolly4u.Bolly4uClient()
        token_name = "_csrf_token_645a83a41868941e4692aa31e7235f2"
        landing_html = (
            '<html><body><form method="post" action="">'
            f'<input type="hidden" name="{token_name}" value="MOCKTOKEN123">'
            '<button>Unlock Links</button></form></body></html>'
        )
        mirror_html = (
            '<html><body>'
            '<a href="https://new3.drivehub.dad/file/abc">'
            'Drishyam 2024 1080p mkv</a>'
            '<a href="https://new3.multicloudlinks.com/file/def">'
            'Wrong Title 2024 1080p mkv</a>'
            '<a href="https://new4.movcloud.click/s/4f229a7dcf1db1a6">MovCloud</a>'
            '<a href="https://sharedrive.0sh.site/file/ghi">ShareDrive</a>'
            '</body></html>'
        )
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.read.return_value = mirror_html.encode("utf-8")
        with patch.object(client, "get_text") as mock_get_text:
            mock_get_text.return_value = (
                200, "https://new2.linkskeep.lat/view/3sWX0M57BSXx57apfcNQ",
                landing_html, {})
            with patch.object(client.opener, "open") as mock_open:
                mock_open.return_value = mock_resp
                results = client.unwrap_linkskeep(
                    "https://new2.linkskeep.lat/view/p-0DQGO9x7",
                    post_title="Drishyam")
        self.assertEqual(
            {r["service"] for r in results},
            {"drivehub", "movcloud", "sharedrive"})

    def test_no_title_keeps_every_mirror(self):
        client = import_bolly4u.Bolly4uClient()
        token_name = "_csrf_token_645a83a41868941e4692aa31e7235f2"
        landing_html = (
            '<html><body><form method="post" action="">'
            f'<input type="hidden" name="{token_name}" value="MOCKTOKEN123">'
            '<button>Unlock Links</button></form></body></html>'
        )
        mirror_html = (
            '<html><body>'
            '<a href="https://new3.drivehub.dad/file/abc">'
            'Drishyam 2024 1080p mkv</a>'
            '<a href="https://new3.multicloudlinks.com/file/def">'
            'Wrong Title 2024 1080p mkv</a>'
            '</body></html>'
        )
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.read.return_value = mirror_html.encode("utf-8")
        with patch.object(client, "get_text") as mock_get_text:
            mock_get_text.return_value = (
                200, "https://new2.linkskeep.lat/view/3sWX0M57BSXx57apfcNQ",
                landing_html, {})
            with patch.object(client.opener, "open") as mock_open:
                mock_open.return_value = mock_resp
                results = client.unwrap_linkskeep(
                    "https://new2.linkskeep.lat/view/p-0DQGO9x7")
        self.assertEqual(
            {r["service"] for r in results}, {"drivehub", "multicloud"})


class TestLinksddrWiring(unittest.TestCase):
    def _run_unwrap(self, post_title):
        client = import_9xmovies.NineXMoviesClient()
        token_name = "_csrf_token_645a83a41868941e4692aa31e7235f2"
        landing_html = (
            '<html><body>'
            f'<input type="hidden" name="{token_name}" value="MOCKTOKEN123">'
            '</body></html>'
        )
        post_html = (
            '<html><body>'
            '<a href="https://megaup.net/abc123/Blackwater.2007.1080p.BluRay.mkv">'
            'Blackwater 1080p BluRay mkv</a>'
            '<a href="https://megaup.net/abc123/Other.Film.2024.720p.mkv">'
            'Other Film 720p mkv</a>'
            '<a href="https://gofile.io/d/v7tgsM6k">GoFile</a>'
            '</body></html>'
        )
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.read.return_value = post_html.encode("utf-8")
        with patch.object(client, "get_text") as mock_get_text:
            mock_get_text.return_value = (
                200, "https://linksddr.com/view/e7Zbc0gX16", landing_html, {})
            with patch.object(client.opener, "open") as mock_open:
                mock_open.return_value = mock_resp
                return client.unwrap_linksddr(
                    "https://linksddr.com/view/e7Zbc0gX16",
                    post_title=post_title)

    def test_mismatched_mirror_dropped_in_unwrap(self):
        results = self._run_unwrap("Blackwater")
        self.assertEqual(
            [r["final_url"] for r in results],
            ["https://megaup.net/abc123/Blackwater.2007.1080p.BluRay.mkv",
             "https://gofile.io/d/v7tgsM6k"])

    def test_no_title_keeps_every_mirror(self):
        results = self._run_unwrap(None)
        self.assertEqual(len(results), 3)


class TestOldSignatureSubclassCompatibility(unittest.TestCase):
    """A client subclass written against the pre-gate signature (no
    ``post_title`` parameter) must keep working — and the gate must still
    run on its output. This is the test_db08_projection_gaps.py doubles'
    shape: ``unwrap_linkskeep(self, lk_url)`` with one argument."""

    def test_linkskeep_old_signature_still_gated(self):
        class _OldClient:
            def unwrap_linkskeep(self, lk_url):
                return [
                    _mirror("https://megaup.net/x/Drishyam.2024.1080p.mkv"),
                    _mirror("https://megaup.net/x/Wrong.Title.2024.720p.mkv"),
                    _mirror("https://gofile.io/d/v7tgsM6k", service="gofile"),
                ]

        kept = import_bolly4u._unwrap_linkskeep(
            _OldClient(), "https://new2.linkskeep.lat/view/X",
            "Drishyam")
        self.assertEqual(
            [m["source_url"] for m in kept],
            ["https://megaup.net/x/Drishyam.2024.1080p.mkv",
             "https://gofile.io/d/v7tgsM6k"])

    def test_linksddr_old_signature_still_gated(self):
        class _OldClient:
            def unwrap_linksddr(self, bridge_url):
                return [
                    _mirror("https://megaup.net/x/Blackwater.2007.1080p.mkv"),
                    _mirror("https://megaup.net/x/Other.Film.2024.720p.mkv"),
                ]

        kept = import_9xmovies._unwrap_linksddr(
            _OldClient(), "https://linksddr.com/view/X", "Blackwater")
        self.assertEqual(
            [m["source_url"] for m in kept],
            ["https://megaup.net/x/Blackwater.2007.1080p.mkv"])

    def test_unrelated_type_error_is_not_swallowed(self):
        class _BrokenClient:
            def unwrap_linkskeep(self, lk_url, post_title=None):
                raise TypeError("boom inside the unwrap")

        with self.assertRaises(TypeError):
            import_bolly4u._unwrap_linkskeep(
                _BrokenClient(), "https://new2.linkskeep.lat/view/X",
                "Drishyam")


if __name__ == "__main__":
    unittest.main()
