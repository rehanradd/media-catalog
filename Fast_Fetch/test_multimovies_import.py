#!/usr/bin/env python3
"""Offline tests for the complete MultiMovies import path.

Field-population tests (2026-11-23) use fixtures modelled on the live
12th Fail detail page: JSON-LD (datePublished, duration, rating), the
cinejoy spec box (Runtime / Release Date / Quality), and the cast grid.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fast_fetch
import import_multimovies


class MultiMoviesImportTests(unittest.TestCase):
    def test_sitemap_locs_support_namespace_and_entities(self):
        xml = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://m1.multimovies.courses/movie/a?x=1&amp;y=2</loc></url>
        </urlset>"""
        self.assertEqual(
            import_multimovies._locs(xml),
            ["https://m1.multimovies.courses/movie/a?x=1&y=2"],
        )

    def test_episode_url_maps_to_root_and_coordinates(self):
        result = import_multimovies.series_root_for_episode(
            "https://m1.multimovies.courses/series/show-name/season/2/episode/7"
        )
        self.assertEqual(
            result,
            ("https://m1.multimovies.courses/series/show-name", 2, 7),
        )

    @patch("import_multimovies.fetch_sitemap_inventory")
    def test_discover_sitemaps_groups_episodes_by_root(self, mock_inventory):
        mock_inventory.return_value = (
            ["https://m1.multimovies.courses/movie/movie-a"],
            [
                "https://m1.multimovies.courses/series/show-x/season/1/episode/2",
                "https://m1.multimovies.courses/series/show-x/season/1/episode/1",
            ],
        )
        client = import_multimovies.SiteClient("https://m1.multimovies.courses", 0.0)
        titles, episodes, grouped = import_multimovies.discover_sitemaps(client)
        self.assertEqual(titles, ["https://m1.multimovies.courses/movie/movie-a"])
        self.assertEqual(len(episodes), 2)
        root = "https://m1.multimovies.courses/series/show-x"
        self.assertIn(root, grouped)
        self.assertEqual(grouped[root][0], "https://m1.multimovies.courses/series/show-x/season/1/episode/1")
        self.assertEqual(grouped[root][1], "https://m1.multimovies.courses/series/show-x/season/1/episode/2")

    def test_download_page_discovery_only_accepts_same_site_download_routes(self):
        page = """
        <a class="cinejoy-btn-download" href="/download/movie-a">Download</a>
        <a href="https://m1.multimovies.courses/download/movie-b">More</a>
        <a href="https://ads.example/redirect">Ad</a>
        """
        self.assertEqual(
            import_multimovies.download_page_urls(
                "https://m1.multimovies.courses/movie/movie-a",
                page,
                "m1.multimovies.courses",
            ),
            [
                "https://m1.multimovies.courses/download/movie-a",
                "https://m1.multimovies.courses/download/movie-b",
            ],
        )

    def test_download_page_discovery_finds_episode_and_season_zip_shapes(self):
        # Trace §1.2.30: series episode pages link
        # /download/<slug>?s=<s>&e=<e> and /download/<slug>?s=<s>&zip=1.
        page = """
        <a href="/download/friends-sex-and-games?s=1&e=1">Download S01E01</a>
        <a href="/download/friends-sex-and-games?s=1&zip=1">Season Zip</a>
        <a href="https://ads.example/out">Ad</a>
        """
        self.assertEqual(
            import_multimovies.download_page_urls(
                "https://m1.multimovies.courses/series/friends-sex-and-games/season/1/episode/1",
                page,
                "m1.multimovies.courses",
            ),
            [
                "https://m1.multimovies.courses/download/friends-sex-and-games?s=1&e=1",
                "https://m1.multimovies.courses/download/friends-sex-and-games?s=1&zip=1",
            ],
        )

    def test_hubcloud_mirrors_normalise_to_the_hubcloud_service(self):
        # Trace §1.2.30: the /download/ episode page lists 5x HubCloud
        # (Direct) at hubcloud.ist/drive/<id>. The service must be the
        # canonical "hubcloud" the unwrapper routes on — not
        # "hubcloud-ist", which no dispatch branch names.
        page = """
        <div class="quality-group"><h3>480p</h3>
          <a class="dl-mirror-btn" href="https://hubcloud.ist/drive/ABC123">HubCloud (Direct)</a>
          <a class="dl-mirror-btn" href="https://hubcloud.ist/drive/DEF456">HubCloud (Direct)</a>
          <a class="dl-mirror-btn" href="https://fastdl.beer/dl?id=abc">GDFlix</a>
        </div>
        """
        releases = import_multimovies.parse_download_mirrors(
            page,
            "https://m1.multimovies.courses/download/friends-sex-and-games?s=1&e=1",
            "m1.multimovies.courses",
            {"clean_title": "Friends Sex and Games", "year": 2024, "language": "Hindi"},
            season=1, episode=1,
        )
        self.assertEqual(len(releases), 1)
        services = [s["service"] for s in releases[0]["sources"]]
        self.assertEqual(services.count("hubcloud"), 2)
        self.assertNotIn("hubcloud-ist", services)
        self.assertEqual(releases[0]["episode"], "E01")

    def test_empty_download_page_is_no_link_not_a_fabricated_one(self):
        # Trace §1.2.30: movie /download/ pages are currently EMPTY
        # ("No download mirrors found") — honour that: no releases.
        page = """
        <div class="download-page"><p>No download mirrors found</p></div>
        """
        releases = import_multimovies.parse_download_mirrors(
            page,
            "https://m1.multimovies.courses/download/how-to-rob-a-bank",
            "m1.multimovies.courses",
            {"clean_title": "How to Rob a Bank", "year": 2024, "language": "Hindi"},
        )
        self.assertEqual(releases, [])

    def test_download_mirrors_are_grouped_by_quality_and_typed(self):
        page = """
        <div class="quality-group"><h3>1080p</h3>
          <a class="dl-mirror-btn" href="https://fastdl.beer/dl?id=abc">GDFlix</a>
          <a class="dl-mirror-btn" href="https://filebee.xyz/file/xyz">Google Drive</a>
        </div>
        <a href="https://ads.example/out">Advertisement</a>
        """
        releases = import_multimovies.parse_download_mirrors(
            page,
            "https://m1.multimovies.courses/download/movie-a",
            "m1.multimovies.courses",
            {"clean_title": "Movie A", "year": 2024, "language": "Hindi"},
        )
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["quality"], "1080P")
        self.assertEqual(len(releases[0]["sources"]), 2)
        self.assertEqual(
            {source["playback_type"] for source in releases[0]["sources"]},
            {"download"},
        )
        self.assertNotIn("ads.example", str(releases))

    def test_episode_watch_servers_preserve_each_server_type(self):
        page = """
        <script>
        var watchConfig = {
          "initialServers": [
            {"name":"Cineverse","type":"iframe","url":"https://embed.example/movie/1","quality":"HD"},
            {"name":"Direct HLS","type":"hls","url":"https://cdn.example/movie/1.m3u8","quality":"FHD"}
          ]
        };
        </script>
        """
        media = {"clean_title": "Series A", "language": "Hindi"}
        releases = import_multimovies.episode_releases(
            page,
            "https://m1.multimovies.courses/series/series-a/season/1/episode/2",
            media,
            1,
            2,
        )
        self.assertEqual(len(releases), 2)
        self.assertEqual(
            [release["episode"] for release in releases],
            ["E02", "E02"],
        )
        self.assertEqual(
            [release["sources"][0]["playback_type"] for release in releases],
            ["iframe", "hls"],
        )
        self.assertEqual(releases[0]["season"], "S01")

    def test_parser_can_skip_episode_fetch_and_link_resolution(self):
        page = """
        <title>Series A (2024) - MultiMovies</title>
        <a href="/series/series-a/season/8/episode/1">Episode</a>
        <script>var watchConfig = {"initialServers":[
          {"name":"Cineverse","type":"iframe","url":"https://embed.example/movie/1"}
        ]};</script>
        """
        with patch.object(fast_fetch, "http_get", side_effect=AssertionError("unexpected fetch")), \
             patch.object(fast_fetch, "resolve_vidout_playlist", side_effect=AssertionError("unexpected resolve")):
            data = fast_fetch.extract_post_data_multimovies(
                "https://m1.multimovies.courses/series/series-a",
                page,
                verbose=False,
                crawl_episodes=False,
                resolve_streams=False,
            )
        self.assertEqual(data["content_type"], "series")
        self.assertEqual(data["releases"][0]["sources"][0]["playback_type"], "iframe")

    def test_restricted_title_filter_matches_project_rules(self):
        self.assertTrue(import_multimovies._is_restricted("Some Adult Title", "some-title"))
        self.assertTrue(import_multimovies._is_restricted("Show", "show-nsfw"))
        self.assertFalse(import_multimovies._is_restricted("Family Movie", "family-movie-2024"))

    def test_source_playback_type_is_saved_after_schema_migration(self):
        original_db_path = fast_fetch.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                fast_fetch.DB_PATH = Path(temp_dir) / "test.db"
                fast_fetch.init_db()
                post_id = fast_fetch.save_scraped_data(
                    {
                        "url": "https://m1.multimovies.courses/movie/test-title",
                        "slug": "test-title",
                        "title": "Test Title",
                        "clean_title": "Test Title",
                        "content_type": "movie",
                        "source_site": "multimovies",
                        "releases": [{
                            "release_title": "Test Title Cineverse",
                            "quality": "HD",
                            "source_site": "multimovies",
                            "sources": [{
                                "source_name": "Cineverse [iframe]",
                                "service": "cineverse",
                                "resource_id": "1",
                                "source_url": "https://embed.example/movie/1",
                                "final_url": "https://embed.example/movie/1",
                                "playback_type": "iframe",
                            }],
                        }],
                    },
                    enrich_metadata=False,
                    ensure_db=False,
                )
                with fast_fetch.get_db() as conn:
                    row = conn.execute(
                        """
                        SELECT ds.playback_type
                        FROM download_sources ds
                        JOIN releases r ON r.id = ds.release_id
                        WHERE r.post_id = ?
                        """,
                        (post_id,),
                    ).fetchone()
                self.assertEqual(row["playback_type"], "iframe")
        finally:
            fast_fetch.DB_PATH = original_db_path


