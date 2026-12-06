#!/usr/bin/env python3
"""Offline tests for the Home rails — GET /api/v1/trending, /api/v1/related,
GET /api/v1/facets, and the two filter extensions they stand on.

What had to be proven, in this order:

1. **Trending is the same order the rail already had.** `/api/v1/trending`
   delegates to `api_v1_get_posts(sort="trending")`, so the test pins that
   the two answers are identical — same order, same envelope — and that an
   adult row never tops the list however many prints it holds.
2. **Related scores what the seed says, and nothing else.** A shared cast
   member outranks a shared genre, the (release+source) tiebreak orders
   equal scores, and a seed with no neighbours — or a missing or adult
   seed — answers an empty page, never an error and never the catalog.
3. **A facet count is what its tap delivers.** Every genre, industry,
   language and type count is asserted equal to the total the matching
   filter returns, so a chip cannot promise a count its tap cannot keep.
   The genre filter covers all 10 panel categories now, and `language=`
   is a real filter, so every facet group is actionable.
4. **The edge.** The three routes answer 200 with the right shape over
   real HTTP, a missing or non-integer `work_id` is a 400, and an adult
   row is indistinguishable from an absent one on every new surface.

    python3 -S Fast_Fetch/test_home_rails.py
"""
import contextlib
import datetime
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.resolve()))

import catalog_v2          # noqa: E402
import fast_fetch          # noqa: E402
import panel_feed          # noqa: E402
import redact              # noqa: E402
import viewer              # noqa: E402

_BASELINE_NEEDLES = redact.needles()
_BASELINE_TEXT_NEEDLES = redact.text_needles()


def _utc_today():
    """Today on the server's clock: `date('now')` is UTC, so the test's
    "today" must be UTC too, or a run near midnight local time disagrees
    with the server about which day it is."""
    return datetime.datetime.now(datetime.timezone.utc).date()


class Fixture(unittest.TestCase):
    """A small ledger with known scores, counts and facets.

    The seed is Dune (2021): Action/Sci-Fi/Adventure, Chalamet+Zendaya,
    Hollywood, movie, 2021. The other rows are placed so the related
    scores, the trending order and every facet count are all pinned:

    * Dune: Part Two — score 18 (both genres + both cast + industry + type)
    * Wonka — score 8, 4 prints+mirrors (cast + industry + type + year)
    * Interstellar — score 8, 2 prints+mirrors (two genres + industry + type)
    * Squid Game — score 1, year only (a weak signal still counts)
    * Humsafar — score 0, so it never appears in related (a complete
      season whose genres, cast, industry, type and year are all its own)
    * Adult Film — score 11 on paper, but adult, so it appears nowhere
    """

    def setUp(self):
        redact.set_needles(_BASELINE_NEEDLES, _BASELINE_TEXT_NEEDLES)
        self.addCleanup(redact.set_needles, _BASELINE_NEEDLES,
                        _BASELINE_TEXT_NEEDLES)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "catalog.db"
        for patcher in (mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
                        mock.patch.object(viewer, "DB_PATH", self.db_path)):
            patcher.start()
            self.addCleanup(patcher.stop)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        catalog_v2.ensure_schema(self.conn)
        self.conn.commit()
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        os.environ["RADD_STREAM_SECRET"] = "test-secret-for-home-rails"
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        self.addCleanup(setattr, viewer, "_SIGNING_SECRET", None)
        self.addCleanup(lambda: redact.limiter._buckets.clear())
        # Dev-cleanup (2026-11-18, C15): the facets cache is process-global
        # and keyed by database fingerprint, so a fresh temp DB per test is
        # already isolated — but a test that mutates its own DB between two
        # facets calls must see the fresh counts, so reset it per test.
        viewer._FACETS_CACHE.update(
            {"expires": 0.0, "value": None, "fingerprint": None,
             "rebuilding": False})
        self.addCleanup(viewer._FACETS_CACHE.update,
                        {"expires": 0.0, "value": None, "fingerprint": None,
                         "rebuilding": False})
        self.seed_id = self.ingest(
            title="Dune", year=2021, content_type="movie",
            genres=["Action", "Sci-Fi", "Adventure"],
            cast=["Timothee Chalamet", "Zendaya"],
            industry="Hollywood", language="English",
            n_releases=2, n_sources=2)
        self.part_two_id = self.ingest(
            title="Dune: Part Two", year=2024, content_type="movie",
            genres=["Action", "Sci-Fi"],
            cast=["Timothee Chalamet", "Zendaya"],
            industry="Hollywood", language="English",
            n_releases=3, n_sources=2)
        self.interstellar_id = self.ingest(
            title="Interstellar", year=2014, content_type="movie",
            genres=["Sci-Fi", "Adventure", "Drama"],
            cast=["Matthew McConaughey"],
            industry="Hollywood", language="English",
            n_releases=1, n_sources=1)
        self.wonka_id = self.ingest(
            title="Wonka", year=2023, content_type="movie",
            genres=["Comedy", "Family"],
            cast=["Timothee Chalamet"],
            industry="Hollywood", language="English",
            n_releases=2, n_sources=1)
        self.humsafar_id = self.ingest(
            title="Humsafar", year=2011, content_type="complete_season",
            genres=["Romance", "Biography"],
            cast=["Fawad Khan"],
            industry="Pakistani", language="Urdu",
            n_releases=1, n_sources=2)
        self.adult_id = self.ingest(
            title="Adult Film", year=2020, content_type="movie",
            genres=["Action"], cast=["Timothee Chalamet"],
            industry="Hollywood", language="English", is_18_plus=1,
            n_releases=5, n_sources=5)
        self.squid_id = self.ingest(
            title="Squid Game", year=2021, content_type="series",
            genres=["Thriller", "Drama"],
            cast=["Lee Jung-jae"],
            industry="Korean", language="Korean",
            n_releases=2, n_sources=3)

    def ingest(self, *, title, year, content_type, genres, cast,
               industry, language, is_18_plus=0, n_releases=1, n_sources=1,
               release_date=None):
        slug = title.lower().replace(" ", "-").replace(":", "")
        # Distinct release titles, qualities and source URLs per row, so
        # no two releases or sources collapse into one in the ledger.
        qualities = ["720p", "1080p", "2160p", "480p", "360p"]
        releases = []
        for i in range(n_releases):
            quality = qualities[i % len(qualities)]
            releases.append({
                "release_title": "%s %s part%d" % (title, quality, i),
                "quality": quality, "codec": "x264", "size": "1.5GB",
                "languages": json.dumps([language]),
                "season": "", "episode": "", "intermediate_url": "",
                "origin_url": "", "source_site": "somecdn.site",
                "sources": [{
                    "source_url": "https://cdn.example/%s-%d-%d.mp4"
                                  % (slug, i, j),
                    "quality": quality, "status": "active"}
                    for j in range(n_sources)],
            })
        data = {
            "url": "https://somecdn.site/movie/%s/" % slug,
            "slug": slug,
            "title": "%s (%d)" % (title, year),
            "clean_title": title,
            "year": year,
            "content_type": content_type,
            "poster_url": "https://cdn/poster.jpg",
            "genres": json.dumps(genres),
            "cast_names": json.dumps(cast),
            "synopsis": "%s synopsis" % title,
            "is_18_plus": is_18_plus,
            "release_date": release_date,
            "source_site": "somecdn.site",
            "industry": industry,
            "country": "India",
            "language": language,
            "canonical_key": fast_fetch.generate_canonical_key(title, year),
            "releases": releases,
        }
        post_id = fast_fetch.save_scraped_data(
            data, enrich_metadata=False, ensure_db=False)
        self.conn.commit()
        return post_id

    def ids(self, resp):
        return [int(item["id"]) for item in resp["results"]]


