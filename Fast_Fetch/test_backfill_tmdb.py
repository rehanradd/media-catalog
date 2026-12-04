#!/usr/bin/env python3
"""Offline tests for `backfill_tmdb.py` and the `season_artwork` wire shape.

Nothing here opens a socket: the HTTP client is replaced by a fake that returns
canned TMDB payloads, and the database is a temporary file. The tests pin the
three decisions that can quietly produce wrong artwork if they drift:

* a title search must not accept a different work (year/title guard);
* a season without its own poster must not inherit the work's poster;
* only public art CDNs may leave the API, because season rows have no
  `posts.poster_url` fallback behind `/api/v1/art`.

Also folded in (2026-12-01, item-10 retry rewrite): the `Item10*` classes
below cover `retry_release_less.py` (audit classification, dry-run purity,
apply idempotency on ledger + staging) and the moviesflix recurrence fix.
They lived in a standalone retry-test module, deleted so the branch could
be pushed without touching `.github/workflows/*`; this module is the
already-registered home for one-off data-repair scripts' tests.
The `DeadPosterRepairTests` class at the end covers
`repair_dead_posters.py` (sweep 2026-11-30: jiopic 404 + keepimg 403 poster
hosts, beyond T5's shared-URL set) against an in-memory fixture catalog.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse
from unittest.mock import patch

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "importers"))

import backfill_tmdb as tmdb
import fix_bundled_posters as fix_bp
import fast_fetch
import import_moviesflix as mf  # noqa: E402
import poster_guard
import retry_release_less as retry  # noqa: E402
import repair_dead_posters as dead_posters
import viewer

TV_DETAIL = {
    "id": 99,
    "poster_path": "/root.jpg",
    "backdrop_path": "/backdrop-1.jpg",
    "images": {
        "posters": [],
        "backdrops": [
            {"file_path": "/backdrop-2.jpg", "vote_average": 5.0,
             "vote_count": 10, "iso_639_1": None},
        ],
    },
    "external_ids": {"imdb_id": "tt1234567"},
    "seasons": [
        {"season_number": 0, "poster_path": "/specials.jpg", "episode_count": 1},
        {"season_number": 1, "poster_path": "/season-1.jpg", "episode_count": 2},
        {"season_number": 2, "poster_path": None, "episode_count": 1},
    ],
}

SEASON_PAYLOADS = {
    1: {
        "poster_path": "/season-1.jpg",
        "images": {"posters": []},
        "episodes": [
            {"episode_number": 1, "still_path": "/still-1-1.jpg"},
            {"episode_number": 2, "still_path": None},
        ],
    },
    2: {
        "poster_path": None,
        "images": {"posters": [
            {"file_path": "/season-2.jpg", "vote_average": 7.0,
             "vote_count": 4, "iso_639_1": "en"},
        ]},
        "episodes": [
            {"episode_number": 1, "still_path": "/still-2-1.jpg"},
        ],
    },
}


class FakeClient:
    def __init__(self, *, detail=None, seasons=None, find=None, search=None):
        self._detail = detail
        self._seasons = seasons or SEASON_PAYLOADS
        self._find = find
        self._search = search
        self.calls = []

    def detail(self, kind, tmdb_id):
        self.calls.append(("detail", kind, tmdb_id))
        return self._detail

    def season(self, tmdb_id, number):
        self.calls.append(("season", tmdb_id, number))
        return self._seasons.get(number)

    def find(self, imdb_id):
        self.calls.append(("find", imdb_id))
        return self._find

    def search(self, kind, query, year):
        self.calls.append(("search", kind, query, year))
        return self._search


def post_row(**overrides):
    row = {
        "id": 7,
        "title": "Example Show (2020) Complete Series",
        "clean_title": "Example Show",
        "year": 2020,
        "content_type": "series",
        "seasons": "Season 1",
        "poster_url": None,
        "backdrop_urls": None,
        "tmdb_id": None,
        "imdb_id": None,
        "genres": None,
        "synopsis": None,
        "imdb_rating": None,
    }
    row.update(overrides)
    return row


CINEMETA_META = {
    "id": "tt1234567",
    "name": "Example Show",
    "type": "series",
    "year": "2020",
    "genres": ["Drama", "Mystery"],
    "description": "A show about examples.",
    "poster": "https://images.metahub.space/poster/medium/tt1234567/img",
    "background": "https://images.metahub.space/background/medium/tt1234567/img",
    "imdbRating": "8.1",
}


class FakeCinemeta:
    def __init__(self, meta=None, error=None):
        self._meta = meta
        self._error = error
        self.calls = []

    def lookup(self, *, imdb_id=None, titles=(), year=None, series=False):
        self.calls.append({"imdb_id": imdb_id, "titles": tuple(titles),
                           "year": year, "series": series})
        if self._error is not None:
            raise self._error
        return self._meta


class TextHelperTests(unittest.TestCase):
    def test_parse_year_reads_labels_and_integers(self):
        self.assertEqual(tmdb.parse_year("2003–2006"), 2003)
        self.assertEqual(tmdb.parse_year(2019), 2019)
        self.assertIsNone(tmdb.parse_year("n/a"))
        self.assertIsNone(tmdb.parse_year(None))
        self.assertIsNone(tmdb.parse_year(12))

    def test_strip_title_noise_leaves_a_real_title_alone(self):
        self.assertEqual(tmdb.strip_title_noise("Hindi Medium (2017)"), "Hindi Medium")
        self.assertEqual(tmdb.strip_title_noise("English Vinglish"), "English Vinglish")
        self.assertEqual(
            tmdb.strip_title_noise(
                "Download Equinox (Season 1) English with Substitle Netflix Series "
                "480p 720p & 1080p WEB-DL | Vegamovies.gallery"),
            "Equinox",
        )
        self.assertEqual(
            tmdb.strip_title_noise("The Diplomat (Season 1–4) [Hindi + English] "
                                   "Dual Audio (2023–2026) Complete Netflix Series"),
            "The Diplomat",
        )

    def test_normalize_title_ignores_case_punctuation_and_width(self):
        self.assertEqual(tmdb.normalize_title("The Punisher"),
                         tmdb.normalize_title("the  PUNISHER!"))
        self.assertEqual(tmdb.normalize_title("Fast & Furious"),
                         tmdb.normalize_title("Fast and Furious"))

    def test_normalize_imdb_id_rejects_anything_else(self):
        self.assertEqual(tmdb.normalize_imdb_id(" TT1234567 "), "tt1234567")
        self.assertIsNone(tmdb.normalize_imdb_id("https://example.test/tt1234567"))

    def test_normalize_rating_accepts_decimals_and_rejects_noise(self):
        self.assertEqual(tmdb.normalize_rating("8.1"), "8.1")
        self.assertEqual(tmdb.normalize_rating("7.8/10"), "7.8")
        self.assertEqual(tmdb.normalize_rating(6), "6.0")
        self.assertIsNone(tmdb.normalize_rating("0"))
        self.assertIsNone(tmdb.normalize_rating("N/A"))
        self.assertIsNone(tmdb.normalize_rating("."))
        self.assertIsNone(tmdb.normalize_rating(None))


class CandidateTests(unittest.TestCase):
    def test_same_title_and_year_wins(self):
        payload = {"results": [
            {"name": "The Diplomat", "first_air_date": "2013-01-01"},
            {"name": "The Diplomat", "first_air_date": "2023-04-20"},
        ]}
        picked = tmdb.choose_candidate(payload, query="The Diplomat", year=2023)
        self.assertEqual(picked["first_air_date"], "2023-04-20")

    def test_a_remake_is_not_the_same_work(self):
        payload = {"results": [
            {"title": "The Thing", "release_date": "1982-06-25"},
        ]}
        self.assertIsNone(tmdb.choose_candidate(payload, query="The Thing", year=2011))

    def test_tmdb_country_suffix_matches_by_prefix(self):
        payload = {"results": [
            {"name": "The Office", "first_air_date": "2005-03-24"},
        ]}
        picked = tmdb.choose_candidate(payload, query="The Office", year=2005)
        self.assertIsNotNone(picked)

    def test_adult_result_is_never_picked(self):
        payload = {"results": [
            {"name": "Example Show", "first_air_date": "2020-01-01", "adult": True},
        ]}
        self.assertIsNone(tmdb.choose_candidate(payload, query="Example Show", year=2020))

    def test_find_prefers_the_catalogued_medium(self):
        payload = {
            "movie_results": [{"id": 1}],
            "tv_results": [{"id": 2}],
        }
        self.assertEqual(tmdb.choose_find_result(payload, want_tv=True), ("tv", {"id": 2}))
        self.assertEqual(tmdb.choose_find_result(payload, want_tv=False), ("movie", {"id": 1}))


class SeasonArtworkTests(unittest.TestCase):
    def test_each_season_gets_its_own_poster_and_stills(self):
        rows = tmdb.season_artwork(7, TV_DETAIL, lambda n: SEASON_PAYLOADS.get(n))
        posters = [row for row in rows if row.kind == "season_poster"]
        stills = [row for row in rows if row.kind == "episode_still"]
        self.assertEqual([row.season_number for row in posters], [1, 2])
        self.assertEqual([row.url for row in posters], [
            "https://image.tmdb.org/t/p/w500/season-1.jpg",
            "https://image.tmdb.org/t/p/w500/season-2.jpg",
        ])
        self.assertEqual(
            [(row.season_number, row.episode_number) for row in stills],
            [(1, 1), (2, 1)],
        )

    def test_specials_are_skipped_unless_asked_for(self):
        rows = tmdb.season_artwork(7, TV_DETAIL, lambda n: SEASON_PAYLOADS.get(n))
        self.assertNotIn(0, [row.season_number for row in rows])
        with_specials = tmdb.season_artwork(
            7, TV_DETAIL, lambda n: SEASON_PAYLOADS.get(n), include_specials=True)
        self.assertIn(0, [row.season_number for row in with_specials])

    def test_a_season_without_a_poster_never_inherits_the_work_poster(self):
        detail = dict(TV_DETAIL)
        detail["seasons"] = [{"season_number": 3, "poster_path": None,
                              "episode_count": 1}]
        rows = tmdb.season_artwork(7, detail, lambda n: None)
        posters = [row for row in rows if row.kind == "season_poster"]
        self.assertEqual(posters, [])
        self.assertNotIn("root.jpg", json.dumps([row.url for row in rows]))

    def test_no_stills_still_maps_season_posters(self):
        rows = tmdb.season_artwork(
            7, TV_DETAIL, lambda n: SEASON_PAYLOADS.get(n), want_stills=False)
        self.assertEqual({row.kind for row in rows}, {"season_poster"})
        self.assertEqual(len(rows), 2)


class PlanPostTests(unittest.TestCase):
    def test_stored_tmdb_id_is_used_without_a_search(self):
        client = FakeClient(detail=TV_DETAIL)
        plan = tmdb.plan_post(post_row(tmdb_id=99), client)
        self.assertEqual(plan.outcome, "matched-stored-id")
        self.assertEqual(plan.updates["poster_url"],
                         "https://image.tmdb.org/t/p/w500/root.jpg")
        self.assertEqual(json.loads(plan.updates["backdrop_urls"]), [
            "https://image.tmdb.org/t/p/w1280/backdrop-1.jpg",
            "https://image.tmdb.org/t/p/w1280/backdrop-2.jpg",
        ])
        self.assertTrue(all(call[0] != "search" for call in client.calls))
        self.assertEqual(len([row for row in plan.artwork
                              if row.kind == "season_poster"]), 2)

    def test_imdb_lookup_wins_over_a_title_search(self):
        found = {"tv_results": [{"id": 99}], "movie_results": []}
        client = FakeClient(detail=TV_DETAIL, find=found)
        plan = tmdb.plan_post(post_row(imdb_id="tt1234567"), client)
        self.assertEqual(plan.outcome, "matched-imdb")
        self.assertTrue(any(call[0] == "find" for call in client.calls))
        self.assertFalse(any(call[0] == "search" for call in client.calls))

    def test_title_search_is_the_last_resort(self):
        client = FakeClient(
            detail=TV_DETAIL,
            search={"results": [{"id": 99, "name": "Example Show",
                                 "first_air_date": "2020-01-01"}]},
        )
        plan = tmdb.plan_post(post_row(), client)
        self.assertEqual(plan.outcome, "matched-title")
        self.assertEqual(plan.updates["tmdb_id"], 99)
        self.assertEqual(plan.updates["imdb_id"], "tt1234567")

    def test_no_candidate_writes_nothing(self):
        plan = tmdb.plan_post(post_row(), FakeClient(search={"results": []}))
        self.assertEqual(plan.outcome, "no-match")
        self.assertEqual(plan.updates, {})
        self.assertEqual(plan.artwork, [])

    def test_existing_root_art_is_left_alone_without_force(self):
        client = FakeClient(detail=TV_DETAIL)
        row = post_row(
            tmdb_id=99,
            imdb_id="tt1234567",
            poster_url="https://image.tmdb.org/t/p/w500/existing.jpg",
            backdrop_urls='["https://image.tmdb.org/t/p/w1280/existing.jpg"]',
        )
        plan = tmdb.plan_post(row, client)
        self.assertEqual(plan.updates, {})
        self.assertTrue(plan.artwork)

    def test_force_replaces_root_art(self):
        client = FakeClient(detail=TV_DETAIL)
        row = post_row(
            tmdb_id=99,
            poster_url="https://image.tmdb.org/t/p/w500/existing.jpg",
            backdrop_urls='["https://image.tmdb.org/t/p/w1280/existing.jpg"]',
        )
        plan = tmdb.plan_post(row, client, force=True)
        self.assertEqual(plan.updates["poster_url"],
                         "https://image.tmdb.org/t/p/w500/root.jpg")


class CinemetaFallbackTests(unittest.TestCase):
    def test_year_reads_a_release_range(self):
        self.assertEqual(tmdb.cinemeta_year({"releaseInfo": "2020–2023"}), 2020)
        self.assertEqual(tmdb.cinemeta_year({"year": "2019"}), 2019)
        self.assertIsNone(tmdb.cinemeta_year({"releaseInfo": "n/a"}))

    def test_search_candidate_must_match_title_and_year(self):
        payload = {"metas": [
            {"id": "tt-old", "name": "The Thing", "releaseInfo": "1982"},
            {"id": "tt-new", "name": "The Thing", "releaseInfo": "2011"},
        ]}
        picked = tmdb.choose_cinemeta_candidate(payload, query="The Thing", year=2011)
        self.assertEqual(picked["id"], "tt-new")
        self.assertIsNone(
            tmdb.choose_cinemeta_candidate(payload, query="Another Film", year=2011))

    def test_meta_fills_only_what_is_missing(self):
        row = post_row()
        updates = tmdb.cinemeta_updates(row, CINEMETA_META)
        self.assertEqual(json.loads(updates["genres"]), ["Drama", "Mystery"])
        self.assertEqual(updates["synopsis"], "A show about examples.")
        self.assertEqual(updates["imdb_id"], "tt1234567")
        self.assertEqual(updates["imdb_rating"], "8.1")
        self.assertEqual(updates["poster_url"], CINEMETA_META["poster"])
        self.assertEqual(json.loads(updates["backdrop_urls"]),
                         [CINEMETA_META["background"]])
        self.assertNotIn("year", updates)  # the row already says 2020

    def test_stored_facts_are_never_overwritten(self):
        row = post_row(
            genres='["Comedy"]',
            synopsis="Stored synopsis",
            poster_url="https://img.example/p.jpg",
            backdrop_urls='["https://img.example/b.jpg"]',
            imdb_id="tt1234567",
            imdb_rating="8.1",
        )
        self.assertEqual(tmdb.cinemeta_updates(row, CINEMETA_META), {})

    def test_no_tmdb_client_uses_cinemeta(self):
        fallback = FakeCinemeta(meta=CINEMETA_META)
        plan = tmdb.plan_post(post_row(), None, fallback=fallback)
        self.assertEqual(plan.outcome, "matched-cinemeta")
        self.assertEqual(json.loads(plan.updates["genres"]), ["Drama", "Mystery"])
        self.assertEqual(plan.updates["synopsis"], "A show about examples.")
        self.assertEqual(plan.artwork, [])
        self.assertEqual(fallback.calls[0]["titles"], ("Example Show",))
        self.assertTrue(fallback.calls[0]["series"])

    def test_tmdb_match_with_missing_metadata_consults_cinemeta(self):
        client = FakeClient(detail=TV_DETAIL)
        fallback = FakeCinemeta(meta=CINEMETA_META)
        plan = tmdb.plan_post(post_row(tmdb_id=99), client, fallback=fallback)
        self.assertEqual(plan.outcome, "matched-stored-id")
        # TMDB still owns the art; Cinemeta fills the fields TMDB's path ignores.
        self.assertEqual(plan.updates["poster_url"],
                         "https://image.tmdb.org/t/p/w500/root.jpg")
        self.assertEqual(json.loads(plan.updates["genres"]), ["Drama", "Mystery"])
        self.assertEqual(plan.updates["synopsis"], "A show about examples.")
        self.assertEqual(len(fallback.calls), 1)

    def test_complete_row_does_not_call_cinemeta(self):
        client = FakeClient(detail=TV_DETAIL)
        fallback = FakeCinemeta(meta=CINEMETA_META)
        row = post_row(tmdb_id=99, imdb_id="tt1234567",
                       genres='["Drama"]', synopsis="Known.", imdb_rating="8.1")
        plan = tmdb.plan_post(row, client, fallback=fallback)
        self.assertEqual(fallback.calls, [])
        self.assertEqual(plan.outcome, "matched-stored-id")

    def test_cinemeta_failure_keeps_the_tmdb_plan(self):
        client = FakeClient(detail=TV_DETAIL)
        fallback = FakeCinemeta(error=tmdb.CinemetaError("unreachable"))
        plan = tmdb.plan_post(post_row(tmdb_id=99), client, fallback=fallback)
        self.assertEqual(plan.outcome, "matched-stored-id")
        self.assertIn("poster_url", plan.updates)

    def test_a_placeholder_rating_is_treated_as_missing(self):
        row = post_row(genres='["Drama"]', synopsis="Known.",
                       imdb_id="tt1234567", imdb_rating=".")
        updates = tmdb.cinemeta_updates(row, CINEMETA_META)
        self.assertEqual(updates["imdb_rating"], "8.1")

    def test_candidate_sql_only_widens_for_the_fallback(self):
        columns = {"id", "title", "clean_title", "year", "content_type", "seasons",
                   "poster_url", "backdrop_urls", "genres", "synopsis", "is_18_plus"}
        with_fallback = tmdb.candidate_sql(columns, art_table=True, force=False,
                                           fallback=True)
        without = tmdb.candidate_sql(columns, art_table=True, force=False,
                                     fallback=False)
        self.assertIn("p.genres", with_fallback)
        self.assertIn("p.synopsis", with_fallback)
        self.assertNotIn("p.genres", without)

    def test_lookup_prefers_imdb_identity_over_search(self):
        class StubClient(tmdb.CinemetaClient):
            def __init__(self):
                self.calls = []

            def meta(self, kind, imdb_id):
                self.calls.append(("meta", kind, imdb_id))
                return CINEMETA_META if kind == "series" else None

            def search(self, kind, query):
                self.calls.append(("search", kind, query))
                return {"metas": []}

        client = StubClient()
        meta = client.lookup(imdb_id="tt1234567", titles=("Example Show",),
                             year=2020, series=True)
        self.assertEqual(meta, CINEMETA_META)
        self.assertEqual(client.calls, [("meta", "series", "tt1234567")])


class DatabaseAndWireTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "catalog.db"
        self.fast_patch = patch.object(fast_fetch, "DB_PATH", self.db_path)
        self.viewer_patch = patch.object(viewer, "DB_PATH", self.db_path)
        self.fast_patch.start()
        self.viewer_patch.start()
        fast_fetch.init_db()
        with fast_fetch.get_db() as conn:
            conn.execute(
                "INSERT INTO posts (url, title, clean_title, year, content_type, "
                "seasons, poster_url, is_18_plus) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                ("https://site.example/show/", "Example Show", "Example Show",
                 2020, "series", "Season 1", None),
            )
            self.post_id = conn.execute("SELECT id FROM posts").fetchone()[0]

    def tearDown(self):
        self.viewer_patch.stop()
        self.fast_patch.stop()
        self.temp_dir.cleanup()

    def test_apply_plan_upserts_and_force_replaces_tmdb_rows(self):
        row = post_row(id=self.post_id, content_type="series")
        plan = tmdb.PostPlan(
            post_id=self.post_id,
            updates={"poster_url": "https://image.tmdb.org/t/p/w500/p.jpg",
                     "backdrop_urls": '["https://image.tmdb.org/t/p/w1280/b.jpg"]'},
            artwork=[tmdb.ArtworkRow(self.post_id, "season_poster", 1, 0,
                                     "https://image.tmdb.org/t/p/w500/s1.jpg")],
            outcome="matched-stored-id",
        )
        with fast_fetch.get_db() as conn:
            with conn:
                written = tmdb.apply_plan(conn, plan, force=False,
                                           columns=tmdb.post_columns(conn))
            self.assertEqual(written, 1)
            stored = conn.execute("SELECT poster_url FROM posts WHERE id = ?",
                                  (self.post_id,)).fetchone()[0]
            self.assertEqual(stored, plan.updates["poster_url"])
            count = conn.execute("SELECT COUNT(*) FROM post_artwork").fetchone()[0]
            self.assertEqual(count, 1)

        plan.artwork = [tmdb.ArtworkRow(self.post_id, "season_poster", 1, 0,
                                        "https://image.tmdb.org/t/p/w500/new.jpg")]
        with fast_fetch.get_db() as conn:
            with conn:
                tmdb.apply_plan(conn, plan, force=True, columns=tmdb.post_columns(conn))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM post_artwork").fetchone()[0], 1)
            url = conn.execute("SELECT url FROM post_artwork").fetchone()[0]
            self.assertTrue(url.endswith("/new.jpg"))

    def test_detail_route_publishes_public_season_art_only(self):
        with fast_fetch.get_db() as conn:
            conn.executemany(
                "INSERT INTO post_artwork (post_id, kind, season_number, "
                "episode_number, url) VALUES (?, ?, ?, ?, ?)",
                [
                    (self.post_id, "season_poster", 1, 0,
                     "https://image.tmdb.org/t/p/w500/s1.jpg"),
                    (self.post_id, "episode_still", 1, 1,
                     "https://image.tmdb.org/t/p/w300/e1.jpg"),
                    (self.post_id, "season_poster", 2, 0,
                     "https://img.site.example/s2.jpg"),
                ],
            )
        detail = viewer.api_v1_get_post_detail(self.post_id, base_url="http://box")
        self.assertIsNotNone(detail)
        art = detail["season_artwork"]
        self.assertEqual(
            [(item["kind"], item["season"], item["episode"]) for item in art],
            [("season_poster", 1, 0), ("episode_still", 1, 1)],
        )
        self.assertTrue(all(item["url"].startswith("https://image.tmdb.org/")
                            for item in art))

    def test_adult_post_never_publishes_season_art(self):
        with fast_fetch.get_db() as conn:
            conn.execute("UPDATE posts SET is_18_plus = 1 WHERE id = ?", (self.post_id,))
            conn.execute(
                "INSERT INTO post_artwork (post_id, kind, season_number, "
                "episode_number, url) VALUES (?, 'season_poster', 1, 0, ?)",
                (self.post_id, "https://image.tmdb.org/t/p/w500/s1.jpg"),
            )
        self.assertIsNone(viewer.api_v1_get_post_detail(self.post_id))

    def test_missing_artwork_table_is_an_honest_empty_list(self):
        with fast_fetch.get_db() as conn:
            conn.execute("DROP TABLE post_artwork")
        detail = viewer.api_v1_get_post_detail(self.post_id, base_url="http://box")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["season_artwork"], [])


#: The Masterplan poster the 2026-10-24 bad import wrote onto 13,234 posts
#: (Fall post 7648 among them). A re-resolve run targets exactly these rows.
WRONG_POSTER = "https://image.tmdb.org/t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg"

MOVIE_DETAIL = {
    "id": 587807,
    "title": "Tom and Jerry",
    "poster_path": "/tom-jerry.jpg",
    "backdrop_path": "/tom-jerry-bg.jpg",
    "images": {"posters": [], "backdrops": []},
    "external_ids": {"imdb_id": "tt1361336"},
}


class PosterUrlScopeTests(unittest.TestCase):
    """--poster-url scopes a --force run to the rows stuck on one wrong poster.

    Without the filter, --force re-reads the whole catalog; with it, only the
    rows carrying that exact poster_url are candidates, so a re-resolve can
    fix the 13,234 Masterplan rows without touching the other ~144,000.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "catalog.db"
        self.fast_patch = patch.object(fast_fetch, "DB_PATH", self.db_path)
        self.fast_patch.start()
        fast_fetch.init_db()
        with fast_fetch.get_db() as conn:
            conn.executescript(fast_fetch.POST_ARTWORK_DDL)
            self.a_id = self._insert(
                conn, "https://site.example/a/", WRONG_POSTER)
            self.b_id = self._insert(
                conn, "https://site.example/b/",
                "https://image.tmdb.org/t/p/w500/good.jpg")
            self.c_id = self._insert(conn, "https://site.example/c/", None)

    def _insert(self, conn, url, poster_url):
        cur = conn.execute(
            "INSERT INTO posts (url, title, clean_title, year, content_type, "
            "seasons, poster_url, tmdb_id, imdb_id, is_18_plus) "
            "VALUES (?, 'Tom and Jerry', 'Tom and Jerry', 2021, 'movie', '', "
            "?, 587807, 'tt1361336', 0)",
            (url, poster_url),
        )
        return cur.lastrowid

    def tearDown(self):
        self.fast_patch.stop()
        self.temp_dir.cleanup()

    def _poster(self, conn, post_id):
        return conn.execute("SELECT poster_url FROM posts WHERE id = ?",
                            (post_id,)).fetchone()[0]

    def test_poster_filter_rewrites_only_the_wrong_poster(self):
        client = FakeClient(detail=MOVIE_DETAIL)
        with fast_fetch.get_db() as conn:
            counters = tmdb.run(conn, client, force=True,
                                poster_url=WRONG_POSTER, fallback=None)
        self.assertEqual(counters["processed"], 1)
        self.assertEqual(counters["matched"], 1)
        with fast_fetch.get_db() as conn:
            self.assertEqual(
                self._poster(conn, self.a_id),
                "https://image.tmdb.org/t/p/w500/tom-jerry.jpg")
            self.assertEqual(
                self._poster(conn, self.b_id),
                "https://image.tmdb.org/t/p/w500/good.jpg")
            self.assertIsNone(self._poster(conn, self.c_id))

    def test_poster_filter_sql_binds_before_the_id_cursor(self):
        with fast_fetch.get_db() as conn:
            columns = tmdb.post_columns(conn)
            scoped = tmdb.candidate_sql(columns, art_table=True, force=True,
                                        poster_url=WRONG_POSTER)
            self.assertIn("p.poster_url = ?", scoped)
            rows = conn.execute(scoped, (WRONG_POSTER, 0, 10)).fetchall()
            self.assertEqual([row["id"] for row in rows], [self.a_id])
            unscoped = tmdb.candidate_sql(columns, art_table=True, force=True)
            self.assertNotIn("p.poster_url = ?", unscoped)

