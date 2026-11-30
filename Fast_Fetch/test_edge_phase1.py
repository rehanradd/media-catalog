#!/usr/bin/env python3
"""Registered suite for the public edge: the list offset window and the neutral
image-host allowlist. Offline — a temp ledger, loopback servers, no catalog read.

    python3 -S Fast_Fetch/test_edge_phase1.py

Two guarantees, one per area:

* **The offset window.** `bounded_int` (viewer.py) already floors and ceilings each
  number, and its own docstring is the `?page=abc` 502 fix — so a page of
  `?page=1000000&limit=100` is two legal values whose *product* is the exposure:
  SQLite walks `OFFSET 99,999,900`. That product, not either number, is what
  `POSTS_MAX_OFFSET` bounds, and the refusal must be a `page_beyond_range` body
  rather than a silently shortened page.
* **The art host rule.** A work's poster leaves this box direct only when its host
  is a third-party CDN we name. A neutral upload bucket names nothing in its host
  but everything in its *filename*, so those URLs are additionally scanned against
  the same token set `is_clean` uses. A scraper's own domain never goes direct.
"""

from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_fetch          # noqa: E402
import redact              # noqa: E402
import test_redact as tr   # noqa: E402  (fixture harness only, not its assertions)
import viewer              # noqa: E402

SECRET = "unit-test-secret"
#: The ceiling `bounded_int` enforces on this route today; asserted here so that a
#: change to it is a decision, not a side effect.
ROUTE_LIMIT_CEILING = 100


class OffsetWindowHttpTests(tr.FixtureMixin):
    """`/api/v1/posts` paging, over real HTTP on loopback."""

    @classmethod
    def setUpClass(cls):
        cls.public_server = viewer.make_server("127.0.0.1", 0, operator=False)
        threading.Thread(target=cls.public_server.serve_forever, daemon=True).start()
        cls.public_port = cls.public_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.public_server.shutdown()
        cls.public_server.server_close()

    def setUp(self):
        self.make_ledger()
        redact.limiter._buckets.clear()

    def tearDown(self):
        super().tearDown()
        redact.limiter._buckets.clear()

    def get(self, path):
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.public_port}{path}", timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def test_first_page_still_answers(self):
        status, body = self.get("/api/v1/posts?limit=20&page=1")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual((payload["page"], payload["limit"]), (1, 20))

    def test_last_page_inside_the_window_is_served(self):
        last = viewer.POSTS_MAX_OFFSET // ROUTE_LIMIT_CEILING + 1
        status, body = self.get(f"/api/v1/posts?limit={ROUTE_LIMIT_CEILING}&page={last}")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["page"], last)

    def test_one_page_past_the_window_is_a_refusal_not_a_short_page(self):
        over = viewer.POSTS_MAX_OFFSET // ROUTE_LIMIT_CEILING + 2
        status, body = self.get(f"/api/v1/posts?limit={ROUTE_LIMIT_CEILING}&page={over}")
        self.assertEqual(status, 400, body)
        payload = json.loads(body)
        self.assertEqual(payload["error"], "page_beyond_range")
        self.assertEqual(payload["max_offset"], viewer.POSTS_MAX_OFFSET)
        self.assertIs(payload["success"], False)

    def test_the_pair_that_motivated_the_cap(self):
        # Both numbers are legal under bounded_int; only the product is the problem.
        status, body = self.get("/api/v1/posts?page=1000000&limit=100")
        self.assertEqual(status, 400, body)
        self.assertEqual(json.loads(body)["error"], "page_beyond_range")

    def test_limit_one_does_not_get_a_wider_window(self):
        # The bound is on rows skipped, so a smaller page must not skip more.
        inside = self.get(f"/api/v1/posts?limit=1&page={viewer.POSTS_MAX_OFFSET + 1}")
        outside = self.get(f"/api/v1/posts?limit=1&page={viewer.POSTS_MAX_OFFSET + 2}")
        self.assertEqual(inside[0], 200, inside[1])
        self.assertEqual(outside[0], 400, outside[1])

    def test_non_integer_and_out_of_range_values_keep_the_shipped_fallbacks(self):
        # Regression pins for `bounded_int`, which had no suite referencing it.
        status, body = self.get("/api/v1/posts?page=abc&limit=abc")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual((payload["page"], payload["limit"]), (1, 20), body)
        status, body = self.get("/api/v1/posts?page=0&limit=0")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["page"], 1, body)
        status, body = self.get(f"/api/v1/posts?limit={ROUTE_LIMIT_CEILING * 50}")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["limit"], ROUTE_LIMIT_CEILING, body)