class TrendingTests(Fixture):
    def test_order_is_release_plus_source_count(self):
        resp = viewer.api_v1_get_trending(limit=20)
        # Part Two 9, Squid Game 8, Dune 6, Wonka 4, Humsafar 3,
        # Interstellar 2. The adult row holds 10 and still never appears.
        self.assertEqual(self.ids(resp), [
            self.part_two_id, self.squid_id, self.seed_id,
            self.wonka_id, self.humsafar_id, self.interstellar_id])
        self.assertEqual(resp["total"], 6)
        self.assertNotIn(self.adult_id, self.ids(resp))

    def test_trending_is_the_posts_trending_sort(self):
        trending = viewer.api_v1_get_trending(limit=20)
        posts = viewer.api_v1_get_posts(sort="trending", limit=20)
        self.assertEqual(self.ids(trending), self.ids(posts))
        self.assertEqual(trending["total"], posts["total"])

    def test_type_filter_and_limit_clamp(self):
        series = viewer.api_v1_get_trending(limit=20, content_type="series")
        self.assertEqual(self.ids(series), [self.squid_id])
        seasons = viewer.api_v1_get_trending(
            limit=20, content_type="complete_season")
        self.assertEqual(self.ids(seasons), [self.humsafar_id])
        self.assertEqual(viewer.api_v1_get_trending(limit=500)["limit"], 100)
        self.assertEqual(viewer.api_v1_get_trending(limit=0)["limit"], 1)

    def test_envelope_is_a_posts_page(self):
        resp = viewer.api_v1_get_trending(limit=3)
        self.assertEqual(resp["page"], 1)
        self.assertEqual(resp["limit"], 3)
        self.assertEqual(resp["total_pages"], 2)
        item = resp["results"][0]
        self.assertIn("poster_url", item)
        self.assertIn("work_ref", item)
        self.assertIn("subtitled", item)
        self.assertNotIn("source_site", item)

    def test_startup_warm_populates_the_cache(self):
        viewer._TRENDING_ORDER_CACHE.clear()
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)
        warmed = viewer._trending_warm()
        self.assertEqual(warmed, ["", "movie", "series"])
        types = {key[0] for key in viewer._TRENDING_ORDER_CACHE}
        self.assertEqual(types, {"", "movie", "series"})
        # The warmed order answers the same page the cold path did.
        resp = viewer.api_v1_get_trending(limit=20)
        self.assertEqual(self.ids(resp), [
            self.part_two_id, self.squid_id, self.seed_id,
            self.wonka_id, self.humsafar_id, self.interstellar_id])
        self.assertNotIn(self.adult_id, self.ids(resp))

    def _reset_warm_status(self):
        saved = dict(viewer._TRENDING_WARM_STATUS)
        saved["failed"] = dict(saved["failed"])
        saved["warmed"] = list(saved["warmed"])
        self.addCleanup(viewer._TRENDING_WARM_STATUS.update, saved)

    def test_warm_failure_is_recorded_and_loud(self):
        # B4: a shape whose rebuild raises must not vanish into one
        # stderr line — the warm records it in _TRENDING_WARM_STATUS
        # and logs the TRENDING-WARM-FAILED marker, while the other
        # shapes still warm.
        viewer._TRENDING_ORDER_CACHE.clear()
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)
        self._reset_warm_status()
        real_rebuild = viewer._trending_rebuild

        def flaky(key, where_sql, params, content_type):
            if content_type == "movie":
                raise RuntimeError("boom")
            return real_rebuild(key, where_sql, params, content_type)

        with mock.patch.object(viewer, "_trending_rebuild",
                               side_effect=flaky):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                warmed = viewer._trending_warm()
        self.assertEqual(warmed, ["", "series"])
        status = viewer._TRENDING_WARM_STATUS
        self.assertEqual(status["warmed"], ["", "series"])
        self.assertEqual(set(status["failed"]), {"movie"})
        self.assertIn("boom", status["failed"]["movie"])
        self.assertGreaterEqual(status["attempts"], 1)
        self.assertIsNotNone(status["at"])
        self.assertIn("TRENDING-WARM-FAILED", err.getvalue())
        self.assertIn("movie", err.getvalue())

    def test_warm_total_failure_returns_empty_and_stays_loud(self):
        viewer._TRENDING_ORDER_CACHE.clear()
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)
        self._reset_warm_status()
        with mock.patch.object(
                viewer, "_trending_rebuild",
                side_effect=RuntimeError("db down")):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                warmed = viewer._trending_warm()
        self.assertEqual(warmed, [])
        self.assertEqual(set(viewer._TRENDING_WARM_STATUS["failed"]),
                         {"", "movie", "series"})
        # The old code printed nothing at all on a total failure.
        self.assertIn("TRENDING-WARM-FAILED", err.getvalue())

    def test_warm_retry_recovers_failed_shapes(self):
        viewer._TRENDING_ORDER_CACHE.clear()
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)
        self._reset_warm_status()
        real_rebuild = viewer._trending_rebuild
        calls = []

        def once_broken(key, where_sql, params, content_type):
            calls.append(content_type)
            if content_type == "series" and calls.count("series") == 1:
                raise RuntimeError("transient")
            return real_rebuild(key, where_sql, params, content_type)

        with mock.patch.object(viewer, "_trending_rebuild",
                               side_effect=once_broken):
            warmed = viewer._trending_warm()
            self.assertEqual(warmed, ["", "movie"])
            self.assertEqual(set(viewer._TRENDING_WARM_STATUS["failed"]),
                             {"series"})
            with contextlib.redirect_stderr(io.StringIO()) as err:
                viewer._trending_warm_retry(delay_s=0)
        self.assertIn("TRENDING-WARM-RETRY-OK", err.getvalue())
        self.assertEqual(viewer._TRENDING_WARM_STATUS["failed"], {})
        types = {key[0] for key in viewer._TRENDING_ORDER_CACHE}
        self.assertEqual(types, {"", "movie", "series"})

    def test_warm_retry_is_a_noop_when_nothing_failed(self):
        viewer._TRENDING_ORDER_CACHE.clear()
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)
        self._reset_warm_status()
        viewer._trending_warm()
        self.assertEqual(viewer._TRENDING_WARM_STATUS["failed"], {})
        with mock.patch.object(viewer, "_trending_rebuild") as rebuild:
            viewer._trending_warm_retry(delay_s=0)
        # Nothing failed, so the retry must not rebuild anything. (It
        # retries all three only when no warm ever recorded — attempts
        # == 0, the wholesale-failure case — which is not this one.)
        rebuild.assert_not_called()

    def test_second_hit_serves_the_cached_order(self):
        first = viewer.api_v1_get_trending(limit=20)
        self.assertTrue(viewer._TRENDING_ORDER_CACHE,
                        "the first trending hit must populate the order cache")
        second = viewer.api_v1_get_trending(limit=20)
        self.assertEqual(self.ids(second), self.ids(first))
        self.assertEqual(second["total"], first["total"])
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)

    def test_paging_comes_from_the_cached_order(self):
        first = viewer.api_v1_get_trending(page=1, limit=2)
        second = viewer.api_v1_get_trending(page=2, limit=2)
        self.assertEqual(self.ids(first), [self.part_two_id, self.squid_id])
        self.assertEqual(self.ids(second), [self.seed_id, self.wonka_id])
        self.assertEqual(second["total"], 6)
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)

    def test_page_past_the_end_is_empty_not_an_error(self):
        resp = viewer.api_v1_get_trending(page=99, limit=20)
        self.assertEqual(resp["results"], [])
        self.assertEqual(resp["total"], 6)
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)

    def test_newly_flagged_row_hides_on_the_next_hit(self):
        # The cache holds the ORDER, never the verdict on what may be
        # listed: flag the top row after the first hit and the very
        # next hit must hide it (backfilled, so the page stays full),
        # even though the order itself is still cached — the frozen
        # fingerprint forces the cache-hit path, so a rebuild cannot
        # stand in for the per-request re-check. `total` is the cached
        # COUNT(*) and may lag the same window; it is a number, never
        # a listing.
        with mock.patch.object(viewer, "_trending_db_fingerprint",
                               return_value=("test",)):
            first = viewer.api_v1_get_trending(limit=3)
            self.assertEqual(self.ids(first), [
                self.part_two_id, self.squid_id, self.seed_id])
            self.conn.execute(
                "UPDATE posts SET is_18_plus=1 WHERE id=?",
                (self.part_two_id,))
            self.conn.commit()
            second = viewer.api_v1_get_trending(limit=3)
            self.assertNotIn(self.part_two_id, self.ids(second))
            self.assertEqual(self.ids(second), [
                self.squid_id, self.seed_id, self.wonka_id])
            self.assertEqual(second["total"], 6)
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)

    def test_expired_cache_serves_stale_then_rebuilds(self):
        # The 503 flake: on TTL expiry the miss rebuilt synchronously
        # (~10 s cold) and tripped the 10 s timeout. Now the expired
        # order is served at once and the rebuild runs in the
        # background — the hit that lands on the expiry still answers
        # the old order, and a later hit answers the new one.
        with mock.patch.object(viewer, "_trending_db_fingerprint",
                               return_value=(str(self.db_path),)):
            first = viewer.api_v1_get_trending(limit=20)
            new_id = self.ingest(
                title="Zulu", year=2024, content_type="movie",
                genres=["Action"], cast=["Zulu Cast"],
                industry="Hollywood", language="English",
                n_releases=5, n_sources=5)
            # Expire every cached entry in place: the fingerprint is
            # frozen, so this is the TTL path, not the merge path.
            for key in list(viewer._TRENDING_ORDER_CACHE):
                expires, value = viewer._TRENDING_ORDER_CACHE[key]
                viewer._TRENDING_ORDER_CACHE[key] = (
                    time.monotonic() - 1, value)
            stale = viewer.api_v1_get_trending(limit=20)
            self.assertEqual(self.ids(stale), self.ids(first))
            self.assertNotIn(new_id, self.ids(stale))
            # Poll the public route: while the rebuild runs it keeps
            # serving stale; once the put lands the new top row leads.
            deadline = time.monotonic() + 5
            refreshed = stale
            while time.monotonic() < deadline:
                refreshed = viewer.api_v1_get_trending(limit=20)
                if self.ids(refreshed) and self.ids(refreshed)[0] == new_id:
                    break
                time.sleep(0.05)
            self.assertEqual(self.ids(refreshed)[0], new_id)
            self.assertEqual(refreshed["total"], 7)
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)

    def test_fingerprint_change_serves_stale_then_rebuilds(self):
        # A merge bumps the DB fingerprint, so the next hit missed
        # under a new key and paid the same ~10 s synchronous build.
        # The newest order under the old fingerprint is the stale
        # fallback here too.
        with mock.patch.object(viewer, "_trending_db_fingerprint",
                               return_value=(str(self.db_path), 1)):
            first = viewer.api_v1_get_trending(limit=20)
        new_id = self.ingest(
            title="Zulu", year=2024, content_type="movie",
            genres=["Action"], cast=["Zulu Cast"],
            industry="Hollywood", language="English",
            n_releases=5, n_sources=5)
        with mock.patch.object(viewer, "_trending_db_fingerprint",
                               return_value=(str(self.db_path), 2)):
            stale = viewer.api_v1_get_trending(limit=20)
            self.assertEqual(self.ids(stale), self.ids(first))
            self.assertNotIn(new_id, self.ids(stale))
            deadline = time.monotonic() + 5
            refreshed = stale
            while time.monotonic() < deadline:
                refreshed = viewer.api_v1_get_trending(limit=20)
                if self.ids(refreshed) and self.ids(refreshed)[0] == new_id:
                    break
                time.sleep(0.05)
            self.assertEqual(self.ids(refreshed)[0], new_id)
        self.addCleanup(viewer._TRENDING_ORDER_CACHE.clear)


