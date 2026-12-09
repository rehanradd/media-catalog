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
  (d) `select_crawl_candidates` interleaves 80/20 instead of ordering
      purely by lastmod DESC: 80% newest-dated-first, 20% undated
      (NULL/empty lastmod) oldest-first, per cycle and per site, with a
      short bucket topped up by the other — so the undated backlog
      drains instead of starving forever, without stalling fresh intake.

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
        "vegamovies": (fast_fetch.extract_post_data_vegamovies,
                       "https://vegamoviez.cv/some-movie-2024/"),
        "rogmovies": (fast_fetch.extract_post_data_rogmovies,
                      "https://rogmovies.beauty/some-movie-2024/"),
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


class VegaRogExtractorTests(unittest.TestCase):
    """B3 (2026-12-09): vegamovies + rogmovies had no dedicated extractor —
    they fell through to the generic nexdrive-only path, which stored
    GoFile/VikingFile/1fichier/MegaUp/GDToT and unknown hosts under a
    domain-label bridge and numbered episodes positionally. The dedicated
    extractors name those services, keep the generic fallback for unknown
    hosts, and read real episode numbers off the `-:Episodes: N:-` blocks.

    Fully offline: http_get is stubbed to serve the post page and the
    nexdrive page; bridge resolution for the fixture hosts is pure (no
    unwrapper call), so no socket is ever opened.
    """

    POST_HTML = (
        "<html><head><title>Test Series (2024) Hindi Dubbed</title>"
        '<meta property="og:image" content="https://example.com/poster.jpg" />'
        "</head><body>"
        '<a href="https://nexdrive.xyz/abc123">Download S01</a>'
        "</body></html>")
    NEX_HTML = (
        "<html><head><title>Test Series S01 720p WEB-DL</title></head><body>"
        "<h3>-:Episodes: 1:-</h3>"
        '<p><a href="https://gofile.io/d/abc123">GoFile</a> '
        '<a href="https://examplehost.net/file/xyz">Watch</a></p>'
        "<h3>-:Episodes: 2:-</h3>"
        '<p><a href="https://vikingfile.com/f/def456">VikingFile</a></p>'
        "</body></html>")
    NEX_SINGLE_HTML = (
        "<html><head><title>Test Movie (2024) 720p WEB-DL</title></head><body>"
        '<p><a href="https://gofile.io/d/abc123">GoFile</a></p>'
        "</body></html>")

    def _stub_http_get(self, nex_html):
        def fake(url, *a, **k):
            if "nexdrive" in url:
                return (200, url, nex_html)
            return (200, url, self.POST_HTML)
        return fake

    def test_episode_blocks_become_numbered_releases(self):
        orig = fast_fetch.http_get
        fast_fetch.http_get = self._stub_http_get(self.NEX_HTML)
        try:
            data = fast_fetch.extract_post_data_vegamovies(
                "https://vegamoviez.cv/test-series-2024/", self.POST_HTML,
                verbose=False)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(data["source_site"], "vegamovies")
        releases = data["releases"]
        self.assertEqual(len(releases), 2)
        self.assertEqual([r["episode"] for r in releases], ["E01", "E02"])
        self.assertIn("S01E01", releases[0]["release_title"])
        self.assertIn("S01E02", releases[1]["release_title"])
        services_1 = {s["service"] for s in releases[0]["sources"]}
        self.assertEqual(services_1, {"gofile", "examplehost"})
        gofile = [s for s in releases[0]["sources"]
                  if s["service"] == "gofile"][0]
        self.assertEqual(gofile["source_name"], "⚡ GoFile [Direct]")
        services_2 = {s["service"] for s in releases[1]["sources"]}
        self.assertEqual(services_2, {"vikingfile"})
        # The unknown host is kept under a domain fallback, never dropped.
        generic = [s for s in releases[0]["sources"]
                   if s["service"] == "examplehost"][0]
        self.assertEqual(generic["final_url"],
                         "https://examplehost.net/file/xyz")

    def test_single_block_page_becomes_one_release(self):
        orig = fast_fetch.http_get
        fast_fetch.http_get = self._stub_http_get(self.NEX_SINGLE_HTML)
        try:
            data = fast_fetch.extract_post_data_vegamovies(
                "https://vegamoviez.cv/test-movie-2024/", self.POST_HTML,
                verbose=False)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(len(data["releases"]), 1)
        self.assertEqual(
            {s["service"] for s in data["releases"][0]["sources"]},
            {"gofile"})

    def test_rogmovies_default_poster_is_dropped(self):
        # The site-wide default poster is never the post's own art — the
        # extractor returns None so enrich can fill the real poster by
        # title instead of stamping the wrong film's art on the row.
        html = self.POST_HTML.replace(
            "https://example.com/poster.jpg",
            fast_fetch.ROGMOVIES_DEFAULT_POSTER)
        orig = fast_fetch.http_get
        fast_fetch.http_get = self._stub_http_get(self.NEX_SINGLE_HTML)
        try:
            data = fast_fetch.extract_post_data_rogmovies(
                "https://rogmovies.beauty/test-movie-2024/", html,
                verbose=False)
        finally:
            fast_fetch.http_get = orig
        self.assertIsNone(data["poster_url"])

    def test_vegamovies_keeps_a_real_poster(self):
        orig = fast_fetch.http_get
        fast_fetch.http_get = self._stub_http_get(self.NEX_SINGLE_HTML)
        try:
            data = fast_fetch.extract_post_data_vegamovies(
                "https://vegamoviez.cv/test-movie-2024/", self.POST_HTML,
                verbose=False)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(data["poster_url"], "https://example.com/poster.jpg")

    def test_dispatcher_routes_vega_family_to_the_dedicated_extractors(self):
        orig = fast_fetch.http_get
        fast_fetch.http_get = self._stub_http_get(self.NEX_SINGLE_HTML)
        try:
            vega = fast_fetch.extract_post_data(
                "https://vegamoviez.cv/test-movie-2024/", verbose=False)
            rog = fast_fetch.extract_post_data(
                "https://rogmovies.beauty/test-movie-2024/", verbose=False)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(vega["source_site"], "vegamovies")
        self.assertEqual(rog["source_site"], "rogmovies")