#: The 7StarHD site logo the bad import filed as a poster on 4,526 works
#: (measured live 2026-11-29). A logo is never a poster.
LOGO_POSTER = "https://7starhd.rich/wp-content/uploads/2025/08/7starhd-logo.png"

GOOD_POSTER = "https://image.tmdb.org/t/p/w500/good-poster.jpg"

TMDB_POSTER = "https://image.tmdb.org/t/p/w500/fixed-poster.jpg"


class PosterGuardTests(unittest.TestCase):
    """FLAG 2 / T5: a poster shared by many works is flagged, and each
    flagged work is re-attached from its own pages (TMDb fallback) or
    cleared to no poster — never left on the shared URL, never fabricated.

    Live shape behind the fixtures: the Masterplan backdrop on 8,558 works,
    a second backdrop on 6,673, the 7StarHD logo on 4,526 (2026-11-29).
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "catalog.db"
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.executescript(
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, url TEXT UNIQUE,"
            " poster_url TEXT, tmdb_id INTEGER, imdb_id TEXT);"
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY,"
            " work_key TEXT UNIQUE, title TEXT, poster_url TEXT,"
            " tmdb_id INTEGER, imdb_id TEXT,"
            " updated_at REAL NOT NULL DEFAULT 0);"
            "CREATE TABLE cat_releases (id INTEGER PRIMARY KEY,"
            " work_id INTEGER NOT NULL, origin_url TEXT);"
            "CREATE TABLE post_sources (post_id INTEGER NOT NULL,"
            " source_site TEXT, url TEXT);")

    def tearDown(self):
        self.conn.close()
        self.temp_dir.cleanup()

    def _add_work(self, title, poster, *, tmdb_id=None, imdb_id=None,
                  page_posters=()):
        cur = self.conn.execute(
            "INSERT INTO cat_works (work_key, title, poster_url, tmdb_id,"
            " imdb_id) VALUES (?, ?, ?, ?, ?)",
            (f"work:{title}", title, poster, tmdb_id, imdb_id))
        work_id = cur.lastrowid
        for index, page_poster in enumerate(page_posters):
            url = f"https://site.example/{title}/{index}/"
            self.conn.execute(
                "INSERT INTO posts (url, poster_url) VALUES (?, ?)",
                (url, page_poster))
            self.conn.execute(
                "INSERT INTO cat_releases (work_id, origin_url)"
                " VALUES (?, ?)", (work_id, url))
        self.conn.commit()
        return work_id

    def _shared_fixture(self):
        """11 works on the Masterplan URL; one has a good page, one has a
        TMDb id and no pages, the rest have only the bad URL on their pages."""
        self.good_id = self._add_work(
            "guarded", WRONG_POSTER,
            page_posters=[WRONG_POSTER, GOOD_POSTER])
        self.tmdb_id = self._add_work(
            "tmdb-only", WRONG_POSTER, tmdb_id=123, imdb_id="tt0000001")
        self.bare_ids = [self._add_work(f"bare-{n}", WRONG_POSTER,
                                         page_posters=[WRONG_POSTER])
                         for n in range(9)]
        self.clean_id = self._add_work("clean", GOOD_POSTER,
                                       page_posters=[GOOD_POSTER])
        return [self.good_id, self.tmdb_id, *self.bare_ids]

    def _poster(self, work_id):
        return self.conn.execute(
            "SELECT poster_url FROM cat_works WHERE id = ?",
            (work_id,)).fetchone()[0]

    def test_logo_poster_is_never_usable(self):
        self.assertTrue(poster_guard.is_logo_poster(LOGO_POSTER))
        self.assertFalse(poster_guard.is_logo_poster(GOOD_POSTER))
        self.assertFalse(poster_guard.is_logo_poster(WRONG_POSTER))
        self.assertFalse(poster_guard.is_usable_poster(LOGO_POSTER))
        self.assertFalse(poster_guard.is_usable_poster(""))
        self.assertFalse(poster_guard.is_usable_poster(None))
        self.assertTrue(poster_guard.is_usable_poster(GOOD_POSTER))

    # Live 2026-12-04 (projector gate run 1): the projection died with
    # ValueError: Invalid IPv6 URL at poster_guard.is_logo_poster. The
    # stored poster_url of post 60598 is a percent-encoded title string
    # with no "/" after the scheme, so its brackets land in the netloc
    # and urlparse refuses it; the seven mp4moviez cover URLs carry
    # brackets in the path and parse fine. A URL Python cannot parse is
    # never a usable poster.
    UNPARSEABLE_POSTER = (
        "http://Legend%20of%20the%20Naga%20Pearls%202017%20720p%20BluRay%20"
        "[Hindi%20DD%202.0%20-%20Chinese%202.0]%20[Dual%20Audio]%20x264%20"
        "E-Subs%20-%20DREDD")
    BRACKET_PATH_POSTER = (
        "https://www.mp4moviez.deal/cover/bali-(2021)-hindi-"
        "[hq-dubbed]-hdrip.jpg")
    BRACKET_HOST_POSTER = "https://[hq-dubbed].mp4moviez.deal/x.jpg"
    UNCLOSED_BRACKET_POSTER = "http://[::1"
    BAD_IPV6_POSTER = "//[not-ipv6]/x.jpg"

    def test_unparseable_poster_never_raises_nor_serves(self):
        for url in (self.UNPARSEABLE_POSTER,
                    self.BRACKET_HOST_POSTER,
                    self.UNCLOSED_BRACKET_POSTER,
                    self.BAD_IPV6_POSTER):
            with self.subTest(url=url):
                self.assertFalse(poster_guard.is_logo_poster(url))
                self.assertFalse(poster_guard.is_usable_poster(url))
                self.assertFalse(poster_guard.is_tmdb_hosted(url))

    def test_bracket_in_path_poster_still_parses(self):
        # The seven live mp4moviez cover URLs carry brackets in the path,
        # which urlparse accepts: they stay usable posters. The fix must
        # not over-refuse them.
        self.assertFalse(
            poster_guard.is_logo_poster(self.BRACKET_PATH_POSTER))
        self.assertTrue(
            poster_guard.is_usable_poster(self.BRACKET_PATH_POSTER))
        self.assertFalse(
            poster_guard.is_tmdb_hosted(self.BRACKET_PATH_POSTER))

    def test_rank_survives_unparseable_candidate(self):
        ranked = poster_guard.rank_poster_candidates({
            self.UNPARSEABLE_POSTER: 1,
            GOOD_POSTER: 1,
        })
        self.assertEqual(ranked[0], GOOD_POSTER)
        self.assertEqual(ranked[1], self.UNPARSEABLE_POSTER)

    def test_candidates_skip_unparseable_poster(self):
        work_id = self._add_work(
            "unparseable", self.UNPARSEABLE_POSTER,
            page_posters=[self.UNPARSEABLE_POSTER])
        self.assertEqual(
            poster_guard.work_poster_candidates(self.conn, work_id), [])

    def test_shared_urls_needs_ten_works(self):
        self.assertEqual(poster_guard.shared_urls([WRONG_POSTER] * 9), set())
        self.assertEqual(poster_guard.shared_urls([WRONG_POSTER] * 10),
                         {WRONG_POSTER})
        self.assertEqual(poster_guard.shared_urls(["", None, "  "]), set())

    def test_rank_prefers_votes_then_tmdb(self):
        ranked = poster_guard.rank_poster_candidates({
            "https://cdn.example/b.jpg": 1,
            GOOD_POSTER: 1,
            "https://cdn.example/a.jpg": 2,
        })
        self.assertEqual(ranked[0], "https://cdn.example/a.jpg")
        self.assertEqual(ranked[1], GOOD_POSTER)
        self.assertEqual(ranked[2], "https://cdn.example/b.jpg")

    def test_candidates_skip_blocked_and_logos(self):
        work_id = self._add_work(
            "mixed", WRONG_POSTER,
            page_posters=[WRONG_POSTER, LOGO_POSTER, GOOD_POSTER])
        self.assertEqual(
            poster_guard.work_poster_candidates(
                self.conn, work_id, blocked={WRONG_POSTER}),
            [GOOD_POSTER])

    def test_pick_prefers_pages_then_tmdb_then_cleared(self):
        calls = []

        def resolver(tmdb_id, imdb_id):
            calls.append((tmdb_id, imdb_id))
            return TMDB_POSTER if tmdb_id == 123 else None

        pages_id = self._add_work("pages", WRONG_POSTER,
                                  page_posters=[GOOD_POSTER])
        url, source = poster_guard.pick_work_poster(
            self.conn, pages_id, blocked={WRONG_POSTER},
            tmdb_resolver=resolver)
        self.assertEqual((url, source), (GOOD_POSTER, "posts"))
        self.assertEqual(calls, [])

        tmdb_only = self._add_work("tmdb", WRONG_POSTER, tmdb_id=123,
                                   imdb_id="tt0000001")
        url, source = poster_guard.pick_work_poster(
            self.conn, tmdb_only, blocked={WRONG_POSTER},
            tmdb_id=123, imdb_id="tt0000001", tmdb_resolver=resolver)
        self.assertEqual((url, source), (TMDB_POSTER, "tmdb"))
        self.assertEqual(calls, [(123, "tt0000001")])

        bare = self._add_work("bare", WRONG_POSTER)
        url, source = poster_guard.pick_work_poster(
            self.conn, bare, blocked={WRONG_POSTER}, tmdb_resolver=resolver)
        self.assertEqual((url, source), (None, "cleared"))

    def test_candidates_resolve_merged_pages_via_post_sources(self):
        # Live 2026-11-29 (works 69/30/92): 118 of 137 releases point at a
        # page URL that lives only in post_sources, not posts.url. A page
        # reached only that way still votes for its poster.
        work_id = self._add_work("merged", WRONG_POSTER)
        post_id = self.conn.execute(
            "INSERT INTO posts (url, poster_url) VALUES (?, ?)",
            ("https://site.example/merged-post/", GOOD_POSTER)).lastrowid
        self.conn.execute(
            "INSERT INTO post_sources (post_id, source_site, url)"
            " VALUES (?, 'site-x', 'https://site.example/merged-page/')",
            (post_id,))
        self.conn.execute(
            "INSERT INTO cat_releases (work_id, origin_url) VALUES (?, ?)",
            (work_id, "https://site.example/merged-page/"))
        self.conn.commit()
        self.assertEqual(
            poster_guard.work_poster_candidates(
                self.conn, work_id, blocked={WRONG_POSTER}),
            [GOOD_POSTER])

    def test_a_release_matching_both_paths_votes_once(self):
        other = "https://cdn.example/other.jpg"
        work_id = self._add_work("dual", WRONG_POSTER)
        post_id = self.conn.execute(
            "INSERT INTO posts (url, poster_url) VALUES (?, ?)",
            ("https://site.example/direct/", other)).lastrowid
        self.conn.execute(
            "INSERT INTO post_sources (post_id, source_site, url)"
            " VALUES (?, 'site-x', 'https://site.example/direct/')",
            (post_id,))
        self.conn.execute(
            "INSERT INTO posts (url, poster_url) VALUES (?, ?)",
            ("https://site.example/second/", GOOD_POSTER))
        for origin in ("https://site.example/direct/",
                       "https://site.example/second/"):
            self.conn.execute(
                "INSERT INTO cat_releases (work_id, origin_url) VALUES (?, ?)",
                (work_id, origin))
        self.conn.commit()
        # One vote each: the tie goes to TMDb-hosted art. Had the dual-path
        # release voted twice, the non-TMDb URL would outvote it.
        self.assertEqual(
            poster_guard.work_poster_candidates(
                self.conn, work_id, blocked={WRONG_POSTER}),
            [GOOD_POSTER, other])

    def test_shared_poster_counts_names_the_bad_url(self):
        self._shared_fixture()
        self.assertEqual(
            poster_guard.shared_poster_counts(self.conn),
            [(WRONG_POSTER, 11)])

    def _tmdb_writeback_fixture(self):
        """11 works on the shared URL; one TMDb-id work has two bad pages
        (so a write-back has a target) and the rest have one bad page."""
        self.tmdb_pages_id = self._add_work(
            "tmdb-pages", WRONG_POSTER, tmdb_id=123, imdb_id="tt0000001",
            page_posters=[WRONG_POSTER, WRONG_POSTER])
        self.bare_ids = [self._add_work(f"bare-{n}", WRONG_POSTER,
                                         page_posters=[WRONG_POSTER])
                         for n in range(10)]
        return self.tmdb_pages_id

    def _posters_of_work(self, work_id):
        return [row[0] for row in self.conn.execute(
            "SELECT p.poster_url FROM cat_releases r "
            "JOIN posts p ON p.url = r.origin_url "
            "WHERE r.work_id = ? ORDER BY p.id", (work_id,)).fetchall()]

    def test_tmdb_repair_writes_back_to_the_works_earliest_post(self):
        tmdb_work = self._tmdb_writeback_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False,
            tmdb_resolver=lambda tid, iid: TMDB_POSTER if tid == 123 else None)
        self.assertEqual(counters["fixed_from_tmdb"], 1)
        self.assertEqual(counters["written_back_to_posts"], 1)
        self.assertEqual(self._poster(tmdb_work), TMDB_POSTER)
        # Only the earliest post moves; the sibling keeps what the site filed.
        self.assertEqual(self._posters_of_work(tmdb_work),
                         [TMDB_POSTER, WRONG_POSTER])

    def test_tmdb_repair_without_a_post_writes_back_nothing(self):
        self._shared_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False,
            tmdb_resolver=lambda tid, iid: TMDB_POSTER if tid == 123 else None)
        self.assertEqual(counters["fixed_from_tmdb"], 1)
        self.assertEqual(counters["written_back_to_posts"], 0)
        # The cat_works fix still lands; it just cannot survive a rebuild.
        self.assertEqual(self._poster(self.tmdb_id), TMDB_POSTER)

    def test_no_write_back_keeps_posts_untouched(self):
        tmdb_work = self._tmdb_writeback_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False, write_back=False,
            tmdb_resolver=lambda tid, iid: TMDB_POSTER if tid == 123 else None)
        self.assertEqual(counters["fixed_from_tmdb"], 1)
        self.assertEqual(counters["written_back_to_posts"], 0)
        self.assertEqual(self._poster(tmdb_work), TMDB_POSTER)
        self.assertEqual(self._posters_of_work(tmdb_work),
                         [WRONG_POSTER, WRONG_POSTER])

    def test_repair_dry_run_writes_nothing_to_posts(self):
        tmdb_work = self._tmdb_writeback_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=True,
            tmdb_resolver=lambda tid, iid: TMDB_POSTER if tid == 123 else None)
        self.assertEqual(counters["written_back_to_posts"], 0)
        self.assertEqual(self._posters_of_work(tmdb_work),
                         [WRONG_POSTER, WRONG_POSTER])

    def test_work_post_ids_resolve_merged_pages_via_post_sources(self):
        work_id = self._add_work("merged", WRONG_POSTER)
        post_id = self.conn.execute(
            "INSERT INTO posts (url, poster_url) VALUES (?, ?)",
            ("https://site.example/merged-post/", WRONG_POSTER)).lastrowid
        self.conn.execute(
            "INSERT INTO post_sources (post_id, source_site, url)"
            " VALUES (?, 'site-x', 'https://site.example/merged-page/')",
            (post_id,))
        self.conn.execute(
            "INSERT INTO cat_releases (work_id, origin_url) VALUES (?, ?)",
            (work_id, "https://site.example/merged-page/"))
        self.conn.commit()
        self.assertEqual(
            poster_guard.work_post_ids(self.conn, work_id), [post_id])

    def test_work_post_ids_fall_back_to_stored_tmdb_identity(self):
        post_id = self.conn.execute(
            "INSERT INTO posts (url, poster_url, tmdb_id)"
            " VALUES (?, ?, ?)",
            ("https://site.example/lonely/", WRONG_POSTER, 123)).lastrowid
        self.conn.commit()
        work_id = self._add_work("lonely", WRONG_POSTER, tmdb_id=123)
        self.assertEqual(
            poster_guard.work_post_ids(self.conn, work_id, tmdb_id=123),
            [post_id])

    def test_repair_dry_run_writes_nothing_and_counts(self):
        flagged = self._shared_fixture()
        counters = poster_guard.repair_shared_posters(self.conn, dry_run=True)
        self.assertTrue(counters["dry_run"])
        self.assertEqual(counters["works_flagged"], 11)
        self.assertEqual(counters["fixed_from_posts"], 1)
        self.assertEqual(counters["fixed_from_tmdb"], 0)
        self.assertEqual(counters["cleared"], 10)
        self.assertEqual(counters["updated"], 0)
        for work_id in flagged:
            self.assertEqual(self._poster(work_id), WRONG_POSTER)

    def test_repair_apply_reattaches_and_clears(self):
        flagged = self._shared_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False,
            tmdb_resolver=lambda tid, iid: TMDB_POSTER if tid == 123 else None)
        self.assertEqual(counters["works_flagged"], 11)
        self.assertEqual(counters["fixed_from_posts"], 1)
        self.assertEqual(counters["fixed_from_tmdb"], 1)
        self.assertEqual(counters["cleared"], 9)
        self.assertEqual(counters["updated"], 11)
        # The TMDb work has no pages, so there is no post to write back to.
        self.assertEqual(counters["written_back_to_posts"], 0)
        self.assertEqual(self._poster(self.good_id), GOOD_POSTER)
        self.assertEqual(self._poster(self.tmdb_id), TMDB_POSTER)
        for work_id in self.bare_ids:
            self.assertIsNone(self._poster(work_id))
        # A work that never carried a shared poster is untouched.
        self.assertEqual(self._poster(self.clean_id), GOOD_POSTER)

    def test_repair_limit_caps_the_run(self):
        self._shared_fixture()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False, limit=2)
        self.assertEqual(counters["works_flagged"], 2)
        self.assertEqual(counters["updated"], 2)

    def test_repair_cli_dry_run_reports_counts(self):
        self._shared_fixture()
        out = io.StringIO()
        with patch("sys.stdout", new=out):
            code = poster_guard.main(
                ["--db", str(self.db_path), "--threshold", "10"])
        self.assertEqual(code, 0)
        self.assertIn("works flagged: 11", out.getvalue())
        self.assertIn("dry run", out.getvalue())
        self.assertEqual(self._poster(self.good_id), WRONG_POSTER)

    def test_plan_post_refuses_a_logo_poster(self):
        class LogoFallback:
            def lookup(self, **_kwargs):
                return {"poster": LOGO_POSTER, "genres": "Action",
                        "description": "A film.", "imdbRating": "7.5"}

        row = {"id": 1, "title": "Example Film", "clean_title": "Example Film",
               "year": 2024, "content_type": "movie", "seasons": "",
               "poster_url": "", "backdrop_urls": "", "genres": "",
               "synopsis": "", "imdb_rating": "", "tmdb_id": None,
               "imdb_id": None}
        plan = tmdb.plan_post(row, None, fallback=LogoFallback())
        self.assertNotIn("poster_url", plan.updates)
        self.assertEqual(plan.updates.get("genres"), '["Action"]')


# --- Bundled-posters catalog fix (folded in, 2026-12-01) -----------------
# Repairs 4 dead/blocked poster srcs (works 7752/7644 dead Amazon;
# 107752/107795 goojara-blocked) to TMDb w500 posters. The tests pin:
# the fix touches exactly the four named works; every new poster is a
# TMDb image.tmdb.org URL (an ArtUrlPolicy-allowed host); an UPDATE is
# pre-conditioned on the current poster being the known-bad value; the
# live catalog file is refused outright. Folded here from the deleted
# test_fix_bundled_posters.py so the suite stays covered by the already
# registered test_backfill_tmdb.py step (no new workflow step).

OLD = {r["work_id"]: r["old"] for r in fix_bp.REPAIRS}
NEW = {r["work_id"]: r["new"] for r in fix_bp.REPAIRS}

# Control rows the fix must leave alone: a live Amazon poster (the
# sampled Amazon rows answer 200) and a goojara row outside the four.
CONTROL_ROWS = (
    (8001, "Control Amazon", 2024,
     "https://m.media-amazon.com/images/M/MV5BMTcxOTU4NzIxMV5BMl5BanBnXkFtZTcwNzE3NjAxNQ@@._SX300.jpg"),
    (107750, "Gangs of London", 2020, "https://md.goojara.to/20195905.jpg"),
)


def make_db(path: Path, current: dict[int, str]) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE cat_works ("
        "id INTEGER PRIMARY KEY, title TEXT, year INTEGER, poster_url TEXT)"
    )
    for r in fix_bp.REPAIRS:
        conn.execute(
            "INSERT INTO cat_works VALUES (?, ?, ?, ?)",
            (r["work_id"], r["title"], r["year"], current[r["work_id"]]),
        )
    for work_id, title, year, poster in CONTROL_ROWS:
        conn.execute(
            "INSERT INTO cat_works VALUES (?, ?, ?, ?)",
            (work_id, title, year, poster),
        )
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# Item-10 retry pass (folded in 2026-12-01 from a standalone test module).
# Fixture shapes mirror the live classes measured 30 Nov 2026
# (1,349 release-less posts / 1,240 release-less works). Offline only.
# ---------------------------------------------------------------------------

LEDGER_SCHEMA = """
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, source_site TEXT, url TEXT UNIQUE,
    title TEXT, raw_meta TEXT);
CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER);
CREATE TABLE sitemap_cache (
    loc TEXT PRIMARY KEY, site TEXT, scraped INTEGER DEFAULT 0,
    attempts INTEGER DEFAULT 0, last_cause TEXT,
    lastmod TEXT, last_attempt REAL);
CREATE TABLE cat_works (id INTEGER PRIMARY KEY, release_count INTEGER);
CREATE TABLE cat_work_sites (work_id INTEGER, post_id INTEGER, source_site TEXT);
CREATE TABLE cat_releases (id INTEGER PRIMARY KEY, work_id INTEGER);
CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT);
"""

STAGING_SCHEMA = """
CREATE TABLE posts (
    canonical_key TEXT PRIMARY KEY, url TEXT, raw_meta TEXT);
CREATE TABLE releases (
    id INTEGER PRIMARY KEY, post_canonical_key TEXT);
CREATE TABLE sitemap_cache (
    loc TEXT PRIMARY KEY, scraped INTEGER DEFAULT 0, error_count INTEGER DEFAULT 0);
"""


def _ledger_fixture():
    """One row per live class (ids are fixture-local, shapes are live)."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(LEDGER_SCHEMA)
    posts = [
        # id, site, url, title, raw_meta
        (1, "moviesflix", "https://moviesflix.casa/movie/a-2026",
         "A (2026)", json.dumps({"links_pending": True})),
        (2, "moviesflix", "https://moviesflix.casa/movie/b-2026",
         "B (2026)", json.dumps({"links_pending": True})),
        (3, "katmoviehd", "https://katmoviehd.mom/star-trek-s4/",
         "Star Trek S4", ""),
        (4, "katmoviehd", "https://katmoviehd.mom/old-page/",
         "Old Page", ""),
        (5, "katmoviehd", "https://katmoviehd.mom/how-to-download/",
         "How To Download ?", ""),
        (6, "mp4moviez", "https://mp4moviez.deal/list/bengali-2014",
         "Download Bengali Movies 2014", ""),
        (7, "themoviebox", "https://themoviebox.xyz/detail/x",
         "Switzerland", json.dumps({"postTitle": "Trailer-Switzerland [Hindi]"})),
        (8, "aryplus", "https://aryplus.tv/title/abc",
         "Cheekh OST", ""),
        (9, "filmyhit", "https://filmyhit.mobile/cam-2022-free-download",
         "CAM (2022) Hindi Dubbed", ""),
        (10, "vegamovies", "https://vegamovies.lat/p/1",
         "Real Movie (2026)", ""),
        (11, "filmyzilla", "https://www.filmyzilla91.com/",
         "filmyzilla.com Bollywood Hollywood Hindi Dubbed Movies filmy", ""),
        (12, "katmoviehd", "https://katmoviehd.mom/real-movie-2026/",
         "Real Movie (2026)", ""),
    ]
    conn.executemany(
        "INSERT INTO posts VALUES (?, ?, ?, ?, ?)", posts)
    # Post 10 has a release (healthy control); post 12's work is the
    # projection-stale case: the post HAS a release but its work is rc0.
    conn.executemany(
        "INSERT INTO releases VALUES (?, ?)", [(1, 10), (2, 12)])
    conn.executemany(
        "INSERT INTO sitemap_cache VALUES (?, ?, ?, ?, ?, ?, ?)", [
            # loc, site, scraped, attempts, last_cause, lastmod, last_attempt
            ("https://katmoviehd.mom/star-trek-s4/", "katmoviehd",
             -1, 1, "parse_no_releases", "2026-11-29", 1.0),
            ("https://katmoviehd.mom/old-page/", "katmoviehd",
             -1, 3, "parse_no_releases", "2026-11-20", 1.0),
            ("https://katmoviehd.mom/real-movie-2026/", "katmoviehd",
             -1, 3, "parse_error", "2026-11-20", 1.0),
        ])
    conn.executemany(
        "INSERT INTO cat_works VALUES (?, ?)",
        [(100, 0), (101, 0), (102, 0), (103, 5)])
    conn.executemany(
        "INSERT INTO cat_work_sites VALUES (?, ?, ?)", [
            (100, 1, "moviesflix"),
            (101, 3, "katmoviehd"),
            (102, 12, "katmoviehd"),
            (103, 10, "vegamovies"),
        ])
    conn.execute(
        "INSERT INTO cat_projection_meta VALUES ('projected_at', 'x')")
    conn.commit()
    return conn


class FixBundledPostersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "staging.db"
        self.conn = make_db(self.db_path, OLD)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_plan_covers_exactly_the_four_works(self) -> None:
        self.assertEqual(len(fix_bp.REPAIRS), 4)
        self.assertEqual(
            sorted(r["work_id"] for r in fix_bp.REPAIRS),
            [7644, 7752, 107752, 107795],
        )

    def test_new_posters_all_on_allowed_tmdb_host(self) -> None:
        for r in fix_bp.REPAIRS:
            parsed = urlparse(r["new"])
            self.assertEqual(parsed.hostname, "image.tmdb.org")
            self.assertTrue(parsed.path.startswith("/t/p/w500/"))
            self.assertTrue(parsed.path.endswith(".jpg"))
            self.assertNotEqual(r["new"], r["old"])

    def test_dry_run_writes_nothing(self) -> None:
        self.assertEqual(fix_bp.main([]), 0)
        current = fix_bp.current_posters(self.conn)
        self.assertEqual(current, OLD)

    def test_apply_updates_exactly_the_four_rows(self) -> None:
        report = fix_bp.apply(self.conn)
        self.assertEqual(len(report), 4)
        self.assertEqual(fix_bp.current_posters(self.conn), NEW)
        self.assertEqual(fix_bp.verify(self.conn), [])
        for work_id, _, _, poster in CONTROL_ROWS:
            row = self.conn.execute(
                "SELECT poster_url FROM cat_works WHERE id = ?", (work_id,)
            ).fetchone()
            self.assertEqual(row[0], poster)

    def test_apply_refuses_when_current_poster_differs(self) -> None:
        self.conn.execute(
            "UPDATE cat_works SET poster_url = ? WHERE id = 7752",
            ("https://image.tmdb.org/t/p/w500/pjnD08FlMAIXsfOLKQbvmO0f0MD.jpg",),
        )
        self.conn.commit()
        with self.assertRaises(ValueError):
            fix_bp.apply(self.conn)
        # The refusal happens before any write for the mismatched row, and
        # the caller rolls back, so no other row moved either.
        self.conn.rollback()
        current = fix_bp.current_posters(self.conn)
        self.assertEqual(current[7644], OLD[7644])
        self.assertEqual(current[107752], OLD[107752])
        self.assertEqual(current[107795], OLD[107795])

    def test_apply_is_not_silently_idempotent(self) -> None:
        fix_bp.apply(self.conn)
        self.conn.commit()
        with self.assertRaises(ValueError):
            fix_bp.apply(self.conn)

    def test_verify_reports_a_wrong_row(self) -> None:
        fix_bp.apply(self.conn)
        self.conn.execute(
            "UPDATE cat_works SET poster_url = NULL WHERE id = 107795"
        )
        failures = fix_bp.verify(self.conn)
        self.assertEqual(len(failures), 1)
        self.assertIn("107795", failures[0])

    def test_rollback_sql_restores_the_old_srcs(self) -> None:
        fix_bp.apply(self.conn)
        self.conn.commit()
        rollback = fix_bp.rollback_sql()
        for r in fix_bp.REPAIRS:
            self.assertIn(r["old"], rollback)
            self.assertIn(str(r["work_id"]), rollback)
        self.conn.executescript(rollback)
        self.assertEqual(fix_bp.current_posters(self.conn), OLD)

    def test_live_catalog_filename_is_refused(self) -> None:
        error = fix_bp.check_db_path(Path("/tmp/merged_catalog_20261025.db"))
        self.assertIsNotNone(error)
        self.assertIn("live", error)
        self.assertIsNone(fix_bp.check_db_path(Path("/tmp/staging.db")))

    def test_cli_apply_and_verify_on_staging_db(self) -> None:
        self.conn.close()
        self.assertEqual(
            fix_bp.main(["--db", str(self.db_path), "--apply"]), 0
        )
        self.assertEqual(
            fix_bp.main(["--db", str(self.db_path), "--verify"]), 0
        )
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(fix_bp.current_posters(conn), NEW)
        finally:
            conn.close()

    def test_cli_apply_refuses_live_catalog_name(self) -> None:
        live = Path(self.tmp.name) / "merged_catalog_20261025.db"
        live.write_bytes(b"")
        self.assertEqual(
            fix_bp.main(["--db", str(live), "--apply"]), 2
        )

    def test_cli_apply_needs_db(self) -> None:
        self.assertEqual(fix_bp.main(["--apply"]), 2)