SAMPLE_MM_DETAIL_HTML = """
<!DOCTYPE html>
<html><head>
<title>12th Fail (2023) - MultiMovies</title>
<meta name="description" content="Inspired by millions of UPSC students' lives and struggles.">
<meta property="og:image" content="https://image.tmdb.org/t/p/w342/98KWNgcxjdkGaenBS2bKLjZMayZ.jpg">
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"Movie","name":"12th Fail",
 "url":"https://m1.multimovies.courses/movie/12th-fail-33452",
 "description":"Inspired by millions of UPSC students' lives and struggles.",
 "image":"https://image.tmdb.org/t/p/w1280/a7u1CU5wb05PSd1IWuP57rSx8zt.jpg",
 "genre":["Animation","Drama"],"datePublished":"2023-10-27","duration":"PT2H26M",
 "aggregateRating":{"@type":"AggregateRating","ratingValue":7.4,"ratingCount":4}}
</script>
<script>
var watchItem = {"titleId":33452,"title":"12th Fail",
 "poster":"https://image.tmdb.org/t/p/w342/98KWNgcxjdkGaenBS2bKLjZMayZ.jpg",
 "backdrop":"https://image.tmdb.org/t/p/w780/a7u1CU5wb05PSd1IWuP57rSx8zt.jpg",
 "type":"movie","url":"/movie/12th-fail-33452"};
var watchConfig = {"initialServers":[
  {"name":"Cineverse","type":"iframe","url":"https://embed.example/movie/1","quality":"HD"}
]};
</script>
</head><body>
<div class="cinejoy-spec-box">
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Runtime</span>
<span class="cinejoy-spec-val">2h 26m</span>
</div>
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Language</span>
<span class="cinejoy-spec-val">Not specified</span>
</div>
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Release Date</span>
<span class="cinejoy-spec-val">Oct 27, 2023</span>
</div>
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Quality</span>
<span class="cinejoy-spec-val">1080p</span>
</div>
</div>
<div class="cinejoy-cast-section">
<h2 class="cinejoy-section-title">Cast</h2>
<div class="cinejoy-cast-grid">
<a href="/person/1208682" class="cinejoy-cast-card">
<img src="https://image.tmdb.org/t/p/w185/zvpP52P7CtVXYONmvWrH1aOcRTx.jpg" alt="Vikrant Massey" class="cinejoy-cast-img" />
<div class="cinejoy-cast-name">Vikrant Massey</div>
<div class="cinejoy-cast-role">Manoj Kumar Sharma</div>
</a>
<a href="/person/3112841" class="cinejoy-cast-card">
<img src="https://image.tmdb.org/t/p/w185/aVemlgs6LIf1GzrpTPjyoV14Y2s.jpg" alt="Medha Shankr" class="cinejoy-cast-img" />
<div class="cinejoy-cast-name">Medha Shankr</div>
<div class="cinejoy-cast-role">Shraddha Joshi</div>
</a>
</div>
</div>
</body></html>
"""