class NeutralImageHostTests(unittest.TestCase):
    """Which stored artwork URL may be named in public, and which becomes a handle."""

    def test_named_cdn_is_still_direct(self):
        url = "https://image.tmdb.org/t/p/w500/abc.jpg"
        self.assertEqual(redact.public_image_value(url), url)
        self.assertEqual(redact.public_art_value(url, 5, SECRET, "", "poster"), url)

    def test_neutral_upload_host_goes_direct(self):
        for url in ("https://i.imgur.com/pdrmC8P.jpeg",
                    "https://iili.io/AbCdEf.png",
                    "https://catimages.org/images/2026-09-16/The-Fixie-2017.jpg",
                    "https://i.imageflix.cam/images/2026-06-10/7b2c82.jpg",
                    "https://blogger.googleusercontent.com/img/b/R29vZ2xl/AVvXsE.jpg",
                    "https://lh3.googleusercontent.com/foo/bar.jpg"):
            self.assertEqual(redact.public_image_value(url), url, url)

    def test_neutral_host_with_a_source_named_in_the_path_stays_handled(self):
        # The crown's 22:47 ruling: the substring scan is conservative on purpose,
        # so a site name merged inside one word still costs the caller a redirect.
        for url in ("https://catimages.org/images/vegamovies-poster.jpg",
                    "https://blogger.googleusercontent.com/img/hdhub4u/x.jpg",
                    "https://i.imgur.com/vegamovieshd.jpg",
                    "https://iili.io/pixeldrain.png"):
            self.assertIsNone(redact.public_image_value(url), url)
            handle = redact.public_art_value(url, 5, SECRET, "", "poster")
            self.assertTrue(handle.startswith("/api/v1/art?id="), handle)

    def test_scraper_host_is_never_direct_however_clean_its_path(self):
        for url in ("https://www.moviesmela.com/wp-content/uploads/a.jpg",
                    "https://thefilmyzilla.in/upload/a.webp",
                    "https://www.pagalmovies.fit/files/images/a.jpg",
                    "https://www.hindilinks4u.zip/wp-content/uploads/a.jpg",
                    "https://img.hdhub4u.example/poster.jpg"):
            self.assertIsNone(redact.public_image_value(url), url)

    def test_no_neutral_host_is_itself_a_source(self):
        # A scraper domain added to the neutral sets would defeat the whole rule.
        for host in redact.NEUTRAL_UPLOAD_HOSTS:
            self.assertFalse(redact._url_names_source(host), host)
        self.assertFalse(redact._url_names_source("googleusercontent.com"))

    def test_every_loaded_token_is_caught_in_a_url(self):
        for token in sorted(redact.needles()):
            if len(token) < 4:
                continue
            for host in redact.NEUTRAL_UPLOAD_HOSTS:
                url = f"https://{host}/2026/{token}/x.jpg"
                self.assertIsNone(redact.public_image_value(url), url)

    def test_empty_and_malformed(self):
        for value in (None, "", "   ", "not a url"):
            self.assertIsNone(redact.public_image_value(value))

    def test_token_cache_follows_a_reloaded_registry(self):
        # set_needles() rebinds the live registry at startup; the compiled scan must
        # rebuild with it rather than keep answering on the import-time set.
        try:
            redact.set_needles({"totallynewhoster"})
            self.assertIsNone(
                redact.public_image_value("https://catimages.org/totallynewhoster/x.jpg"))
            self.assertEqual(  # the import-time token is no longer loaded
                redact.public_image_value("https://catimages.org/vegamovies/x.jpg"),
                "https://catimages.org/vegamovies/x.jpg")
        finally:
            redact.set_needles(redact.BASE_NEEDLES)
        self.assertIsNone(
            redact.public_image_value("https://catimages.org/vegamovies/x.jpg"))


class ArtHandleStillResolvesTests(tr.FixtureMixin):
    """Widening the direct set must not break the redirector for everything else."""

    def setUp(self):
        self.make_ledger()
        redact.limiter._buckets.clear()

    def test_scraper_poster_is_still_a_resolvable_handle(self):
        # The fixture's second post stores an hdhub4u-hosted poster. Minted with the
        # service's own secret, because the redirector parses with that one.
        secret = viewer.signing_secret()
        handle = redact.public_art_value("https://img.hdhub4u.example/poster.jpg",
                                         self.second_id, secret, "", "poster")
        self.assertTrue(handle.startswith("/api/v1/art?id="), handle)
        self.assertNotIn("hdhub4u", handle)
        token = handle.split("id=")[1].split("&")[0]
        self.assertEqual(redact.parse_token(token, secret), int(self.second_id))
        self.assertEqual(redact.art_url_for(int(self.second_id), "poster", 0,
                                            str(viewer.DB_PATH)),
                         "https://img.hdhub4u.example/poster.jpg")