def _staging_fixture():
    conn = sqlite3.connect(":memory:")
    conn.executescript(STAGING_SCHEMA)
    conn.executemany(
        "INSERT INTO posts VALUES (?, ?, ?)", [
            ("a-2026", "https://moviesflix.casa/movie/a-2026",
             json.dumps({"links_pending": True})),
            ("b-2026", "https://moviesflix.casa/movie/b-2026",
             json.dumps({"links_pending": True})),
            ("c-2026", "https://moviesflix.casa/movie/c-2026",
             json.dumps({"links_pending": True})),
            ("d-2026", "https://moviesflix.casa/movie/d-2026",
             json.dumps({"links_pending": False})),
        ])
    conn.executemany(
        "INSERT INTO sitemap_cache VALUES (?, ?, ?)", [
            ("https://moviesflix.casa/movie/a-2026", 1, 0),
            ("https://moviesflix.casa/movie/b-2026", 0, 0),
            ("https://moviesflix.casa/movie/c-2026", -1, 3),
            ("https://moviesflix.casa/movie/d-2026", 1, 0),
        ])
    conn.commit()
    return conn


def _pending_post(canonical_key="a-2026", pending=True):
    return {
        "canonical_key": canonical_key,
        "title": "A (2026)",
        "clean_title": "A",
        "year": 2026,
        "media_type": "movie",
        "poster_url": None,
        "backdrop_url": None,
        "backdrop_urls": None,
        "imdb_id": None,
        "tmdb_id": None,
        "imdb_rating": None,
        "synopsis": None,
        "genres": None,
        "director": None,
        "cast_names": None,
        "duration": None,
        "release_date": None,
        "languages": None,
        "industry": None,
        "country": None,
        "seasons": None,
        "url": f"https://moviesflix.casa/movie/{canonical_key}",
        "slug": canonical_key,
        "is_18_plus": 0,
        "is_animated": 0,
        "releases": [],
        "raw_meta": {"site": "moviesflix", "links_pending": pending},
    }


