#!/usr/bin/env python3
"""test_bollyflix3_download.py — offline tests for the bollyflix3 -> bfdl handoff.

Robots re-check §2 F8 / §4 Q6. Fixtures reuse the live page shape probed
from the VM 2026-12-09 (fresh title: Scene 2026 Tamil HD — detail page
links only to /download/watch-scene-2026-tamil-hd; that page links to
bfdl.link/download/watch-scene-2026-tamil-hd?v=0 and ?v=1). No live
network: the page fetch and the bfdl unwrap are both injected.
"""

import unittest

import bollyflix3_download as b3


LIVE_PAGE_HTML = """
<html><body>
<a href="https://bfdl.link/download/watch-scene-2026-tamil-hd?v=0">Server 1</a>
<a href="https://bfdl.link/download/watch-scene-2026-tamil-hd?v=1">Server 2</a>
<a href="https://bollyflix3.asia/movie/watch-scene-2026-tamil-hd">Back</a>
</body></html>
"""


class NormalizeWatchSlugTests(unittest.TestCase):

    def test_bare_slug_gets_watch_prefix(self):
        self.assertEqual(b3.normalize_watch_slug("scene-2026-tamil-hd"),
                         "watch-scene-2026-tamil-hd")

    def test_watch_slug_unchanged(self):
        self.assertEqual(b3.normalize_watch_slug("watch-scene-2026-tamil-hd"),
                         "watch-scene-2026-tamil-hd")

    def test_movie_and_download_paths_stripped(self):
        self.assertEqual(b3.normalize_watch_slug("/movie/watch-scene-2026-tamil-hd"),
                         "watch-scene-2026-tamil-hd")
        self.assertEqual(b3.normalize_watch_slug("/download/watch-scene-2026-tamil-hd"),
                         "watch-scene-2026-tamil-hd")

    def test_full_url_stripped(self):
        self.assertEqual(
            b3.normalize_watch_slug("https://bollyflix3.asia/movie/watch-scene-2026-tamil-hd"),
            "watch-scene-2026-tamil-hd")

    def test_download_page_url(self):
        self.assertEqual(
            b3.download_page_url("https://bollyflix3.asia", "scene-2026-tamil-hd"),
            "https://bollyflix3.asia/download/watch-scene-2026-tamil-hd")


class ExtractBfdlVariantUrlsTests(unittest.TestCase):

    def test_live_page_yields_v0_then_v1(self):
        self.assertEqual(
            b3.extract_bfdl_variant_urls(LIVE_PAGE_HTML),
            ["https://bfdl.link/download/watch-scene-2026-tamil-hd?v=0",
             "https://bfdl.link/download/watch-scene-2026-tamil-hd?v=1"])

    def test_duplicates_collapsed_and_other_v_ignored(self):
        html = (
            '<a href="https://bfdl.link/download/watch-x?v=0">1</a>'
            '<a href="https://bfdl.link/download/watch-x?v=0">1 again</a>'
            '<a href="https://bfdl.link/download/watch-x?v=2">not a variant</a>'
            '<a href="https://example.com/download/watch-x?v=0">wrong host</a>'
        )
        self.assertEqual(b3.extract_bfdl_variant_urls(html),
                         ["https://bfdl.link/download/watch-x?v=0"])

    def test_protocol_relative_accepted(self):
        html = '<a href="//bfdl.link/download/watch-x?v=1">Server 2</a>'
        self.assertEqual(b3.extract_bfdl_variant_urls(html),
                         ["https://bfdl.link/download/watch-x?v=1"])

    def test_no_variants(self):
        self.assertEqual(b3.extract_bfdl_variant_urls("<html>no links</html>"), [])
        self.assertEqual(b3.extract_bfdl_variant_urls(""), [])


class FetchBfdlVariantsTests(unittest.TestCase):

    def test_fetches_download_page(self):
        requested = []

        def fetch(url):
            requested.append(url)
            return 200, LIVE_PAGE_HTML

        variants = b3.fetch_bfdl_variants("scene-2026-tamil-hd", fetch)
        self.assertEqual(requested,
                         ["https://bollyflix3.asia/download/watch-scene-2026-tamil-hd"])
        self.assertEqual(len(variants), 2)
        self.assertTrue(variants[0].endswith("?v=0"))

    def test_non_200_yields_no_variants(self):
        self.assertEqual(b3.fetch_bfdl_variants("x", lambda url: (404, "")), [])
        self.assertEqual(b3.fetch_bfdl_variants("x", lambda url: (0, "")), [])

    def test_fetch_exception_yields_no_variants(self):
        def fetch(url):
            raise RuntimeError("boom")

        self.assertEqual(b3.fetch_bfdl_variants("x", fetch), [])


class UnwrapBollyflix3DownloadTests(unittest.TestCase):

    def _fetch(self, url):
        return 200, LIVE_PAGE_HTML

    def test_v0_active_wins_and_v1_never_tried(self):
        calls = []

        def unwrap(url):
            calls.append(url)
            return {"service": "bfdl", "status": "active",
                    "final_url": "https://dl1.moviesdl.site/dl/x?md5=1&expires=2",
                    "notes": []}

        result = b3.unwrap_bollyflix3_download("scene-2026-tamil-hd", self._fetch, unwrap)
        self.assertEqual(result["status"], "active")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("?v=0"))

    def test_v0_dead_falls_back_to_v1(self):
        calls = []

        def unwrap(url):
            calls.append(url)
            if url.endswith("?v=0"):
                return {"service": "bfdl", "status": "dead", "final_url": None, "notes": ["gone"]}
            return {"service": "bfdl", "status": "active",
                    "final_url": "https://dl1.moviesdl.site/dl/x?md5=3&expires=4", "notes": []}

        result = b3.unwrap_bollyflix3_download("scene-2026-tamil-hd", self._fetch, unwrap)
        self.assertEqual(result["status"], "active")
        self.assertEqual(result["final_url"], "https://dl1.moviesdl.site/dl/x?md5=3&expires=4")
        self.assertEqual(len(calls), 2)

    def test_both_dead_returns_last_result(self):
        def unwrap(url):
            return {"service": "bfdl", "status": "dead", "final_url": None,
                    "notes": [f"dead {url[-4:]}"]}

        result = b3.unwrap_bollyflix3_download("scene-2026-tamil-hd", self._fetch, unwrap)
        self.assertEqual(result["status"], "dead")
        self.assertIn("?v=1", result["notes"][0])

    def test_no_variants_returns_unknown_without_unwrapping(self):
        calls = []

        def fetch(url):
            return 200, "<html>no bfdl links here</html>"

        result = b3.unwrap_bollyflix3_download("scene-2026-tamil-hd", fetch, calls.append)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [])
        self.assertIn("download/watch-scene-2026-tamil-hd", result["embed_url"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