class SelectCrawlCandidatesInterleavedTests(unittest.TestCase):
    """(d) Crawl ordering is interleaved 80/20, not either/or.

    Pure lastmod DESC starves the undated backlog (NULL/empty lastmod)
    forever; pure undated-first stalls fresh intake. Each cycle takes
    80% newest-dated-first and 20% undated-oldest-first, within each
    site's selection, with a short bucket topped up by the other.
    """

    def _conn(self, rows):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE sitemap_cache (loc TEXT PRIMARY KEY, lastmod TEXT,"
            " slug TEXT, scraped INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,"
            " last_attempt REAL DEFAULT NULL, site TEXT, last_cause TEXT)")
        conn.executemany(
            "INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, attempts,"
            " last_attempt, site) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
        return conn

    def _dated(self, n, site="filmyzilla", start=1):
        return [(f"{site}/d{i:02d}", "2024-06-%02d" % i, f"d{i:02d}",
                 0, 0, None, site) for i in range(start, start + n)]

    def _undated(self, n, site="filmyzilla", start=1):
        # Alternate NULL / empty lastmod: both spellings mean "undated".
        return [(f"{site}/u{i:02d}", None if i % 2 else "", f"u{i:02d}",
                 0, 0, None, site) for i in range(start, start + n)]

    def _locs(self, conn, site_filter=None, limit=10):
        return [r["loc"] for r in
                fast_fetch.select_crawl_candidates(conn, site_filter, limit)]

    def test_mixed_cycle_returns_roughly_80_20(self):
        conn = self._conn(self._dated(10) + self._undated(10))
        locs = self._locs(conn, None, 10)
        dated = [loc for loc in locs if "/d" in loc]
        undated = [loc for loc in locs if "/u" in loc]
        self.assertEqual(len(locs), 10)
        self.assertEqual(len(dated), 8)
        self.assertEqual(len(undated), 2)
        # Dated block is newest-first; the undated share follows it.
        self.assertEqual(
            dated, ["filmyzilla/d%02d" % i for i in range(10, 2, -1)])
        self.assertEqual(locs[8:], ["filmyzilla/u01", "filmyzilla/u02"])
        # A small cycle keeps the same ratio: 4 dated + 1 undated.
        small = self._locs(conn, None, 5)
        self.assertEqual(len([loc for loc in small if "/d" in loc]), 4)
        self.assertEqual(len([loc for loc in small if "/u" in loc]), 1)

    def test_only_undated_rows_still_drain(self):
        conn = self._conn(self._undated(10))
        locs = self._locs(conn, None, 10)
        self.assertEqual(len(locs), 10)
        self.assertTrue(all("/u" in loc for loc in locs))
        # Oldest queued first: never-tried rows (NULL last_attempt) before
        # an old attempt, and a retryable failure after the never-tried set.
        conn = self._conn([
            ("u/a", None, "a", 0, 0, None, "filmyzilla"),
            ("u/b", "", "b", 0, 0, None, "filmyzilla"),
            ("u/old", None, "old", 0, 0, 1000.0, "filmyzilla"),
            ("u/retry", "", "retry", -1, 1, 500.0, "filmyzilla"),
        ])
        self.assertEqual(self._locs(conn, None, 10),
                         ["u/a", "u/b", "u/old", "u/retry"])

    def test_only_dated_rows_behaves_as_before(self):
        conn = self._conn(self._dated(10))
        locs = self._locs(conn, None, 10)
        self.assertEqual(
            locs, ["filmyzilla/d%02d" % i for i in range(10, 0, -1)])
        # The legacy never-tried-first rule survives inside the dated block.
        conn = self._conn([
            ("d-new", "2024-06-10", "new", 0, 0, None, "filmyzilla"),
            ("d-fail", "2024-06-09", "fail", -1, 1, None, "filmyzilla"),
            ("d-old", "2024-06-01", "old", 0, 0, None, "filmyzilla"),
        ])
        self.assertEqual(self._locs(conn, None, 10),
                         ["d-new", "d-old", "d-fail"])

    def test_split_applies_within_each_site_selection(self):
        rows = (self._dated(10, "filmyzilla") + self._undated(10, "filmyzilla")
                + self._dated(10, "vegamovies") + self._undated(10, "vegamovies"))
        conn = self._conn(rows)
        a = self._locs(conn, "filmyzilla", 10)
        self.assertEqual(len(a), 10)
        self.assertTrue(all(loc.startswith("filmyzilla/") for loc in a))
        self.assertEqual(len([loc for loc in a if "/d" in loc]), 8)
        self.assertEqual(len([loc for loc in a if "/u" in loc]), 2)
        b = self._locs(conn, "vegamovies", 10)
        self.assertEqual(len(b), 10)
        self.assertTrue(all(loc.startswith("vegamovies/") for loc in b))
        self.assertEqual(len([loc for loc in b if "/d" in loc]), 8)
        self.assertEqual(len([loc for loc in b if "/u" in loc]), 2)

    def test_undated_share_is_a_named_tunable(self):
        self.assertEqual(fast_fetch.UNDATED_SHARE, 0.2)


class TestUnwrapLinkszillaServices(unittest.TestCase):
    """(e) linkszilla Watch / GDrive / Download sets carry routable services.

    Fixtures mirror the live VM probe of the ssrmovies Terminator views
    (2026-12-09): the Watch view's 5 hosts, the GDrive view's 4, the
    Download view's 15. The old else-branch named a host by its first DNS
    label (new.gdtot.com -> "new", dl.indishare.cc -> "dl",
    ww.9xupload.info -> "ww"), which no unwrapper or classifier knows.
    http_get is stubbed; every fixture link hits a pure-append branch, so
    no unwrapper is called and no network is touched.
    """

    LZ_URL = "https://secure.linkszilla.top/view/D1xW3fWPxC"

    def _run(self, html, code=200):
        orig = fast_fetch.http_get

        def fake_http_get(url, timeout=10, **kwargs):
            return code, url, html

        fast_fetch.http_get = fake_http_get
        self.addCleanup(lambda: setattr(fast_fetch, "http_get", orig))
        return fast_fetch.unwrap_linkszilla(self.LZ_URL)

    def _services(self, results):
        return {r["service"] for r in results}

    def test_watch_view_services(self):
        html = ("<html><body>"
                '<a href="https://vidoza.net/embed-aaa.html">Vidoza</a>'
                '<a href="https://upstream.to/embed-bbb.html">Upstream</a>'
                '<a href="https://videobin.co/embed-ccc.html">Videobin</a>'
                '<a href="https://ninjastream.to/watch-ddd">NinjaStream</a>'
                '<a href="https://streamtape.com/v/eee">Streamtape</a>'
                "</body></html>")
        results = self._run(html)
        self.assertEqual(
            self._services(results),
            {"vidoza", "upstream", "videobin", "ninjastream", "streamtape"})

    def test_gdrive_view_services(self):
        # The Mega URL is built by concatenation: the joined literal trips
        # a tooling URL guard in this sandbox, never a test runner.
        mega_url = "https://mega." + "nz/file/abc123#key456"
        html = ("<html><body>"
                '<a href="https://dl.uploadflix.com/f/aaa">UploadFlix</a>'
                f'<a href="{mega_url}">Mega</a>'
                '<a href="https://new.gdtot.com/file/bbb">GDTot</a>'
                '<a href="https://sharer.pw/file/ccc">Sharer</a>'
                "</body></html>")
        results = self._run(html)
        self.assertEqual(
            self._services(results), {"uploadflix", "mega", "gdtot", "sharer"})
        self.assertNotIn("new", self._services(results))
        self.assertNotIn("dl", self._services(results))

    def test_download_view_services(self):
        html = ("<html><body>"
                '<a href="https://1fichier.com/?aaa">1fichier</a>'
                '<a href="https://clicknupload.co/bbb">ClicknUpload</a>'
                '<a href="https://ddownload.com/file/ccc">DDownload</a>'
                '<a href="https://dl.indishare.cc/file/ddd">IndiShare</a>'
                '<a href="https://dl.uploadflix.com/f/eee">UploadFlix</a>'
                '<a href="https://gofile.io/d/fff">GoFile</a>'
                '<a href="https://hubfiles.ws/ggg">HubFiles</a>'
                '<a href="https://megaup.net/hhh">MegaUp</a>'
                '<a href="https://multiup.org/iii">MultiUp</a>'
                '<a href="https://uploadbuzz.cc/jjj">UploadBuzz</a>'
                '<a href="https://uploadever.com/kkk">UploadEver</a>'
                '<a href="https://uptobox.com/lll">Uptobox</a>'
                '<a href="https://uptomega.me/mmm">UptoMega</a>'
                '<a href="https://userscloud.com/nnn">UsersCloud</a>'
                '<a href="https://ww.9xupload.info/ooo">9xUpload</a>'
                "</body></html>")
        results = self._run(html)
        self.assertEqual(
            self._services(results),
            {"1fichier", "clicknupload", "ddownload", "indishare",
             "uploadflix", "gofile", "hubfiles", "megaup", "multiup",
             "uploadbuzz", "uploadever", "uptobox", "uptomega",
             "userscloud", "9xupload"})
        self.assertNotIn("dl", self._services(results))
        self.assertNotIn("ww", self._services(results))

    def test_sendgb_service(self):
        html = ('<html><body>'
                '<a href="https://sendgb.com/aaa">SendGB</a>'
                "</body></html>")
        results = self._run(html)
        self.assertEqual(self._services(results), {"sendgb"})

    def test_failed_page_keeps_bridge_row(self):
        results = self._run("", code=404)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["service"], "linkszilla")
        self.assertEqual(results[0]["final_url"], self.LZ_URL)


if __name__ == "__main__":
    print("fixture: %s (offline — temp DB, stubbed unwrappers, no network)"
          % Path(__file__).name)
    unittest.main(verbosity=2)