class Item10ParityTests(unittest.TestCase):
    def test_transient_set_matches_fast_fetch(self):
        self.assertEqual(retry.TRANSIENT_CRAWL_CAUSES,
                         fast_fetch.TRANSIENT_CRAWL_CAUSES)

    def test_max_attempts_matches_fast_fetch(self):
        self.assertEqual(retry.MAX_CRAWL_ATTEMPTS,
                         fast_fetch.MAX_CRAWL_ATTEMPTS)


class Item10JunkRuleTests(unittest.TestCase):
    def test_homepage_and_info_pages(self):
        cases = [
            ("https://www.filmyzilla91.com/", "filmyzilla.com ...", "filmyzilla"),
            ("https://katmoviehd.mom/how-to-download/", "How To Download ?", "katmoviehd"),
            ("https://katmoviehd.mom/join-whatsapp-group-2/", "Join TeleGram Channel", "katmoviehd"),
            ("https://katmoviehd.mom/trailer-latest/", "Trailer latest", "katmoviehd"),
            ("https://www.filmyzilla91.com/more-movies-websites.html",
             "More Movies Downloads Website Filmyzilla", "filmyzilla"),
            ("https://ww16.katmoviehd.fit/katmoviehd-com/?sub1=x",
             "katmoviehd.fit - This website is for sale!", "katmoviehd"),
            ("https://new17.hdhub4u.cl/xmlrpc.php?rsd",
             "Xmlrpc.Php?Rsd", "hdhub4u"),
        ]
        for url, title, site in cases:
            with self.subTest(url=url):
                self.assertIsNotNone(retry.is_junk_post(url, title, site, ""))

    def test_parked_domain_title(self):
        self.assertIsNotNone(retry.is_junk_post(
            "https://ww16.katmoviehd.nl/trailer-latest/?sub1=x",
            "katmoviehd.nl - katmoviehd Resources and Information.",
            "katmoviehd", ""))

    def test_trailer_and_ost_pages(self):
        self.assertEqual("trailer-page", retry.is_junk_post(
            "https://themoviebox.xyz/detail/x", "Switzerland", "themoviebox",
            json.dumps({"postTitle": "Trailer-Switzerland [Hindi]"})))
        self.assertEqual("ost-page", retry.is_junk_post(
            "https://aryplus.tv/title/abc", "Cheekh OST", "aryplus", ""))

    def test_category_listings(self):
        for title in ("Hollywood Hindi Dubbed Movies", "Bollywood Movies",
                      "Tamil Movies", "Download Bengali Movies 2014",
                      "Hollywood Movies In Hindi Dubbed",
                      "Hollywood Hindi Dubbed Movies (below",
                      "New Bollywood Movies", "New Hindi Bollywood Movies",
                      "Bollywwood Movies"):
            with self.subTest(title=title):
                self.assertEqual("category-listing", retry.is_junk_post(
                    "https://mp4moviez.deal/list/x", title, "mp4moviez", ""))

    def test_real_titles_are_not_junk(self):
        for url, title, site in [
            ("https://moviesflix.casa/movie/stop-2025-gujarati-hdtc-300mb-480p-720p-1080p",
             "Stop", "moviesflix"),
            ("https://filmyhit.mobile/cam-2022-hindi-dubbed-free-download",
             "CAM (2022) Hindi Dubbed", "filmyhit"),
            ("https://m1.multimovies.courses/movie/wonder-woman-1984-785",
             "Wonder Woman 1984", "multimovies"),
            ("https://mp4moviez.deal/yan-jia-master", "Yan Jia Master", "mp4moviez"),
        ]:
            with self.subTest(title=title):
                self.assertIsNone(retry.is_junk_post(url, title, site, ""))