SAMPLE_MM_DETAIL_NO_JSONLD_HTML = """
<!DOCTYPE html>
<html><head><title>Plain Film (2024) - MultiMovies</title></head><body>
<script>
var watchConfig = {"initialServers":[
  {"name":"Cineverse","type":"iframe","url":"https://embed.example/movie/2","quality":"HD"}
]};
</script>
<div class="cinejoy-spec-box">
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Runtime</span>
<span class="cinejoy-spec-val">1h 45m</span>
</div>
<div class="cinejoy-spec-row">
<span class="cinejoy-spec-label">Release Date</span>
<span class="cinejoy-spec-val">Mar 3, 2024</span>
</div>
</div>
</body></html>
"""

SAMPLE_MM_DETAIL_NO_YEAR_HTML = """
<!DOCTYPE html>
<html><head><title>Mystery Film - MultiMovies</title></head><body>
<script>
var watchConfig = {"initialServers":[
  {"name":"Cineverse","type":"iframe","url":"https://embed.example/movie/3","quality":"HD"}
]};
</script>
</body></html>
"""


class MultiMoviesFieldPopulationTests(unittest.TestCase):
    def _extract(self, page_html, url):
        with patch.object(fast_fetch, "http_get", side_effect=AssertionError("unexpected fetch")), \
             patch.object(fast_fetch, "resolve_vidout_playlist", side_effect=AssertionError("unexpected resolve")):
            return fast_fetch.extract_post_data_multimovies(
                url, page_html, verbose=False,
                crawl_episodes=False, resolve_streams=False)

    def test_jsonld_duration_release_date_cast_quality(self):
        data = self._extract(
            SAMPLE_MM_DETAIL_HTML, "https://m1.multimovies.courses/movie/12th-fail-33452")
        self.assertIsNotNone(data)
        self.assertEqual(data["year"], 2023)
        # PT2H26M -> 146 min (the catalog's "90 min" convention).
        self.assertEqual(data["duration"], "146 min")
        self.assertEqual(data["release_date"], "2023-10-27")
        # Actor names only — the character roles are not cast members.
        self.assertEqual(data["cast_names"], "Vikrant Massey, Medha Shankr")
        self.assertNotIn("Manoj Kumar Sharma", data["cast_names"])
        # The spec box's Quality is the discover-API quality value.
        self.assertEqual(json.loads(data["raw_meta"]), {"quality": "1080p"})
        self.assertEqual(data["imdb_rating"], "7.4")
        self.assertIn("Drama", data["genres"])
        self.assertEqual(
            data["releases"][0]["release_title"],
            "12th Fail (2023) Stream Server Cineverse")

    def test_spec_box_fills_duration_and_release_date_without_jsonld(self):
        data = self._extract(
            SAMPLE_MM_DETAIL_NO_JSONLD_HTML, "https://m1.multimovies.courses/movie/plain-film")
        self.assertEqual(data["duration"], "105 min")
        self.assertEqual(data["release_date"], "Mar 3, 2024")
        self.assertIsNone(data["cast_names"])
        self.assertIsNone(data["raw_meta"])

    def test_no_year_means_no_empty_parens_in_release_title(self):
        data = self._extract(
            SAMPLE_MM_DETAIL_NO_YEAR_HTML, "https://m1.multimovies.courses/movie/mystery-film")
        self.assertIsNone(data["year"])
        self.assertEqual(
            data["releases"][0]["release_title"],
            "Mystery Film Stream Server Cineverse")
        self.assertNotIn("()", data["releases"][0]["release_title"])

    def test_youtube_trailer_id_is_a_trailer_record_not_a_play_link(self):
        # Trace §1.2.30 / lane-F: the page HTML names the trailer as a
        # plain YouTube link. It lands in raw_meta only — no release,
        # no source row, nothing playable.
        page = SAMPLE_MM_DETAIL_NO_YEAR_HTML.replace(
            "</body>",
            '<a href="https://www.youtube.com/watch?v=wu8fg04W3VA">Watch Trailer</a></body>')
        data = self._extract(
            page, "https://m1.multimovies.courses/movie/friends-sex-and-games")
        self.assertEqual(
            json.loads(data["raw_meta"]),
            {"trailer": {"youtube_id": "wu8fg04W3VA"}})
        self.assertNotIn("youtube", json.dumps(data["releases"]))

    def test_trailer_id_shapes(self):
        cases = (
            ("https://www.youtube.com/watch?v=SNDUEuZAYTU", "SNDUEuZAYTU"),
            ("https://youtu.be/KdZBcsIWhbY", "KdZBcsIWhbY"),
            ("https://www.youtube.com/embed/wu8fg04W3VA", "wu8fg04W3VA"),
            ("https://www.youtube.com/watch?x=1&v=wu8fg04W3VA&t=5s", "wu8fg04W3VA"),
        )
        for url, want in cases:
            with self.subTest(url=url):
                self.assertEqual(
                    fast_fetch.extract_trailer_id(f'<a href="{url}">t</a>'), want)
        self.assertIsNone(fast_fetch.extract_trailer_id("<html></html>"))
        self.assertIsNone(fast_fetch.extract_trailer_id(""))
        # A 10-char id is not a YouTube id — never half-match one.
        self.assertIsNone(fast_fetch.extract_trailer_id(
            '<a href="https://youtu.be/short1234">t</a>'))

    def test_duration_helpers(self):
        self.assertEqual(fast_fetch._iso8601_duration_minutes("PT2H26M"), 146)
        self.assertEqual(fast_fetch._iso8601_duration_minutes("PT45M"), 45)
        self.assertEqual(fast_fetch._iso8601_duration_minutes("PT1H"), 60)
        self.assertIsNone(fast_fetch._iso8601_duration_minutes("PT0S"))
        self.assertIsNone(fast_fetch._iso8601_duration_minutes("not-a-duration"))
        self.assertEqual(fast_fetch._display_runtime_minutes("2h 26m"), 146)
        self.assertEqual(fast_fetch._display_runtime_minutes("45m"), 45)
        self.assertIsNone(fast_fetch._display_runtime_minutes("Not specified"))

    def test_fields_save_to_staging_db(self):
        data = self._extract(
            SAMPLE_MM_DETAIL_HTML, "https://m1.multimovies.courses/movie/12th-fail-33452")
        original_db_path = fast_fetch.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                fast_fetch.DB_PATH = Path(temp_dir) / "test.db"
                fast_fetch.init_db()
                post_id = fast_fetch.save_scraped_data(
                    data, enrich_metadata=False, ensure_db=False)
                with fast_fetch.get_db() as conn:
                    row = conn.execute(
                        "SELECT duration, release_date, cast_names, raw_meta"
                        " FROM posts WHERE id = ?",
                        (post_id,),
                    ).fetchone()
                self.assertEqual(row["duration"], "146 min")
                self.assertEqual(row["release_date"], "2023-10-27")
                self.assertEqual(row["cast_names"], "Vikrant Massey, Medha Shankr")
                self.assertEqual(json.loads(row["raw_meta"]), {"quality": "1080p"})
        finally:
            fast_fetch.DB_PATH = original_db_path


