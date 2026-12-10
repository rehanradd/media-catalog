"""Hybrid recipe engine — server half (wire spec v1).

Pure-stdlib tests for ``recipe_engine``: schema validation, the
deterministic recipe id, transcription of the two v1 hosts, the
server-side step executor (fake opener — no socket is opened),
selection/stale-skip, the §3 report validation, and the distinct-device
demotion contract on an in-memory ops journal.
"""

import json
import re
import sqlite3
import sys
import time
import unittest
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import recipe_engine as engine


def bridge_recipe(**overrides):
    """The spec §1 example: bridge GET → Location extract → HEAD probe."""
    recipe = {
        "recipe_id": "r_8f2c1a",
        "recipe_version": 1,
        "rank": 1,
        "host": "hubcloud",
        "band": "1080p",
        "proven_at": 1796851200,
        "recipe_ttl_seconds": 86400,
        "mint_ttl_seconds": 3600,
        "max_attempts": 1,
        "resume_supported": True,
        "headers": {"Referer": "https://hubcloud.example/"},
        "steps": [
            {"step": 1, "type": "get",
             "url": "https://hubcloud.example/d/abc123",
             "follow_redirects": False, "out": "bridge_page"},
            {"step": 2, "type": "extract",
             "from": "bridge_page.headers.Location",
             "pattern": r"^https?://[^\s]+$", "out": "file_url"},
            {"step": 3, "type": "get", "url": "${file_url}",
             "method": "HEAD", "expect_status": [200, 206],
             "out": "probe"},
        ],
    }
    recipe.update(overrides)
    return recipe


def valid_report(**overrides):
    report = {
        "device_id": "d_9a41f0c2e7b8",
        "app_version": "3381",
        "recipe_id": "r_8f2c1a",
        "release_id": 2118851,
        "band": "1080p",
        "outcome": "failed",
        "error_class": "extract_failed",
        "failed_step": 2,
        "http_status": 200,
        "elapsed_ms": 1840,
        "attempted_at": 1796851520,
        "minted_ok": False,
    }
    report.update(overrides)
    return report


class FakeResponse:
    """One canned HTTP answer for the fake opener."""

    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """A urllib opener that answers from a {(method, url): answer} map.

    An answer is a ``FakeResponse``, an exception instance to raise, or
    a ``(status, headers, body)`` tuple. Unknown URLs 404.
    """

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def open(self, req, timeout=None):
        method = req.get_method()
        url = req.full_url
        self.calls.append((method, url))
        answer = self.answers.get((method, url))
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        if isinstance(answer, tuple):
            status, headers, body = answer
            return FakeResponse(status, headers, body)
        return answer


