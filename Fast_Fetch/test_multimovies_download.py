#!/usr/bin/env python3
"""Offline tests for the MultiMovies /download/ page parser.

All fetches are faked; no live network is used. Fixtures are modelled on
the live pages measured 2026-12-09 (same class names, same empty-state
wording, same literal ``\\n`` escapes between tags).
"""

import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multimovies_download


BASE = "https://m1.multimovies.bar"
PAGE_URL = f"{BASE}/download/dhurandhar-the-revenge-152000"

# Trimmed excerpt of the live Dhurandhar page: one package card, five
# mirrors across the real hosts, literal \n escapes between the tags.
LIVE_SHAPED_PAGE = """<!doctype html><html><head><title>Download Dhurandhar: The Revenge - High Speed Mirrors | MultiMovies</title></head><body>
<div class="dl-package-grid">
<div class="dl-package-card">
<div class="dl-package-header">
<div class="dl-package-quality">\\n<span>HD WEB-DL [Hindi]</span>\\n</div>
</div>
<div class="dl-mirrors-grid">\\n
<a href="https://gofile.io/d/6EeIGY" target="_blank" rel="noopener nofollow" class="dl-mirror-btn">\\n<span>GoFile</span></a>
<a href="https://1fichier.com/?11wgosdjba5xlhor7zh0&amp;af=62851" target="_blank" rel="noopener nofollow" class="dl-mirror-btn">\\n<span>1Fichier</span></a>
<a href="https://vikingfile.com/f/qoTlYKOGKM" target="_blank" rel="noopener nofollow" class="dl-mirror-btn">\\n<span>vikingfile.com</span></a>
<a href="https://mixdrop.ag/f/8l1llrxmapr7r9" target="_blank" rel="noopener nofollow" class="dl-mirror-btn">\\n<span>mixdrop.ag</span></a>
<a href="https://megaup.net/1b9ac0ab039a8cff7aa084a07a94a673/Dhurandhar_The_Revenge_(2026)_Hindi_1080p_WEB-DL_ESub_[BollyFlix].mkv" target="_blank" rel="noopener nofollow" class="dl-mirror-btn">\\n<span>MegaUp</span></a>
</div>
</div>
</div>
</body></html>"""

EMPTY_PAGE = """<!doctype html><html><head><title>Download Mookuthi Amman 2 - High Speed Mirrors | MultiMovies</title></head><body>
<div class="dl-empty-box"><p>No download mirrors found for this selection</p></div>
</body></html>"""


class FakeResponse:
    def __init__(self, status=200, url="", headers=None, body=b""):
        self.status = status
        self._url = url
        self.headers = headers or {}
        self._body = body

    def geturl(self):
        return self._url

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Open a canned response (or raise) per (method, url)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def open(self, request, timeout=None):
        method = request.get_method()
        url = request.full_url
        self.calls.append((method, url))
        outcome = self.routes.get((method, url))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _http_error(url, code):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)


class DownloadPageUrlTests(unittest.TestCase):
    def test_slug_and_id_form(self):
        self.assertEqual(
            multimovies_download.download_page_url(BASE, "dhurandhar-the-revenge", 152000),
            f"{BASE}/download/dhurandhar-the-revenge-152000",
        )

    def test_slug_only_form(self):
        self.assertEqual(
            multimovies_download.download_page_url(BASE, "how-to-rob-a-bank"),
            f"{BASE}/download/how-to-rob-a-bank",
        )

    def test_slug_slashes_are_stripped(self):
        self.assertEqual(
            multimovies_download.download_page_url(BASE, "/the-substitute/"),
            f"{BASE}/download/the-substitute",
        )

    def test_empty_slug_is_rejected(self):
        with self.assertRaises(ValueError):
            multimovies_download.download_page_url(BASE, "  ")