SEARCH_API_PAYLOAD = {
    "movies": [
        {"id": 780, "title": "Batman 2 : The Dark Knight", "type": "movie",
         "year": 2008, "rating": 8.5, "quality": "1080p",
         "poster": "https://image.tmdb.org/t/p/w185/qJ2tW6WMUDux911r6m7haRef0WH.jpg",
         "url": "/movie/the-dark-knight-780"},
    ],
    "tv_shows": [
        {"id": 926, "title": "Dark", "type": "tv", "year": 2017, "rating": 8.4,
         "quality": "1080p",
         "poster": "https://image.tmdb.org/t/p/w185/darkposter.jpg",
         "url": "/series/dark-926"},
    ],
    "people": [
        {"id": 605, "name": "Darko Perić", "type": "person", "role": "Acting",
         "image": "/assets/img/default-col.svg",
         "url": "/person/605-darko-peri"},
    ],
    "results": [
        {"id": 780, "title": "Batman 2 : The Dark Knight", "type": "movie",
         "year": 2008, "rating": 8.5, "quality": "1080p",
         "poster": "https://image.tmdb.org/t/p/w185/qJ2tW6WMUDux911r6m7haRef0WH.jpg",
         "url": "/movie/the-dark-knight-780"},
        {"id": 926, "title": "Dark", "type": "tv", "year": 2017, "rating": 8.4,
         "quality": "1080p",
         "poster": "https://image.tmdb.org/t/p/w185/darkposter.jpg",
         "url": "/series/dark-926"},
    ],
    "total": 3,
}


class MultiMoviesSearchApiTests(unittest.TestCase):
    def _fake_get(self, payload, status=200, calls=None):
        def fake(url):
            if calls is not None:
                calls.append(url)
            return (status, url, json.dumps(payload))
        return fake

    def test_short_query_never_calls_the_api(self):
        calls = []
        data = fast_fetch.search_multimovies_api(
            "a", _get=self._fake_get(SEARCH_API_PAYLOAD, calls=calls),
            _base="https://m1.multimovies.bar")
        self.assertEqual(calls, [])
        self.assertEqual(data, {"movies": [], "tv_shows": [], "people": [],
                                "results": [], "total": 0})
        self.assertEqual(fast_fetch.search_multimovies(
            "a", _get=self._fake_get(SEARCH_API_PAYLOAD, calls=calls),
            _base="https://m1.multimovies.bar"), [])

    def test_full_payload_keeps_categories_people_and_total(self):
        calls = []
        data = fast_fetch.search_multimovies_api(
            "dark", _get=self._fake_get(SEARCH_API_PAYLOAD, calls=calls),
            _base="https://m1.multimovies.bar")
        self.assertEqual(len(calls), 1)
        self.assertIn("q=dark", calls[0])
        self.assertIn("limit=6", calls[0])
        self.assertEqual(data["total"], 3)
        self.assertEqual([m["id"] for m in data["movies"]], [780])
        self.assertEqual([t["id"] for t in data["tv_shows"]], [926])
        self.assertEqual(data["people"][0]["name"], "Darko Perić")
        self.assertEqual(data["people"][0]["type"], "person")
        self.assertEqual(len(data["results"]), 2)

    def test_missing_total_is_recomputed(self):
        payload = dict(SEARCH_API_PAYLOAD)
        payload.pop("total")
        data = fast_fetch.search_multimovies_api(
            "dark", _get=self._fake_get(payload),
            _base="https://m1.multimovies.bar")
        self.assertEqual(data["total"], 3)  # 2 results + 1 person

    def test_glued_poster_split_is_defensive_only(self):
        # Defensive only (double-verify 2026-12-09: the glued-poster bug
        # was NOT reproduced in 5 fresh samples). The helper pins the
        # split behaviour on a synthetic glued input; no test requires the
        # bug to exist live.
        fixed = fast_fetch._fix_multimovies_poster(
            "https://image.tmdb.org/t/p/w185https://image.tmdb.org/t/p/original/abc123.jpg")
        self.assertEqual(
            fixed, "https://image.tmdb.org/t/p/original/abc123.jpg")
        plain = "https://image.tmdb.org/t/p/w185/qJ2tW6WMUDux911r6m7haRef0WH.jpg"
        self.assertEqual(fast_fetch._fix_multimovies_poster(plain), plain)
        self.assertEqual(
            fast_fetch._fix_multimovies_poster("/assets/img/default-col.svg"),
            "/assets/img/default-col.svg")
        self.assertEqual(fast_fetch._fix_multimovies_poster(None), "")

    def test_wrapper_merges_categories_and_people_without_duplicates(self):
        results = fast_fetch.search_multimovies(
            "dark", _get=self._fake_get(SEARCH_API_PAYLOAD),
            _base="https://m1.multimovies.bar")
        self.assertEqual(
            [(r["id"], r["type"]) for r in results],
            [(780, "movie"), (926, "tv"), (605, "person")])
        person = [r for r in results if r["type"] == "person"][0]
        self.assertEqual(person["title"], "Darko Perić")
        self.assertEqual(person["url"], "/person/605-darko-peri")

    def test_non_200_and_bad_json_return_empty(self):
        self.assertEqual(fast_fetch.search_multimovies(
            "dark", _get=self._fake_get({}, status=403),
            _base="https://m1.multimovies.bar"), [])
        self.assertEqual(fast_fetch.search_multimovies_api(
            "dark", _get=lambda url: (200, url, "not json"),
            _base="https://m1.multimovies.bar")["total"], 0)

    def test_api_base_is_the_live_m1_host_not_the_registry_base(self):
        base = fast_fetch._multimovies_api_base()
        self.assertTrue(base.startswith("https://m1.multimovies."),
                        base)
        self.assertNotIn("garden", base)
