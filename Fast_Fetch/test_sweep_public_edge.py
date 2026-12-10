#!/usr/bin/env python3
"""Registered suite for the public-edge sweep's recipe-entry exception.

Offline — no socket is opened, no catalog is read. The sweep predicate
(``sweep_public_edge.Sweep.assert_clean``) is exercised directly on a
/play-shaped body whose recipes are built by the real transcriber
(``recipe_engine``) from real entry URLs.

    python3 -S Fast_Fetch/test_sweep_public_edge.py

The exception under test (``sweep_public_edge._without_recipe_entries``):
a hybrid recipe intentionally names its host — the ``host`` label and
the entry URLs in its steps — because the app must fetch those hosts
from the user's IP to mint the file at play time. The sweep must not
flag that; it must still flag every other upstream host, brand needle
and provenance key. The three real entry URLs below were read from the
live ledger (read-only, 2026-12-10); the animetoonhindi URL is the
repo's own transcriber fixture (``test_recipe_engine.py``) because the
live ledger holds no animetoonhindi rows yet.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import redact  # noqa: E402
import recipe_engine  # noqa: E402
from sweep_public_edge import (  # noqa: E402
    Sweep, _pick_play_sample, _without_recipe_entries)

#: Real entry URLs (live ledger, read-only, 2026-12-10).
#: pixeldrain + hubcloud rows are banked under their own service names;
#: vidmoly rows are banked under service ``embed`` — the live server
#: therefore emits no vidmoly recipe until that label is fixed (a
#: recipe-engine gap, not this lane), so the vidmoly row below is passed
#: with the service label ``transcribe()`` dispatches on, to prove the
#: SHAPE is excepted whenever the server does emit it.
PIXELDRAIN_URL = "https://pixeldrain.com/api/file/Yhz6RNqh"
VIDMOLY_URL = "https://vidmoly.org/embed-whss9knqr8tv.html"
HUBCLOUD_URL = "https://hubcloud.mov/drive/hr31brhmrhchzrp"
ANIMETOONHINDI_URL = "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb"

#: Needle vocabulary as ``Sweep.harvest`` + ``compile_patterns`` would
#: build it from a ledger holding these hosts (sites + host names).
SITES = ["multimovies", "moviesdrive", "animetoonhindi", "desicinemas"]
NEEDLES = {
    "pixeldrain", "pixeldrain.com", "vidmoly", "vidmoly.org",
    "hubcloud", "hubcloud.mov", "gamerxyt", "gamerxyt.com",
    "googleusercontent", "video-downloads.googleusercontent.com",
    "animetoonhindi", "animetoonhindi.com", "r2.cloudflarestorage.com",
    "multimovies", "moviesdrive", "desicinemas",
}


def _recipes(rows):
    """The transcribable shapes, built by the real transcriber.

    ``/play`` carries at most ``MAX_RECIPES_PER_RESPONSE`` (3) recipes,
    so the four shapes are proven in two bundles below.
    """
    now = int(time.time())
    built = recipe_engine.recipes_for_play(
        [{**row, "proven_at": now - 60} for row in rows], "1080p", now=now)
    assert built, f"expected recipes, got none from {rows}"
    return built


#: Bundle A: the three shapes the server emits first. Bundle B: the
#: fourth shape (animetoonhindi), which only fits in a bundle of its own
#: once the 3-recipe cap is counted.
ROWS_A = [
    {"service": "pixeldrain", "final_url": PIXELDRAIN_URL},
    {"service": "vidmoly", "final_url": VIDMOLY_URL},
    {"service": "hubcloud", "final_url": HUBCLOUD_URL},
]
ROWS_B = [
    {"service": "animetoonhindi", "final_url": ANIMETOONHINDI_URL},
]


def _play_body(recipes):
    return json.dumps({
        "ok": True, "playable": True, "work_id": 9917,
        "recipes": recipes,
        "recommended_recipe_id": recipes[0]["recipe_id"] if recipes else None,
        "report_endpoint": "/api/v2/recipe/report",
        "server_time": int(time.time()),
    })


def _sweep():
    sweep = Sweep(8090, 8091)
    sweep.compile_patterns(redact, SITES, NEEDLES)
    return sweep


class RecipeExceptionTests(unittest.TestCase):
    def test_real_recipe_play_body_passes(self):
        """The exception, on real entry URLs: no failure at all.

        Load-bearing: the raw bodies DO contain the needles and hosts
        (a vacuous pass — e.g. a broken transcriber emitting no recipes
        — fails here first).
        """
        bodies = [_play_body(_recipes(ROWS_A)), _play_body(_recipes(ROWS_B))]
        for needle in ("pixeldrain.com", "hubcloud.mov",
                       "animetoonhindi", "animetoonhindi.com",
                       "vidmoly.org"):
            self.assertTrue(any(needle in body for body in bodies),
                            f"fixture lost {needle}")
        for body in bodies:
            sweep = _sweep()
            sweep.assert_clean("public /api/v2/play", body)
            self.assertEqual(sweep.failures, [])

    def test_non_recipe_upstream_url_still_flags(self):
        """A genuinely foreign URL outside ``recipes`` still flags."""
        body = json.loads(_play_body(_recipes(ROWS_A)))
        body["stream_url"] = "https://evil-upstream.example/file.mp4"
        sweep = _sweep()
        sweep.assert_clean("public /api/v2/play", json.dumps(body))
        self.assertTrue(
            any("hands out upstream host evil-upstream.example" in f
                for f in sweep.failures),
            f"foreign host not flagged: {sweep.failures}")

    def test_brand_needle_outside_recipes_still_flags(self):
        """A site name in a title outside ``recipes`` still flags."""
        body = json.loads(_play_body(_recipes(ROWS_A)))
        body["title"] = "animetoonhindi special"
        sweep = _sweep()
        sweep.assert_clean("public /api/v2/play", json.dumps(body))
        self.assertTrue(
            any("'animetoonhindi'" in f for f in sweep.failures),
            f"brand needle not flagged: {sweep.failures}")

    def test_url_key_outside_recipes_still_flags(self):
        """A ``url`` provenance key outside ``recipes`` still flags."""
        body = json.loads(_play_body(_recipes(ROWS_A)))
        body["source"] = {"url": PIXELDRAIN_URL}
        sweep = _sweep()
        sweep.assert_clean("public /api/v2/play", json.dumps(body))
        self.assertTrue(
            any("publishes keys ['url']" in f for f in sweep.failures),
            f"provenance key not flagged: {sweep.failures}")

    def test_scrub_is_narrow(self):
        """Only the deliberate publications go: host, step url/pattern,
        http(s) header values — everything else in the recipe, and
        everything outside ``recipes``, is left exactly as it was."""
        body = json.dumps({
            "title": "A quiet film",
            "recipes": [{
                "recipe_id": "r_abcdef", "recipe_version": 1, "rank": 1,
                "host": "pixeldrain", "band": "1080p", "proven_at": 123,
                "recipe_ttl_seconds": 86400, "mint_ttl_seconds": 86400,
                "max_attempts": 1, "resume_supported": True,
                "headers": {"Referer": PIXELDRAIN_URL,
                            "X-Custom": "keep-me"},
                "steps": [
                    {"step": 1, "type": "get", "url": PIXELDRAIN_URL,
                     "method": "HEAD", "expect_status": [200],
                     "out": "file_url"},
                    {"step": 2, "type": "extract", "from": "page.body",
                     "pattern": "https://video-downloads\\.example/x",
                     "out": "file_url"},
                ],
            }],
            "other": {"url": "https://example.com/keep"},
        })
        scrubbed = json.loads(_without_recipe_entries(body))
        recipe = scrubbed["recipes"][0]
        self.assertEqual(recipe["host"], "")
        self.assertEqual(recipe["headers"]["Referer"], "")
        self.assertEqual(recipe["headers"]["X-Custom"], "keep-me")
        self.assertNotIn("url", recipe["steps"][0])
        self.assertEqual(recipe["steps"][0]["type"], "get")
        self.assertEqual(recipe["steps"][0]["out"], "file_url")
        self.assertEqual(recipe["steps"][1]["pattern"], "")
        self.assertEqual(recipe["steps"][1]["from"], "page.body")
        self.assertEqual(recipe["recipe_id"], "r_abcdef")
        self.assertEqual(recipe["rank"], 1)
        # Outside ``recipes``: untouched, including its ``url`` key.
        self.assertEqual(scrubbed["other"]["url"],
                         "https://example.com/keep")
        self.assertEqual(scrubbed["title"], "A quiet film")

    def test_scrub_passthrough(self):
        """Non-JSON and non-list ``recipes`` pass through unchanged."""
        self.assertEqual(_without_recipe_entries("not json"), "not json")
        body = json.dumps({"recipes": "not-a-list",
                           "url": "https://example.com/x"})
        self.assertEqual(json.loads(_without_recipe_entries(body)),
                         json.loads(body))

    def test_http_headers_exception_unchanged(self):
        """Regression: the older ``http_headers`` exception still works,
        and the same host named anywhere else still flags."""
        body = json.dumps({
            "http_headers": {"Referer": "https://embed.vidrift.net/x"},
            "title": "ok",
        })
        sweep = _sweep()
        sweep.assert_clean("public", body)
        self.assertEqual(sweep.failures, [])
        body2 = json.dumps({"page": "https://embed.vidrift.net/x"})
        sweep2 = _sweep()
        sweep2.assert_clean("public", body2)
        self.assertTrue(
            any("hands out upstream host embed.vidrift.net" in f
                for f in sweep2.failures),
            f"host outside http_headers not flagged: {sweep2.failures}")


def _recording_post(calls, answer):
    """A ``Sweep.post`` stand-in: records each call, answers ``answer``
    — one tuple, or a list consumed in order."""
    def stub(port, path, payload):
        calls.append((port, path, payload))
        if isinstance(answer, list):
            return answer.pop(0)
        return answer
    return stub


class PlayProbeTests(unittest.TestCase):
    def test_probe_play_posts_and_scans_recipe_body(self):
        """probe_play POSTs {"work_id": …} and scans the real bundle:
        the recipes pass, so no failure."""
        body = _play_body(_recipes(ROWS_A))
        calls = []
        sweep = _sweep()
        sweep.post = _recording_post(calls, (200, {}, body))
        sweep.probe_play([9917])
        self.assertEqual(calls, [(8090, "/api/v2/play", {"work_id": 9917})])
        self.assertEqual(sweep.failures, [])
        self.assertIn("play probe: 1 works, 1 carried recipes", sweep.notes)

    def test_probe_play_flags_leaking_body(self):
        """A foreign URL outside ``recipes`` in a /play bundle flags,
        exactly as the GET scan flags it."""
        body = json.loads(_play_body(_recipes(ROWS_A)))
        body["stream_url"] = "https://evil-upstream.example/file.mp4"
        calls = []
        sweep = _sweep()
        sweep.post = _recording_post(calls, (200, {}, json.dumps(body)))
        sweep.probe_play([9917])
        self.assertTrue(
            any("hands out upstream host evil-upstream.example" in f
                for f in sweep.failures),
            f"foreign host not flagged: {sweep.failures}")

    def test_probe_play_tolerates_errors(self):
        """A 404, a 409, a non-JSON 200 and an empty-recipes 200 are
        noted and skipped — probe_play never raises, never flags."""
        calls = []
        sweep = _sweep()
        sweep.post = _recording_post(calls, [
            (404, {}, "not found"),
            (409, {}, "download only"),
            (200, {}, "not json"),
            (200, {}, json.dumps({"ok": True, "recipes": []})),
        ])
        sweep.probe_play([1, 2, 3, 4])
        self.assertEqual(len(calls), 4)
        self.assertEqual(sweep.failures, [])
        self.assertIn("play probe: 4 works, 0 carried recipes", sweep.notes)

    def test_pick_play_sample(self):
        """The picker: anchor first, then freshest ok evidence on a
        transcribable service, non-adult only; stale, untranscribable
        and adult rows never pick."""
        now = int(time.time())
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE cat_works (id INTEGER PRIMARY KEY, "
                     "work_key TEXT, title TEXT, is_18_plus INTEGER)")
        conn.execute("CREATE TABLE cat_links (id INTEGER PRIMARY KEY, "
                     "release_id INTEGER, work_id INTEGER, service TEXT, "
                     "final_url TEXT)")
        conn.execute("CREATE TABLE cat_link_evidence (id INTEGER PRIMARY KEY, "
                     "link_id INTEGER, probed_at REAL, ok INTEGER)")
        works = [
            # (id, is_18_plus, service, probed_at, ok)
            (100, 0, "pixeldrain", now - 60, 1),    # fresh: picked first
            (101, 0, "pixeldrain", now - 90000, 1),  # stale: never
            (102, 0, "gofile", now - 30, 1),         # untranscribable: never
            (103, 1, "pixeldrain", now - 30, 1),     # adult: never
            (104, 0, "hubcloud", now - 120, 1),      # fresh: picked second
            (105, 0, "pixeldrain", now - 30, 0),     # failed probe: never
        ]
        for wid, adult, service, probed_at, ok in works:
            conn.execute("INSERT INTO cat_works VALUES (?, ?, ?, ?)",
                         (wid, f"w{wid}", f"Work {wid}", adult))
            conn.execute("INSERT INTO cat_links VALUES (?, 1, ?, ?, ?)",
                         (wid, wid, service, f"https://example.com/{wid}"))
            conn.execute("INSERT INTO cat_link_evidence VALUES (?, ?, ?, ?)",
                         (wid, wid, probed_at, ok))
        self.assertEqual(_pick_play_sample(conn, now), [9917, 100, 104])
        self.assertEqual(_pick_play_sample(conn, now, limit=2), [9917, 100])
        # A connection without the tables answers anchor-only, never raises.
        broken = sqlite3.connect(":memory:")
        self.assertEqual(_pick_play_sample(broken, now), [9917])


if __name__ == "__main__":
    unittest.main()