class Item10AuditTests(unittest.TestCase):
    def test_classification_counts(self):
        conn = _ledger_fixture()
        try:
            rep = retry.audit_ledger(conn)
        finally:
            conn.close()
        # 12 posts, 2 with releases -> 10 release-less.
        self.assertEqual(rep["posts_no_rel"], 10)
        self.assertEqual(len(rep["pending_moviesflix"]), 2)
        self.assertEqual(len(rep["queue_eligible"]), 1)   # post 3
        # Only post 4: post 12's queue row is exhausted too, but post 12
        # HAS a release, so the reset scope (release-less posts only)
        # correctly skips it.
        self.assertEqual(len(rep["queue_exhausted"]), 1)
        self.assertEqual(rep["junk"], {
            "info-page": 1, "category-listing": 1,
            "trailer-page": 1, "ost-page": 1, "homepage": 1,
        })
        self.assertEqual(rep["manual_by_site"], {"filmyhit": 1})
        # Work 102 is projection-stale: its post has a release.
        self.assertEqual(rep["stale_works"], [102])
        self.assertEqual(rep["works_no_rel"], 3)
        # Only posts 1 and 3 have work rows in this fixture; the other
        # 8 release-less posts are orphans.
        self.assertEqual(rep["orphan_posts"], 8)

    def test_audit_writes_nothing(self):
        conn = _ledger_fixture()
        try:
            before = "\n".join(conn.iterdump())
            retry.audit_ledger(conn)
            self.assertEqual(before, "\n".join(conn.iterdump()))
        finally:
            conn.close()

    def test_site_filter(self):
        conn = _ledger_fixture()
        try:
            rep = retry.audit_ledger(conn, site="filmyhit")
        finally:
            conn.close()
        self.assertEqual(rep["posts_no_rel"], 1)
        self.assertEqual(rep["manual_by_site"], {"filmyhit": 1})


class Item10ApplyLedgerTests(unittest.TestCase):
    def test_reset_only_exhausted_rows_and_idempotent(self):
        conn = _ledger_fixture()
        try:
            first = retry.apply_ledger(conn)
            self.assertEqual(first, 1)
            attempts = dict(conn.execute(
                "SELECT loc, attempts FROM sitemap_cache").fetchall())
            self.assertEqual(attempts["https://katmoviehd.mom/old-page/"], 0)
            # The eligible row (attempts=1) is untouched.
            self.assertEqual(
                attempts["https://katmoviehd.mom/star-trek-s4/"], 1)
            # The exhausted row for post 12 (which HAS a release) is out
            # of scope and keeps its budget spent.
            self.assertEqual(
                attempts["https://katmoviehd.mom/real-movie-2026/"], 3)
            conn.commit()
            self.assertEqual(retry.apply_ledger(conn), 0)
        finally:
            conn.close()

    def test_apply_leaves_posts_and_releases_alone(self):
        conn = _ledger_fixture()
        try:
            before_posts = conn.execute(
                "SELECT COUNT(*) FROM posts").fetchone()[0]
            before_releases = conn.execute(
                "SELECT COUNT(*) FROM releases").fetchone()[0]
            retry.apply_ledger(conn)
            self.assertEqual(before_posts, conn.execute(
                "SELECT COUNT(*) FROM posts").fetchone()[0])
            self.assertEqual(before_releases, conn.execute(
                "SELECT COUNT(*) FROM releases").fetchone()[0])
        finally:
            conn.close()

    def test_locs_scope_respects_classification(self):
        # The raw scope would reset post 4's row; scoping to an empty
        # classified set (the live case: both exhausted rows are junk)
        # resets nothing, and scoping to post 4 resets exactly it.
        conn = _ledger_fixture()
        try:
            self.assertEqual(retry.apply_ledger(conn, locs=[]), 0)
            self.assertEqual(retry.apply_ledger(
                conn, locs=["https://katmoviehd.mom/old-page/"]), 1)
            conn.commit()
            self.assertEqual(retry.apply_ledger(
                conn, locs=["https://katmoviehd.mom/old-page/"]), 0)
        finally:
            conn.close()