class ValidateRecipeTests(unittest.TestCase):

    def test_spec_example_is_valid(self):
        self.assertEqual(engine.validate_recipe(bridge_recipe()), [])

    def test_pixeldrain_direct_recipe_is_valid(self):
        body = engine.transcribe("pixeldrain",
                                 "https://pixeldrain.com/u/AbC123")
        recipe = {
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "recipe_version": 1, "rank": 1, "host": body["host"],
            "band": "1080p", "proven_at": 1796851200,
            "recipe_ttl_seconds": 86400,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"], "steps": body["steps"],
        }
        self.assertEqual(engine.validate_recipe(recipe), [])

    def test_vidmoly_recipe_is_valid(self):
        body = engine.transcribe(
            "vidmoly", "https://vidmoly.example/embed-abc123.html")
        recipe = {
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "recipe_version": 1, "rank": 1, "host": body["host"],
            "band": "1080p", "proven_at": 1796851200,
            "recipe_ttl_seconds": 86400,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"], "steps": body["steps"],
        }
        self.assertEqual(engine.validate_recipe(recipe), [])

    def test_embed_label_vidmoly_url_recipe_is_valid(self):
        # Banked rows whose importer stored the generic "embed" label
        # instead of the host still transcribe: the URL is the evidence.
        body = engine.transcribe(
            "embed", "https://vidmoly.example/embed-abc123.html")
        self.assertIsNotNone(body)
        self.assertEqual(body["host"], "vidmoly")
        recipe = {
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "recipe_version": 1, "rank": 1, "host": body["host"],
            "band": "1080p", "proven_at": 1796851200,
            "recipe_ttl_seconds": 86400,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"], "steps": body["steps"],
        }
        self.assertEqual(engine.validate_recipe(recipe), [])

    def test_hubcloud_drive_recipe_is_valid(self):
        body = engine.transcribe(
            "hubcloud", "https://hubcloud.mov/drive/rn_37lnqqexentk")
        recipe = {
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "recipe_version": 1, "rank": 1, "host": body["host"],
            "band": "1080p", "proven_at": 1796851200,
            "recipe_ttl_seconds": 86400,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"], "steps": body["steps"],
        }
        self.assertEqual(engine.validate_recipe(recipe), [])

    def test_animetoonhindi_recipe_is_valid(self):
        body = engine.transcribe(
            "animetoonhindi",
            "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb")
        recipe = {
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "recipe_version": 1, "rank": 1, "host": body["host"],
            "band": "1080p", "proven_at": 1796851200,
            "recipe_ttl_seconds": 86400,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"], "steps": body["steps"],
        }
        self.assertEqual(engine.validate_recipe(recipe), [])

    def test_seven_steps_rejected(self):
        steps = [{"step": i + 1, "type": "delay", "ms": 100, "out": f"d{i}"}
                 for i in range(7)]
        recipe = bridge_recipe(steps=steps)
        self.assertIn("steps must be a list of 1..6",
                      engine.validate_recipe(recipe))

    def test_two_delays_rejected(self):
        steps = [
            {"step": 1, "type": "delay", "ms": 100, "out": "w1"},
            {"step": 2, "type": "delay", "ms": 100, "out": "w2"},
            {"step": 3, "type": "get", "url": "https://a.example/x",
             "out": "file_url", "expect_status": [200]},
        ]
        self.assertTrue(any("delay" in e for e in
                            engine.validate_recipe(bridge_recipe(steps=steps))))

    def test_delay_over_ten_seconds_rejected(self):
        steps = [
            {"step": 1, "type": "delay", "ms": 11000, "out": "w"},
            {"step": 2, "type": "get", "url": "https://a.example/x",
             "out": "file_url", "expect_status": [200]},
        ]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("10000" in e for e in errors))

    def test_max_attempts_three_rejected(self):
        self.assertTrue(engine.validate_recipe(bridge_recipe(max_attempts=3)))

    def test_cookie_and_authorization_headers_forbidden(self):
        for name in ("Cookie", "Authorization", "X-Api-Key"):
            recipe = bridge_recipe(headers={name: "secret"})
            self.assertTrue(
                any("forbidden" in e for e in engine.validate_recipe(recipe)),
                name)

    def test_bad_recipe_id_version_band_rejected(self):
        self.assertTrue(engine.validate_recipe(bridge_recipe(recipe_id="x")))
        self.assertTrue(engine.validate_recipe(
            bridge_recipe(recipe_id="r_zzzzzz")))
        self.assertTrue(engine.validate_recipe(bridge_recipe(recipe_version=2)))
        self.assertTrue(engine.validate_recipe(bridge_recipe(band="4k")))

    def test_unknown_step_type_rejected(self):
        steps = [{"step": 1, "type": "eval", "out": "file_url"}]
        self.assertTrue(engine.validate_recipe(bridge_recipe(steps=steps)))

    def test_extract_from_unbound_variable_rejected(self):
        steps = [{"step": 1, "type": "extract", "from": "ghost.body",
                  "pattern": "x", "out": "file_url"}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("not bound" in e for e in errors))

    def test_no_file_url_binding_rejected(self):
        steps = [{"step": 1, "type": "get", "url": "https://a.example/x",
                  "out": "page"}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertIn("no step binds file_url", errors)

    def test_literal_media_url_rejected(self):
        steps = [{"step": 1, "type": "get",
                  "url": "https://cdn.example/f/movie.mp4",
                  "out": "file_url", "expect_status": [200]}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("embeds a file URL" in e for e in errors))

    def test_bad_regex_rejected(self):
        steps = [{"step": 1, "type": "get", "url": "https://a.example/x",
                  "out": "page"},
                 {"step": 2, "type": "extract", "from": "page.body",
                  "pattern": "([", "out": "file_url"}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("does not compile" in e for e in errors))

    def test_get_binding_file_url_needs_expect_status(self):
        steps = [{"step": 1, "type": "get", "url": "https://a.example/x",
                  "out": "file_url"}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("expect_status" in e for e in errors))

    def test_post_cannot_bind_file_url(self):
        steps = [{"step": 1, "type": "post", "url": "https://a.example/unlock",
                  "fields": {"k": "v"}, "out": "file_url"}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("post step cannot bind" in e for e in errors))

    def test_unbound_variable_in_url_rejected(self):
        steps = [{"step": 1, "type": "get", "url": "${ghost}/x",
                  "out": "file_url", "expect_status": [200]}]
        errors = engine.validate_recipe(bridge_recipe(steps=steps))
        self.assertTrue(any("unbound variable" in e for e in errors))


class RecipeIdTests(unittest.TestCase):

    def test_id_is_stable_and_changes_with_steps(self):
        steps = bridge_recipe()["steps"]
        first = engine.recipe_id_for(steps)
        self.assertEqual(first, engine.recipe_id_for(steps))
        changed = [dict(step) for step in steps]
        changed[0] = dict(changed[0], url="https://hubcloud.example/d/zzz")
        self.assertNotEqual(first, engine.recipe_id_for(changed))
        self.assertRegex(first, r"^r_[0-9a-f]{6}$")


class TranscribeTests(unittest.TestCase):

    def test_pixeldrain_u_and_api_forms_agree(self):
        for url in ("https://pixeldrain.com/u/AbC123",
                    "https://pixeldrain.com/api/file/AbC123",
                    "https://pixeldrain.dev/u/AbC123"):
            body = engine.transcribe("pixeldrain", url)
            self.assertIsNotNone(body, url)
            self.assertEqual(
                body["steps"][0]["url"],
                "https://pixeldrain.com/api/file/AbC123?download")
            self.assertEqual(body["steps"][0]["out"], "file_url")

    def test_pixeldrain_matches_the_repo_unwrapper(self):
        import fast_fetch
        for url in ("https://pixeldrain.com/u/AbC123",
                    "https://pixeldrain.dev/d/xY_9"):
            direct, _fid, _ = fast_fetch.unwrap_pixeldrain(url)
            body = engine.transcribe("pixeldrain", url)
            self.assertEqual(body["steps"][0]["url"], direct)

    def test_vidmoly_extracts_the_jwplayer_manifest(self):
        body = engine.transcribe(
            "vidmoly", "https://vidmoly.example/embed-abc123.html")
        self.assertEqual(len(body["steps"]), 3)
        self.assertEqual(body["steps"][1]["type"], "extract")
        self.assertIn(".m3u8", body["steps"][1]["pattern"])
        self.assertEqual(body["headers"],
                         {"Referer": "https://vidmoly.example/embed-abc123.html"})

    def test_hubcloud_drive_chain(self):
        body = engine.transcribe(
            "hubcloud", "https://hubcloud.mov/drive/rn_37lnqqexentk")
        self.assertIsNotNone(body)
        self.assertEqual(len(body["steps"]), 5)
        self.assertEqual(
            [s["type"] for s in body["steps"]],
            ["get", "extract", "get", "extract", "get"])
        self.assertEqual(body["steps"][0]["url"],
                         "https://hubcloud.mov/drive/rn_37lnqqexentk")
        self.assertIn("gamerxyt", body["steps"][1]["pattern"])
        self.assertEqual(body["steps"][2]["url"], "${gamerxyt}")
        self.assertIn("r2\\.cloudflarestorage\\.com",
                      body["steps"][3]["pattern"])
        self.assertEqual(body["steps"][4]["url"], "${file_url}")
        self.assertEqual(body["steps"][4]["expect_status"], [200, 206])
        self.assertTrue(body["resume_supported"])
        self.assertEqual(body["mint_ttl_seconds"], 14400)

    def test_hubcloud_drive_accepts_search_recover(self):
        body = engine.transcribe(
            "hubcloud",
            "https://hubcloud.ist/drive/search-recover.php?q=abc123")
        self.assertIsNotNone(body)
        self.assertEqual(
            body["steps"][0]["url"],
            "https://hubcloud.ist/drive/search-recover.php?q=abc123")

    def test_hubcloud_drive_rejects_non_drive_urls(self):
        for url in ("https://hubcloud.ist/d/abc",
                    "https://hubcloud.ist/drive/",
                    "https://pixel.hubcloud.pw/?id=deadbeef",
                    "https://hubcloud.ist/",
                    "https://gamerxyt.com/hubcloud.php?host=hubcloud&id=x"):
            self.assertIsNone(engine.transcribe("hubcloud", url), url)

    def test_moviesdrive_service_routes_drive_urls_only(self):
        drive = "https://hubcloud.mov/drive/rn_37lnqqexentk"
        self.assertIsNotNone(engine.transcribe("moviesdrive", drive))
        # The post -> archive -> drive chain is 9 steps against the v1
        # limit of 6: a post or archive URL is skipped, never faked —
        # the importer banks the drive anchor, so /play sees the drive.
        self.assertIsNone(engine.transcribe(
            "moviesdrive", "https://new6.moviesdrive.cyou/anbil-avan-2026"))
        self.assertIsNone(engine.transcribe(
            "moviesdrive", "https://mdrive.lol/archive/26148/"))

    def test_animetoonhindi_switch_episode_shape(self):
        body = engine.transcribe(
            "animetoonhindi",
            "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb")
        self.assertIsNotNone(body)
        self.assertEqual(len(body["steps"]), 5)
        self.assertEqual(
            [s["type"] for s in body["steps"]],
            ["get", "extract", "get", "extract", "get"])
        self.assertIn("csrf-token", body["steps"][1]["pattern"])
        switch_url = body["steps"][2]["url"]
        self.assertIn("action=switch_episode", switch_url)
        self.assertIn("fid=a2b2b892iabhabb", switch_url)
        self.assertIn("token=${csrf}", switch_url)
        self.assertIn("video-downloads\\.googleusercontent\\.com",
                      body["steps"][3]["pattern"])
        self.assertEqual(body["steps"][4]["expect_status"], [200, 206])
        self.assertFalse(body["resume_supported"])
        self.assertEqual(body["mint_ttl_seconds"], 3600)
        self.assertEqual(
            body["headers"],
            {"Referer":
             "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb"})

    def test_animetoonhindi_accepts_zipper_entry(self):
        body = engine.transcribe(
            "animetoonhindi",
            "https://animetoonhindi.com/zipper/?url=bg8lslsaa3grsgg")
        self.assertIsNotNone(body)
        self.assertEqual(
            body["steps"][0]["url"],
            "https://animetoonhindi.com/streambeta/?url=bg8lslsaa3grsgg")

    def test_animetoonhindi_rejects_non_episode_urls(self):
        for url in ("https://animetoonhindi.com/",
                    "https://animetoonhindi.com/streambeta/",
                    "https://animetoonhindi.com/streambeta/?url=",
                    "https://rareanimes.foo/wistoria-wand-and-sword-s01",
                    "https://animetoonhindi.com/streambeta/?x=1"):
            self.assertIsNone(engine.transcribe("animetoonhindi", url), url)

    def test_animetoonhindi_csrf_pattern_matches_the_real_page_shape(self):
        snippet = ('<meta name="csrf-token" content="FAKECSRF123">'
                   '<script>var x={"csrfToken":"FAKECSRF123"}</script>')
        match = re.search(engine._ATH_CSRF_RE, snippet)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "FAKECSRF123")

    def test_untranscribable_hosts_return_none(self):
        self.assertIsNone(engine.transcribe(
            "hubcloud", "https://hubcloud.ist/d/abc"))
        self.assertIsNone(engine.transcribe(
            "streamtape", "https://streamtape.com/e/abc"))
        self.assertIsNone(engine.transcribe(
            "xcloud", "https://xcloud1.space/stream_abc"))
        self.assertIsNone(engine.transcribe(
            "unknownhost", "https://example.com/x"))

    def test_embed_label_falls_back_to_url_host_only(self):
        # The URL-host fallback fires only for a vidmoly URL: a
        # non-vidmoly "embed" link returns None exactly as before.
        body = engine.transcribe(
            "embed", "https://vidmoly.example/embed-abc123.html")
        self.assertIsNotNone(body)
        self.assertEqual(body["host"], "vidmoly")
        for url in ("https://example.com/embed-abc123.html",
                    "https://streamtape.com/e/abc",
                    "https://vidhide.example/e/abc"):
            self.assertIsNone(engine.transcribe("embed", url), url)