# ---------------------------------------------------------------------------
# watchConfig parse (Multimovies §2.2): one page fetch gives the title id,
# season/episode, all 7 servers, and the TMDb/IMDb ids carried by the
# server embed URLs. Fixtures are the live server URL shapes probed from
# the VM 2026-12-09 (How to Rob a Bank movie + The Substitute S01E01);
# the theneozen key value is a placeholder — only the URL shape matters.
# ---------------------------------------------------------------------------

WATCHCONFIG_MOVIE_HTML = """
<script>
var watchConfig = {"titleId":177571,"season":1,"episode":1,"initialServers":[
 {"id":"autoembed_1","name":"Cineverse","type":"iframe","url":"https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1437511","quality":"HD","is_custom":false},
 {"id":"autoembed_2","name":"GD mirror","type":"iframe","url":"https://streams.theneozen.com/embed/movie/tt35866986?key=0123456789abcdef0123456789abcdef01234567","quality":"HD","is_custom":false},
 {"id":"autoembed_3","name":"HubCloud","type":"iframe","url":"https://hdplay4u.tv/watch/tt35866986?embed=1","quality":"HD","is_custom":false},
 {"id":"autoembed_4","name":"Vidrift","type":"iframe","url":"https://embed.vidrift.net/embed/movie/1437511","quality":"HD","is_custom":false},
 {"id":"autoembed_5","name":"Nexus","type":"iframe","url":"https://www.moviesnexus.fun/movie/1437511?sv=multi-audio","quality":"HD","is_custom":false},
 {"id":"autoembed_6","name":"VIDOUT","type":"iframe","url":"https://vidout.pages.dev/movie/tt35866986","quality":"HD","is_custom":false},
 {"id":"autoembed_7","name":"Vidbolt","type":"iframe","url":"https://vidbolt.xyz/movie/1437511","quality":"HD","is_custom":false}
],"directEpisode":false,"playRequested":false};
</script>
"""

WATCHCONFIG_EPISODE_HTML = """
<script>
var watchConfig = {"titleId":177572,"season":1,"episode":1,"initialServers":[
 {"id":"autoembed_1","name":"Cineverse","type":"iframe","url":"https://rozgarlelo.modiplay.xyz/embed/tmdb/tv?id=303552&s=1&e=1","quality":"HD","is_custom":false},
 {"id":"autoembed_2","name":"GD mirror","type":"iframe","url":"https://streams.theneozen.com/embed/tv/303552/1/1?key=0123456789abcdef0123456789abcdef01234567","quality":"HD","is_custom":false},
 {"id":"autoembed_3","name":"HubCloud","type":"iframe","url":"https://hdplay4u.tv/series/tmdb-tv-303552/s-1/ep-1?embed=1","quality":"HD","is_custom":false},
 {"id":"autoembed_4","name":"Vidrift","type":"iframe","url":"https://embed.vidrift.net/embed/tv/303552/1/1","quality":"HD","is_custom":false},
 {"id":"autoembed_5","name":"Nexus","type":"iframe","url":"https://www.moviesnexus.fun/tv/303552/1/1","quality":"HD","is_custom":false},
 {"id":"autoembed_6","name":"VIDOUT","type":"iframe","url":"https://vidout.pages.dev/tv/303552/s1/e1","quality":"HD","is_custom":false},
 {"id":"autoembed_7","name":"Vidbolt","type":"iframe","url":"https://vidbolt.xyz/tv/303552/1/1","quality":"HD","is_custom":false}
],"directEpisode":false,"playRequested":false};
</script>
"""


class TestWatchConfigParse(unittest.TestCase):
    def test_movie_config_gives_title_servers_and_both_ids(self):
        config = import_multimovies.parse_watch_config(WATCHCONFIG_MOVIE_HTML)
        self.assertEqual(config["title_id"], 177571)
        self.assertEqual(config["season"], 1)
        self.assertEqual(config["episode"], 1)
        self.assertEqual(len(config["servers"]), 7)
        self.assertEqual(
            [server["name"] for server in config["servers"]],
            ["Cineverse", "GD mirror", "HubCloud", "Vidrift", "Nexus",
             "VIDOUT", "Vidbolt"])
        self.assertEqual(config["tmdb_id"], 1437511)
        self.assertEqual(config["imdb_id"], "tt35866986")

    def test_episode_config_gives_tv_ids_and_no_imdb_id(self):
        # Episode server URLs carry the TMDB TV id in every shape but no
        # IMDb id anywhere — the episode parse must report that honestly
        # instead of inheriting an id from somewhere else.
        config = import_multimovies.parse_watch_config(WATCHCONFIG_EPISODE_HTML)
        self.assertEqual(config["title_id"], 177572)
        self.assertEqual(config["season"], 1)
        self.assertEqual(config["episode"], 1)
        self.assertEqual(len(config["servers"]), 7)
        self.assertEqual(config["tmdb_id"], 303552)
        self.assertIsNone(config["imdb_id"])

    def test_server_ids_cover_all_three_url_shapes(self):
        cases = {
            "https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1437511": (1437511, None),
            "https://rozgarlelo.modiplay.xyz/embed/tmdb/tv?id=303552&s=1&e=1": (303552, None),
            "https://streams.theneozen.com/embed/movie/tt35866986?key=x": (None, "tt35866986"),
            "https://streams.theneozen.com/embed/tv/303552/1/1?key=x": (303552, None),
            "https://hdplay4u.tv/watch/tt35866986?embed=1": (None, "tt35866986"),
            "https://embed.vidrift.net/embed/movie/1437511": (1437511, None),
            "https://www.moviesnexus.fun/movie/1437511?sv=multi-audio": (1437511, None),
            "https://vidout.pages.dev/movie/tt35866986": (None, "tt35866986"),
            "https://vidbolt.xyz/movie/1437511": (1437511, None),
            "https://example.com/movie/no-ids-here": (None, None),
        }
        for url, expected in cases.items():
            self.assertEqual(import_multimovies._server_ids_from_url(url),
                             expected, url)

    def test_parse_watch_servers_still_returns_the_server_list(self):
        servers = import_multimovies.parse_watch_servers(WATCHCONFIG_MOVIE_HTML)
        self.assertEqual(len(servers), 7)
        self.assertEqual(servers[0]["name"], "Cineverse")

    def test_missing_or_broken_config_is_empty_not_an_exception(self):
        self.assertEqual(
            import_multimovies.parse_watch_config("<html><body>no config</body></html>"),
            {"title_id": None, "season": None, "episode": None,
             "servers": [], "tmdb_id": None, "imdb_id": None})
        self.assertEqual(
            import_multimovies.parse_watch_config(
                "<script>var watchConfig = {\"initialServers\": [;</script>"),
            {"title_id": None, "season": None, "episode": None,
             "servers": [], "tmdb_id": None, "imdb_id": None})
        self.assertEqual(import_multimovies.parse_watch_servers(""), [])

    def test_cineverse_only_page_still_yields_tmdb_id(self):
        # Regression: the old fast_fetch path regex could not see
        # Cineverse's ?id= form, so a page whose only server is Cineverse
        # lost its TMDb id entirely.
        page = """
        <title>How to Rob a Bank (2026) - MultiMovies</title>
        <script>
        var watchConfig = {"titleId":177571,"season":1,"episode":1,"initialServers":[
          {"name":"Cineverse","type":"iframe","url":"https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1437511","quality":"HD"}
        ]};
        </script>
        """
        with patch.object(fast_fetch, "http_get",
                          side_effect=AssertionError("unexpected fetch")), \
             patch.object(fast_fetch, "resolve_vidout_playlist",
                          side_effect=AssertionError("unexpected resolve")):
            data = fast_fetch.extract_post_data_multimovies(
                "https://m1.multimovies.courses/movie/how-to-rob-a-bank",
                page, verbose=False, crawl_episodes=False, resolve_streams=False)
        self.assertEqual(data["tmdb_id"], 1437511)
        self.assertIsNone(data["imdb_id"])