class SearchWarmTests(Fixture):
    """Startup search warm (2026-11-17): the default first page and one
    trigram search, so the first browse and the first search after a
    restart never pay the cold page-ins on their own threads."""

    def test_warm_warms_browse_and_search(self):
        # "dune" matches the fixture's Dune rows; the warmed search
        # answers the same rows the cold path does.
        warmed = viewer._search_warm(probe="dune")
        self.assertEqual(warmed, ["browse", "search"])
        resp = viewer.api_v1_get_posts(query="dune", limit=20)
        self.assertEqual(resp["total"], 2)
        self.assertEqual(set(self.ids(resp)),
                         {self.part_two_id, self.seed_id})
        browse = viewer.api_v1_get_posts(limit=20)
        self.assertEqual(browse["total"], 6)

    def test_default_probe_tolerates_no_match(self):
        # The production probe is "love" — a mood word, so on this
        # fixture it answers the mood-genre rows (Humsafar's Romance,
        # Interstellar's and Squid Game's Drama), not an empty page.
        # The warm still reports both shapes warmed and never raises.
        warmed = viewer._search_warm()
        self.assertEqual(warmed, ["browse", "search"])
        resp = viewer.api_v1_get_posts(query="love")
        self.assertEqual(resp["total"], 3)
        self.assertEqual(set(self.ids(resp)),
                         {self.humsafar_id, self.interstellar_id,
                          self.squid_id})


class RelatedTests(Fixture):
    def test_scores_order_and_tiebreak(self):
        resp = viewer.api_v1_get_related(self.seed_id, limit=20)
        # Part Two 18, then Wonka and Interstellar tied at 8 — Wonka
        # first on the (release+source) tiebreak (4 vs 2) — then Squid
        # Game on the year alone (1). Humsafar (0) and the adult row
        # never appear, and neither does the seed itself.
        self.assertEqual(self.ids(resp), [
            self.part_two_id, self.wonka_id,
            self.interstellar_id, self.squid_id])
        self.assertEqual(resp["total"], 4)
        self.assertNotIn(self.seed_id, self.ids(resp))
        self.assertNotIn(self.adult_id, self.ids(resp))
        self.assertNotIn(self.humsafar_id, self.ids(resp))

    def test_paging(self):
        first = viewer.api_v1_get_related(self.seed_id, page=1, limit=2)
        second = viewer.api_v1_get_related(self.seed_id, page=2, limit=2)
        self.assertEqual(self.ids(first), [self.part_two_id, self.wonka_id])
        self.assertEqual(self.ids(second),
                         [self.interstellar_id, self.squid_id])
        self.assertEqual(first["total"], 4)
        self.assertEqual(first["total_pages"], 2)

    def test_missing_seed_is_an_empty_page_not_an_error(self):
        resp = viewer.api_v1_get_related(999999, limit=10)
        self.assertEqual(resp["total"], 0)
        self.assertEqual(resp["results"], [])

    def test_adult_seed_is_an_empty_page(self):
        resp = viewer.api_v1_get_related(self.adult_id, limit=10)
        self.assertEqual(resp["total"], 0)
        self.assertEqual(resp["results"], [])

    def test_seed_with_no_neighbours_is_empty(self):
        # Humsafar shares nothing with any other public row on any axis
        # (its genres, cast, industry, type and year are all its own).
        resp = viewer.api_v1_get_related(self.humsafar_id, limit=10)
        self.assertEqual(resp["total"], 0)
        self.assertEqual(resp["results"], [])

    def test_non_integer_work_id_raises(self):
        for bad in ("abc", "1.5", "", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                viewer.api_v1_get_related(bad)

    def test_envelope_is_a_posts_page(self):
        resp = viewer.api_v1_get_related(self.seed_id, limit=2)
        item = resp["results"][0]
        self.assertIn("poster_url", item)
        self.assertIn("work_ref", item)
        self.assertNotIn("source_site", item)

    def test_boundary_tie_group_can_win_the_page(self):
        # A row past the page slice on (score, id) order must still win
        # the page when its (release+source) tiebreak beats the rows
        # inside the slice: the join covers the whole tie group at the
        # boundary score, not just the slice. Newrow scores 8 like
        # Wonka/Interstellar (two shared genres + industry + type)
        # but carries 12 prints+mirrors to their 4 and 2, so page 1
        # (limit 2) is Part Two + Newrow, and page 2 is Wonka +
        # Interstellar. A shape that joined only the slice's ids
        # would answer page 1 as Part Two + Wonka instead.
        new_id = self.ingest(
            title="Newrow", year=2014, content_type="movie",
            genres=["Sci-Fi", "Adventure"], cast=["Nobody Shared"],
            industry="Hollywood", language="English",
            n_releases=3, n_sources=3)
        first = viewer.api_v1_get_related(self.seed_id, page=1, limit=2)
        second = viewer.api_v1_get_related(self.seed_id, page=2, limit=2)
        self.assertEqual(self.ids(first), [self.part_two_id, new_id])
        self.assertEqual(self.ids(second),
                         [self.wonka_id, self.interstellar_id])
        self.assertEqual(first["total"], 5)

    def test_join_covers_page_candidates_only(self):
        # The 2026-11-29 /related 503 (seed 461644, 3/3 at the 10 s
        # deadline): the page query joined every scored row to
        # releases + download_sources and GROUPed before the LIMIT.
        # The join must now carry an IN-list of candidate ids, and no
        # statement may carry the old HAVING on the score.
        seen = []
        orig_get_db = viewer.get_db

        class _TracingConn:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, params=()):
                seen.append(sql)
                return self._conn.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        @contextlib.contextmanager
        def tracing():
            with orig_get_db() as conn:
                yield _TracingConn(conn)

        with mock.patch.object(viewer, "get_db", tracing):
            resp = viewer.api_v1_get_related(self.seed_id, limit=20)
        self.assertEqual(resp["total"], 4)
        joined = [s for s in seen if "download_sources" in s]
        self.assertTrue(joined, "expected a counts join, got none")
        for sql in joined:
            self.assertIn("IN (", sql)
        self.assertFalse([s for s in seen if "HAVING _rel_score" in s])