class VerifyRecipeTests(unittest.TestCase):

    def test_pixeldrain_head_probe_mints(self):
        recipe = bridge_recipe()
        body = engine.transcribe("pixeldrain",
                                 "https://pixeldrain.com/u/AbC123")
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "pixeldrain", "steps": body["steps"],
            "mint_ttl_seconds": 86400,
        })
        opener = FakeOpener({
            ("HEAD", "https://pixeldrain.com/api/file/AbC123?download"):
                FakeResponse(206, {"content-type": "video/mp4"}),
        })
        ok, file_url, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertTrue(ok, (error, step))
        self.assertEqual(
            file_url, "https://pixeldrain.com/api/file/AbC123?download")

    def test_vidmoly_page_extract_then_probe_mints(self):
        body = engine.transcribe(
            "vidmoly", "https://vidmoly.example/embed-abc123.html")
        recipe = bridge_recipe()
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "vidmoly", "steps": body["steps"],
            "mint_ttl_seconds": 43200, "resume_supported": False,
            "headers": body["headers"],
        })
        page = (b"<script>sources: [{ file: "
                b"'https://cdn.vidmoly.example/hls2/x/master.m3u8?token=1' }]</script>")
        opener = FakeOpener({
            ("GET", "https://vidmoly.example/embed-abc123.html"):
                FakeResponse(200, {}, page),
            ("HEAD", "https://cdn.vidmoly.example/hls2/x/master.m3u8?token=1"):
                FakeResponse(200, {"content-type": "application/x-mpegurl"}),
        })
        ok, file_url, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertTrue(ok, (error, step))
        self.assertEqual(
            file_url, "https://cdn.vidmoly.example/hls2/x/master.m3u8?token=1")

    def test_hubcloud_drive_chain_mints(self):
        # Canned pages shaped on the real ones (fixtures in
        # test_hubcloud_oneround.py): drive page links gamerxyt, the
        # gamerxyt page's first FSL R2 button href is the file.
        drive = "https://hubcloud.mov/drive/rn_37lnqqexentk"
        gx = ("https://gamerxyt.com/hubcloud.php?host=hubcloud"
              "&id=rn_37lnqqexentk&token=FAKETOKEN")
        r2 = ("https://0123456789abcdef0123456789abcdef"
              ".r2.cloudflarestorage.com/hub/key"
              "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=0000")
        body = engine.transcribe("hubcloud", drive)
        recipe = bridge_recipe()
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "hubcloud", "steps": body["steps"],
            "mint_ttl_seconds": 14400, "headers": body["headers"],
        })
        opener = FakeOpener({
            ("GET", drive): FakeResponse(
                200, {},
                ('<a id="download" href="' + gx + '">Download</a>').encode()),
            ("GET", gx): FakeResponse(
                200, {},
                ('<a href="' + r2 + '" id="s3">Download [FSLv2 Server]</a>'
                 ).encode()),
            ("GET", r2): FakeResponse(206, {"content-type": "video/mp4"}),
        })
        ok, file_url, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertTrue(ok, (error, step))
        self.assertEqual(file_url, r2)

    def test_hubcloud_drive_empty_gamerxyt_is_extract_failed(self):
        # The stale-token shape: gamerxyt renders the expiry alert
        # instead of buttons, so the R2 extract finds nothing.
        drive = "https://hubcloud.mov/drive/rn_37lnqqexentk"
        gx = ("https://gamerxyt.com/hubcloud.php?host=hubcloud"
              "&id=rn_37lnqqexentk&token=STALE")
        body = engine.transcribe("hubcloud", drive)
        recipe = bridge_recipe()
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "hubcloud", "steps": body["steps"],
            "mint_ttl_seconds": 14400, "headers": body["headers"],
        })
        opener = FakeOpener({
            ("GET", drive): FakeResponse(
                200, {},
                ('<a id="download" href="' + gx + '">Download</a>').encode()),
            ("GET", gx): FakeResponse(
                200, {}, b"<h2>Token Expired!</h2>"),
        })
        ok, _url, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertEqual((ok, error, step), (False, "extract_failed", 4))

    def test_animetoonhindi_switch_episode_mints(self):
        # Canned pages shaped on the real ones (verified live
        # 2026-12-10): the episode page's meta csrf-token mints the
        # file through switch_episode; the probe is a GET because
        # googleusercontent answers HEAD with 400.
        episode = "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb"
        switch = ("https://animetoonhindi.com/streambeta/"
                  "?action=switch_episode&prefetch=1"
                  "&fid=a2b2b892iabhabb&token=FAKECSRF123")
        file_url = ("https://video-downloads.googleusercontent.com/"
                    "FAKEFILETOKEN")
        body = engine.transcribe("animetoonhindi", episode)
        recipe = bridge_recipe()
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "animetoonhindi", "steps": body["steps"],
            "mint_ttl_seconds": 3600, "resume_supported": False,
            "headers": body["headers"],
        })
        page = b'<meta name="csrf-token" content="FAKECSRF123">'
        switch_body = json.dumps({
            "success": True, "file_size": "185.66 MB",
            "player_sources": [{"name": "WatchNow V1", "type": "vault",
                                "url": file_url}],
            "servers": [{"name": "Vault V1", "type": "dl_1",
                         "url": "https://animetoonhindi.com/zipper/?url=x"}],
        }).encode()
        opener = FakeOpener({
            ("GET", episode): FakeResponse(200, {}, page),
            ("GET", switch): FakeResponse(200, {}, switch_body),
            ("GET", file_url): FakeResponse(200, {"content-type": "video/mkv"}),
        })
        ok, minted, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertTrue(ok, (error, step))
        self.assertEqual(minted, file_url)

    def test_animetoonhindi_bad_token_is_extract_failed(self):
        episode = "https://animetoonhindi.com/streambeta/?url=a2b2b892iabhabb"
        switch = ("https://animetoonhindi.com/streambeta/"
                  "?action=switch_episode&prefetch=1"
                  "&fid=a2b2b892iabhabb&token=FAKECSRF123")
        body = engine.transcribe("animetoonhindi", episode)
        recipe = bridge_recipe()
        recipe.update({
            "recipe_id": engine.recipe_id_for(body["steps"]),
            "host": "animetoonhindi", "steps": body["steps"],
            "mint_ttl_seconds": 3600, "resume_supported": False,
            "headers": body["headers"],
        })
        opener = FakeOpener({
            ("GET", episode): FakeResponse(
                200, {}, b'<meta name="csrf-token" content="FAKECSRF123">'),
            ("GET", switch): FakeResponse(
                200, {}, json.dumps({"success": False}).encode()),
        })
        ok, _url, error, step = engine.verify_recipe(recipe, opener=opener)
        self.assertEqual((ok, error, step), (False, "extract_failed", 4))

    def test_bridge_location_extract_then_probe_mints(self):
        opener = FakeOpener({
            ("GET", "https://hubcloud.example/d/abc123"):
                FakeResponse(302, {"location": "https://cdn.example/f.mkv"}),
            ("HEAD", "https://cdn.example/f.mkv"):
                FakeResponse(206, {}),
        })
        ok, file_url, error, step = engine.verify_recipe(
            bridge_recipe(), opener=opener)
        self.assertTrue(ok, (error, step))
        self.assertEqual(file_url, "https://cdn.example/f.mkv")

    def test_extract_miss_is_extract_failed_at_that_step(self):
        opener = FakeOpener({
            ("GET", "https://hubcloud.example/d/abc123"):
                FakeResponse(200, {}, b"<html>no location here</html>"),
        })
        ok, _url, error, step = engine.verify_recipe(
            bridge_recipe(), opener=opener)
        self.assertEqual((ok, error, step), (False, "extract_failed", 2))

    def test_failed_probe_is_http_status_at_that_step(self):
        opener = FakeOpener({
            ("GET", "https://hubcloud.example/d/abc123"):
                FakeResponse(302, {"location": "https://cdn.example/f.mkv"}),
            ("HEAD", "https://cdn.example/f.mkv"):
                FakeResponse(404, {}),
        })
        ok, _url, error, step = engine.verify_recipe(
            bridge_recipe(), opener=opener)
        self.assertEqual((ok, error, step), (False, "http_status", 3))

    def test_timeout_maps_to_timeout_not_network(self):
        opener = FakeOpener({
            ("GET", "https://hubcloud.example/d/abc123"): TimeoutError(),
        })
        ok, _url, error, step = engine.verify_recipe(
            bridge_recipe(), opener=opener)
        self.assertEqual((ok, error, step), (False, "timeout", 1))

    def test_unbound_variable_is_extract_failed(self):
        recipe = bridge_recipe(steps=[
            {"step": 1, "type": "get", "url": "${missing}/x",
             "out": "file_url", "expect_status": [200]},
        ])
        ok, _url, error, step = engine.verify_recipe(
            recipe, opener=FakeOpener({}))
        self.assertEqual((ok, error, step), (False, "extract_failed", 1))