class ParseDownloadPageTests(unittest.TestCase):
    def test_live_shaped_page_yields_five_mirrors_in_one_package(self):
        parsed = multimovies_download.parse_download_page(LIVE_SHAPED_PAGE, PAGE_URL)
        self.assertEqual(parsed["title"], "Download Dhurandhar: The Revenge - High Speed Mirrors")
        self.assertFalse(parsed["empty"])
        self.assertEqual(len(parsed["mirrors"]), 5)
        self.assertEqual(len(parsed["packages"]), 1)
        self.assertEqual(parsed["packages"][0]["label"], "HD WEB-DL [Hindi]")
        self.assertEqual(
            [m["host"] for m in parsed["mirrors"]],
            ["gofile.io", "1fichier.com", "vikingfile.com", "mixdrop.ag", "megaup.net"],
        )
        self.assertEqual(
            [m["label"] for m in parsed["mirrors"]],
            ["GoFile", "1Fichier", "vikingfile.com", "mixdrop.ag", "MegaUp"],
        )
        self.assertEqual(
            [m["service"] for m in parsed["mirrors"]],
            ["gofile-io", "1fichier-com", "vikingfile-com", "mixdrop-ag", "megaup-net"],
        )
        for mirror in parsed["mirrors"]:
            self.assertEqual(mirror["package"], "HD WEB-DL [Hindi]")
            self.assertIsNone(mirror["liveness"])
            self.assertTrue(mirror["backend"])
            self.assertTrue(mirror["category"])

    def test_empty_state_is_zero_mirrors_not_an_error(self):
        parsed = multimovies_download.parse_download_page(
            EMPTY_PAGE, f"{BASE}/download/mookuthi-amman-2"
        )
        self.assertTrue(parsed["empty"])
        self.assertEqual(parsed["mirrors"], [])
        self.assertEqual(parsed["packages"], [])
        self.assertEqual(parsed["title"], "Download Mookuthi Amman 2 - High Speed Mirrors")

    def test_no_mirrors_without_empty_state_is_not_empty(self):
        parsed = multimovies_download.parse_download_page(
            "<html><head><title>Download X | MultiMovies</title></head><body></body></html>",
            f"{BASE}/download/x",
        )
        self.assertFalse(parsed["empty"])
        self.assertEqual(parsed["mirrors"], [])

    def test_duplicate_urls_ads_and_bad_hrefs_are_dropped(self):
        page = """
        <div class="dl-package-card"><div class="dl-package-quality"><span>HD</span></div>
        <div class="dl-mirrors-grid">
          <a class="dl-mirror-btn" href="https://gofile.io/d/AAA">GoFile</a>
          <a class="dl-mirror-btn" href="https://gofile.io/d/AAA">GoFile again</a>
          <a class="dl-mirror-btn" href="/download/relative">Relative</a>
          <a class="dl-mirror-btn" href="javascript:void(0)">Nope</a>
          <a href="https://ads.example/out">Advertisement</a>
        </div></div>
        """
        parsed = multimovies_download.parse_download_page(page, PAGE_URL)
        self.assertEqual(
            [m["url"] for m in parsed["mirrors"]],
            ["https://gofile.io/d/AAA", f"{BASE}/download/relative"],
        )

    def test_mirrors_outside_a_package_card_still_count(self):
        page = '<a class="dl-mirror-btn" href="https://gofile.io/d/AAA">GoFile</a>'
        parsed = multimovies_download.parse_download_page(page, PAGE_URL)
        self.assertEqual(len(parsed["mirrors"]), 1)
        self.assertEqual(parsed["mirrors"][0]["package"], "")