class FacetsTests(Fixture):
    def _facet(self, facets, group, key):
        for entry in facets[group]:
            if entry["key"] == key:
                return entry
        self.fail("no %s facet %r in %r" % (group, key, facets[group]))

    def test_shape(self):
        facets = viewer.api_v1_get_facets()
        self.assertEqual(set(facets), {"genres", "languages",
                                       "industries", "types"})
        for group in facets.values():
            for entry in group:
                self.assertEqual(set(entry), {"key", "label", "count"})
                self.assertIsInstance(entry["count"], int)
                self.assertGreaterEqual(entry["count"], 0)

    def test_genre_counts(self):
        facets = viewer.api_v1_get_facets()
        expected = {"action": 2, "adventure": 2, "animation": 0,
                    "comedy": 1, "crime": 0, "drama": 2, "horror": 0,
                    "romance": 1, "sci-fi": 3, "thriller": 1, "kpop": 0}
        self.assertEqual(
            [e["key"] for e in facets["genres"]], list(viewer.GENRE_KEYS))
        for key, count in expected.items():
            self.assertEqual(self._facet(facets, "genres", key)["count"],
                             count, key)

    def test_language_and_industry_and_type_counts(self):
        facets = viewer.api_v1_get_facets()
        self.assertEqual(self._facet(facets, "languages", "english")["count"], 4)
        self.assertEqual(self._facet(facets, "languages", "urdu")["count"], 1)
        self.assertEqual(self._facet(facets, "languages", "korean")["count"], 1)
        self.assertEqual(
            self._facet(facets, "industries", "hollywood")["count"], 4)
        self.assertEqual(
            self._facet(facets, "industries", "pakistani")["count"], 1)
        self.assertEqual(
            self._facet(facets, "industries", "bollywood")["count"], 0)
        self.assertEqual(self._facet(facets, "types", "movie")["count"], 4)
        self.assertEqual(self._facet(facets, "types", "series")["count"], 1)
        self.assertEqual(
            self._facet(facets, "types", "complete_season")["count"], 1)

    def test_facet_count_is_what_the_filter_returns(self):
        facets = viewer.api_v1_get_facets()
        for entry in facets["genres"]:
            total = viewer.api_v1_get_posts(genre=entry["key"])["total"]
            self.assertEqual(total, entry["count"],
                             "genre %s" % entry["key"])
        for entry in facets["industries"]:
            total = viewer.api_v1_get_posts(industry=entry["key"])["total"]
            self.assertEqual(total, entry["count"],
                             "industry %s" % entry["key"])
        for entry in facets["languages"]:
            total = viewer.api_v1_get_posts(language=entry["key"])["total"]
            self.assertEqual(total, entry["count"],
                             "language %s" % entry["key"])
        for entry in facets["types"]:
            total = viewer.api_v1_get_posts(
                content_type=entry["key"])["total"]
            self.assertEqual(total, entry["count"],
                             "type %s" % entry["key"])

    def test_placeholder_language_is_not_a_facet(self):
        """Dev-cleanup (2026-11-18, C6): a language of "Unknown" is 60,226
        rows of missing data, not a chip — it must not appear in the
        facet list, and its rows must not inflate any real language."""
        self.ingest(title="Mystery Film", year=2022, content_type="movie",
                    genres=["Drama"], cast=["Nobody"],
                    industry="Hollywood", language="Unknown",
                    n_releases=1, n_sources=1)
        facets = viewer.api_v1_get_facets()
        keys = [entry["key"] for entry in facets["languages"]]
        self.assertNotIn("unknown", keys)
        self.assertNotIn("n/a", keys)
        self.assertEqual(self._facet(facets, "languages", "english")["count"], 4)

    def test_second_call_is_served_from_cache_without_rebuilding(self):
        """Dev-cleanup (2026-11-18, C15): the facet values change slowly,
        so a second call inside the TTL must not rescan the catalog —
        the 503 the live server returned under sweep load was the
        per-request full-catalog aggregate tripping the 10 s deadline."""
        builds = []
        original = viewer._facets_build

        def _counting_build(*args, **kwargs):
            builds.append(1)
            return original(*args, **kwargs)

        with mock.patch.object(viewer, "_facets_build", _counting_build):
            first = viewer.api_v1_get_facets()
            second = viewer.api_v1_get_facets()
        self.assertEqual(len(builds), 1, "the second call must be cached")
        self.assertEqual(first, second)
        self.assertIsNot(first, second,
                         "callers get a copy, never the cached entry itself")

    def test_expired_entry_is_served_stale_while_it_rebuilds(self):
        """Stale-while-revalidate, the same trade the trending order
        already makes: an expired entry is still answered immediately,
        and the rebuild happens off the request thread."""
        first = viewer.api_v1_get_facets()
        with viewer._FACETS_CACHE_LOCK:
            viewer._FACETS_CACHE["expires"] = 0.0
        rebuilt = threading.Event()
        original = viewer._facets_build

        def _slow_build(*args, **kwargs):
            value = original(*args, **kwargs)
            rebuilt.set()
            return value

        with mock.patch.object(viewer, "_facets_build", _slow_build):
            stale = viewer.api_v1_get_facets()
            self.assertEqual(stale, first, "stale is served, not a 503")
            self.assertTrue(rebuilt.wait(timeout=10),
                            "the background rebuild must finish")
        fresh = viewer.api_v1_get_facets()
        self.assertEqual(fresh, first)


class GenreFilterTests(Fixture):
    def test_all_eleven_categories_filter(self):
        expected = {"action": {self.seed_id, self.part_two_id},
                    "adventure": {self.seed_id, self.interstellar_id},
                    "animation": set(),
                    "comedy": {self.wonka_id},
                    "crime": set(),
                    "drama": {self.interstellar_id, self.squid_id},
                    "horror": set(),
                    "romance": {self.humsafar_id},
                    "sci-fi": {self.seed_id, self.part_two_id,
                               self.interstellar_id},
                    "thriller": {self.squid_id},
                    "kpop": set()}
        for key, ids in expected.items():
            resp = viewer.api_v1_get_posts(genre=key, limit=20)
            self.assertEqual({int(i["id"]) for i in resp["results"]}, ids,
                             key)
            self.assertNotIn(self.adult_id,
                             {int(i["id"]) for i in resp["results"]})

    def test_unknown_genre_is_ignored_not_guessed(self):
        resp = viewer.api_v1_get_posts(genre="no-such-genre", limit=20)
        self.assertEqual(resp["total"], 6)


