#!/usr/bin/env python3
"""
test_hdhed_import.py — offline unit tests for the hdhed.com POST search client.

No test touches the network: every POST is a fake and every fixture is
shaped from the live capture (robots re-check 2026-12-09 §2 F4,
lane-B5-raw/hdhed_postsearch.body: POST /index.php with
do=search&subaction=search&story=avengers → 200, 166,988 B, 51
mentions of the query, 14 real result links). The rules this suite keeps,
and the measured fact each one exists because of:

* the search is a POST to /index.php with the form body
  do=search&subaction=search&story=<q> — the GET form without
  subaction=search returns the shell with no results.
* each result is a DLE <li class="thumb"> card: a poster <figure>
  whose anchor carries NO text, and a <figcaption> anchor carrying
  the title — the empty anchor must be skipped, not staged as a
  titleless result.
* result links are absolute https://hdhed.com/<slug>.html post URLs;
  the static pages (/rules.html, /dmca.html, /statistics.html) and
  off-site links are not results.
* the call fails closed: a blank query, a non-200, or an empty body
  returns [], never a guessed result.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_hdhed as hh  # noqa: E402

# Shaped on the live capture: thumb cards with a figure anchor (empty
# text) + a figcaption anchor (the title), one per-episode post, one
# duplicate card, static-page and off-site links that must be dropped.
SEARCH_HTML = """<!DOCTYPE html><html lang="en-US"><head>
<title>Site search &raquo; HDHub4u 2026</title>
</head><body>
<nav><a href="https://hdhed.com/rules.html">Rules</a><a href="https://hdhed.com/dmca.html">DMCA</a><a href="https://hdhed.com/disclaimer.html">Disclaimer</a><a href="https://hdhed.com/request-a-movie.html">Request a Movie</a></nav>
<ul class="search-results">
<li class="thumb col-md-2 col-sm-4 col-xs-6">
    <figure>
        <img src="" alt="Avengers Endgame (2019) Hollywood Hindi Dubbed Movie" title="Avengers Endgame (2019) Hollywood Hindi Dubbed Movie" onerror="this.onerror=null;this.src='/templates/hdhub4u/images/no-poster.webp';">
        <a href="https://hdhed.com/avengers-endgame-2019-hollywood-hindi-dubbed-movie.html" data-wpel-link="internal">
            <div class="thumb-hover"></div>
        </a>
    </figure>
    <figcaption>
        <a href="https://hdhed.com/avengers-endgame-2019-hollywood-hindi-dubbed-movie.html" data-wpel-link="internal">Avengers Endgame (2019) Hollywood Hindi Dubbed Movie</a>
    </figcaption>
</li>
<li class="thumb col-md-2 col-sm-4 col-xs-6">
    <figure>
        <img src="" alt="The Falcon and the Winter Soldier S01 (Ep.01-06) (2021) (Hindi + English) Dual Audio MCU Completed Web Series HEVC ESub" title="The Falcon and the Winter Soldier S01 (Ep.01-06) (2021) (Hindi + English) Dual Audio MCU Completed Web Series HEVC ESub">
        <a href="https://hdhed.com/the-falcon-and-the-winter-soldier-s01-ep-01-06-2021-hindi-english-dual-audio-mcu-completed-web-series-hevc-esub.html" data-wpel-link="internal">
            <div class="thumb-hover"></div>
        </a>
    </figure>
    <figcaption>
        <a href="https://hdhed.com/the-falcon-and-the-winter-soldier-s01-ep-01-06-2021-hindi-english-dual-audio-mcu-completed-web-series-hevc-esub.html" data-wpel-link="internal">The Falcon and the Winter Soldier S01 (Ep.01-06) (2021) (Hindi + English) Dual Audio MCU Completed Web Series HEVC ESub</a>
    </figcaption>
</li>
<li class="thumb col-md-2 col-sm-4 col-xs-6">
    <figure>
        <img src="" alt="Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub" title="Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub">
        <a href="https://hdhed.com/loki-s01-2021-hindi-english-dual-audio-completed-web-series-bluray-hevc-esub.html" data-wpel-link="internal">
            <div class="thumb-hover"></div>
        </a>
    </figure>
    <figcaption>
        <a href="https://hdhed.com/loki-s01-2021-hindi-english-dual-audio-completed-web-series-bluray-hevc-esub.html" data-wpel-link="internal">Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub</a>
    </figcaption>
</li>
<li class="thumb col-md-2 col-sm-4 col-xs-6">
    <figure>
        <img src="" alt="Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub" title="Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub">
        <a href="https://hdhed.com/loki-s01-2021-hindi-english-dual-audio-completed-web-series-bluray-hevc-esub.html" data-wpel-link="internal">
            <div class="thumb-hover"></div>
        </a>
    </figure>
    <figcaption>
        <a href="https://hdhed.com/loki-s01-2021-hindi-english-dual-audio-completed-web-series-bluray-hevc-esub.html" data-wpel-link="internal">Loki S01 (2021) (Hindi + English) Dual Audio Completed Web Series BluRay HEVC ESub</a>
    </figcaption>