class MultiMoviesHistoryCommentsTests(unittest.TestCase):
    def _history_art_request(self, calls, payload=None, status=200):
        body = json.dumps(payload if payload is not None else {
            "items": [{"titleId": 780,
                       "backdrop": "https://image.tmdb.org/t/p/w780/abc.jpg"}]
        }).encode("utf-8")

        def fake_request(method, url, headers, data):
            calls.append((method, url, headers, data))
            return (status, body, "application/json")

        return fake_request

    def test_history_art_posts_twelve_capped_items(self):
        calls = []
        items = [{"titleId": 700 + n, "season": 1, "episode": n + 1}
                 for n in range(13)]
        data = fast_fetch.fetch_multimovies_history_art(
            items, _request=self._history_art_request(calls))
        self.assertEqual(len(calls), 1)
        method, url, headers, sent = calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/api/history_art"), url)
        self.assertEqual(headers["Content-Type"], "application/json")
        posted = json.loads(sent.decode("utf-8"))
        self.assertEqual(len(posted["items"]), 12)
        self.assertEqual(posted["items"][0]["titleId"], 700)
        self.assertEqual(posted["items"][11]["titleId"], 711)
        self.assertEqual(data, {"items": [{
            "titleId": 780,
            "backdrop": "https://image.tmdb.org/t/p/w780/abc.jpg"}]})

    def test_history_art_skips_items_without_a_title_id(self):
        calls = []
        data = fast_fetch.fetch_multimovies_history_art(
            [{"season": 1}, {"titleId": "780", "season": 1, "episode": 1}],
            _request=self._history_art_request(calls))
        posted = json.loads(calls[0][3].decode("utf-8"))
        self.assertEqual(posted["items"],
                         [{"titleId": 780, "season": 1, "episode": 1}])
        self.assertEqual(data["items"][0]["titleId"], 780)

    def test_history_art_empty_input_makes_no_call(self):
        calls = []
        data = fast_fetch.fetch_multimovies_history_art(
            [], _request=self._history_art_request(calls))
        self.assertEqual(calls, [])
        self.assertEqual(data, {"items": []})

    def test_history_art_failure_answers_the_empty_shape(self):
        for status in (0, 405, 500):
            data = fast_fetch.fetch_multimovies_history_art(
                [{"titleId": 780, "season": 1, "episode": 1}],
                _request=self._history_art_request([], status=status))
            self.assertEqual(data, {"items": []},
                             f"status {status} did not answer empty")

    def test_comments_gets_the_envelope_and_passes_comments_through(self):
        calls = []
        payload = {"enabled": True,
                   "comments": [{"id": 1, "author": "A",
                                 "text": "Great film!", "created_at": "2026-12-01"}],
                   "total": 1, "csrf_token": "c70a1b2c", "moderation": True}

        def fake_request(method, url, headers, data):
            calls.append((method, url, headers, data))
            return (200, json.dumps(payload).encode("utf-8"),
                    "application/json")

        data = fast_fetch.fetch_multimovies_comments(
            177571, limit=12, offset=0, _request=fake_request)
        self.assertEqual(len(calls), 1)
        method, url, headers, sent = calls[0]
        self.assertEqual(method, "GET")
        self.assertIn("/api/comments.php?", url)
        self.assertIn("title_id=177571", url)
        self.assertIn("limit=12", url)
        self.assertIn("offset=0", url)
        self.assertIsNone(sent)
        self.assertEqual(data, payload)

    def test_comments_empty_live_shape(self):
        def fake_request(method, url, headers, data):
            return (200, json.dumps(
                {"enabled": True, "comments": [], "total": 0,
                 "csrf_token": "c70a1b2c", "moderation": True}).encode("utf-8"),
                "application/json")

        data = fast_fetch.fetch_multimovies_comments(
            177571, _request=fake_request)
        self.assertEqual(data, {"enabled": True, "comments": [], "total": 0,
                                "csrf_token": "c70a1b2c", "moderation": True})

    def test_comments_failure_answers_the_empty_shape(self):
        def failing(method, url, headers, data):
            return (0, b"", "")

        data = fast_fetch.fetch_multimovies_comments(
            177571, _request=failing)
        self.assertEqual(data, {"enabled": False, "comments": [], "total": 0,
                                "csrf_token": None, "moderation": False})
        bad_id = fast_fetch.fetch_multimovies_comments(
            "not-an-id", _request=failing)
        self.assertEqual(bad_id["comments"], [])