class KpopGenreTests(Fixture):
    """genre=kpop on the v1 path: the title token AND the genres token.

    One row per signal arm, mirroring the live catalog (measured
    2026-11-16): the flagship title carries the token in its title
    with no k-pop token in genres; the BTS-style row carries it in
    genres with a token-free title; the hyphen row carries "K-Pops!"
    in its title. The facet count must equal the filter total.
    """

    def setUp(self):
        super().setUp()
        self.hunters_id = self.ingest(
            title="KPop Demon Hunters", year=2025, content_type="movie",
            genres=["Action", "Music"],
            cast=["Arden Cho"], industry="Hollywood", language="English",
            n_releases=1, n_sources=1)
        self.bts_id = self.ingest(
            title="BTS World Tour", year=2025, content_type="movie",
            genres=["Documentary", "Music", "K-Pop"],
            cast=["BTS"], industry="Hollywood", language="English",
            n_releases=1, n_sources=1)
        self.kpops_id = self.ingest(
            title="K-Pops!", year=2025, content_type="movie",
            genres=["Comedy"], cast=["Anderson .Paak"],
            industry="Hollywood", language="English",
            n_releases=1, n_sources=1)

    def test_kpop_filter_returns_title_and_genre_rows(self):
        resp = viewer.api_v1_get_posts(genre="kpop", limit=20)
        self.assertEqual({int(i["id"]) for i in resp["results"]},
                         {self.hunters_id, self.bts_id, self.kpops_id})
        self.assertNotIn(self.seed_id,
                         {int(i["id"]) for i in resp["results"]})

    def test_kpop_filter_is_case_insensitive(self):
        resp = viewer.api_v1_get_posts(genre="KPOP", limit=20)
        self.assertEqual({int(i["id"]) for i in resp["results"]},
                         {self.hunters_id, self.bts_id, self.kpops_id})

    def test_kpop_facet_count_matches_filter(self):
        facets = viewer.api_v1_get_facets()
        entry = [e for e in facets["genres"] if e["key"] == "kpop"]
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry[0]["count"], 3)
        total = viewer.api_v1_get_posts(genre="kpop")["total"]
        self.assertEqual(total, entry[0]["count"])


class LanguageFilterTests(Fixture):
    def test_language_filter(self):
        english = viewer.api_v1_get_posts(language="english", limit=20)
        self.assertEqual({int(i["id"]) for i in english["results"]}, {
            self.seed_id, self.part_two_id, self.interstellar_id,
            self.wonka_id})
        urdu = viewer.api_v1_get_posts(language="urdu", limit=20)
        self.assertEqual([int(i["id"]) for i in urdu["results"]],
                         [self.humsafar_id])

    def test_language_like_pattern_is_escaped(self):
        # A `%` in the value must not match every row.
        resp = viewer.api_v1_get_posts(language="%", limit=20)
        self.assertEqual(resp["total"], 0)


class HiddenTests(Fixture):
    def _build_panel(self):
        panel_path = Path(self.tmp.name) / "admin_v2.db"
        conn = sqlite3.connect(panel_path)
        conn.execute(
            "CREATE TABLE content_visibility (id INTEGER PRIMARY KEY, "
            "scope TEXT, scope_id TEXT, is_hidden INTEGER, reason TEXT, "
            "note TEXT, expires_at INTEGER, restored_at INTEGER)")
        conn.execute(
            "INSERT INTO content_visibility VALUES (1, 'work', ?, 1, "
            "'takedown', NULL, NULL, NULL)", (str(self.part_two_id),))
        conn.commit()
        conn.close()
        return panel_path

    def test_hidden_work_is_absent_from_all_three(self):
        panel_path = self._build_panel()
        with mock.patch.dict(os.environ,
                             {"RADD_ADMIN_V2_DB": str(panel_path)}):
            self.assertNotIn(self.part_two_id,
                             self.ids(viewer.api_v1_get_trending(limit=20)))
            self.assertNotIn(
                self.part_two_id,
                self.ids(viewer.api_v1_get_related(self.seed_id, limit=20)))
            facets = viewer.api_v1_get_facets()
            action = [e for e in facets["genres"] if e["key"] == "action"][0]
            self.assertEqual(action["count"], 1)


class HttpTests(Fixture):
    @classmethod
    def setUpClass(cls):
        cls.public_server = viewer.make_server("127.0.0.1", 0, operator=False)
        threading.Thread(target=cls.public_server.serve_forever,
                         daemon=True).start()
        cls.public_port = cls.public_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.public_server.shutdown()
        cls.public_server.server_close()

    def get(self, path):
        redact.limiter._buckets.clear()
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.public_port, path))
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_trending_route(self):
        status, data = self.get("/api/v1/trending?limit=20")
        self.assertEqual(status, 200, data)
        self.assertEqual([int(i["id"]) for i in data["results"]], [
            self.part_two_id, self.squid_id, self.seed_id,
            self.wonka_id, self.humsafar_id, self.interstellar_id])
        self.assertEqual(data["total"], 6)

    def test_related_route(self):
        status, data = self.get(
            "/api/v1/related?work_id=%d&limit=20" % self.seed_id)
        self.assertEqual(status, 200, data)
        self.assertEqual([int(i["id"]) for i in data["results"]], [
            self.part_two_id, self.wonka_id,
            self.interstellar_id, self.squid_id])

    def test_related_route_missing_seed_is_empty_not_404(self):
        status, data = self.get("/api/v1/related?work_id=999999")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["results"], [])

    def test_related_route_bad_work_id_is_400(self):
        for path in ("/api/v1/related",
                     "/api/v1/related?work_id=abc",
                     "/api/v1/related?work_id=1.5"):
            status, data = self.get(path)
            self.assertEqual(status, 400, path)
            self.assertEqual(data["error"], "invalid work_id")

    def test_facets_route(self):
        status, data = self.get("/api/v1/facets")
        self.assertEqual(status, 200, data)
        self.assertEqual(set(data), {"genres", "languages",
                                    "industries", "types"})
        genres = {e["key"]: e["count"] for e in data["genres"]}
        self.assertEqual(genres["action"], 2)
        self.assertEqual(genres["sci-fi"], 3)
        self.assertEqual(genres["animation"], 0)


class LadderGatingTests(unittest.TestCase):
    """Audit #1/#32: the ladder Play follows — gated tiers last, audio first.

    `_option_groups` is tested directly with projected link dicts, no DB:
    the 1080p tier is premium, so a free viewer must never start on it.
    """

    def _link(self, stream_id, kind="direct"):
        return {"stream_id": stream_id, "kind": kind, "playable": True,
                "status": "active", "is_resumable": True,
                "is_temporary": False, "file_size_bytes": 2_000_000_000,
                "mime_type": "video/mp4"}

    def _release(self, quality, languages, stream_id):
        return ({"season": "", "episode": "", "quality": quality,
                 "codec": "x264", "size": "1.5GB",
                 "release_title": "Dune %s" % quality,
                 "languages": languages},
                {"season": "", "episode": "", "quality": quality,
                 "codec": "x264", "size": "1.5GB",
                 "release_title": "Dune %s" % quality,
                 "languages": languages,
                 "sources": [self._link(stream_id)]})

    def _groups(self, **kwargs):
        rels, projected = zip(*[
            self._release("1080p", "Telugu", "h1080"),
            self._release("720p", "Hindi", "h720"),
            self._release("480p", "Telugu", "h480"),
        ])
        return viewer._option_groups(list(rels), list(projected), **kwargs)

    def test_free_user_starts_on_720p_not_1080p(self):
        groups = self._groups()
        tiers_out = groups[0]["tiers"]
        self.assertEqual([t["band"] for t in tiers_out],
                         ["720p", "480p", "1080p"])
        self.assertTrue(tiers_out[-1]["gated"])
        self.assertFalse(tiers_out[0]["gated"])
        self.assertEqual(groups[0]["auto"]["band"], "720p")
        self.assertEqual(groups[0]["auto"]["stream_id"], "h720")

    def test_vip_user_starts_on_1080p(self):
        groups = self._groups(vip=True)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]],
                         ["1080p", "720p", "480p"])
        self.assertFalse(any(t["gated"] for t in groups[0]["tiers"]))
        self.assertEqual(groups[0]["auto"]["band"], "1080p")

    def test_preferred_audio_wins_within_free_tiers(self):
        groups = self._groups(audio_languages=("Hindi",))
        tiers_out = groups[0]["tiers"]
        self.assertEqual(groups[0]["auto"]["band"], "720p")
        self.assertTrue(tiers_out[0]["preferred_audio"])
        self.assertFalse(tiers_out[1]["preferred_audio"])

    def test_preferred_audio_wins_for_vip_too(self):
        groups = self._groups(vip=True, audio_languages=("Hindi",))
        self.assertEqual(groups[0]["auto"]["band"], "720p")
        self.assertEqual([t["band"] for t in groups[0]["tiers"]],
                         ["720p", "1080p", "480p"])

    def test_audio_languages_travel_on_the_tier(self):
        groups = self._groups()
        by_band = {t["band"]: t for t in groups[0]["tiers"]}
        self.assertEqual(by_band["720p"]["audio_languages"], ["Hindi"])
        self.assertEqual(by_band["1080p"]["audio_languages"], ["Telugu"])