class SelectRecipesTests(unittest.TestCase):

    def _recipe(self, rank, proven_at, ttl=86400):
        recipe = bridge_recipe(rank=rank, proven_at=proven_at,
                               recipe_ttl_seconds=ttl)
        recipe["recipe_id"] = f"r_00000{rank}"
        return recipe

    def test_stale_recipes_are_dropped(self):
        now = 1796851500
        recipes = [self._recipe(1, now - 90000),
                   self._recipe(2, now - 100)]
        chosen = engine.select_recipes(recipes, "1080p", now)
        # The stale rank-1 recipe drops; the survivor is re-numbered rank 1.
        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0]["recipe_id"], "r_000002")
        self.assertEqual(chosen[0]["rank"], 1)

    def test_wrong_band_dropped_and_capped_at_three(self):
        now = 1796851500
        recipes = [self._recipe(i, now - 10) for i in range(1, 6)]
        recipes[2] = bridge_recipe(rank=3, proven_at=now - 10, band="720p")
        recipes[2]["recipe_id"] = "r_000003"
        chosen = engine.select_recipes(recipes, "1080p", now)
        self.assertEqual(len(chosen), 3)
        # Wrong-band rank 3 drops; survivors re-number to 1..3.
        self.assertEqual([r["recipe_id"] for r in chosen],
                         ["r_000001", "r_000002", "r_000004"])
        self.assertEqual([r["rank"] for r in chosen], [1, 2, 3])
        self.assertTrue(all(r["band"] == "1080p" for r in chosen))