DISCOVER_FEED_PAYLOAD = {
    "items": [
        {"id": 1347, "type": "tv", "slug": "money-heist-1347",
         "url": "/series/money-heist-1347", "title": "Money Heist",
         "year": 2017, "rating": 8.2, "quality": "1080p", "audio": "",
         "kind": "Series",
         "poster": "https://image.tmdb.org/t/p/w342/heist.jpg",
         "backdrop": "https://image.tmdb.org/t/p/w780/heistbg.jpg",
         "views": 952915},
        {"id": 780, "type": "movie", "slug": "the-dark-knight-780",
         "url": "/movie/the-dark-knight-780", "title": "Batman 2 : The Dark Knight",
         "year": 2008, "rating": 8.5, "quality": "1080p", "audio": "",
         "kind": "Movie",
         "poster": "https://image.tmdb.org/t/p/w342/dark.jpg",
         "backdrop": "https://image.tmdb.org/t/p/w780/darkbg.jpg",
         "views": 364672},
    ],
    "sections": [],
    "reason": "Made for you",
    "personalized": False,
    "signal_count": 0,
}


class MultiMoviesDiscoverApiTests(unittest.TestCase):
    def test_bare_feed_is_a_get_and_returns_the_full_envelope(self):
        calls = []

        def fake_get(url):
            calls.append(url)
            return (200, url, json.dumps(DISCOVER_FEED_PAYLOAD))

        data = fast_fetch.discover_multimovies(
            _get=fake_get, _base="https://m1.multimovies.bar")
        self.assertEqual(calls, ["https://m1.multimovies.bar/api/discover"])
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["views"], 952915)
        self.assertEqual(data["items"][0]["kind"], "Series")
        self.assertEqual(data["reason"], "Made for you")
        self.assertFalse(data["personalized"])
        self.assertEqual(data["signal_count"], 0)
        # Rotating feed: never cached locally, never canonical — but
        # back-to-back calls CAN repeat (short server-side cache).
        self.assertTrue(data["rotating_feed"])
        self.assertFalse(data["surprise_pick"])

    def test_suggestions_posts_mode_and_cleaned_history(self):
        seen = {}

        def fake_request(method, url, headers, data_bytes):
            seen["method"] = method
            seen["url"] = url
            seen["payload"] = json.loads(data_bytes.decode("utf-8"))
            seen["content_type"] = headers.get("Content-Type")
            return (200, json.dumps(DISCOVER_FEED_PAYLOAD).encode("utf-8"),
                    "application/json")

        history = [
            {"titleId": 780, "type": "movie", "updatedAt": 1796000000000,
             "time": 100, "duration": 9000, "progressKnown": True,
             "junk_key": "dropped"},
            {"type": "movie"},  # no titleId: dropped
        ]
        data = fast_fetch.discover_multimovies(
            "suggestions", history, _request=fake_request,
            _base="https://m1.multimovies.bar")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], "https://m1.multimovies.bar/api/discover")
        self.assertEqual(seen["content_type"], "application/json")
        self.assertEqual(seen["payload"]["mode"], "suggestions")
        self.assertEqual(seen["payload"]["history"], [
            {"titleId": 780, "type": "movie", "updatedAt": 1796000000000,
             "time": 100, "duration": 9000, "progressKnown": True}])
        self.assertEqual(len(data["items"]), 2)

    def test_history_is_capped_at_24_items(self):
        seen = {}

        def fake_request(method, url, headers, data_bytes):
            seen["payload"] = json.loads(data_bytes.decode("utf-8"))
            return (200, json.dumps(DISCOVER_FEED_PAYLOAD).encode("utf-8"),
                    "application/json")

        history = [{"titleId": i, "type": "movie"} for i in range(30)]
        fast_fetch.discover_multimovies(
            "feed", history, _request=fake_request,
            _base="https://m1.multimovies.bar")
        self.assertEqual(len(seen["payload"]["history"]), 24)

    def test_surprise_singular_item_is_normalized_to_items(self):
        surprise = {"item": DISCOVER_FEED_PAYLOAD["items"][1],
                    "personalized": False}

        def fake_request(method, url, headers, data_bytes):
            return (200, json.dumps(surprise).encode("utf-8"),
                    "application/json")

        data = fast_fetch.discover_multimovies(
            "surprise", [], _request=fake_request,
            _base="https://m1.multimovies.bar")
        self.assertTrue(data["surprise_pick"])
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["title"],
                         "Batman 2 : The Dark Knight")

    def test_unknown_mode_raises_before_any_call(self):
        with self.assertRaises(ValueError):
            fast_fetch.discover_multimovies(
                "trending", _request=lambda *a: (_ for _ in ()).throw(
                    AssertionError("must not call")))

    def test_non_200_and_bad_json_return_empty_items(self):
        def fake_request(method, url, headers, data_bytes):
            return (403, b"", "text/html")

        data = fast_fetch.discover_multimovies(
            "suggestions", [], _request=fake_request,
            _base="https://m1.multimovies.bar")
        self.assertEqual(data["items"], [])
        self.assertTrue(data["rotating_feed"])

    def test_wrapper_returns_the_items_list_with_kind_and_audio(self):
        calls = []

        def fake_get(url):
            calls.append(url)
            return (200, url, json.dumps(DISCOVER_FEED_PAYLOAD))

        with patch.object(fast_fetch, "http_get", side_effect=fake_get):
            items = fast_fetch.fetch_multimovies_discover()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["kind"], "Series")
        self.assertEqual(items[0]["audio"], "")

SITEMAP_INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://m1.multimovies.bar/sitemap-pages.xml</loc></sitemap>
<sitemap><loc>https://m1.multimovies.bar/sitemap-titles-1.xml</loc></sitemap>
<sitemap><loc>https://m1.multimovies.bar/sitemap-titles-2.xml</loc></sitemap>
<sitemap><loc>https://m1.multimovies.bar/sitemap-episodes-1.xml</loc></sitemap>
</sitemapindex>"""

SITEMAP_TITLES_1_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://m1.multimovies.bar/movie/pathaan-5</loc><lastmod>2024-09-23</lastmod></url>
<url><loc>https://m1.multimovies.bar/movie/elio-91792</loc><lastmod>2026-12-08</lastmod></url>
</urlset>"""

SITEMAP_TITLES_2_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://m1.multimovies.bar/series/dark-926</loc><lastmod>2026-12-07</lastmod></url>
</urlset>"""

SITEMAP_EPISODES_1_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://m1.multimovies.bar/series/dark-926/season/1/episode/1</loc><lastmod>2026-12-08</lastmod></url>
<url><loc>https://m1.multimovies.bar/series/dark-926/season/1/episode/2</loc><lastmod>2026-12-01</lastmod></url>
</urlset>"""