class Item10ApplyStagingTests(unittest.TestCase):
    def test_audit_staging(self):
        conn = _staging_fixture()
        try:
            rep = retry.audit_staging(conn)
        finally:
            conn.close()
        self.assertEqual(rep["pending"], 3)
        self.assertEqual(rep["requeueable"], 1)     # a-2026 (scraped=1)
        self.assertEqual(rep["already_queued"], 1)  # b-2026 (scraped=0)
        self.assertEqual(rep["parked_terminal"], 1)  # c-2026 (errors=3)

    def test_requeue_and_idempotent(self):
        conn = _staging_fixture()
        try:
            first = retry.apply_staging(conn)
            self.assertEqual(first, 1)
            self.assertEqual(conn.execute(
                "SELECT scraped FROM sitemap_cache"
                " WHERE loc = 'https://moviesflix.casa/movie/a-2026'"
            ).fetchone()[0], 0)
            # Terminal row (errors=3) and already-queued row untouched.
            self.assertEqual(conn.execute(
                "SELECT scraped FROM sitemap_cache"
                " WHERE loc = 'https://moviesflix.casa/movie/c-2026'"
            ).fetchone()[0], -1)
            conn.commit()
            self.assertEqual(retry.apply_staging(conn), 0)
        finally:
            conn.close()


class Item10MoviesflixPendingMarkTests(unittest.TestCase):
    def _staging_db(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def _mark(self, db_path, canonical_key):
        conn = sqlite3.connect(db_path, timeout=60)
        try:
            row = conn.execute(
                "SELECT scraped, raw_json FROM sitemap_cache WHERE loc = ?",
                (f"https://moviesflix.casa/movie/{canonical_key}",)).fetchone()
            return row[0], json.loads(row[1]) if row and row[1] else {}
        finally:
            conn.close()

    def test_pending_page_books_retryable_then_parks(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 2)
        self.assertEqual(payload["status"], "links_pending")
        self.assertEqual(payload["pending_retries"], 1)
        # Second pending save: still retryable, counter at 2.
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 2)
        self.assertEqual(payload["pending_retries"], 2)
        # Third pending save: budget spent, parks as done-pending.
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["pending_retries"], 3)

    def test_page_that_gains_links_books_done(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("a-2026", pending=True)])
        self.assertEqual(self._mark(db_path, "a-2026")[0], 2)
        record = _pending_post("a-2026", pending=False)
        record["releases"] = [{
            "label": "A (2026) [720p]", "quality": "720p",
            "resolution": "720p", "size_bytes": 123,
            "codec": None, "season_number": None, "episode_number": None,
            "audio_languages": None, "bridge_url": record["url"],
            "origin_url": record["url"], "raw_meta": {},
            "sources": [{
                "source_name": "moviesflix", "service": "mfdl.store",
                "resource_id": "0",
                "source_url": "https://mfdl.store/download/a?v=0",
                "final_url": "https://mfdl.store/download/a?v=0",
                "playback_type": "download", "status": "unverified",
                "is_temporary": 0, "quality": "720p",
                "last_checked": None,
            }],
        }]
        mf.export_staging(db_path, [record])
        scraped, payload = self._mark(db_path, "a-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["pending_retries"], 0)

    def test_non_pending_page_still_books_done(self):
        db_path = self._staging_db()
        mf.export_staging(db_path, [_pending_post("b-2026", pending=False)])
        scraped, payload = self._mark(db_path, "b-2026")
        self.assertEqual(scraped, 1)
        self.assertEqual(payload["status"], "ok")


class DeadPosterRepairTests(unittest.TestCase):
    """repair_dead_posters.py: dead-host posters are cleared or re-attached.

    Fixture is a minimal in-memory catalog (only the columns the repair
    touches). Nothing here opens a socket: dead-ness is the measured host
    list in the module, not a live probe — the probe evidence lives in the
    module docstring (jiopic 6/6 404, keepimg 403, both egresses, 2026-11-30).
    """

    JIOPIC = "https://www.jiopic.com/images/2019/05/01/dead.jpg"
    JIOPIC2 = "https://www.jiopic.com/images/2019/02/22/dead2.jpg"
    KEEPIMG = "https://keepimg.com/images/2IH.jpg"
    TMDB = "https://image.tmdb.org/t/p/w500/live.jpg"
    BLOGGER = "https://blogger.googleusercontent.com/img/b/live.jpg"

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, poster_url TEXT);"
            "CREATE TABLE cat_links (release_id INTEGER, work_id INTEGER);"
            "CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER);"
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, poster_url TEXT);"
        )

    def tearDown(self):
        self.conn.close()

    def _work(self, work_id, poster):
        self.conn.execute("INSERT INTO cat_works VALUES (?, ?)", (work_id, poster))

    def _link(self, work_id, release_id, post_id, post_poster):
        self.conn.execute("INSERT INTO releases VALUES (?, ?)", (release_id, post_id))
        self.conn.execute("INSERT INTO posts VALUES (?, ?)", (post_id, post_poster))
        self.conn.execute("INSERT INTO cat_links VALUES (?, ?)", (release_id, work_id))

    def test_is_dead_poster_url_names_both_measured_hosts(self):
        self.assertTrue(dead_posters.is_dead_poster_url(self.JIOPIC))
        self.assertTrue(dead_posters.is_dead_poster_url(self.KEEPIMG))
        self.assertTrue(dead_posters.is_dead_poster_url("https://jiopic.com/x.jpg"))

    def test_is_dead_poster_url_leaves_live_hosts_and_blanks_alone(self):
        self.assertFalse(dead_posters.is_dead_poster_url(self.TMDB))
        self.assertFalse(dead_posters.is_dead_poster_url(self.BLOGGER))
        self.assertFalse(dead_posters.is_dead_poster_url("https://i.imgur.com/x.jpg"))
        self.assertFalse(dead_posters.is_dead_poster_url(None))
        self.assertFalse(dead_posters.is_dead_poster_url(""))
        # A lookalike suffix is not the dead host.
        self.assertFalse(dead_posters.is_dead_poster_url("https://eviljiopic.com/x.jpg"))

    def test_find_affected_counts_only_dead_hosts(self):
        self._work(1, self.JIOPIC)
        self._work(2, self.KEEPIMG)
        self._work(3, self.TMDB)
        self._work(4, None)
        self._work(5, "")
        self.assertEqual(dead_posters.find_affected(self.conn), [(1, self.JIOPIC), (2, self.KEEPIMG)])

    def test_plan_reattaches_from_a_linked_post(self):
        self._work(1, self.JIOPIC)
        self._link(1, 10, 100, self.TMDB)
        plan = dead_posters.plan_repair(self.conn)
        self.assertEqual(plan, [{"work_id": 1, "old": self.JIOPIC, "new": self.TMDB,
                                 "action": "reattach"}])

    def test_plan_clears_when_no_linked_post_has_a_poster(self):
        self._work(1, self.KEEPIMG)
        self._link(1, 10, 100, None)
        self._work(2, self.JIOPIC2)
        plan = dead_posters.plan_repair(self.conn)
        self.assertEqual([(row["work_id"], row["action"], row["new"]) for row in plan],
                         [(1, "clear", None), (2, "clear", None)])

    def test_plan_skips_a_dead_alt_poster(self):
        # A linked post stuck on the same dead host is not a rescue.
        self._work(1, self.JIOPIC)
        self._link(1, 10, 100, self.JIOPIC2)
        plan = dead_posters.plan_repair(self.conn)
        self.assertEqual(plan, [{"work_id": 1, "old": self.JIOPIC, "new": None,
                                 "action": "clear"}])

    def test_apply_clears_and_reattaches_then_verifies_clean(self):
        self._work(1, self.JIOPIC)
        self._link(1, 10, 100, self.TMDB)
        self._work(2, self.KEEPIMG)
        plan = dead_posters.plan_repair(self.conn)
        reattached, cleared = dead_posters.apply_plan(self.conn, plan)
        self.assertEqual((reattached, cleared), (1, 1))
        rows = dict(self.conn.execute("SELECT id, poster_url FROM cat_works").fetchall())
        self.assertEqual(rows, {1: self.TMDB, 2: None})
        self.assertEqual(dead_posters.verify_clean(self.conn), 0)

    def test_dry_run_main_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, poster_url TEXT);"
                "CREATE TABLE cat_links (release_id INTEGER, work_id INTEGER);"
                "CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER);"
                "CREATE TABLE posts (id INTEGER PRIMARY KEY, poster_url TEXT);"
                "INSERT INTO cat_works VALUES (1, '%s');" % self.JIOPIC
            )
            conn.commit()
            conn.close()
            self.assertEqual(dead_posters.main(["--db", str(db_path)]), 0)
            after = sqlite3.connect(str(db_path))
            self.assertEqual(after.execute("SELECT poster_url FROM cat_works WHERE id=1").fetchone(),
                             (self.JIOPIC,))
            after.close()

    def test_main_refuses_the_live_catalog_path(self):
        live = "/home/ubuntu/radd-stream-data/merged_catalog_20261025.db"
        self.assertEqual(dead_posters.main(["--db", live]), 2)

    def test_diff_csv_marks_clears_with_an_empty_new_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "diff.csv"
            dead_posters.write_diff_csv(out, [
                {"work_id": 1, "old": self.JIOPIC, "new": self.TMDB, "action": "reattach"},
                {"work_id": 2, "old": self.KEEPIMG, "new": None, "action": "clear"},
            ])
            lines = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "work_id,old_poster_url,new_poster_url")
        self.assertEqual(lines[1], "1,%s,%s" % (self.JIOPIC, self.TMDB))
        self.assertEqual(lines[2], "2,%s," % self.KEEPIMG)


if __name__ == "__main__":
    unittest.main(verbosity=2)