class RecipesForPlayTests(unittest.TestCase):

    NOW = 1796851500

    def _rows(self):
        return [
            {"service": "pixeldrain",
             "final_url": "https://pixeldrain.com/u/AbC123",
             "proven_at": self.NOW - 60},
            {"service": "vidmoly",
             "final_url": "https://vidmoly.example/embed-abc123.html",
             "proven_at": self.NOW - 120},
            {"service": "hubcloud",
             "final_url": "https://hubcloud.ist/d/abc",
             "proven_at": self.NOW - 60},
            {"service": "pixeldrain",
             "final_url": "https://pixeldrain.com/u/Stale1",
             "proven_at": self.NOW - 90000},
        ]

    def test_builds_ranked_valid_recipes_only(self):
        recipes = engine.recipes_for_play(self._rows(), "1080p", now=self.NOW)
        self.assertEqual(len(recipes), 2)
        self.assertEqual([r["rank"] for r in recipes], [1, 2])
        self.assertEqual([r["host"] for r in recipes],
                         ["pixeldrain", "vidmoly"])
        for recipe in recipes:
            self.assertEqual(engine.validate_recipe(recipe), [])
            self.assertEqual(recipe["band"], "1080p")
            self.assertEqual(recipe["recipe_version"], 1)

    def test_embed_label_vidmoly_row_emits_recipe(self):
        # A banked row with service "embed" and a vidmoly URL emits a
        # vidmoly recipe — the URL-host fallback covers already-banked
        # rows with zero DB writes.
        rows = [
            {"service": "pixeldrain",
             "final_url": "https://pixeldrain.com/u/AbC123",
             "proven_at": self.NOW - 60},
            {"service": "embed",
             "final_url": "https://vidmoly.example/embed-abc123.html",
             "proven_at": self.NOW - 120},
        ]
        recipes = engine.recipes_for_play(rows, "1080p", now=self.NOW)
        self.assertEqual(len(recipes), 2)
        self.assertEqual([r["rank"] for r in recipes], [1, 2])
        self.assertEqual([r["host"] for r in recipes],
                         ["pixeldrain", "vidmoly"])
        for recipe in recipes:
            self.assertEqual(engine.validate_recipe(recipe), [])

    def test_demoted_sorts_last_retired_drops(self):
        rows = self._rows()[:2]
        ids = [engine.recipe_id_for(
            engine.transcribe(r["service"], r["final_url"])["steps"])
            for r in rows]
        health = {ids[0]: "demoted"}
        recipes = engine.recipes_for_play(rows, "1080p", now=self.NOW,
                                          health=health)
        self.assertEqual([r["host"] for r in recipes],
                         ["vidmoly", "pixeldrain"])
        health = {ids[0]: "retired"}
        recipes = engine.recipes_for_play(rows, "1080p", now=self.NOW,
                                          health=health)
        self.assertEqual([r["host"] for r in recipes], ["vidmoly"])

    def test_unproven_rows_are_skipped(self):
        rows = [{"service": "pixeldrain",
                 "final_url": "https://pixeldrain.com/u/AbC123",
                 "proven_at": None}]
        self.assertEqual(engine.recipes_for_play(rows, "1080p",
                                                 now=self.NOW), [])

    def test_new_hosts_build_ranked_valid_recipes(self):
        rows = [
            {"service": "hubcloud",
             "final_url": "https://hubcloud.mov/drive/rn_37lnqqexentk",
             "proven_at": self.NOW - 60},
            {"service": "animetoonhindi",
             "final_url": ("https://animetoonhindi.com/streambeta/"
                           "?url=a2b2b892iabhabb"),
             "proven_at": self.NOW - 120},
            # Skipped, never faked: a moviesdrive post URL (9 steps)
            # and a non-drive hubcloud landing.
            {"service": "moviesdrive",
             "final_url": "https://new6.moviesdrive.cyou/anbil-avan-2026",
             "proven_at": self.NOW - 60},
            {"service": "hubcloud",
             "final_url": "https://hubcloud.ist/d/abc",
             "proven_at": self.NOW - 60},
        ]
        recipes = engine.recipes_for_play(rows, "1080p", now=self.NOW)
        self.assertEqual(len(recipes), 2)
        self.assertEqual([r["rank"] for r in recipes], [1, 2])
        self.assertEqual([r["host"] for r in recipes],
                         ["hubcloud", "animetoonhindi"])
        for recipe in recipes:
            self.assertEqual(engine.validate_recipe(recipe), [])