class _StubSitemapClient:
    """Offline stand-in for import_multimovies.SiteClient (sitemaps only)."""

    def __init__(self, pages):
        self.base_url = "https://m1.multimovies.bar"
        self._pages = pages

    def get_text(self, url, check_robots=True):
        return (200, url, self._pages[url])


def _stub_sitemap_pages():
    base = "https://m1.multimovies.bar"
    return {
        f"{base}/sitemap.xml": SITEMAP_INDEX_XML,
        f"{base}/sitemap-pages.xml": "<urlset></urlset>",
        f"{base}/sitemap-titles-1.xml": SITEMAP_TITLES_1_XML,
        f"{base}/sitemap-titles-2.xml": SITEMAP_TITLES_2_XML,
        f"{base}/sitemap-episodes-1.xml": SITEMAP_EPISODES_1_XML,
    }


class MultiMoviesSitemapIncrementalTests(unittest.TestCase):
    def test_sitemap_entries_parse_loc_lastmod_namespaces_and_entities(self):
        xml = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://m1.multimovies.bar/movie/a?x=1&amp;y=2</loc>
          <lastmod>2026-12-08</lastmod></url>
          <url><sitemap:loc xmlns:sitemap="http://example">https://m1.multimovies.bar/movie/b</sitemap:loc></url>
        </urlset>"""
        self.assertEqual(
            import_multimovies._sitemap_entries(xml),
            [("https://m1.multimovies.bar/movie/a?x=1&y=2", "2026-12-08"),
             ("https://m1.multimovies.bar/movie/b", None)],
        )

    def test_fetch_sitemap_entries_returns_pairs_and_skips_pages_map(self):
        client = _StubSitemapClient(_stub_sitemap_pages())
        titles, episodes = import_multimovies.fetch_sitemap_entries(client)
        self.assertEqual(titles, [
            ("https://m1.multimovies.bar/movie/pathaan-5", "2024-09-23"),
            ("https://m1.multimovies.bar/movie/elio-91792", "2026-12-08"),
            ("https://m1.multimovies.bar/series/dark-926", "2026-12-07"),
        ])
        self.assertEqual(episodes, [
            ("https://m1.multimovies.bar/series/dark-926/season/1/episode/1",
             "2026-12-08"),
            ("https://m1.multimovies.bar/series/dark-926/season/1/episode/2",
             "2026-12-01"),
        ])

    def test_fetch_sitemap_inventory_still_returns_plain_urls(self):
        client = _StubSitemapClient(_stub_sitemap_pages())
        titles, episodes = import_multimovies.fetch_sitemap_inventory(client)
        self.assertEqual(len(titles), 3)
        self.assertEqual(len(episodes), 2)
        self.assertTrue(all(isinstance(url, str) for url in titles + episodes))

    def test_select_changed_entries_new_newer_and_stale(self):
        cached = {
            "https://m1.multimovies.bar/movie/old": "2026-12-01",
            "https://m1.multimovies.bar/movie/same": "2026-12-08",
            "https://m1.multimovies.bar/movie/nomod": None,
        }
        entries = [
            ("https://m1.multimovies.bar/movie/new", "2026-12-08"),
            ("https://m1.multimovies.bar/movie/old", "2026-12-08"),
            ("https://m1.multimovies.bar/movie/same", "2026-12-08"),
            ("https://m1.multimovies.bar/movie/nomod", "2026-12-08"),
            ("https://m1.multimovies.bar/movie/nomod2", None),
        ]
        self.assertEqual(
            import_multimovies.select_changed_entries(cached, entries),
            [("https://m1.multimovies.bar/movie/new", "2026-12-08"),
             ("https://m1.multimovies.bar/movie/old", "2026-12-08"),
             ("https://m1.multimovies.bar/movie/nomod2", None)],
        )

    def test_cache_urls_stores_lastmod_and_plain_urls_keep_it(self):
        original_db_path = fast_fetch.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                fast_fetch.DB_PATH = Path(temp_dir) / "test.db"
                fast_fetch.init_db()
                import_multimovies._cache_urls([
                    ("https://m1.multimovies.bar/movie/elio-91792", "2026-12-08"),
                    "https://m1.multimovies.bar/movie/pathaan-5",
                ])
                self.assertEqual(
                    import_multimovies._cache_lastmods(),
                    {"https://m1.multimovies.bar/movie/elio-91792": "2026-12-08",
                     "https://m1.multimovies.bar/movie/pathaan-5": None},
                )
                # A later plain-URL cache must not wipe a recorded lastmod.
                import_multimovies._cache_urls(
                    ["https://m1.multimovies.bar/movie/elio-91792"])
                self.assertEqual(
                    import_multimovies._cache_lastmods()[
                        "https://m1.multimovies.bar/movie/elio-91792"],
                    "2026-12-08",
                )
        finally:
            fast_fetch.DB_PATH = original_db_path

    def test_changed_roots_only_new_and_newer_with_episode_roots(self):
        client = _StubSitemapClient(_stub_sitemap_pages())
        cached = {
            "https://m1.multimovies.bar/movie/pathaan-5": "2024-09-23",
            "https://m1.multimovies.bar/movie/elio-91792": "2026-12-01",
            "https://m1.multimovies.bar/series/dark-926": "2026-12-07",
            "https://m1.multimovies.bar/series/dark-926/season/1/episode/1": "2026-12-01",
            "https://m1.multimovies.bar/series/dark-926/season/1/episode/2": "2026-12-01",
        }
        roots, titles, episodes = import_multimovies.changed_roots(
            client, cached)
        self.assertEqual(titles,
                         ["https://m1.multimovies.bar/movie/elio-91792"])
        self.assertEqual(episodes, [
            "https://m1.multimovies.bar/series/dark-926/season/1/episode/1"])
        # The changed episode pulls in its series root.
        self.assertEqual(roots, [
            "https://m1.multimovies.bar/movie/elio-91792",
            "https://m1.multimovies.bar/series/dark-926",
        ])

    def test_incremental_and_dry_run_conflict(self):
        with self.assertRaises(SystemExit):
            import_multimovies.parse_args(["--incremental", "--dry-run"])
        args = import_multimovies.parse_args(["--incremental"])
        self.assertTrue(args.incremental)
        self.assertFalse(args.dry_run)

if __name__ == "__main__":
    unittest.main()
