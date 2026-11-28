"""Offline regression tests for backend-loop item 9 (sitemap backlog +
parse_error triage, 2026-11-29).

Fully offline: a temp SQLite file (RADD_DB_PATH set before importing
fast_fetch), stubbed unwrappers / stubbed http_get, no sockets, no live DB.

Pins the three fixes:

  (a) `classify_crawl_failure` used to book every exception as
      `parse_error` — including an `HTTPError`, whose `.code` it read and
      then threw away, so a 404/403/429/5xx that escaped as an exception
      was recorded as "our parser broke". HTTP errors now fall through to
      the same code dispatch the `http_code=` path uses.
  (b) A save-validator refusal for a degenerate page (no usable title, no
      attributable site, a non-HTTP(S) URL) is `not_a_post` (permanent —
      retrying cannot grow the page a title), not a transient
      `parse_error`. Adapter-shape refusals stay `parse_error`.
  (c) One bad bridge link used to fail the whole page: the five per-site
      adapters called their unwrapper unguarded, so a raising bridge
      propagated out of `extract_post_data_*` and booked the page
      `parse_error`. Each call site now banks the bridge row unverified
      (the shape the unwrapper itself returns on failure) and keeps the
      release — the same degradation the generic Vegamovies path already
      had per release.

Also pins the shape the degenerate-HTML fixtures take: every adapter
returns a dict with zero releases (never raises) on an empty page, a
challenge page, or a title-only page, so those book `parse_no_releases`
downstream instead of `parse_error`.
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["RADD_DB_PATH"] = str(Path(_TMP.name) / "item9.db")
sys.path.insert(0, str(Path(__file__).parent))
import fast_fetch


def _http_error(code):
    return urllib.error.HTTPError("http://example.test/x", code, "err", {}, None)


class ClassifyHttpErrorTests(unittest.TestCase):
    """(a) an HTTPError classifies by its code, not as parse_error."""

    def test_http_error_404_is_gone(self):
        self.assertEqual("http_404_gone", fast_fetch.classify_crawl_failure(exc=_http_error(404)))

    def test_http_error_410_is_gone(self):
        self.assertEqual("http_410_gone", fast_fetch.classify_crawl_failure(exc=_http_error(410)))

    def test_http_error_403_is_forbidden(self):
        self.assertEqual("http_403_forbidden", fast_fetch.classify_crawl_failure(exc=_http_error(403)))

    def test_http_error_429_is_rate_limited(self):
        self.assertEqual("http_429_rate_limited", fast_fetch.classify_crawl_failure(exc=_http_error(429)))

    def test_http_error_5xx_is_upstream(self):
        for code in (500, 502, 503):
            self.assertEqual("http_5xx_upstream_error",
                             fast_fetch.classify_crawl_failure(exc=_http_error(code)))

    def test_http_error_408_is_timeout(self):
        self.assertEqual("timeout", fast_fetch.classify_crawl_failure(exc=_http_error(408)))

    def test_http_error_other_4xx_is_transport(self):
        self.assertEqual("transport_error", fast_fetch.classify_crawl_failure(exc=_http_error(401)))

    def test_http_code_kwarg_path_unchanged(self):
        self.assertEqual("http_404_gone", fast_fetch.classify_crawl_failure(http_code=404))
        self.assertEqual("http_429_rate_limited", fast_fetch.classify_crawl_failure(http_code=429))
        self.assertEqual("http_5xx_upstream_error", fast_fetch.classify_crawl_failure(http_code=503))
        self.assertEqual("parse_no_releases", fast_fetch.classify_crawl_failure(http_code=200))
        self.assertEqual("parse_no_releases", fast_fetch.classify_crawl_failure())

    def test_non_http_exceptions_still_parse_error(self):
        for exc in (
            ValueError("boom"),
            TypeError("not a dict"),
            KeyError("missing"),
            AttributeError("none has no attr"),
            IndexError("out of range"),
            json.JSONDecodeError("bad json", "doc", 0),
            sqlite3.IntegrityError("UNIQUE constraint failed: posts.url"),
            sqlite3.OperationalError("no such table: posts"),
        ):
            self.assertEqual("parse_error", fast_fetch.classify_crawl_failure(exc=exc),
                             type(exc).__name__)

    def test_timeout_urlerror_sqlite_locked_unchanged(self):
        self.assertEqual("timeout", fast_fetch.classify_crawl_failure(exc=TimeoutError("t")))
        self.assertEqual("transport_error",
                         fast_fetch.classify_crawl_failure(exc=urllib.error.URLError("dns")))
        self.assertEqual("transport_error",
                         fast_fetch.classify_crawl_failure(exc=OSError("reset")))
        self.assertEqual("sqlite_locked", fast_fetch.classify_crawl_failure(
            exc=sqlite3.OperationalError("database is locked")))
        self.assertEqual("sqlite_locked", fast_fetch.classify_crawl_failure(
            exc=sqlite3.OperationalError("database table is locked")))


class ClassifyNotAPostTests(unittest.TestCase):
    """(b) validator refusals about the page park it; shape bugs stay parse_error."""

    def test_missing_title_is_not_a_post(self):
        self.assertEqual(
            "not_a_post",
            fast_fetch.classify_crawl_failure(
                exc=ValueError("Scraped media data is missing a usable title")))

    def test_missing_site_is_not_a_post(self):
        self.assertEqual(
            "not_a_post",
            fast_fetch.classify_crawl_failure(
                exc=ValueError("Scraped media data is missing its source site")))

    def test_non_http_url_is_not_a_post(self):
        self.assertEqual(
            "not_a_post",
            fast_fetch.classify_crawl_failure(
                exc=ValueError("Source URL must be an absolute HTTP(S) URL: not a url")))

    def test_not_a_post_is_permanent(self):
        self.assertIn("not_a_post", fast_fetch.PERMANENT_CRAWL_CAUSES)
        self.assertNotIn("not_a_post", fast_fetch.TRANSIENT_CRAWL_CAUSES)
        scraped, attempts = fast_fetch.crawl_attempt_state("not_a_post", prior_attempts=0)
        self.assertEqual((-1, fast_fetch.MAX_CRAWL_ATTEMPTS), (scraped, attempts))

    def test_shape_refusals_stay_parse_error(self):
        for msg in (
            "Scraped media data is missing its source URL",
            "Scraped releases must be a list",
            "Release sources must be a list",
        ):
            self.assertEqual("parse_error",
                             fast_fetch.classify_crawl_failure(exc=ValueError(msg)), msg)


class ValidatorRefusalEndToEndTests(unittest.TestCase):
    """(b) through the real save path, on a temp DB."""

    def setUp(self):
        fast_fetch.init_db_once()
        self.loc = "https://katmoviehd.mom/download-720p/"
        with fast_fetch.get_db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sitemap_cache (loc, lastmod, slug, scraped, site)"
                " VALUES (?, '', 'download-720p', 0, 'katmoviehd')", (self.loc,))

    def _payload(self, **overrides):
        payload = {
            "url": "https://katmoviehd.mom/download-720p/",
            "slug": "download-720p",
            "title": "Test Movie (2024) Hindi",
            "clean_title": "Test Movie",
            "year": 2024,
            "content_type": "movie",
            "source_site": "katmoviehd",
            "releases": [],
        }
        payload.update(overrides)
        return payload

    def test_unknown_title_refuses_as_not_a_post(self):
        # A page titled "unknown" strips to clean_title "unknown" in the
        # adapter; the save refuses it (the validator falls back to the raw
        # title, so the refusal needs title and clean_title both unusable),
        # and the crawl books it not_a_post — never a transient parse_error.
        data = fast_fetch.extract_post_data_katmoviehd(
            "https://katmoviehd.mom/unknown/",
            "<html><head><title>unknown</title></head><body></body></html>",
            verbose=False)
        self.assertEqual("unknown", data["clean_title"])
        with self.assertRaises(ValueError) as ctx:
            fast_fetch.save_scraped_data(data, enrich_metadata=False)
        self.assertEqual("not_a_post",
                         fast_fetch.classify_crawl_failure(exc=ctx.exception))

    def test_quality_only_title_strips_to_empty_clean_title(self):
        # The adapter strips a quality-only title to clean_title ""; the
        # validator then falls back to the raw title, so this files (as a
        # junk-titled post) rather than refusing — pinned here so a future
        # validator change notices, not fixed in this item.
        data = fast_fetch.extract_post_data_katmoviehd(
            "https://katmoviehd.mom/download-720p/",
            "<html><head><title>Download 720p</title></head><body></body></html>",
            verbose=False)
        self.assertEqual("", data["clean_title"])
        self.assertEqual("Download 720p", data["title"])

    def test_empty_title_payload_refuses_as_not_a_post(self):
        with self.assertRaises(ValueError) as ctx:
            fast_fetch.save_scraped_data(
                self._payload(clean_title="", title=""), enrich_metadata=False)
        self.assertEqual("not_a_post",
                         fast_fetch.classify_crawl_failure(exc=ctx.exception))

    def test_release_less_page_books_parse_no_releases(self):
        pid = fast_fetch.save_scraped_data(
            self._payload(), enrich_metadata=False, queue_loc=self.loc)
        self.assertIsInstance(pid, int)
        with fast_fetch.get_db() as conn:
            row = conn.execute(
                "SELECT scraped, attempts, last_cause FROM sitemap_cache WHERE loc = ?",
                (self.loc,)).fetchone()
        self.assertEqual((-1, 1, "parse_no_releases"), tuple(row))


def _boom(*args, **kwargs):
    raise ValueError("boom from unwrapper")


class BridgeGuardTests(unittest.TestCase):
    """(c) a raising bridge degrades to one banked row, never a page failure."""

    def setUp(self):
        self._orig = {}
        for name in ("fetch_kmhd_bridge", "unwrap_mobilejsr",
                     "unwrap_linkszilla", "unwrap_hubcloud"):
            self._orig[name] = getattr(fast_fetch, name)
            setattr(fast_fetch, name, _boom)
        self.addCleanup(self._restore)

    def _restore(self):
        for name, fn in self._orig.items():
            setattr(fast_fetch, name, fn)

    def test_katmoviehd_bridge_failure_keeps_release(self):
        html = ('<html><head><title>Sinners (2025) Hindi</title></head><body>'
                '<div id="post_content"><a href="https://links.kmhd.me/file/abc123">DL</a>'
                '</div></body></html>')
        data = fast_fetch.extract_post_data_katmoviehd(
            "https://katmoviehd.mom/sinners-2025-hindi/", html, verbose=False)
        self.assertEqual(1, len(data["releases"]))
        src = data["releases"][0]["sources"][0]
        self.assertEqual("kmhd", src["service"])
        self.assertEqual("https://links.kmhd.me/file/abc123", src["final_url"])

    def test_7starhd_bridge_failure_keeps_release(self):
        html = ('<html><head><h1>Blue Whale (2024) Hindi</h1></head><body>'
                '<a href="https://mobilejsr.com/view/abc123">Download</a></body></html>')
        data = fast_fetch.extract_post_data_7starhd(
            "https://7starhd.surgery/blue-whale-2024-hindi-org-dual-audio-hdrip-1080p-720p-480p-esubs/",
            html, verbose=False)
        self.assertEqual(1, len(data["releases"]))
        src = data["releases"][0]["sources"][0]
        self.assertEqual("mobilejsr", src["service"])
        self.assertEqual("https://mobilejsr.com/view/abc123", src["final_url"])

    def test_10xflix_bridge_failure_keeps_release(self):
        html = ('<html><head><h1>Sundaram Master (2024)</h1></head><body>'
                '<a href="https://mobilejsr.com/view/abc123">Download</a></body></html>')
        data = fast_fetch.extract_post_data_10xflix(
            "https://10xflix.asia/sundaram-master-2024-amzn-hindi-org-dual-audio-south-movie-hdrip-1080p-720p-480p-esubs/",
            html, verbose=False)
        self.assertEqual(1, len(data["releases"]))
        src = data["releases"][0]["sources"][0]
        self.assertEqual("mobilejsr", src["service"])
        self.assertEqual("https://mobilejsr.com/view/abc123", src["final_url"])

    def test_ssrmovies_bridge_failure_keeps_release(self):
        html = ('<html><head><title>Some Movie (2024)</title></head><body>'
                '<a href="https://secure.linkszilla.top/view/abc123">Download</a></body></html>')
        data = fast_fetch.extract_post_data_ssrmovies(
            "https://new1.ssrmovies.page/some-movie-2024/", html, verbose=False)
        self.assertEqual(1, len(data["releases"]))
        src = data["releases"][0]["sources"][0]
        self.assertEqual("linkszilla", src["service"])
        self.assertEqual("https://secure.linkszilla.top/view/abc123", src["final_url"])

    def test_multimovies_bridge_failure_keeps_release(self):
        html = ('<html><head><title>Masters of the Universe (2026)</title></head><body>'
                '<a href="https://hubcloud.mov/drive/abc123">HubCloud</a></body></html>')
        data = fast_fetch.extract_post_data_multimovies(
            "https://m1.multimovies.courses/movie/masters-of-the-universe-167571",
            html, verbose=False)
        self.assertEqual(1, len(data["releases"]))
        src = data["releases"][0]["sources"][0]
        self.assertEqual("hubcloud", src["service"])
        self.assertEqual("https://hubcloud.mov/drive/abc123", src["final_url"])


def _no_network(*args, **kwargs):
    raise AssertionError("adapter tried a network fetch")


class AdapterDegenerateHtmlTests(unittest.TestCase):
    """Every adapter returns a release-less dict (never raises) on degenerate HTML."""

    FIXTURES = {
        "empty": "",
        "challenge": ("<html><head><title>Just a moment...</title></head><body>"
                      "<div id='cf-challenge'>Checking your browser</div></body></html>"),
        "title-only": "<html><head><title>Some Movie (2024) Hindi</title></head><body></body></html>",
        "quality-only": "<html><head><title>Download 720p</title></head><body></body></html>",
        "unknown-title": "<html><head><title>unknown</title></head><body></body></html>",
        "no-title": "<html><head></head><body><p>hello</p></body></html>",
    }
    ADAPTERS = {
        "multimovies": (fast_fetch.extract_post_data_multimovies,
                        "https://m1.multimovies.courses/movie/masters-of-the-universe-167571"),
        "katmoviehd": (fast_fetch.extract_post_data_katmoviehd,
                       "https://katmoviehd.mom/sinners-2025-hindi/"),
        "7starhd": (fast_fetch.extract_post_data_7starhd,
                    "https://7starhd.surgery/blue-whale-2024-hindi-org-dual-audio-hdrip-1080p-720p-480p-esubs/"),
        "10xflix": (fast_fetch.extract_post_data_10xflix,
                    "https://10xflix.asia/sundaram-master-2024-amzn-hindi-org-dual-audio-south-movie-hdrip-1080p-720p-480p-esubs/"),
        "ssrmovies": (fast_fetch.extract_post_data_ssrmovies,
                      "https://new1.ssrmovies.page/some-movie-2024/"),
        "filmyzilla": (fast_fetch.extract_post_data_filmyzilla,
                       "https://www.filmyzilla90.com/movie/17633/Amar-singh-chamkila-(2024)-hindi-movie.html"),
        "hdhub4u": (fast_fetch.extract_post_data_hdhub4u,
                    "https://hdtvb.net/some-movie-2024/"),
        "bollyshares": (fast_fetch.extract_post_data_bollyshares,
                        "https://bollyshares.xyz/some-movie-2024/"),
    }

    def test_no_adapter_raises_on_degenerate_html(self):
        orig = fast_fetch.http_get
        fast_fetch.http_get = _no_network
        try:
            for site, (fn, url) in self.ADAPTERS.items():
                for fx_name, fx in self.FIXTURES.items():
                    with self.subTest(site=site, fixture=fx_name):
                        data = fn(url, fx, verbose=False)
                        self.assertIsNotNone(data, (site, fx_name))
                        self.assertEqual([], data.get("releases"), (site, fx_name))
        finally:
            fast_fetch.http_get = orig


if __name__ == "__main__":
    print("fixture: %s (offline — temp DB, stubbed unwrappers, no network)"
          % Path(__file__).name)
    unittest.main(verbosity=2)