class ValidateReportTests(unittest.TestCase):

    def test_spec_example_report_is_valid(self):
        self.assertEqual(engine.validate_report(valid_report()), [])

    def test_played_and_stale_outcomes_valid(self):
        for outcome in ("played", "stale"):
            self.assertEqual(
                engine.validate_report(valid_report(outcome=outcome)), [])

    def test_played_report_may_omit_failure_fields(self):
        self.assertEqual(engine.validate_report(valid_report(
            outcome="played", error_class=None, failed_step=None,
            http_status=None, minted_ok=True)), [])

    def test_failed_report_must_name_its_error(self):
        self.assertTrue(engine.validate_report(valid_report(error_class=None)))
        self.assertTrue(engine.validate_report(valid_report(failed_step=None)))
        self.assertTrue(engine.validate_report(valid_report(http_status=None)))

    def test_unknown_field_rejected(self):
        body = valid_report()
        body["url"] = "https://hubcloud.example/d/abc"
        errors = engine.validate_report(body)
        self.assertTrue(any("never URLs or headers" in e for e in errors))

    def test_bad_enum_and_shape_rejected(self):
        self.assertTrue(engine.validate_report(
            valid_report(error_class="nope")))
        self.assertTrue(engine.validate_report(valid_report(outcome="nope")))
        self.assertTrue(engine.validate_report(valid_report(device_id="")))
        self.assertTrue(engine.validate_report(valid_report(recipe_id="bad")))
        self.assertTrue(engine.validate_report(valid_report(band="4k")))
        self.assertTrue(engine.validate_report(valid_report(failed_step=-1)))
        self.assertTrue(engine.validate_report(valid_report(http_status=600)))
        self.assertTrue(engine.validate_report(valid_report(minted_ok="yes")))
        self.assertTrue(engine.validate_report(valid_report(release_id="x")))
        self.assertTrue(engine.validate_report("not a dict"))