class SafeLocationUrlTests(unittest.TestCase):
    """`redact.safe_location_url`: a redirect target must be latin-1 safe,
    because `send_header` encodes header values as latin-1."""

    def test_ascii_url_passes_through_unchanged(self):
        url = "https://example.com/a.jpg?x=1&y=2#frag"
        self.assertEqual(redact.safe_location_url(url), url)

    def test_en_dash_and_guillemets_are_percent_encoded(self):
        url = ("https://www.rareanimes.mov/wp-content/uploads/2026/09/"
               "KONOSUBA-\u2013-An-Explosion.jpg")
        encoded = redact.safe_location_url(url)
        self.assertIn("%E2%80%93", encoded)
        self.assertNotIn("\u2013", encoded)
        encoded.encode("latin-1")
        self.assertEqual(
            redact.safe_location_url("https://example.com/\u2039x\u203a.jpg"),
            "https://example.com/%E2%80%B9x%E2%80%BA.jpg")

    def test_space_in_path_is_encoded_and_query_survives(self):
        self.assertEqual(
            redact.safe_location_url("https://example.com/a b.jpg?f=a\u2013b&g=1"),
            "https://example.com/a%20b.jpg?f=a%E2%80%93b&g=1")

    def test_already_encoded_sequences_are_not_double_encoded(self):
        url = "https://example.com/a%20b.jpg"
        self.assertEqual(redact.safe_location_url(url), url)

    def test_empty_and_unparseable_answer_none(self):
        self.assertIsNone(redact.safe_location_url(None))
        self.assertIsNone(redact.safe_location_url(""))
        self.assertIsNone(redact.safe_location_url("https://[::1"))


class ArtUnicodeRedirectTests(tr.FixtureMixin):
    """Sweep 2026-11-30: a stored art URL with a raw non-ASCII character
    (an en dash in a scraped image slug) used to raise UnicodeEncodeError
    inside send_header, so the request died with no HTTP response at all —
    live, 15 of 23 tracebacks in the API log, and 215,502 posts rows carry
    such a URL. The redirect must percent-encode the target."""

    @classmethod
    def setUpClass(cls):
        cls.public_server = viewer.make_server("127.0.0.1", 0, operator=False)
        threading.Thread(target=cls.public_server.serve_forever, daemon=True).start()
        cls.public_port = cls.public_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.public_server.shutdown()
        cls.public_server.server_close()

    def setUp(self):
        self.make_ledger()
        redact.limiter._buckets.clear()
        self.unicode_poster = (
            "https://www.rareanimes.mov/wp-content/uploads/2026/09/"
            "KONOSUBA-\u2013-An-Explosion-on-This-Wonderful-World.jpg")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE posts SET poster_url = ? WHERE id = ?",
                         (self.unicode_poster, int(self.second_id)))
            conn.commit()

    def tearDown(self):
        super().tearDown()
        redact.limiter._buckets.clear()

    def raw_get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.public_port,
                                          timeout=10)
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        conn.close()
        return response.status, headers, body

    def test_unicode_poster_redirects_with_an_encoded_location(self):
        secret = os.environ.get("RADD_STREAM_SECRET") or SECRET
        token = redact.mint_token(int(self.second_id), secret)
        status, headers, _ = self.raw_get(f"/api/v1/art?id={token}")
        self.assertEqual(status, 302)
        location = headers["location"]
        location.encode("latin-1")  # what send_header itself requires
        self.assertIn("%E2%80%93", location)
        self.assertNotIn("\u2013", location)

    def test_ascii_poster_still_redirects_unchanged(self):
        secret = os.environ.get("RADD_STREAM_SECRET") or SECRET
        token = redact.mint_token(int(self.second_id), secret)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE posts SET poster_url = ? WHERE id = ?",
                         ("https://img.hdhub4u.example/poster.jpg",
                          int(self.second_id)))
            conn.commit()
        status, headers, _ = self.raw_get(f"/api/v1/art?id={token}")
        self.assertEqual(status, 302)
        self.assertEqual(headers["location"],
                         "https://img.hdhub4u.example/poster.jpg")


