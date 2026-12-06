#!/usr/bin/env python3
"""Socket-level tests for `GET /api/v1/download`.

The endpoint is the download twin of `/api/v1/stream`: same signed handle, same
adult gate, same resolver — and the same rule that a public body never names the
hoster or the upstream file URL. Only a socket can prove the 302, the JSON
descriptor and the provenance split, so this file boots the real server on
loopback against a temporary catalog.

    python3 -S Fast_Fetch/test_download_endpoint.py
"""
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.resolve() / "importers"))

import accounts        # noqa: E402
import admin_panel     # noqa: E402
import engagement      # noqa: E402
import fast_fetch      # noqa: E402
import host_resolvers  # noqa: E402
import ops_db          # noqa: E402
import redact          # noqa: E402
import viewer          # noqa: E402

SITE = "somecdn.site"
DIRECT_URL = "https://media.example.test/film.mp4"
# The operator port requires the bearer <redacted> since the whole-port gate
# (viewer._operator_gate / admin_panel.gate_operator_port): loopback alone no
# longer opens it. The two operator-port tests below present it, exactly as
# the isolation suites do; the tests still prove the port takes a plain row id
# and never shortens, the credential is not the thing under test.
TOKEN = "download-endpoint-operator-token"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ingest(conn, title, *, is_18_plus, direct_url, quality="720p",
            mime_type="video/mp4"):
    # The fixture is a free-tier print on purpose: the server-side quality
    # gate (audit critical 5) 402s 1080p/2160p for a free viewer when it is
    # on, so a 1080p fixture would 402 every ordinary download test below
    # if the gate were flipped on. The gate itself is pinned by its own
    # tests at the bottom of this file.
    data = {
        "url": f"https://{SITE}/movie/{title.lower().replace(' ', '-')}/",
        "slug": title.lower().replace(" ", "-"),
        "title": f"{title} (2024)",
        "clean_title": title,
        "year": 2024,
        "content_type": "movie",
        "poster_url": "https://cdn/poster.jpg",
        "genres": '["Action"]',
        "synopsis": f"{title} synopsis",
        "is_18_plus": is_18_plus,
        "source_site": SITE,
        "industry": "Bollywood",
        "country": "India",
        "language": "Hindi",
        "canonical_key": fast_fetch.generate_canonical_key(title, 2024),
        "releases": [{
            "release_title": f"{title} {quality}", "quality": quality,
            "codec": "x264", "size": "1.5GB", "languages": '["Hindi"]',
            "season": "", "episode": "", "intermediate_url": "",
            "origin_url": "", "source_site": SITE,
            "sources": [{"source_url": direct_url, "quality": quality,
                         "status": "active"}],
        }],
    }
    fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
    conn.commit()
    row = conn.execute(
        "SELECT id FROM download_sources ORDER BY id DESC LIMIT 1").fetchone()
    conn.execute(
        "UPDATE download_sources SET final_url = ?, status = 'active', "
        "is_temporary = 0, is_resumable = 1, mime_type = ? WHERE id = ?",
        (direct_url, mime_type, row[0]))
    conn.commit()
    return row[0]


def _stage2_probe_stub(url):
    """Stage-2 probe stand-in for the offline fixture URLs.

    The resolver probes every candidate address over the network, and this
    suite is offline (the fixture URLs are fake hosts). The probe is a
    network boundary, so it is stubbed here — the same pattern
    `test_redact.py` uses — but only for the fixture hosts: any other
    address fails the probe, so a dead link still answers
    `no_playable_source` instead of being stubbed alive.
    """
    if str(url or "").startswith("https://media.example.test/"):
        # 1-16: a .zip fixture answers with the measured non-media mime
        # the real HubCloud .zip carries (application/x-zip), so the
        # stream route must refuse it while the download route still
        # serves it as a file.
        if str(url or "").endswith(".zip"):
            return {"ok": True, "kind": "file", "mime": "application/x-zip",
                    "size": None, "resumable": True, "renditions": [],
                    "failure": None}
        return {"ok": True, "kind": "file", "mime": "video/mp4",
                "size": None, "resumable": True, "renditions": [],
                "failure": None}
    return {"ok": False, "kind": None, "mime": None, "size": None,
            "resumable": False, "renditions": [],
            "failure": "probe_failed"}


class DownloadEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db_path = root / "catalog.db"
        self.state_path = root / "user_state.db"
        for patcher in (mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
                        mock.patch.object(viewer, "DB_PATH", self.db_path),
                        mock.patch.object(fast_fetch, "_stage2_probe",
                                          side_effect=_stage2_probe_stub),
                        mock.patch.dict("os.environ",
                                        {"RADD_USER_STATE_DB": str(self.state_path),
                                         "RADD_ADMIN_TOKEN": TOKEN})):
            patcher.start()
            self.addCleanup(patcher.stop)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.source_id = _ingest(self.conn, "Ordinary Film", is_18_plus=0,
                                 direct_url=DIRECT_URL)
        self.adult_id = _ingest(self.conn, "Grown Up Film", is_18_plus=1,
                                direct_url="https://media.example.test/adult.mp4")

        self.public = viewer.make_server("127.0.0.1", 0, operator=False)
        self.operator = viewer.make_server("127.0.0.1", 0, operator=True)
        for server in (self.public, self.operator):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            self.addCleanup(server.server_close)
        self.public_url = f"http://127.0.0.1:{self.public.server_address[1]}"
        self.operator_url = f"http://127.0.0.1:{self.operator.server_address[1]}"

    def token(self, source_id):
        return redact.mint_token(source_id, viewer.signing_secret())

    def fetch(self, base, path, *, follow=True, headers=None):
        opener = urllib.request.build_opener() if follow else \
            urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(base + path, headers=headers or {})
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read()

    def configure_shorteners(self, *, shrinkme="", droplink="", enabled=True):
        admin_panel._ensure_monetization(self.conn)
        self.conn.execute(
            "UPDATE app_remote_config SET shrinkme_api_token = ?, "
            "droplink_api_token = ?, feature_link_shorteners = ? WHERE id = 1",
            (shrinkme, droplink, 1 if enabled else 0))
        self.conn.commit()

    # ---- public JSON descriptor ------------------------------------------- #
    def test_json_descriptor_has_a_handle_and_no_upstream_address(self):
        token = self.token(self.source_id)
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 200, raw)
        body = json.loads(raw)
        self.assertTrue(body["success"])
        self.assertEqual(body["stream_id"], token)
        self.assertEqual(body["kind"], "download")
        self.assertEqual(body["mime_type"], "video/mp4")
        self.assertTrue(body["resumable"])
        self.assertTrue(body["filename"].endswith(".mp4"))
        self.assertIn(f"/api/v1/download?id={token}&redirect=1", body["download_url"])
        self.assertNotIn("media.example.test", raw.decode("utf-8", "replace"))
        self.assertNotIn(SITE, raw.decode("utf-8", "replace"))

    def test_json_descriptor_echoes_the_presented_handle(self):
        """A descriptor answers the handle it was asked about, not a fresh
        mint: mint_token embeds the expiry second, so a re-mint a second
        later is a different token for the same download — Backend CI
        44626688528 caught exactly that second-boundary race on a slow
        runner. Minting five seconds in the past makes the re-mint differ
        deterministically, so this test pins the echo without waiting on
        wall-clock luck."""
        token = redact.mint_token(self.source_id, viewer.signing_secret(),
                                  now=time.time() - 5)
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 200, raw)
        body = json.loads(raw)
        self.assertEqual(body["stream_id"], token)
        self.assertIn(f"/api/v1/download?id={token}&redirect=1", body["download_url"])

    def test_redirect_points_at_the_resolved_media_url(self):
        token = self.token(self.source_id)
        status, headers, _body = self.fetch(
            self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertTrue(headers["Content-Disposition"].rstrip('"').endswith(".mp4"))

    # ---- the handle and the adult gate ------------------------------------ #
    def test_a_plain_row_id_is_refused_on_the_public_port(self):
        status, _headers, _raw = self.fetch(
            self.public_url, f"/api/v1/download?id={self.source_id}&redirect=0")
        self.assertEqual(status, 400)

    def test_missing_or_forged_handle_is_refused(self):
        for token in ("", "not-a-token", str(self.source_id)):
            status, _headers, _raw = self.fetch(
                self.public_url, f"/api/v1/download?id={token}&redirect=0")
            self.assertEqual(status, 400, token)

    def test_adult_source_answers_like_an_absent_one(self):
        token = self.token(self.adult_id)
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw),
                         {"success": False, "error": "not_found"})

    def test_handle_for_a_vanished_source_is_404(self):
        token = redact.mint_token(999999, viewer.signing_secret())
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw),
                         {"success": False, "error": "not_found"})

    # ---- failures are failures -------------------------------------------- #
    def test_a_link_that_cannot_be_re_resolved_is_not_a_download(self):
        self.conn.execute(
            "UPDATE download_sources SET final_url = '', status = 'dead', "
            "source_url = '' WHERE id = ?", (self.source_id,))
        self.conn.commit()
        token = self.token(self.source_id)
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw),
                         {"success": False, "error": "no_playable_source",
                          "message": "That copy didn't play. Try another quality."})

    # ---- the operator port still sees provenance -------------------------- #
    def test_operator_port_accepts_a_plain_id_and_returns_the_resolved_url(self):
        status, _headers, raw = self.fetch(
            self.operator_url,
            f"/api/v1/download?id={self.source_id}&redirect=0",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["url"], DIRECT_URL)

    def test_operator_port_is_never_monetized_by_a_shortener(self):
        self.configure_shorteners(shrinkme="shrinkme-token")
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("operator must not be shortened")):
            status, headers, _body = self.fetch(
                self.operator_url,
                f"/api/v1/download?id={self.source_id}", follow=False,
                headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)

    # ---- free-tier shorteners --------------------------------------------- #
    def test_a_free_web_download_uses_the_configured_shortener_and_caches_it(self):
        self.configure_shorteners(shrinkme="shrinkme-token")
        token = self.token(self.source_id)
        with mock.patch.object(
                viewer, "call_shortener",
                return_value="https://short.test/once") as call:
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}&via=web", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://short.test/once")
        # A shortened target is a landing page, not the file.
        self.assertNotIn("Content-Disposition", headers)
        call.assert_called_once_with("shrinkme", "shrinkme-token", DIRECT_URL)
        # G3: shortened links are ops state — the row lives in the ops
        # file beside the catalog, not in the ledger.
        with ops_db.ops_read(ledger_path=self.db_path) as ops:
            columns = [row[1] for row in ops.execute(
                "PRAGMA table_info(cat_shortened_links)")]
            row = ops.execute(
                "SELECT shortener_name, shortened_url FROM cat_shortened_links"
                " WHERE original_url = ?", (DIRECT_URL,)).fetchone()
        self.assertEqual(columns, ["original_url", "shortener_name",
                                   "shortened_url", "created_at"])
        self.assertEqual(tuple(row), ("shrinkme", "https://short.test/once"))

        # Cache first: the second request must not spend another API call.
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("cache was not used")):
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}&via=web", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://short.test/once")

    def test_a_free_download_without_the_web_marker_stays_direct(self):
        """Web-only shortening (owner decision 2026-11-06): the app's own
        native downloads never carry `via=web`, so they stay direct however
        the operator configures the panel — the shortener is never even asked.
        """
        self.configure_shorteners(shrinkme="shrinkme-token")
        token = self.token(self.source_id)
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("in-app download must not shorten")):
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_a_bought_credit_skips_the_shortener_once_and_only_once(self):
        """Daily check-in Build 4: a free viewer who spent 100 coins on a
        direct download gets the file, not the ShrinkMe page — and the same
        token a second time is spent, so the second download is shortened
        like any other free web download."""
        self.configure_shorteners(shrinkme="shrinkme-token")
        token = self.token(self.source_id)
        secret = viewer.signing_secret()
        with closing(engagement.connect(self.state_path)) as wallet:
            accounts.ensure_schema(wallet)
            account_id = accounts.create_account(wallet, key="c" * 20)["account_id"]
            engagement.grant_coins(wallet, account_id, amount=100,
                                   reason="admin_grant", source="admin")
            credit = engagement.redeem_download_credit(
                wallet, account_id, handle=token, credit_secret=secret)
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("a bought credit must not shorten")) as call:
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={token}&via=web&credit={credit['token']}",
                follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertIn("attachment", headers["Content-Disposition"])
        call.assert_not_called()
        with sqlite3.connect(str(self.state_path)) as conn:
            used = conn.execute(
                "SELECT used_at FROM coin_download_credits WHERE id = ?",
                (redact.parse_download_credit(credit["token"], secret),)
                ).fetchone()
        self.assertIsNotNone(used[0], "the first download must spend the credit")
        # Second use of the same token: the credit is spent, so this is an
        # ordinary free web download and the shortener runs.
        with mock.patch.object(
                viewer, "call_shortener",
                return_value="https://short.test/once") as call:
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={token}&via=web&credit={credit['token']}",
                follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://short.test/once")
        call.assert_called_once()

    def test_a_credit_for_another_movie_or_a_bad_token_still_shortens(self):
        """A credit buys one movie: presenting it for a different download, or
        a token that was never minted, falls back to the ordinary shortening —
        a bad token costs a direct link, never the download itself."""
        self.configure_shorteners(shrinkme="shrinkme-token")
        token = self.token(self.source_id)
        other_id = _ingest(self.conn, "Second Film", is_18_plus=0,
                           direct_url="https://media.example.test/second.mp4")
        other = self.token(other_id)
        secret = viewer.signing_secret()
        with closing(engagement.connect(self.state_path)) as wallet:
            accounts.ensure_schema(wallet)
            account_id = accounts.create_account(wallet, key="d" * 20)["account_id"]
            engagement.grant_coins(wallet, account_id, amount=100,
                                   reason="admin_grant", source="admin")
            credit = engagement.redeem_download_credit(
                wallet, account_id, handle=token, credit_secret=secret)
        with mock.patch.object(
                viewer, "call_shortener",
                return_value="https://short.test/once") as call:
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={token}&via=web&credit=not-a-token",
                follow=False)
            self.assertEqual(status, 302)
            self.assertEqual(headers["Location"], "https://short.test/once")
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={other}&via=web&credit={credit['token']}",
                follow=False)
            self.assertEqual(status, 302)
            self.assertEqual(headers["Location"], "https://short.test/once")
        self.assertEqual(call.call_count, 2)
        # and the credit itself is still unspent, for its own movie
        with sqlite3.connect(str(self.state_path)) as conn:
            used = conn.execute(
                "SELECT used_at FROM coin_download_credits WHERE id = ?",
                (redact.parse_download_credit(credit["token"], secret),)
                ).fetchone()
        self.assertIsNone(used[0])

    def test_an_unconfigured_or_failing_shortener_falls_back_to_direct(self):
        token = self.token(self.source_id)
        status, headers, _body = self.fetch(
            self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)

        self.configure_shorteners(shrinkme="shrinkme-token")
        with mock.patch.object(viewer, "call_shortener",
                               side_effect=OSError("network down")):
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_a_saved_token_alone_does_not_enable_shortening(self):
        """The flag is the switch, not the token. Shortening is web-only
        (owner decision 2026-11-06): a saved token with the flag off hands the
        route no targets, so every download stays direct until the operator
        enables it — and even then only `?via=web` requests are shortened.
        """
        self.configure_shorteners(shrinkme="shrinkme-token", enabled=False)
        self.assertEqual(admin_panel.shortener_targets(self.conn), [],
                         "a retired detour must hand the route no targets")
        # `shortener_targets` migrates the settings schema on a second connection; leave it
        # no lock, or the handler's own `get_db()` waits on it and the request never lands.
        self.conn.commit()
        token = self.token(self.source_id)
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("the retired detour was called")):
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertIn("attachment", headers["Content-Disposition"],
                      "a direct file must still download as a file")

    def test_the_detour_runs_only_when_the_retired_flag_is_deliberately_flipped(self):
        self.configure_shorteners(shrinkme="shrinkme-token", enabled=False)
        self.assertEqual(admin_panel.shortener_targets(self.conn), [])
        self.conn.execute(
            "UPDATE app_remote_config SET feature_link_shorteners = 1 WHERE id = 1")
        self.conn.commit()
        self.assertEqual(admin_panel.shortener_targets(self.conn),
                         [("shrinkme", "shrinkme-token")])

    def test_a_live_account_vip_skips_the_shortener(self):
        self.configure_shorteners(shrinkme="shrinkme-token")
        key = accounts.new_sync_key()
        created = accounts.create_account(accounts.default_db_path(), key=key)
        with sqlite3.connect(str(self.state_path)) as state:
            state.execute("UPDATE user_accounts SET vip_until = ? WHERE id = ?",
                          (time.time() + 3600, created["account_id"]))
            state.commit()
        token = self.token(self.source_id)
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("VIP must not be shortened")):
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}", follow=False,
                headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_an_expired_account_vip_is_treated_as_free(self):
        self.configure_shorteners(shrinkme="shrinkme-token")
        key = accounts.new_sync_key()
        created = accounts.create_account(accounts.default_db_path(), key=key)
        with sqlite3.connect(str(self.state_path)) as state:
            state.execute("UPDATE user_accounts SET vip_until = ? WHERE id = ?",
                          (time.time() - 1, created["account_id"]))
            state.commit()
        token = self.token(self.source_id)
        with mock.patch.object(viewer, "call_shortener",
                               return_value="https://short.test/free") as call:
            status, headers, _body = self.fetch(
                self.public_url, f"/api/v1/download?id={token}&via=web", follow=False,
                headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://short.test/free")
        call.assert_called_once()

    def test_a_signed_vip_pass_skips_the_shortener_but_a_forged_one_does_not(self):
        self.configure_shorteners(shrinkme="shrinkme-token")
        token = self.token(self.source_id)
        pass_token = redact.mint_vip_pass(time.time() + 3600,
                                          viewer.signing_secret())
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("signed pass must not be shortened")):
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={token}&vip={pass_token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], DIRECT_URL)

        expired = redact.mint_vip_pass(time.time() - 1, viewer.signing_secret())
        # G3: shortened links are ops state — ensure the ops table and
        # clear it between forged passes there, not in the ledger.
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            viewer.ensure_shortened_links(ops)
        for forged in ("1", "true", expired, "not-a-pass"):
            with ops_db.ops_write(ledger_path=self.db_path) as ops:
                ops.execute("DELETE FROM cat_shortened_links")
            with mock.patch.object(viewer, "call_shortener",
                                   return_value="https://short.test/free") as call:
                status, headers, _body = self.fetch(
                    self.public_url,
                    f"/api/v1/download?id={token}&vip={forged}&via=web", follow=False)
            self.assertEqual(status, 302, forged)
            self.assertEqual(headers["Location"], "https://short.test/free", forged)
            call.assert_called_once()

    # ---- the server-side quality gate (audit critical 5) ----------------- #
    def test_a_premium_download_is_402_for_a_free_user(self):
        """The 720p free cap is server-side, not app-only: a free viewer
        asking for a 1080p print gets 402 `premium_quality_requires_vip`,
        never the file — and the body names no hoster and no URL.

        The gate is flipped on explicitly here: the shipped default is OFF
        (launch plan Phase 0, G-1), so this test proves the enforcement,
        not the default.
        """
        admin_panel._ensure_monetization(self.conn)
        self.conn.execute(
            "UPDATE app_remote_config SET feature_quality_gate = 1 "
            "WHERE id = 1")
        self.conn.commit()
        premium_id = _ingest(self.conn, "Premium Film", is_18_plus=0,
                             direct_url="https://media.example.test/premium.mp4",
                             quality="1080p")
        token = self.token(premium_id)
        status, _headers, raw = self.fetch(
            self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 402)
        self.assertEqual(json.loads(raw),
                         {"success": False,
                          "error": "premium_quality_requires_vip",
                          "message": "This quality needs VIP. A lower quality is included — try that instead."})
        self.assertNotIn("media.example.test", raw.decode("utf-8", "replace"))

    def test_a_premium_download_plays_for_a_signed_vip_pass(self):
        """The gate is a purchase boundary, not a denial: the same 1080p
        print with a signed VIP pass downloads as a file."""
        premium_id = _ingest(self.conn, "Premium Film", is_18_plus=0,
                             direct_url="https://media.example.test/premium.mp4",
                             quality="1080p")
        token = self.token(premium_id)
        pass_token = redact.mint_vip_pass(time.time() + 3600,
                                          viewer.signing_secret())
        with mock.patch.object(
                viewer, "call_shortener",
                side_effect=AssertionError("VIP must not be shortened")):
            status, headers, _body = self.fetch(
                self.public_url,
                f"/api/v1/download?id={token}&vip={pass_token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"],
                         "https://media.example.test/premium.mp4")
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_a_premium_download_is_exempt_on_the_operator_port(self):
        """The operator port is the healing and audit surface, loopback-only
        by design: the paywall boundary has no reason to blind the person
        who owns the ledger, so a 1080p print resolves there without VIP."""
        premium_id = _ingest(self.conn, "Premium Film", is_18_plus=0,
                             direct_url="https://media.example.test/premium.mp4",
                             quality="1080p")
        status, headers, _body = self.fetch(
            self.operator_url,
            f"/api/v1/download?id={premium_id}", follow=False,
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"],
                         "https://media.example.test/premium.mp4")

    def test_shortener_replies_are_parsed_conservatively(self):
        parse = viewer._shortened_from_body
        original = "https://media.example.test/film.mp4"
        self.assertEqual(
            parse(b'{"status":"success","shortenedUrl":"https://s.test/a"}', original),
            "https://s.test/a")
        self.assertEqual(
            parse(b'{"status":"success","shortened_url":"https://s.test/b"}', original),
            "https://s.test/b")
        self.assertEqual(parse(b"https://s.test/c\n", original), "https://s.test/c")
        self.assertIsNone(parse(b'{"status":"error","shortenedUrl":"https://s.test/d"}',
                                original))
        self.assertIsNone(parse(b'{"status":"success","shortenedUrl":"javascript:alert(1)"}',
                                original))
        self.assertIsNone(parse(json.dumps({"shortenedUrl": original}).encode(),
                                original))

    def test_shortener_rotation_advances_by_the_hour(self):
        targets = [("shrinkme", "a"), ("droplink", "b")]
        self.assertEqual(viewer.rotate_shortener_targets(targets, now=0)[0][0],
                         "shrinkme")
        self.assertEqual(viewer.rotate_shortener_targets(targets, now=3600)[0][0],
                         "droplink")
        self.assertEqual(viewer.rotate_shortener_targets(targets, now=7200)[0][0],
                         "shrinkme")

    # ---- shared plumbing -------------------------------------------------- #
    def test_download_pays_into_the_play_bucket(self):
        self.assertEqual(viewer.DashboardHandler._bucket_for(None, "/api/v1/download"),
                         "play")

    def test_filename_never_copies_the_declared_mime(self):
        self.assertEqual(viewer.download_filename("abcdefghijklmnop", "video/mp4"),
                         "radd-abcdefghijkl.mp4")
        self.assertEqual(
            viewer.download_filename("abcdefghijklmnop", "video/mp4; codecs=avc1"),
            "radd-abcdefghijkl.mp4")
        self.assertEqual(viewer.download_filename("abcdefghijklmnop",
                                                  'video/x-evil"\r\nX: y'),
                         "radd-abcdefghijkl.bin")

    # ---- client-side decrypt (mega) --------------------------------------- #
    MEGA_URL = ("https://mega.nz/file/78QnEaBK#"
                "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")

    def _mega_id(self):
        mega_id = _ingest(self.conn, "Mega Film", is_18_plus=0,
                          direct_url=self.MEGA_URL)
        self.conn.execute(
            "UPDATE download_sources SET service = 'mega', final_url = ?, "
            "is_temporary = 1, mime_type = 'video/x-matroska' WHERE id = ?",
            (self.MEGA_URL, mega_id))
        self.conn.commit()
        return mega_id

    def _verify(self, verdict):
        return mock.patch.object(host_resolvers, "verify_mega_live",
                                 return_value=verdict)

    def test_mega_download_descriptor_carries_node_and_key_not_a_url(self):
        mega_id = self._mega_id()
        token = self.token(mega_id)
        with self._verify({"ok": True, "size": 944948612,
                           "attrs": "ENCRYPTED-ATTRS"}):
            status, _headers, raw = self.fetch(
                self.public_url, f"/api/v1/download?id={token}&redirect=0")
        self.assertEqual(status, 200, raw)
        body = json.loads(raw)
        self.assertTrue(body["success"])
        self.assertEqual(body["stream_id"], token)
        self.assertEqual(body["decrypt"], "aes-ctr")
        self.assertEqual(body["decrypt_node_id"], "78QnEaBK")
        self.assertEqual(body["decrypt_key"],
                         "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        self.assertEqual(body["file_size_bytes"], 944948612)
        text = raw.decode("utf-8", "replace")
        self.assertNotIn("mega", text)
        self.assertNotIn("mega.nz", text)
        self.assertNotIn("g.api.mega.co.nz", text)
        self.assertNotIn("gfs", text)

    def test_mega_stream_descriptor_carries_node_and_key(self):
        mega_id = self._mega_id()
        token = self.token(mega_id)
        with self._verify({"ok": True, "size": 944948612,
                           "attrs": "ENCRYPTED-ATTRS"}):
            status, _headers, raw = self.fetch(
                self.public_url, f"/api/v1/stream?id={token}&redirect=0")
        self.assertEqual(status, 200, raw)
        body = json.loads(raw)
        self.assertTrue(body["success"])
        self.assertEqual(body["stream_id"], token)
        self.assertEqual(body["decrypt"], "aes-ctr")
        self.assertEqual(body["decrypt_node_id"], "78QnEaBK")
        self.assertEqual(body["decrypt_key"],
                         "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")

    def test_mega_stream_redirect_1_answers_the_descriptor_not_a_302(self):
        # There is no URL to redirect to — the ciphertext URL is useless
        # without the key, so even redirect=1 answers the descriptor.
        mega_id = self._mega_id()
        token = self.token(mega_id)
        with self._verify({"ok": True, "size": 944948612,
                           "attrs": "ENCRYPTED-ATTRS"}):
            status, headers, raw = self.fetch(
                self.public_url, f"/api/v1/stream?id={token}&redirect=1",
                follow=False)
        self.assertEqual(status, 200, raw)
        self.assertNotIn("Location", headers)
        self.assertEqual(json.loads(raw)["decrypt"], "aes-ctr")

    def test_mega_quota_and_dead_answer_no_playable_source(self):
        mega_id = self._mega_id()
        token = self.token(mega_id)
        for verdict in ({"ok": False, "reason": "quota"},
                        {"ok": False, "reason": "dead"}):
            with self._verify(verdict):
                status, _headers, raw = self.fetch(
                    self.public_url, f"/api/v1/stream?id={token}&redirect=0")
            self.assertEqual(status, 404, verdict)
            self.assertEqual(json.loads(raw)["error"], "no_playable_source")

    # ---- 1-16: a known non-media target is never a stream ------------ #
    def test_stream_refuses_to_302_a_zip_archive(self):
        """The stream route must not 302 the player at a file it can never
        play. The fixture is the real case: a HubCloud drive holding a
        .zip archive (the .mkv is inside it) — the resolver answers
        success with the measured mime application/x-zip, the bank
        refuses it as non-media, and the old serve decision read only
        success+url, so the player was 302'd at the archive and stalled
        ~50 s. The fix turns that answer into a failure here, so the
        route answers 404 no_playable_source and the client's failover
        ladder moves to the next source. The download route is
        unaffected: a .zip is a real file to download."""
        zip_url = "https://media.example.test/film.zip"
        zip_id = _ingest(self.conn, "Zip Film", is_18_plus=0,
                         direct_url=zip_url, mime_type="application/x-zip")
        token = self.token(zip_id)
        status, headers, raw = self.fetch(
            self.public_url, f"/api/v1/stream?id={token}&redirect=1",
            follow=False)
        self.assertEqual(status, 404, raw)
        self.assertEqual(json.loads(raw),
                         {"success": False, "error": "no_playable_source",
                          "message": "That copy didn't play. Try another quality."})
        self.assertNotIn("Location", headers)

        # Stream-only: the same link still downloads as a file.
        status, headers, _body = self.fetch(
            self.public_url, f"/api/v1/download?id={token}", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], zip_url)
        self.assertIn("attachment", headers["Content-Disposition"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