class DemotionTests(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.now = 1796851500

    def _report(self, device, *, minted_ok=False, outcome="failed",
                recipe_id="r_8f2c1a", attempted_at=None):
        return valid_report(device_id=device, minted_ok=minted_ok,
                            outcome=outcome, recipe_id=recipe_id,
                            attempted_at=attempted_at or self.now - 100)

    def _health(self, recipe_id="r_8f2c1a"):
        return engine.recipe_health(self.conn, recipe_id, self.now)

    def test_three_distinct_devices_demotes(self):
        for device in ("d_1", "d_2", "d_3"):
            engine.record_recipe_report(self.conn, self._report(device))
        self.assertEqual(engine.demotion_for(self._health()), "demoted")

    def test_five_distinct_devices_retires(self):
        for device in ("d_1", "d_2", "d_3", "d_4", "d_5"):
            engine.record_recipe_report(self.conn, self._report(device))
        self.assertEqual(engine.demotion_for(self._health()), "retired")

    def test_one_device_five_times_never_demotes(self):
        for _ in range(5):
            engine.record_recipe_report(self.conn, self._report("d_1"))
        self.assertEqual(engine.demotion_for(self._health()), "ok")

    def test_played_reports_never_demote(self):
        for device in ("d_1", "d_2", "d_3", "d_4", "d_5"):
            engine.record_recipe_report(
                self.conn, self._report(device, outcome="played"))
        self.assertEqual(engine.demotion_for(self._health()), "ok")

    def test_file_failures_count_separately_from_bridge_failures(self):
        for device in ("d_1", "d_2"):
            engine.record_recipe_report(
                self.conn, self._report(device, minted_ok=True))
        health = self._health()
        self.assertEqual(health["bridge_failures"], 0)
        self.assertEqual(health["file_failures"], 2)
        self.assertEqual(engine.demotion_for(health), "ok")
        for device in ("d_3", "d_4", "d_5", "d_6", "d_7"):
            engine.record_recipe_report(
                self.conn, self._report(device, minted_ok=True))
        self.assertEqual(engine.demotion_for(self._health()), "retired")

    def test_reports_outside_the_window_do_not_count(self):
        for device in ("d_1", "d_2", "d_3"):
            engine.record_recipe_report(
                self.conn, self._report(device,
                                        attempted_at=self.now - 90000))
        self.assertEqual(engine.demotion_for(self._health()), "ok")

    def test_record_returns_row_id_and_persists(self):
        row_id = engine.record_recipe_report(self.conn, self._report("d_1"))
        self.assertGreater(row_id, 0)
        row = self.conn.execute(
            "SELECT recipe_id, outcome FROM client_recipe_reports"
            " WHERE id = ?", (row_id,)).fetchone()
        self.assertEqual(row, ("r_8f2c1a", "failed"))


if __name__ == "__main__":
    unittest.main()