class ProbeMirrorTests(unittest.TestCase):
    def test_head_200_is_alive(self):
        opener = FakeOpener({
            ("HEAD", "https://mixdrop.ag/f/8l1llrxmapr7r9"): FakeResponse(
                200, "https://mxdrop.click/f/8l1llrxmapr7r9",
                {"Content-Type": "text/html"},
            ),
        })
        result = multimovies_download.probe_mirror(
            "https://mixdrop.ag/f/8l1llrxmapr7r9", opener=opener
        )
        self.assertTrue(result["alive"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["final_url"], "https://mxdrop.click/f/8l1llrxmapr7r9")
        self.assertEqual(result["content_type"], "text/html")

    def test_head_404_is_dead(self):
        opener = FakeOpener({
            ("HEAD", "https://1fichier.com/?dead"): FakeResponse(404, "https://1fichier.com/?dead"),
        })
        result = multimovies_download.probe_mirror(
            "https://1fichier.com/?dead", opener=opener
        )
        self.assertFalse(result["alive"])
        self.assertEqual(result["status"], 404)

    def test_head_refused_falls_back_to_range_get(self):
        url = "https://example.invalid/f/1"
        opener = FakeOpener({
            ("HEAD", url): _http_error(url, 405),
            ("GET", url): FakeResponse(206, url, {"Content-Type": "video/mp4"}),
        })
        result = multimovies_download.probe_mirror(url, opener=opener)
        self.assertTrue(result["alive"])
        self.assertEqual(result["status"], 206)
        self.assertEqual(
            [call[0] for call in opener.calls], ["HEAD", "GET"]
        )
        self.assertEqual(opener.calls[1][1], url)

    def test_transport_error_is_dead_without_a_status(self):
        opener = FakeOpener({
            ("HEAD", "https://down.invalid/f/1"): urllib.error.URLError("no route"),
        })
        result = multimovies_download.probe_mirror("https://down.invalid/f/1", opener=opener)
        self.assertFalse(result["alive"])
        self.assertIsNone(result["status"])
        self.assertTrue(result["error"])


class FetchAndCollectTests(unittest.TestCase):
    def test_fetch_returns_status_and_html(self):
        opener = FakeOpener({
            ("GET", PAGE_URL): FakeResponse(200, PAGE_URL, {}, LIVE_SHAPED_PAGE.encode()),
        })
        fetched = multimovies_download.fetch_download_page(
            BASE, "dhurandhar-the-revenge", 152000, opener=opener
        )
        self.assertEqual(fetched["status"], 200)
        self.assertIn("GoFile", fetched["html"])

    def test_fetch_404_is_data_not_an_exception(self):
        url = f"{BASE}/download/no-such-title"
        opener = FakeOpener({("GET", url): _http_error(url, 404)})
        fetched = multimovies_download.fetch_download_page(BASE, "no-such-title", opener=opener)
        self.assertEqual(fetched["status"], 404)
        self.assertEqual(fetched["html"], "")

    def test_collect_parses_a_fetched_page(self):
        opener = FakeOpener({
            ("GET", PAGE_URL): FakeResponse(200, PAGE_URL, {}, LIVE_SHAPED_PAGE.encode()),
        })
        result = multimovies_download.collect_download_mirrors(
            BASE, "dhurandhar-the-revenge", 152000, opener=opener
        )
        self.assertEqual(result["status"], 200)
        self.assertFalse(result["empty"])
        self.assertEqual(len(result["mirrors"]), 5)

    def test_collect_empty_page_is_zero_mirrors_with_empty_true(self):
        url = f"{BASE}/download/mookuthi-amman-2"
        opener = FakeOpener({
            ("GET", url): FakeResponse(200, url, {}, EMPTY_PAGE.encode()),
        })
        result = multimovies_download.collect_download_mirrors(
            BASE, "mookuthi-amman-2", opener=opener
        )
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["empty"])
        self.assertEqual(result["mirrors"], [])
        self.assertEqual(result["error"], "")

    def test_collect_non_200_reports_status_and_no_mirrors(self):
        url = f"{BASE}/download/no-such-title"
        opener = FakeOpener({("GET", url): _http_error(url, 404)})
        result = multimovies_download.collect_download_mirrors(
            BASE, "no-such-title", opener=opener
        )
        self.assertEqual(result["status"], 404)
        self.assertEqual(result["mirrors"], [])
        self.assertEqual(result["error"], "HTTP 404")

    def test_collect_with_probe_attaches_liveness(self):
        opener = FakeOpener({
            ("GET", PAGE_URL): FakeResponse(200, PAGE_URL, {}, LIVE_SHAPED_PAGE.encode()),
            ("HEAD", "https://gofile.io/d/6EeIGY"): FakeResponse(200, "https://gofile.io/d/6EeIGY"),
            ("HEAD", "https://1fichier.com/?11wgosdjba5xlhor7zh0&af=62851"): FakeResponse(
                404, "https://1fichier.com/?11wgosdjba5xlhor7zh0&af=62851"
            ),
            ("HEAD", "https://vikingfile.com/f/qoTlYKOGKM"): FakeResponse(200, "https://vikingfile.com/f/qoTlYKOGKM"),
            ("HEAD", "https://mixdrop.ag/f/8l1llrxmapr7r9"): FakeResponse(200, "https://mxdrop.click/f/8l1llrxmapr7r9"),
            ("HEAD", "https://megaup.net/1b9ac0ab039a8cff7aa084a07a94a673/Dhurandhar_The_Revenge_(2026)_Hindi_1080p_WEB-DL_ESub_[BollyFlix].mkv"): FakeResponse(200, "https://megaup.net/1b9ac0ab039a8cff7aa084a07a94a673/Dhurandhar_The_Revenge_(2026)_Hindi_1080p_WEB-DL_ESub_[BollyFlix].mkv"),
        })
        result = multimovies_download.collect_download_mirrors(
            BASE, "dhurandhar-the-revenge", 152000, probe=True, opener=opener
        )
        liveness = [m["liveness"] for m in result["mirrors"]]
        self.assertEqual([bool(item and item["alive"]) for item in liveness],
                         [True, False, True, True, True])
        self.assertEqual(liveness[3]["final_url"], "https://mxdrop.click/f/8l1llrxmapr7r9")

    def test_resolver_jobs_hand_mirrors_to_resolvers(self):
        parsed = multimovies_download.parse_download_page(LIVE_SHAPED_PAGE, PAGE_URL)
        jobs = multimovies_download.resolver_jobs(parsed)
        self.assertEqual(len(jobs), 5)
        self.assertEqual(
            {job["service"] for job in jobs},
            {"gofile-io", "1fichier-com", "vikingfile-com", "mixdrop-ag", "megaup-net"},
        )
        for job in jobs:
            self.assertIn("backend", job)
            self.assertIn("category", job)
            self.assertIn("url", job)
            self.assertIn("label", job)
            self.assertIn("package", job)
            self.assertIn("liveness", job)


if __name__ == "__main__":
    unittest.main()