class DetailWarmTests(Fixture):
    """Audit #1: `?warm=1` reports warm/warming without slowing detail."""

    def test_warm_reports_warming_and_starts_the_resolve(self):
        # Player Fix v2: warm-all-bands — the seed title has two tiers
        # (720p, 1080p), so one warm thread starts per band, not one.
        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=False),
              mock.patch.object(viewer, "_start_preresolve") as start):
            detail = viewer.api_v1_get_post_detail(self.seed_id, warm=True)
        self.assertEqual(detail["preresolve"]["status"], "warming")
        self.assertEqual(detail["preresolve"]["band"], "720p")
        self.assertEqual(detail["preresolve"]["bands"], ["720p", "1080p"])
        self.assertEqual(start.call_count, 2)

    def test_warm_reports_warm_when_the_cache_has_it(self):
        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=True),
              mock.patch.object(viewer, "_start_preresolve") as start):
            detail = viewer.api_v1_get_post_detail(self.seed_id, warm=True)
        self.assertEqual(detail["preresolve"]["status"], "warm")
        start.assert_not_called()

    def test_no_warm_flag_means_no_preresolve_key(self):
        detail = viewer.api_v1_get_post_detail(self.seed_id)
        self.assertNotIn("preresolve", detail)

    def test_verified_detail_returns_without_a_live_resolve(self):
        # Detail fast path: the response answers from cached verdicts
        # only, so a cold title opens without paying a live resolve —
        # the resolver must never be called on the request path, even
        # with verify=True. The seed's links are unchecked (fixture DB,
        # no probe evidence), so every band stays and the detail still
        # answers.
        with mock.patch.object(
                viewer, "_resolve_coalesced",
                side_effect=AssertionError("live resolve on fast path")):
            detail = viewer.api_v1_get_post_detail(self.seed_id, verify=True)
        self.assertIsNotNone(detail)
        self.assertTrue(detail["option_groups"])
        bands = [t["band"] for g in detail["option_groups"]
                 for t in g["tiers"]]
        self.assertEqual(bands, ["720p", "1080p"])

    def test_preresolve_thread_calls_the_resolver(self):
        calls = []
        with mock.patch.object(viewer, "_resolve_and_bank",
                               side_effect=calls.append):
            thread = viewer._start_preresolve(4242)
            thread.join(timeout=5)
        self.assertEqual(calls, [4242])

    def test_stream_errors_carry_plain_language(self):
        self.assertEqual(
            viewer._plain_stream_error("no_playable_source")["message"],
            "That copy didn't play. Try another quality.")
        self.assertIn(
            "VIP",
            viewer._plain_stream_error(
                "premium_quality_requires_vip")["message"])


class FetchReleasesTests(Fixture):
    """The batched releases fetch keeps the evidence ladder order."""

    def test_ladder_key_orders_verified_before_unprobed_before_dead(self):
        rows = [
            {"status": "dead", "http_status": 404,
             "last_checked_at": "2026-11-13 00:00:00", "is_temporary": 0,
             "service": "pixeldrain"},
            {"status": "expired", "http_status": None,
             "last_checked_at": None, "is_temporary": 0,
             "service": "pixeldrain"},
            {"status": "active", "http_status": None,
             "last_checked_at": None, "is_temporary": 0,
             "service": "pixeldrain"},
            {"status": "active", "http_status": 200,
             "last_checked_at": "2026-11-13 00:00:00", "is_temporary": 0,
             "service": "pixeldrain"},
        ]
        ordered = sorted(rows, key=viewer._source_ladder_key)
        self.assertEqual([r["status"] for r in ordered],
                         ["active", "active", "expired", "dead"])
        self.assertEqual(ordered[0]["http_status"], 200)

    def test_ladder_key_prefers_pixeldrain_and_non_temporary(self):
        rows = [
            {"status": "active", "http_status": 200,
             "last_checked_at": "2026-11-13 00:00:00", "is_temporary": 1,
             "service": "pixeldrain"},
            {"status": "active", "http_status": 200,
             "last_checked_at": "2026-11-13 00:00:00", "is_temporary": 0,
             "service": "other"},
            {"status": "active", "http_status": 200,
             "last_checked_at": "2026-11-13 00:00:00", "is_temporary": 0,
             "service": "pixeldrain"},
        ]
        ordered = sorted(rows, key=viewer._source_ladder_key)
        self.assertEqual(ordered[0]["service"], "pixeldrain")
        self.assertEqual(ordered[0]["is_temporary"], 0)
        self.assertEqual(ordered[1]["service"], "other")
        self.assertEqual(ordered[2]["is_temporary"], 1)

    def test_batched_fetch_keeps_the_ladder_order_per_release(self):
        # The seed has two releases, two sources each. Shuffle their
        # ledger statuses, then the batched fetch must still order each
        # release's sources by the ladder the old per-release query's
        # ORDER BY gave — verified-active first, dead last — and must
        # keep each source under its own release.
        rels = self.conn.execute(
            "SELECT id FROM releases WHERE post_id = ? ORDER BY id",
            (self.seed_id,)).fetchall()
        self.assertEqual(len(rels), 2)
        sources = self.conn.execute(
            "SELECT id, release_id FROM download_sources"
            " WHERE release_id IN (?, ?) ORDER BY release_id, id",
            (int(rels[0]["id"]), int(rels[1]["id"]))).fetchall()
        self.assertEqual(len(sources), 4)
        by_rel = {}
        for s in sources:
            by_rel.setdefault(int(s["release_id"]), []).append(int(s["id"]))
        first, second = by_rel[int(rels[0]["id"])], by_rel[int(rels[1]["id"])]
        self.conn.execute(
            "UPDATE download_sources SET status='dead', http_status=404,"
            " last_checked_at='2026-11-13 00:00:00' WHERE id = ?",
            (first[0],))
        self.conn.execute(
            "UPDATE download_sources SET status='active', http_status=200,"
            " last_checked_at='2026-11-13 00:00:00' WHERE id = ?",
            (first[1],))
        self.conn.execute(
            "UPDATE download_sources SET status='expired', http_status=NULL,"
            " last_checked_at=NULL WHERE id = ?", (second[0],))
        self.conn.commit()
        _releases, rel_list, _, _ = viewer._fetch_releases_with_sources(
            self.conn, [self.seed_id])
        self.assertEqual(len(rel_list), 2)
        got = [[redact.parse_token(s["stream_id"], viewer.signing_secret(),
                                   signed_only=True)
                for s in r["sources"]] for r in rel_list]
        self.assertEqual(got, [[first[1], first[0]],
                                [second[1], second[0]]])