</li>
</ul>
<footer><a href="https://hdhed.com/statistics.html">Statistics</a><a href="https://example.com/avengers.html">Elsewhere</a></footer>
</body></html>"""


class TestCallShape(unittest.TestCase):
    def test_search_url_is_index_php_on_canonical_base(self):
        self.assertEqual(hh.search_url(), "https://hdhed.com/index.php")
        self.assertEqual(hh.DEFAULT_BASE_URL, "https://hdhed.com")
        # hdri.pro is the registry alias, not the live base: it serves
        # the homepage for every unknown path (no robots/sitemap).
        self.assertEqual(hh.ALIAS_BASE_URL, "https://hdri.pro")

    def test_build_search_body_carries_do_and_subaction(self):
        self.assertEqual(
            hh.build_search_body("avengers"),
            "do=search&subaction=search&story=avengers")

    def test_build_search_body_urlencodes_the_query(self):
        self.assertEqual(
            hh.build_search_body("captain america"),
            "do=search&subaction=search&story=captain+america")


class TestParseSearchResults(unittest.TestCase):
    def test_figcaptions_yield_url_title_slug(self):
        results = hh.parse_search_results(SEARCH_HTML)
        self.assertEqual([r["slug"] for r in results], [
            "avengers-endgame-2019-hollywood-hindi-dubbed-movie",
            "the-falcon-and-the-winter-soldier-s01-ep-01-06-2021-hindi-english-dual-audio-mcu-completed-web-series-hevc-esub",
            "loki-s01-2021-hindi-english-dual-audio-completed-web-series-bluray-hevc-esub",
        ])
        self.assertEqual(
            results[0]["title"],
            "Avengers Endgame (2019) Hollywood Hindi Dubbed Movie")
        self.assertEqual(
            results[0]["url"],
            "https://hdhed.com/avengers-endgame-2019-hollywood-hindi-dubbed-movie.html")
        # The per-episode post is a real result, not a duplicate of the series.
        self.assertIn("Ep.01-06", results[1]["title"])

    def test_empty_figure_anchors_skipped_and_cards_deduped(self):
        results = hh.parse_search_results(SEARCH_HTML)
        # Four cards in the fixture, but the Loki card appears twice and
        # every figure anchor carries no text: 3 results, none titleless.
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r["title"] for r in results))
        self.assertEqual(len({r["url"] for r in results}), 3)

    def test_static_pages_and_offsite_links_dropped(self):
        results = hh.parse_search_results(SEARCH_HTML)
        urls = [r["url"] for r in results]
        self.assertNotIn("https://hdhed.com/rules.html", urls)
        self.assertNotIn("https://hdhed.com/dmca.html", urls)
        self.assertNotIn("https://hdhed.com/statistics.html", urls)
        # The live search page's other static pages also carry title
        # text (parsed 18 on the raw capture before this filter: 14
        # posts + these 4) — they are not results either.
        self.assertNotIn("https://hdhed.com/disclaimer.html", urls)
        self.assertNotIn("https://hdhed.com/request-a-movie.html", urls)
        self.assertNotIn("https://example.com/avengers.html", urls)

    def test_relative_post_links_join_against_base(self):
        html = ('<figcaption><a href="/avengers-endgame-2019-hollywood-hindi-dubbed-movie.html">'
                "Avengers Endgame (2019) Hollywood Hindi Dubbed Movie</a></figcaption>")
        results = hh.parse_search_results(html)
        self.assertEqual(
            results[0]["url"],
            "https://hdhed.com/avengers-endgame-2019-hollywood-hindi-dubbed-movie.html")

    def test_empty_html_is_empty(self):
        self.assertEqual(hh.parse_search_results(""), [])
        self.assertEqual(hh.parse_search_results("<html></html>"), [])


class TestSearchHdhed(unittest.TestCase):
    def test_search_posts_form_body_to_index_php(self):
        seen = {}

        def fake_post(url, body):
            seen["url"] = url
            seen["body"] = body
            return (200, SEARCH_HTML)

        results = hh.search_hdhed("avengers", post=fake_post)
        self.assertEqual(seen["url"], "https://hdhed.com/index.php")
        self.assertEqual(seen["body"],
                         "do=search&subaction=search&story=avengers")
        self.assertEqual(len(results), 3)

    def test_search_respects_limit(self):
        results = hh.search_hdhed(
            "avengers", post=lambda url, body: (200, SEARCH_HTML), limit=2)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["slug"],
                         "avengers-endgame-2019-hollywood-hindi-dubbed-movie")

    def test_search_fails_closed(self):
        for post in (lambda url, body: (404, ""),
                     lambda url, body: (200, ""),
                     lambda url, body: (403, "blocked")):
            self.assertEqual(hh.search_hdhed("avengers", post=post), [])
        self.assertEqual(hh.search_hdhed("   "), [])
        self.assertEqual(hh.search_hdhed(""), [])


if __name__ == "__main__":
    unittest.main()