class ResolveCoalescingTests(unittest.TestCase):
    """`viewer._resolve_coalesced` (Appetize FAILED 1): a Play press during
    the detail warm must JOIN the warm's live resolve instead of starting a
    second one the 8 s player watchdog abandons. The upstream resolver is
    stubbed — no network, no catalog — so these tests pin the sharing, not
    the resolving.
    """

    def _run_threads(self, calls):
        """Run each zero-arg callable in its own thread; return their
        (result, error) pairs in call order, joined."""
        outcomes = [None] * len(calls)

        def run(index, fn):
            try:
                outcomes[index] = (fn(), None)
            except Exception as exc:  # noqa: BLE001 — the error IS the outcome
                outcomes[index] = (None, exc)

        threads = [threading.Thread(target=run, args=(i, fn))
                   for i, fn in enumerate(calls)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "a resolve thread hung")
        return outcomes

    def test_two_concurrent_resolves_run_the_upstream_once(self):
        calls = []

        def slow_resolve(source_id, *, v2=False, want="either", _failover=True, background=False):
            calls.append((source_id, v2, want))
            time.sleep(0.2)
            return {"success": True, "url": "https://cdn.example/film.mp4"}

        with mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=slow_resolve):
            outcomes = self._run_threads([
                lambda: viewer._resolve_coalesced(7, want="watch"),
                lambda: viewer._resolve_coalesced(7, want="watch"),
            ])
        self.assertEqual(len(calls), 1,
                         "the second caller started its own resolve")
        self.assertEqual([outcome[1] for outcome in outcomes], [None, None])
        self.assertTrue(all(outcome[0].get("success") for outcome in outcomes))
        self.assertEqual(outcomes[0][0]["url"], outcomes[1][0]["url"])
        self.assertIsNot(outcomes[0][0], outcomes[1][0],
                         "callers share one dict object — a mutation would leak")
        self.assertEqual(viewer._RESOLVE_IN_FLIGHT, {})

    def test_different_contracts_do_not_share_a_resolve(self):
        """`v2` and `want` shape the answer, so they are part of the key: a
        download must never inherit a watch-shaped answer or vice versa."""
        calls = []

        def instant_resolve(source_id, *, v2=False, want="either", _failover=True, background=False):
            calls.append((source_id, v2, want))
            return {"success": True, "url": "https://cdn.example/film.mp4"}

        with mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=instant_resolve):
            outcomes = self._run_threads([
                lambda: viewer._resolve_coalesced(7, want="watch"),
                lambda: viewer._resolve_coalesced(7, v2=True, want="download"),
            ])
        self.assertEqual(len(calls), 2)
        self.assertEqual({tuple(call) for call in calls},
                         {(7, False, "watch"), (7, True, "download")})
        self.assertTrue(all(outcome[0].get("success") for outcome in outcomes))
        self.assertEqual(viewer._RESOLVE_IN_FLIGHT, {})

    def test_a_waiter_whose_leader_fails_resolves_on_its_own(self):
        calls = []

        def fail_once(source_id, *, v2=False, want="either", _failover=True, background=False):
            calls.append((source_id, v2, want))
            if len(calls) == 1:
                raise RuntimeError("upstream blew up")
            return {"success": True, "url": "https://cdn.example/film.mp4"}

        with mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=fail_once):
            outcomes = self._run_threads([
                lambda: viewer._resolve_coalesced(7, want="watch"),
                lambda: viewer._resolve_coalesced(7, want="watch"),
            ])
        self.assertEqual(len(calls), 2,
                         "the waiter must fall back to its own resolve")
        errors = [outcome[1] for outcome in outcomes if outcome[1] is not None]
        successes = [outcome[0] for outcome in outcomes if outcome[0] is not None]
        self.assertEqual(len(errors), 1, "the leader's raise must propagate")
        self.assertIsInstance(errors[0], RuntimeError)
        self.assertEqual(len(successes), 1)
        self.assertTrue(successes[0].get("success"))
        self.assertEqual(viewer._RESOLVE_IN_FLIGHT, {})

    def test_a_timed_out_waiter_resolves_on_its_own(self):
        """A leader stuck past the wait bound must never wedge a request:
        the waiter falls back to the old behaviour — its own resolve."""
        calls = []

        def slow_resolve(source_id, *, v2=False, want="either", _failover=True, background=False):
            calls.append((source_id, v2, want))
            time.sleep(0.5)
            return {"success": True, "url": "https://cdn.example/film.mp4"}

        with mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=slow_resolve), \
                mock.patch.object(viewer, "_RESOLVE_WAIT_SECONDS", 0.05):
            outcomes = self._run_threads([
                lambda: viewer._resolve_coalesced(7, want="watch"),
                lambda: viewer._resolve_coalesced(7, want="watch"),
            ])
        self.assertEqual(len(calls), 2,
                         "the timed-out waiter must resolve on its own")
        self.assertTrue(all(outcome[0].get("success") for outcome in outcomes))
        self.assertEqual(viewer._RESOLVE_IN_FLIGHT, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