class DetailCapTests(Fixture):
    """One Piece detail 504: a big title's detail carries at most
    ``_DETAIL_MAX_RELEASES`` releases, each with at most
    ``_DETAIL_MAX_SOURCES_PER_RELEASE`` sources, with the true totals
    alongside — so the wire and the ladder work stay inside nginx's
    15 s budget."""

    def _big_post(self, post_id, *, n_releases, n_sources,
                  title="Big Series"):
        self.conn.execute(
            "INSERT INTO posts (id, url, title, clean_title, year,"
            " content_type, seasons, poster_url, backdrop_urls,"
            " imdb_rating, genres, synopsis, cast_names, is_18_plus,"
            " is_animated, imdb_id, tmdb_id, industry, country, language,"
            " slug, source_site, canonical_key)"
            " VALUES (?, ?, ?, ?, 2025, 'series', '1',"
            " 'https://cdn/poster.jpg', NULL, '8.9', '[\"Action\"]',"
            " 'Pirates.', '[\"Luffy\"]', 0, 1, 'tt0388629', 12345,"
            " 'Japanese', 'Japan', 'Japanese', ?, 'somecdn.site', ?)",
            (post_id, "https://somecdn.site/%d/" % post_id,
             "%s (2025)" % title, title,
             title.lower().replace(" ", "-"),
             fast_fetch.generate_canonical_key(title, 2025)))
        quals = ["720p", "1080p", "480p", "2160p"]
        rel_rows = []
        src_rows = []
        for i in range(n_releases):
            rid = 900000 + i
            rel_rows.append((rid, post_id,
                             "%s %s part%d" % (title, quals[i % 4], i),
                             "", "",
                             quals[i % 4], "x264", "350MB",
                             '["Japanese"]', "2026-11-01 00:00:00"))
            for j in range(n_sources):
                src_rows.append((910000 + i * 12 + j, rid,
                                 "pixeldrain", "direct", 0, "active",
                                 1, "video/mp4", 200, 350000000, None,
                                 "2026-11-17 20:00:00"))
        self.conn.executemany(
            "INSERT INTO releases (id, post_id, release_title, season,"
            " episode, quality, codec, size, languages, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)", rel_rows)
        self.conn.executemany(
            "INSERT INTO download_sources (id, release_id, service,"
            " playback_type, is_temporary, status, is_resumable, mime_type,"
            " http_status, file_size_bytes, expires_at, last_checked_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", src_rows)
        self.conn.commit()
        return post_id

    def test_big_title_detail_is_capped_with_true_total(self):
        big_id = self._big_post(900001, n_releases=1200, n_sources=2)
        detail = viewer.api_v1_get_post_detail(big_id)
        self.assertEqual(len(detail["releases"]),
                         viewer._DETAIL_MAX_RELEASES)
        self.assertEqual(detail["release_total"], 1200)
        self.assertTrue(detail["releases_truncated"])
        # The ladder only ever sees the kept releases.
        tiers = sum(len(g.get("tiers") or [])
                    for g in detail["option_groups"])
        self.assertLessEqual(tiers, viewer._DETAIL_MAX_RELEASES)

    def test_small_title_is_not_truncated(self):
        detail = viewer.api_v1_get_post_detail(self.seed_id)
        self.assertEqual(len(detail["releases"]), 2)
        self.assertEqual(detail["release_total"], 2)
        self.assertFalse(detail["releases_truncated"])

    def test_sources_per_release_are_capped(self):
        one_id = self._big_post(900002, n_releases=1, n_sources=12,
                                title="Many Mirrors")
        detail = viewer.api_v1_get_post_detail(one_id)
        self.assertEqual(len(detail["releases"][0]["sources"]),
                         viewer._DETAIL_MAX_SOURCES_PER_RELEASE)

    def test_work_detail_counts_stay_true_and_guide_stays_full(self):
        big_id = self._big_post(900003, n_releases=1200, n_sources=1,
                                title="Long Series")
        # Episodes 1..998 cycle over the first 1,199 releases; episode
        # 999 exists ONLY on the last release, past the cap — so a guide
        # built from the capped list would stop at 998. (Episodes above
        # 999 are not episodes at all: works.parse_episode caps at 999,
        # pre-existing, so the guide tops out there by design.)
        # G3: `viewer.get_db()` is read-only now — the fixture writes
        # through its own connection.
        with self.conn as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM releases WHERE post_id = ? ORDER BY id",
                (big_id,)).fetchall()]
            for n, rid in enumerate(ids[:-1], start=1):
                conn.execute(
                    "UPDATE releases SET season = '1', episode = ?"
                    " WHERE id = ?", (str((n - 1) % 998 + 1), rid))
            conn.execute(
                "UPDATE releases SET season = '1', episode = '999'"
                " WHERE id = ?", (ids[-1],))
            conn.commit()
        work = viewer.api_v1_get_work_detail(big_id)
        self.assertEqual(len(work["releases"]),
                         viewer._DETAIL_MAX_RELEASES)
        self.assertEqual(work["release_count"], 1200)
        self.assertEqual(work["source_count"], 1200)
        self.assertTrue(work["releases_truncated"])
        # The episode guide is built from the FULL release set, not the
        # capped list: every episode stays listed.
        guide = work["episode_guide"]
        self.assertEqual(len(guide), 1)
        self.assertEqual(len(guide[0]["episodes"]), 999)
        self.assertEqual(work["latest_episode_added_at"],
                         "2026-11-01 00:00:00")


class RailDedupeTests(Fixture):
    """Audit #17: a rail shows each film once, even filed by two sites."""

    def setUp(self):
        super().setUp()
        self.salaar_a_id = self.ingest(
            title="Salaar Cease Fire", year=2023, content_type="movie",
            genres=["Action"], cast=["Prabhas"], industry="Bollywood",
            language="Hindi", n_releases=5, n_sources=3)
        self.salaar_b_id = self.ingest(
            title="Salaar: Part 1 – Ceasefire", year=2023,
            content_type="movie", genres=["Action"], cast=["Prabhas"],
            industry="Bollywood", language="Hindi",
            n_releases=4, n_sources=2)
        # A legacy twin row for Wonka, filed under a per-site key the
        # way the live catalog holds twins: `save_scraped_data` would
        # merge a second "Wonka" 2023 ingest into the first (title+year
        # identity), so the twin is written directly.
        cur = self.conn.execute(
            "INSERT INTO posts (url, slug, title, clean_title, year,"
            " content_type, poster_url, genres, cast_names, industry,"
            " country, language, is_18_plus, canonical_key)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("https://othersite.example/movie/wonka/", "wonka-legacy",
             "Wonka (2023)", "Wonka", 2023, "movie",
             "https://cdn/poster.jpg", '["Comedy", "Family"]',
             '["Timothee Chalamet"]', "Hollywood", "India", "English", 0,
             "wonka-2023-legacy"))
        self.wonka_twin_id = cur.lastrowid
        cur = self.conn.execute(
            "INSERT INTO releases (post_id, release_title, quality, codec,"
            " languages) VALUES (?,?,?,?,?)",
            (self.wonka_twin_id, "Wonka 720p part0", "720p", "x264",
             '["English"]'))
        self.conn.execute(
            "INSERT INTO download_sources (release_id, source_url, status)"
            " VALUES (?,?,?)",
            (cur.lastrowid, "https://cdn.example/wonka-twin-0-0.mp4",
             "active"))
        self.conn.commit()

    def _titles(self, resp):
        return [(item.get("clean_title") or item.get("title") or "")
                for item in resp["results"]]

    def test_trending_shows_one_salaar(self):
        resp = viewer.api_v1_get_trending(limit=20)
        salaar = [t for t in self._titles(resp) if "Salaar" in t]
        self.assertEqual(len(salaar), 1)
        wonka = [t for t in self._titles(resp) if t == "Wonka"]
        self.assertEqual(len(wonka), 1)
        # Total still counts rows (9: the six public fixture rows plus
        # the two Salaar filings plus the Wonka twin); the page shows
        # works, so it is two shorter — one Salaar filing and the twin
        # both folded into their work.
        self.assertEqual(resp["total"], 9)
        self.assertEqual(len(resp["results"]), 7)

    def test_related_shows_one_wonka(self):
        resp = viewer.api_v1_get_related(self.seed_id, limit=20)
        wonka = [t for t in self._titles(resp) if t == "Wonka"]
        self.assertEqual(len(wonka), 1)
        self.assertIn(self.wonka_id, self.ids(resp))


class ReleasedFeedTests(Fixture):
    """`sort=released` — Home row 1, "New releases": the latest RELEASED
    movies first, not the latest scraped. Only a parseable YYYY-MM-DD
    release_date counts, only a release that already happened (<= today,
    UTC), flagged posts and flagged works are excluded, and the window
    is today first, then this week, then the most recent releases. The
    seven seeded fixture films carry no release_date, so they never
    appear here — only the dated rows each test ingests do."""

    def _released_titles(self, **kwargs):
        answer = viewer.api_v1_get_posts(sort="released", **kwargs)
        return [(row.get("clean_title") or row.get("title") or "")
                for row in answer["results"]]

    def _dated(self, title, *, days_ago, **kwargs):
        day = _utc_today() - datetime.timedelta(days=days_ago)
        return self.ingest(
            title=title, year=2026, content_type="movie",
            genres=["Action"], cast=["Nobody"], industry="Hollywood",
            language="English", release_date=day.isoformat(), **kwargs)

    def test_only_parseable_yyyy_mm_dd_release_dates_appear(self):
        self._dated("Dated One", days_ago=3)
        self.ingest(title="Messy Date", year=2026, content_type="movie",
                    genres=["Action"], cast=["Nobody"], industry="Hollywood",
                    language="English",
                    release_date="Video 6 November 2015")
        self.ingest(title="Empty Date", year=2026, content_type="movie",
                    genres=["Action"], cast=["Nobody"], industry="Hollywood",
                    language="English", release_date="")
        self.ingest(title="Impossible Date", year=2026,
                    content_type="movie", genres=["Action"], cast=["Nobody"],
                    industry="Hollywood", language="English",
                    release_date="2026-13-45")
        self.assertEqual(["Dated One"], self._released_titles())

    def test_future_release_dates_are_excluded(self):
        self._dated("Out Now", days_ago=2)
        future = _utc_today() + datetime.timedelta(days=30)
        self.ingest(title="Coming Soon", year=2026, content_type="movie",
                    genres=["Action"], cast=["Nobody"], industry="Hollywood",
                    language="English", release_date=future.isoformat())
        self.assertEqual(["Out Now"], self._released_titles())

    def test_flagged_post_is_excluded(self):
        self._dated("Clean Film", days_ago=2)
        self._dated("Flagged Film", days_ago=1, is_18_plus=1)
        self.assertEqual(["Clean Film"], self._released_titles())

    def test_post_of_a_flagged_work_is_excluded(self):
        # The post row itself is unflagged; its WORK is flagged in the
        # projection. The rail must still hide it — the flag belongs to
        # the work, not to one row.
        self._dated("Flagged Work Film", days_ago=1)
        self._dated("Clean Film", days_ago=2)
        self._dated("Linked Clean Film", days_ago=3)
        post_id = self.conn.execute(
            "SELECT id FROM posts WHERE title = 'Flagged Work Film (2026)'"
        ).fetchone()[0]
        work_id = self.conn.execute(
            "INSERT INTO cat_works"
            " (work_key, title, year, is_18_plus, updated_at)"
            " VALUES (?, ?, ?, 1, '2026-11-30 00:00:00')",
            ("flagged-work-film-2026", "Flagged Work Film", 2026)
        ).lastrowid
        self.conn.execute(
            "INSERT INTO cat_work_sites"
            " (work_id, source_site, post_id, page_url)"
            " VALUES (?, ?, ?, ?)",
            (work_id, "somecdn.site", post_id,
             "https://somecdn.site/movie/flagged-work-film/"))
        # A post linked to an UNFLAGGED work is still served — the
        # exclusion is the flag, not the link.
        clean_id = self.conn.execute(
            "SELECT id FROM posts WHERE title = 'Linked Clean Film (2026)'"
        ).fetchone()[0]
        clean_work = self.conn.execute(
            "INSERT INTO cat_works"
            " (work_key, title, year, is_18_plus, updated_at)"
            " VALUES (?, ?, ?, 0, '2026-11-30 00:00:00')",
            ("linked-clean-film-2026", "Linked Clean Film", 2026)
        ).lastrowid
        self.conn.execute(
            "INSERT INTO cat_work_sites"
            " (work_id, source_site, post_id, page_url)"
            " VALUES (?, ?, ?, ?)",
            (clean_work, "somecdn.site", clean_id,
             "https://somecdn.site/movie/linked-clean-film/"))
        self.conn.commit()
        self.assertEqual(["Clean Film", "Linked Clean Film"],
                         self._released_titles())

    def test_window_is_today_then_week_then_most_recent(self):
        self._dated("Today Film", days_ago=0)
        self._dated("Week Film", days_ago=3)
        self._dated("Old Film", days_ago=30)
        self.assertEqual(["Today Film"], self._released_titles())
        self.conn.execute("DELETE FROM posts WHERE title LIKE 'Today Film%'")
        self.conn.commit()
        self.assertEqual(["Week Film"], self._released_titles())
        self.conn.execute("DELETE FROM posts WHERE title LIKE 'Week Film%'")
        self.conn.commit()
        self.assertEqual(["Old Film"], self._released_titles())

    def test_order_is_release_date_desc_then_created_at_desc(self):
        self._dated("Older Release", days_ago=2)
        self._dated("Newer Release", days_ago=1)
        self._dated("Same Day Early", days_ago=2)
        self._dated("Same Day Late", days_ago=2)
        # Same release_date: the later scrape wins. Pin created_at
        # explicitly — ingests in one second share a timestamp.
        self.conn.execute(
            "UPDATE posts SET created_at = '2026-01-01 00:00:00'"
            " WHERE title LIKE 'Older Release%'")
        self.conn.execute(
            "UPDATE posts SET created_at = '2026-03-01 00:00:00'"
            " WHERE title LIKE 'Same Day Early%'")
        self.conn.execute(
            "UPDATE posts SET created_at = '2026-06-01 00:00:00'"
            " WHERE title LIKE 'Same Day Late%'")
        self.conn.commit()
        self.assertEqual(
            ["Newer Release", "Same Day Late", "Same Day Early",
             "Older Release"],
            self._released_titles())

    def test_cursor_pages_through_the_released_feed(self):
        for index in range(5):
            self._dated("Film %d" % (index + 1), days_ago=index + 1)
        page1 = viewer.api_v1_get_posts(sort="released", limit=2)
        self.assertEqual(["Film 1", "Film 2"],
                         [(row.get("clean_title") or row.get("title"))
                          for row in page1["results"]])
        self.assertTrue(page1["has_more"])
        self.assertIsNotNone(page1["next_cursor"])
        page2 = viewer.api_v1_get_posts(
            sort="released", limit=2, cursor=page1["next_cursor"])
        self.assertEqual(["Film 3", "Film 4"],
                         [(row.get("clean_title") or row.get("title"))
                          for row in page2["results"]])
        page3 = viewer.api_v1_get_posts(
            sort="released", limit=2, cursor=page2["next_cursor"])
        self.assertEqual(["Film 5"],
                         [(row.get("clean_title") or row.get("title"))
                          for row in page3["results"]])
        self.assertFalse(page3["has_more"])

    def test_search_with_released_sort_dedupes_and_pages(self):
        self._dated("Alpha One", days_ago=1)
        self._dated("Alpha Two", days_ago=2)
        self._dated("Alpha Three", days_ago=3)
        page1 = viewer.api_v1_get_posts(
            query="alpha", sort="released", limit=2)
        self.assertEqual(["Alpha One", "Alpha Two"],
                         [(row.get("clean_title") or row.get("title"))
                          for row in page1["results"]])
        self.assertIsNotNone(page1["next_cursor"])
        page2 = viewer.api_v1_get_posts(
            query="alpha", sort="released", limit=2,
            cursor=page1["next_cursor"])
        self.assertEqual(["Alpha Three"],
                         [(row.get("clean_title") or row.get("title"))
                          for row in page2["results"]])


if __name__ == "__main__":
    unittest.main()
