#!/usr/bin/env python3
"""Offline tests for `admin_panel.py` — the operator's read-only surface.

The gate is the product here, so most of these files are about what a caller
must NOT be able to do: reach it from a non-loopback peer, reach it without the
token, reach it through a path that is not `/admin`, or get a site name out of a
screen whose data is scraped. Everything runs as a plain function call — no
port is opened, no live database is touched.

    python3 -S Fast_Fetch/test_admin_panel.py
"""
import ast
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.resolve()))

import admin_panel          # noqa: E402
import accounts             # noqa: E402
import api_v2               # noqa: E402
import catalog_v2           # noqa: E402
import engagement           # noqa: E402
import fast_fetch           # noqa: E402
import link_state           # noqa: E402
import redact               # noqa: E402
import viewer               # noqa: E402

TOKEN = "operator-token-for-tests"
NEEDLE = "clicknupload"          # one of redact's own needles, not an invented word

# `viewer._ensure_schema()` repoints `redact`'s process-global needle set at the
# database it was last handed and never restores it. test_database runs first in
# the full suite and leaves its fixture hostnames there, so an admin body that
# merely contains a saved address would fail its own leak scan. This module is
# imported before any test executes, which makes the set captured here the
# deployment default the admin surface is written against.
_BASELINE_NEEDLES = redact.needles()
_BASELINE_TEXT_NEEDLES = redact.text_needles()


class Fixture(unittest.TestCase):
    """A real ledger → real `catalog_v2` projection, because a hand-drawn `cat_*`
    fixture would test the screens against columns the projector does not write."""

    def setUp(self):
        redact.set_needles(_BASELINE_NEEDLES, _BASELINE_TEXT_NEEDLES)
        self.addCleanup(redact.set_needles, _BASELINE_NEEDLES, _BASELINE_TEXT_NEEDLES)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "catalog.db"
        for patcher in (mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
                        mock.patch.object(viewer, "DB_PATH", self.db_path)):
            patcher.start()
            self.addCleanup(patcher.stop)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

    def ingest(self, *, title="Example Film", site="somecdn.site", is_18_plus=0,
               sources=({"source_url": "https://cdn.example/one.mp4",
                         "quality": "1080p", "status": "active"},)):
        data = {
            "url": f"https://{site}/movie/{title.lower().replace(' ', '-')}/",
            "slug": title.lower().replace(" ", "-"),
            "title": f"{title} ({2024})",
            "clean_title": title,
            "year": 2024,
            "content_type": "movie",
            "poster_url": "https://cdn/poster.jpg",
            "genres": '["Action"]',
            "synopsis": f"{title} synopsis",
            "is_18_plus": is_18_plus,
            "source_site": site,
            "industry": "Bollywood",
            "country": "India",
            "language": "Hindi",
            "canonical_key": fast_fetch.generate_canonical_key(title, 2024),
            "releases": [{"release_title": f"{title} 1080p", "quality": "1080p",
                          "codec": "x264", "size": "1.5GB", "languages": '["Hindi"]',
                          "season": "", "episode": "", "intermediate_url": "",
                          "origin_url": "", "source_site": site,
                          "sources": [dict(s) for s in sources]}],
        }
        fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
        self.conn.commit()
        catalog_v2.project(self.conn, rev=1, verbose=False)
        self.conn.commit()


class Gate(Fixture):
    def get(self, path="/admin", peer="127.0.0.1", header=f"Bearer {TOKEN}"):
        with mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN}):
            return admin_panel.route_get(path, {}, db_path=self.db_path,
                                         peer_address=peer, token_header=header)

    def post(self, path, peer="127.0.0.1", header=f"Bearer {TOKEN}"):
        with mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN}):
            return admin_panel.route_post(path, {}, db_path=self.db_path,
                                          peer_address=peer, token_header=header)

    # ── reachability ─────────────────────────────────────────────────────
    def test_a_remote_peer_is_refused_before_any_sql_runs(self):
        refused = self.get(peer="203.0.113.9")
        self.assertEqual(refused[0], 403)
        self.assertEqual(refused[1], admin_panel.CONTENT_PROBLEM)
        self.assertIn("loopback", refused[2].decode())

    def test_loopback_checks_run_before_the_token_check(self):
        """Order matters: a remote caller with a *correct* token must still learn
        only "loopback only", or the token becomes a remote-access password for a
        page that is supposed to be unreachable by design."""
        refused = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                        peer_address="10.0.0.5",
                                        token_header=f"Bearer {TOKEN}")
        self.assertEqual(refused[0], 403)

    def test_no_configured_token_denies_everything_including_an_empty_bearer(self):
        with mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": ""}):
            denied = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                           peer_address="127.0.0.1", token_header="")
        self.assertEqual(denied[0], 401)

    def test_a_missing_and_a_wrong_token_answer_identically(self):
        with mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN}):
            missing = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                            peer_address="127.0.0.1", token_header="")
            wrong = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                          peer_address="127.0.0.1",
                                          token_header="Bearer not-it")
        self.assertEqual(missing, wrong)

    def test_the_right_token_on_loopback_is_allowed(self):
        self.ingest()
        self.assertEqual(self.get()[0], 200)

    def test_ipv6_loopback_is_loopback(self):
        self.ingest()
        self.assertEqual(self.get(peer="::1")[0], 200)

    # ── namespace ────────────────────────────────────────────────────────
    def test_paths_outside_the_prefix_fall_through_as_none(self):
        for path in ("/api/v2/browse", "/administration", "/adminx", "/",
                     "/api/v2/account"):
            self.assertIsNone(self.get(path), path)
            self.assertIsNone(self.post(path), path)

    def test_an_unknown_screen_or_action_is_404_not_a_fallthrough(self):
        self.assertEqual(self.get("/admin/api/teleport")[0], 404)
        self.assertEqual(self.post("/admin/api/links/1/teleport")[0], 404)
        self.assertEqual(self.get("/admin/deep/nested/path")[0], 404)


class Screens(Fixture):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)

    def screen(self, name):
        answered = admin_panel.route_get(f"/admin/api/{name}", {}, db_path=self.db_path,
                                         peer_address="127.0.0.1",
                                         token_header=f"Bearer {TOKEN}")
        self.assertIsNotNone(answered)
        return answered

    def payload(self, name):
        status, _type, body = self.screen(name)
        self.assertEqual(status, 200)
        return json.loads(body.decode("utf-8"))

    # ── honest empty states ──────────────────────────────────────────────
    def test_a_ledger_with_no_projection_says_so_instead_of_crashing(self):
        for name in ("projection", "link-health", "review", "adult", "catalog"):
            data = self.payload(name)
            self.assertFalse(data["available"], name)
            self.assertIn(admin_panel.NOT_BUILT, json.dumps(data))

    def test_the_html_page_renders_empty_states_rather_than_blanks(self):
        answered = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                         peer_address="127.0.0.1",
                                         token_header=f"Bearer {TOKEN}")
        self.assertEqual(answered[0], 200)
        self.assertEqual(answered[1], "text/html; charset=utf-8")
        self.assertIn(admin_panel.NOT_BUILT, answered[2].decode())

    # ── a real projection ────────────────────────────────────────────────
    def test_projection_counts_the_work_it_was_given(self):
        self.ingest()
        data = self.payload("projection")
        self.assertTrue(data["available"])
        self.assertGreaterEqual(data["table_counts"].get("cat_works", 0), 1)

    def test_adult_proof_reports_the_flagged_work_as_projected_by_design(self):
        """Adult rows inside `cat_*` are the correct state — suppression is the
        edge's job — so the screen must count them without calling them a failure."""
        self.ingest(title="Grown Up Picture", site="adultcdn.example", is_18_plus=1)
        self.ingest(title="Normal Picture")
        data = self.payload("adult")
        self.assertTrue(data["available"])
        self.assertEqual(data["ledger_flagged_posts"], 1, data)
        self.assertEqual(data["projected_flagged_works"], 1, data)
        self.assertEqual(data["works_that_lost_their_flag"], 0, data)
        self.assertTrue(data["suppression_holds"], data)

    def test_adult_proof_fails_when_a_projected_work_lost_its_flag(self):
        """The one way display filtering can actually break: a work built from a
        flagged post that reached `cat_works` unflagged would be served to everyone.
        If the screen cannot see that, it is not proof of anything."""
        self.ingest(title="Grown Up Picture", site="adultcdn.example", is_18_plus=1)
        self.conn.execute("UPDATE cat_works SET is_18_plus = 0")
        self.conn.commit()
        data = self.payload("adult")
        self.assertEqual(data["works_that_lost_their_flag"], 1, data)
        self.assertEqual(data["exposed_rows_if_leaked"]["links"], 1, data)
        self.assertFalse(data["suppression_holds"], data)

    def test_link_health_reports_the_projected_link(self):
        self.ingest()
        data = self.payload("link-health")
        self.assertEqual(sum(data["by_state"].values()), 1, data)

    def test_link_health_reads_the_stamped_counts_not_a_live_scan(self):
        """The stamp wins: the screen must publish the stored number even
        when the live tables disagree with it."""
        self.ingest()
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('links_by_state', ?)",
            (json.dumps({"active": 5, "dead": 2}),))
        self.conn.commit()
        data = self.payload("link-health")
        self.assertEqual(data["by_state"], {"active": 5, "dead": 2})

    def test_link_health_without_a_stamp_falls_back_to_live_counts(self):
        self.ingest()
        self.conn.execute(
            "DELETE FROM cat_projection_meta WHERE key = 'links_by_state'")
        self.conn.commit()
        data = self.payload("link-health")
        self.assertEqual(sum(data["by_state"].values()), 1, data)

    def test_link_health_reports_the_stamped_coverage(self):
        self.ingest()
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('link_coverage', '0.25')")
        self.conn.commit()
        data = self.payload("link-health")
        self.assertEqual(data["coverage"], 0.25)

    def test_link_health_surfaces_the_last_sweep_stamp(self):
        self.ingest()
        stamp = {"started_at": 1700000000.0, "finished_at": 1700000600.0,
                 "sample_limit": 1000, "links_done": 1000, "alive": 700,
                 "dead": 200, "expired": 50, "blocked": 10, "no_verdict": 40,
                 "host_parked": 3, "alive_share": 0.7368, "margin_95": 0.031,
                 "merged_links": 1000, "applied_at": 1700000600.0}
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('link_sweep_last_run', ?)", (json.dumps(stamp),))
        self.conn.commit()
        data = self.payload("link-health")
        self.assertEqual(data["sweep"], stamp)
        # The stamp carries counts only — no URL, no site, no provenance.
        self.assertNotIn("url", json.dumps(data["sweep"]))

    def test_link_health_surfaces_the_latest_propagate_run(self):
        self.ingest()
        link_state.ensure_schema(self.conn)
        self.conn.execute(
            "INSERT INTO link_state_runs (run_id, scope, started_at,"
            " finished_at, rows_checked, rows_updated, by_status)"
            " VALUES ('1700000000000-serve', 'serve', 1700000000.0,"
            " 1700000600.0, 400, 12, ?)",
            (json.dumps({"active": 10, "dead": 2}),))
        self.conn.execute(
            "INSERT INTO link_state_cursor (scope, last_id, rows_checked,"
            " rows_updated, rows_probed, state, run_id, started_at,"
            " updated_at, detail) VALUES ('serve', 12345, 400, 12, 12,"
            " 'running', '1700000000000-serve', 1700000000.0, 1700000600.0, '')")
        self.conn.commit()
        data = self.payload("link-health")
        propagate = data["propagate"]
        self.assertEqual(propagate["run_id"], "1700000000000-serve")
        self.assertEqual(propagate["scope"], "serve")
        self.assertEqual(propagate["rows_checked"], 400)
        self.assertEqual(propagate["rows_updated"], 12)
        self.assertEqual(propagate["by_status"], {"active": 10, "dead": 2})
        self.assertEqual(propagate["cursor_last_id"], 12345)
        self.assertEqual(propagate["cursor_state"], "running")

    def test_link_health_renders_the_sweep_on_the_admin_page(self):
        self.ingest()
        stamp = {"started_at": 1700000000.0, "finished_at": 1700000600.0,
                 "sample_limit": 1000, "links_done": 1000, "alive": 700,
                 "dead": 200, "expired": 50, "blocked": 10, "no_verdict": 40,
                 "host_parked": 3, "alive_share": 0.7368, "margin_95": 0.031,
                 "merged_links": 1000, "applied_at": 1700000600.0}
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('link_sweep_last_run', ?)", (json.dumps(stamp),))
        self.conn.commit()
        answered = admin_panel.route_get(
            "/admin", {}, db_path=self.db_path, peer_address="127.0.0.1",
            token_header=f"Bearer {TOKEN}")
        self.assertEqual(answered[0], 200)
        body = answered[2].decode()
        self.assertIn("last sweep", body)
        self.assertIn("host_parked", body)

    # ── provenance ───────────────────────────────────────────────────────
    def test_a_screen_that_names_a_forbidden_column_is_refused_whole(self):
        """`_provenance_offenders` is checked on the serialised body, so a SELECT
        list gaining `source_site` by accident fails the screen instead of
        publishing the site."""
        self.ingest()
        with mock.patch.object(admin_panel, "screen_projection",
                               lambda conn: {"available": True, "source_site": "katmoviehd"}):
            answered = self.screen("projection")
        self.assertEqual(answered[0], 500)
        self.assertEqual(answered[2].decode(), admin_panel.LEAK_MESSAGE)

    def test_a_brand_that_reaches_a_screen_body_collapses_the_response(self):
        """A scraped value that slips past `redact.scrub_text` must never be
        partially rendered: the whole answer becomes one fixed, clean string."""
        self.ingest()
        self.conn.execute("UPDATE cat_links SET playability = ?", (NEEDLE,))
        self.conn.commit()
        answered = self.screen("link-health")
        self.assertEqual(answered[0], 500)
        self.assertNotIn(NEEDLE, answered[2].decode())

    def test_a_site_shaped_release_label_is_scrubbed_not_rendered(self):
        """The gentler half of the same rule: a title carrying a brand is cleaned
        at build time, so the operator sees the work and nobody sees the site."""
        self.ingest(title="VegaMovies Showcase Special")
        data = self.payload("catalog")
        blob = json.dumps(data).lower()
        self.assertNotIn("vegamovies", blob)

    def test_no_screen_names_a_url_or_site_column_at_all(self):
        """Read the module's SQL, not its prose. A SELECT list is where a
        provenance leak would be written first, but a docstring is *allowed* to
        name a column it forbids — so parse the literals an `execute()` could see
        and skip only the docstrings."""
        tree = ast.parse(Path(admin_panel.__file__).read_text(encoding="utf-8"))
        doc_nodes = set()
        holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        for node in ast.walk(tree):
            if isinstance(node, holders) and node.body:
                first = node.body[0]
                if (isinstance(first, ast.Expr)
                        and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    doc_nodes.add(id(first.value))
        offenders = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in doc_nodes or "SELECT" not in node.value.upper():
                continue
            for statement in ("source_site", "origin_url", "page_url", "final_url"):
                if statement in node.value:
                    offenders.append((statement, node.value.strip()[:80]))
        self.assertEqual(offenders, [], f"a SQL literal selects provenance: {offenders}")


class TheOneWrite(Fixture):
    def post(self, path):
        with mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN}):
            return admin_panel.route_post(path, {}, db_path=self.db_path,
                                          peer_address="127.0.0.1",
                                          token_header=f"Bearer {TOKEN}")

    def test_re_folding_evidence_touches_only_the_named_link(self):
        self.ingest()
        link_id = self.conn.execute("SELECT id FROM cat_links LIMIT 1").fetchone()[0]
        # The rows carry measured 404s on two separate days: since the
        # verdict-state fix a failure with no HTTP evidence earns no verdict
        # at all, so a bare row could not show the fold moved anything — the
        # point here is the re-fold, not the verdict — and since 1-10 a
        # single 404 only holds a link, so the fold needs the corroborating
        # second failure on another day to move it to dead.
        self.conn.execute(
            "INSERT INTO cat_link_evidence(link_id, probed_at, ok, latency_ms, error,"
            " http_status)"
            " VALUES(?, 1730000000, 0, 900, 'http_404', 404),"
            "        (?, 1730086400, 0, 900, 'http_404', 404)", (link_id, link_id))
        self.conn.commit()
        answered = self.post(f"/admin/api/links/{link_id}/evidence")
        self.assertEqual(answered[0], 200, answered)
        body = json.loads(answered[2].decode())
        self.assertTrue(body["ok"])
        self.assertEqual(body["evidence"]["link_id"], int(link_id))
        state = self.conn.execute("SELECT state FROM cat_links WHERE id = ?",
                                 (link_id,)).fetchone()[0]
        self.assertEqual(state, "dead")

    def test_re_folding_a_bare_failure_row_moves_no_state(self):
        # One Piece S04E92, 2026-12-02: a failure with no HTTP status, no
        # protocol and no error at all — the shape of a client report with
        # an empty detail — earns no verdict, so the re-fold moves the
        # timings (proving it ran) but leaves the link unchecked.
        self.ingest()
        link_id = self.conn.execute("SELECT id FROM cat_links LIMIT 1").fetchone()[0]
        self.conn.execute(
            "INSERT INTO cat_link_evidence(link_id, probed_at, ok, latency_ms)"
            " VALUES(?, 1730000000, 0, 900)", (link_id,))
        self.conn.commit()
        answered = self.post(f"/admin/api/links/{link_id}/evidence")
        self.assertEqual(answered[0], 200, answered)
        body = json.loads(answered[2].decode())
        self.assertTrue(body["ok"])
        row = self.conn.execute("SELECT state, latency_ms FROM cat_links WHERE id = ?",
                                (link_id,)).fetchone()
        self.assertEqual(row[0], "unchecked")
        self.assertEqual(row[1], 900)

    def test_a_link_that_is_not_in_the_projection_is_404(self):
        self.ingest()
        status, content_type, body = self.post("/admin/api/links/987654/evidence")
        self.assertEqual(status, 404)
        self.assertEqual(content_type, admin_panel.CONTENT_PROBLEM)
        self.assertEqual(json.loads(body)["code"], "not_found")

    def test_a_non_numeric_link_id_is_400(self):
        self.ingest()
        status, content_type, body = self.post("/admin/api/links/abc/evidence")
        self.assertEqual(status, 400)
        self.assertEqual(content_type, admin_panel.CONTENT_PROBLEM)
        self.assertEqual(json.loads(body)["code"], "invalid_params")

    def test_admin_only_uses_codes_the_public_manifest_declares(self):
        """§16.4 is a closed vocabulary and `/manifest` publishes it. An admin
        refusal with an invented code would be a shape a client cannot know."""
        for code, answer in admin_panel._PROBLEM.items():
            self.assertIn(code, api_v2.PROBLEM_CODES, code)
            self.assertEqual(answer, api_v2.PROBLEM_CODES[code], code)

    def test_the_action_needs_no_projection_and_never_invents_one(self):
        self.assertEqual(self.post("/admin/api/links/1/evidence")[0], 503)

    def test_no_review_resolve_route_exists(self):
        """`catalog_v2` exposes no setter for `cat_review_queue.resolved_at`, so a
        route that looked like one would be a button that does nothing."""
        self.ingest()
        self.assertEqual(self.post("/admin/api/review/1/resolve")[0], 404)


class Monetization(Fixture):
    """The operator's own settings card, its save action, and the app's read of
    the same row. The gate still decides everything, but the questions here are
    different: does a refused save write nothing, and does a credential ever
    reach a body a phone can fetch."""

    SAVE = "/admin/action/save-monetization"
    TOKEN_VALUE = "shrinkme-live-api-token-98765"

    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)

    def save(self, body, peer="127.0.0.1", header=None):
        return admin_panel.route_post(self.SAVE, {}, db_path=self.db_path,
                                      peer_address=peer,
                                      token_header=header if header is not None
                                      else f"Bearer {TOKEN}", body=body)

    def card(self):
        answered = admin_panel.route_get("/admin/api/monetization", {},
                                         db_path=self.db_path, peer_address="127.0.0.1",
                                         token_header=f"Bearer {TOKEN}")
        status, _type, raw = answered
        self.assertEqual(status, 200, answered)
        return json.loads(raw.decode("utf-8"))

    def public(self):
        with admin_panel._session(self.db_path) as conn:
            return admin_panel.remote_config(conn)

    def values(self):
        return {field["key"]: field["value"] for field in self.card()["fields"]}

    # ── the card ─────────────────────────────────────────────────────────
    def test_the_card_shows_the_pkr_defaults_before_anything_is_saved(self):
        """A card that 404s until the operator has saved once would be a screen
        that hides its own existence; defaults are the honest empty state, and
        the card needs no `cat_*` projection to answer."""
        data = self.card()
        self.assertTrue(data["available"])
        self.assertEqual(self.values()["vip_monthly_pkr"], "200")
        self.assertEqual(self.values()["vip_yearly_pkr"], "1500")
        self.assertFalse(self.values()["pak_till_id"])
        # PNL-05: the ads switches show their fail-closed defaults on
        # the card before anything is saved (off / clean-only).
        self.assertEqual(self.values()["ads_enabled"], "off")
        self.assertEqual(self.values()["clean_ads_only"], "on")
        # 250 is `docs/MONETIZATION_AND_FLEET_PLAN.md:46` (owner's decision, and the
        # plan doc is authoritative). A pinned test, not a comment, because both
        # `payments.PLAN_DEFAULTS` and this spec's first draft said 200, and the
        # next person to read a 200 somewhere will be tempted to "fix" this back.
        self.assertEqual(admin_panel._FIELD_BY_KEY["pass_monthly_vip_pkr"][3], 250,
                         "the 30-day pass is ₨250 per the owner's plan doc")
        self.assertEqual(self.values()["pass_monthly_vip_pkr"], "250")

    def test_the_card_is_on_the_html_page(self):
        self.ingest()
        status, _type, raw = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                                   peer_address="127.0.0.1",
                                                   token_header=f"Bearer {TOKEN}")
        self.assertEqual(status, 200)
        page = raw.decode("utf-8")
        self.assertIn("Monetag Rewarded Video zone ID", page)
        self.assertIn("EasyPaisa Mobile Number", page)

    # ── the save ─────────────────────────────────────────────────────────
    def test_a_save_persists_and_the_card_reads_it_back(self):
        answered = self.save({"pak_till_id": "123456",
                              "pak_jazzcash_number": "0300-1234567",
                              "pak_easypaisa_number": "0333 7654321",
                              "pak_raast_id": "03001234567",
                              "vip_monthly_pkr": "350",
                              "monetag_zone_id": "10293847"})
        self.assertEqual(answered[0], 200, answered)
        values = self.values()
        self.assertEqual(values["pak_till_id"], "123456")
        self.assertEqual(values["pak_jazzcash_number"], "0300-1234567")
        self.assertEqual(values["vip_monthly_pkr"], "350")
        self.assertGreater(self.card()["updated_at"], 0)

    def test_one_bad_field_refuses_the_whole_body(self):
        """Atomic: half a pricing block applied would bill a subscriber off a
        config nobody approved."""
        self.save({"vip_monthly_pkr": 200, "vip_yearly_pkr": 1500})
        status, _type, raw = self.save({"vip_monthly_pkr": 999,
                                        "vip_yearly_pkr": -5})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["code"], "invalid_params")
        self.assertEqual(self.values()["vip_monthly_pkr"], "200")

    def test_an_empty_body_does_not_clear_the_settings(self):
        self.save({"pak_till_id": "123456"})
        self.assertEqual(self.save({})[0], 400)
        self.assertEqual(self.values()["pak_till_id"], "123456")

    def test_an_unknown_setting_is_refused_and_writes_nothing(self):
        self.assertEqual(self.save({"pak_till_id": "123456",
                                    "hero_title_id": 42})[0], 400)
        self.assertFalse(self.values()["pak_till_id"])

    def test_a_field_the_edge_would_rewrite_is_refused_at_the_gate_of_the_row(self):
        """A stored value that `scrub_text` would edit is a payment handle the
        app shows with a piece missing. Refusing the paste beats a silent rewrite
        at the public edge — and beats the whole card collapsing to a 500."""
        status, _type, raw = self.save({"pak_till_id": NEEDLE})
        self.assertEqual(status, 400)
        self.assertIn("JazzCash Merchant Till ID", json.loads(raw)["detail"])
        self.assertFalse(self.values()["pak_till_id"])

    def test_an_address_in_an_identifier_field_is_refused(self):
        self.assertEqual(self.save({"pak_raast_id": "https://example.com/pay"}
                                   )[0], 400)
        self.assertFalse(self.values()["pak_raast_id"])

    def test_a_non_numeric_price_is_refused(self):
        for bad in ("two hundred", "-1", "1e6", True, [200]):
            self.assertEqual(self.save({"vip_monthly_pkr": bad})[0], 400, bad)

    def test_the_save_is_gated_like_every_other_admin_route(self):
        self.assertEqual(self.save({"pak_till_id": "1"}, peer="10.0.0.5")[0], 403)
        self.assertEqual(self.save({"pak_till_id": "1"}, header="Bearer wrong")[0], 401)
        self.assertFalse(self.values()["pak_till_id"])

    # ── the secrets ──────────────────────────────────────────────────────
    def test_a_shortener_token_never_reaches_a_body_whole(self):
        """The card masks, the public projection omits. A token in either is a
        stranger able to shorten on the operator's payout account over plain
        HTTP — which is how an affiliate gets banned."""
        self.save({"shrinkme_api_token": self.TOKEN_VALUE,
                   "droplink_api_token": ""})
        card_raw = json.dumps(self.card())
        page_raw = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                         peer_address="127.0.0.1",
                                         token_header=f"Bearer {TOKEN}")[2].decode()
        public_raw = json.dumps(self.public())
        for label, body in (("card", card_raw), ("page", page_raw),
                            ("public", public_raw)):
            self.assertNotIn(self.TOKEN_VALUE, body, f"{label} published the token")
        self.assertIn("*", self.values()["shrinkme_api_token"])
        self.assertTrue(self.card()["secrets_masked"])

    def test_a_plain_connection_reads_what_the_operator_actually_saved(self):
        """The settings reader must not depend on the caller's row factory.

        `_read_monetization` indexed its row by name, so a connection without
        `sqlite3.Row` raised TypeError inside a `try` that catches only
        `sqlite3.Error`, and the caller answered with the **defaults**. The visible
        result was an operator who saved a price and was silently ignored,
        and settings that read differently depending on which module opened the file.
        """
        self.save({"apk_update_url": "https://downloads.example/app/radd-stream.apk",
                   "vip_monthly_pkr": 250})
        plain = sqlite3.connect(self.db_path)
        try:
            values = admin_panel._read_monetization(plain)
            self.assertEqual(values["apk_update_url"],
                             "https://downloads.example/app/radd-stream.apk",
                             "a plain connection read the default, not the stored value")
            self.assertEqual(values["vip_monthly_pkr"], 250)
            payload = admin_panel.remote_config(plain)
            self.assertEqual(payload["apk_update_url"],
                             "https://downloads.example/app/radd-stream.apk",
                             "the phone was told there was no update banner")
        finally:
            plain.close()

    def test_a_settings_read_that_cannot_be_answered_says_so_instead_of_lying(self):
        """`settings_unavailable` is the difference between a default and a lie.

        The fallback this replaces published the shipped defaults with no marker, so a
        phone read an empty update banner while the operator had published one, and
        the default PKR price while the stored one was different. The panel's own
        diagnostic already reports `the settings row is unavailable` in this state;
        only the public route was silent about it.

        Saved row deliberately differs from the defaults on two fields, so this fails
        if the marker is dropped *and* if the degraded body starts diverging in shape
        from a healthy one.
        """
        self.save({"apk_update_url": "https://downloads.example/app/radd-stream.apk",
                   "vip_monthly_pkr": 250})
        healthy = self.public()
        self.assertEqual(healthy["apk_update_url"],
                         "https://downloads.example/app/radd-stream.apk")
        self.assertEqual(healthy["vip"]["monthly_pkr"], 250)

        boom = mock.patch.object(admin_panel, "_read_monetization",
                                 side_effect=sqlite3.Error("database is locked"))
        boom.start()
        self.addCleanup(boom.stop)
        degraded = self.public()

        self.assertTrue(degraded["settings_unavailable"])
        self.assertEqual(sorted(degraded), sorted(healthy),
                         "a degraded body dropped keys a client decodes")
        # What a degraded read prints, and why the marker is the whole point: without
        # it these two lines are indistinguishable from an operator's decision.
        self.assertEqual(degraded["apk_update_url"], "")
        self.assertEqual(degraded["vip"]["monthly_pkr"], 200)

    def test_a_missing_row_is_unknown_too_and_not_a_set_of_defaults(self):
        """`_read_monetization` answers None when the row is not there. After
        `_ensure_monetization` has only just inserted it, a None means the insert did
        not land — the same statement about the world as a raised read, so it gets the
        same answer."""
        gone = mock.patch.object(admin_panel, "_read_monetization", return_value=None)
        gone.start()
        self.addCleanup(gone.stop)
        body = self.public()
        self.assertTrue(body["settings_unavailable"])

    def test_the_marker_is_a_boolean_and_false_on_the_healthy_path(self):
        """The positive control. A flag that is always true guards nothing, and a phone
        comparing `settingsUnavailable === true` must not be handed SQLite's 0/1 — the
        rule every other flag in this body already follows."""
        self.save({"vip_monthly_pkr": 250})
        body = self.public()
        self.assertIs(body["settings_unavailable"], False)
        self.assertEqual(body["vip"]["monthly_pkr"], 250)

    def test_the_retired_detour_is_off_on_a_fresh_install(self):
        """Nothing has to be typed to keep downloads direct: the flag ships off.

        A token alone must never re-enable the detour — that was the whole defect:
        the directive held only because the token column happened to be empty.
        """
        fresh = sqlite3.connect(self.db_path)
        try:
            admin_panel._ensure_monetization(fresh)
            fresh.execute(
                "UPDATE app_remote_config SET shrinkme_api_token = ?, "
                "droplink_api_token = ? WHERE id = 1",
                (self.TOKEN_VALUE, "droplink-token"))
            fresh.commit()
            self.assertEqual(
                int(admin_panel._read_monetization(fresh)["feature_link_shorteners"]),
                0, "a fresh install must default the retired detour off")
            self.assertEqual(admin_panel.shortener_targets(fresh), [],
                            "configured tokens must not shorten anything while retired")
        finally:
            fresh.close()

    def test_the_public_projection_publishes_what_a_payment_screen_shows(self):
        self.save({"pak_till_id": "123456", "pak_jazzcash_number": "0300-1234567",
                   "pak_easypaisa_number": "03337654321", "pak_raast_id": "03001234567",
                   "vip_monthly_pkr": 200, "vip_yearly_pkr": 1500,
                   "monetag_zone_id": "10293847", "adsterra_tag_id": "0d1a7f3b9c",
                   "shrinkme_api_token": self.TOKEN_VALUE})
        # The zone ids alone serve nothing: the ads switches are flags,
        # so they are edited in the v2 panel, not the v1 save — flip
        # them the way the panel does, by writing the row directly.
        with admin_panel._session(self.db_path) as conn:
            conn.execute("UPDATE app_remote_config SET ads_enabled=1, "
                         "clean_ads_only=0 WHERE id=1")
            conn.commit()
        data = self.public()
        self.assertTrue(data["success"])
        self.assertEqual(data["currency"], "PKR")
        self.assertEqual(data["vip"], {"monthly_pkr": 200, "yearly_pkr": 1500})
        self.assertEqual(data["payments"]["jazzcash"]["till_id"], "123456")
        self.assertEqual(data["payments"]["raast"]["instant_id"], "03001234567")
        self.assertIs(data["ads"]["enabled"], True)
        self.assertIs(data["ads"]["clean_ads_only"], False)
        self.assertEqual(data["ads"]["monetag_rewarded_zone_id"], "10293847")
        self.assertEqual(data["ads"]["adsterra_native_banner_id"], "0d1a7f3b9c")
        self.assertEqual(data["link_shorteners"],
                         [{"network": "shrinkme", "configured": True},
                          {"network": "droplink", "configured": False}])

    # ── the ads switches (PNL-05) ──────────────────────────────────────
    def _set_ads_flags(self, enabled, clean_only):
        with admin_panel._session(self.db_path) as conn:
            conn.execute("UPDATE app_remote_config SET ads_enabled=?, "
                         "clean_ads_only=? WHERE id=1", (enabled, clean_only))
            conn.commit()

    def test_ads_off_serves_no_unit_id(self):
        """Zone ids stored, switch off: the public body serves no ad
        inventory at all — the ids alone are not an ad decision."""
        self.save({"monetag_zone_id": "10293847",
                   "adsterra_tag_id": "0d1a7f3b9c"})
        self._set_ads_flags(0, 1)
        data = self.public()
        self.assertIs(data["ads"]["enabled"], False)
        self.assertEqual(data["ads"]["monetag_rewarded_zone_id"], "")
        self.assertEqual(data["ads"]["adsterra_native_banner_id"], "")

    def test_clean_ads_only_withholds_adsterra(self):
        """Ads on, clean-ads-only on (the default): Monetag is served,
        Adsterra is withheld even though its id is stored."""
        self.save({"monetag_zone_id": "10293847",
                   "adsterra_tag_id": "0d1a7f3b9c"})
        self._set_ads_flags(1, 1)
        data = self.public()
        self.assertIs(data["ads"]["enabled"], True)
        self.assertIs(data["ads"]["clean_ads_only"], True)
        self.assertEqual(data["ads"]["monetag_rewarded_zone_id"], "10293847")
        self.assertEqual(data["ads"]["adsterra_native_banner_id"], "")

    def test_an_older_settings_row_gains_ads_columns_with_fail_closed_defaults(self):
        """The 17-column row a running deployment already holds must pick
        up the ads switches on the next read, with their defaults, without
        losing what the operator saved."""
        self.conn.execute("DROP TABLE IF EXISTS app_remote_config")
        keep = ("pak_till_id", "pak_jazzcash_number", "pak_easypaisa_number",
                "pak_raast_id", "vip_monthly_pkr", "vip_yearly_pkr", "monetag_zone_id",
                "adsterra_tag_id", "shrinkme_api_token", "droplink_api_token",
                "feature_link_shorteners", "maintenance_mode", "apk_update_url",
                "feature_downloads", "feature_pure_cinema", "feature_chromecast",
                "feature_quality_gate")
        self.conn.execute("CREATE TABLE app_remote_config ("
                          " id INTEGER PRIMARY KEY CHECK (id = 1),"
                          + ", ".join(f"{name} TEXT NOT NULL DEFAULT ''" for name in keep)
                          + ", updated_at INTEGER NOT NULL DEFAULT 0)")
        self.conn.execute("INSERT INTO app_remote_config(id, monetag_zone_id,"
                          " adsterra_tag_id) VALUES(1, '10293847', '0d1a7f3b9c')")
        self.conn.commit()
        data = self.public()
        self.assertIs(data["ads"]["enabled"], False)
        self.assertIs(data["ads"]["clean_ads_only"], True)
        self.assertEqual(data["ads"]["monetag_rewarded_zone_id"], "")
        self.assertEqual(data["ads"]["adsterra_native_banner_id"], "")

    def test_ads_enabled_key_published_for_the_app(self):
        """Lane F / mega reconciliation: the app reads
        `ads_enabled` (VipRemoteAds), so the served body carries
        it alongside PNL-05's `enabled` key, with the same value."""
        self.save({"monetag_zone_id": "10293847",
                   "adsterra_tag_id": "0d1a7f3b9c"})
        self._set_ads_flags(1, 1)
        data = self.public()
        self.assertIs(data["ads"]["ads_enabled"], True)
        self.assertIs(data["ads"]["enabled"], True)

    def test_the_public_projection_names_no_provenance_key(self):
        """This body leaves the box on the public port, so it obeys the same rule
        as every other emitter: no `url`/`site`/`service`/`hoster` key, whatever
        the operator pasted into a field."""
        self.save({"pak_till_id": "123456"})
        body = json.dumps(self.public()).lower()
        for key in redact.PROVENANCE:
            self.assertNotIn(f'"{key}"', body, key)

    def test_only_the_save_action_consumes_a_body(self):
        """The evidence re-fold still derives everything from the journal; a
        mount that read a body for it would be reading bytes nobody asked for."""
        self.assertTrue(admin_panel.takes_body(self.SAVE))
        self.assertFalse(admin_panel.takes_body("/admin/api/links/1/evidence"))
        self.assertFalse(admin_panel.takes_body("/admin/api/monetization"))

    def test_the_schema_is_the_field_spec_and_one_row(self):
        """`CHECK (id = 1)` is what makes a partial save unambiguous: there is no
        second settings row to guess between."""
        self.card()                       # the first read creates the table
        self.conn.rollback()              # end this connection's stale snapshot
        columns = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(app_remote_config)")}
        # PNL-01 F6: config_version is a column of the same row (the
        # version stamp both writers allocate from) but NOT a field
        # spec entry — the v1 card must not render it as editable.
        self.assertEqual(columns,
                         {"id", "updated_at", "config_version"}
                         | set(admin_panel._FIELD_BY_KEY))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM app_remote_config").fetchone()[0], 1)

    # ── the app's remote controls ─────────────────────────────────────────
    def test_remote_controls_have_honest_defaults_before_any_save(self):
        """An unconfigured deployment is open for business: no maintenance
        window, no update banner, and the three feature flags on. A flag that
        defaulted off would look like a feature the owner had switched off.

        `quality_gate` is the deliberate exception, and it defaults OFF
        (launch plan Phase 0, G-1): the live catalog row, the panel v2 DDL
        and the app default all say 0. A fresh deployment must not gate
        1080p/4K by surprise — the operator turns the gate ON in the panel
        when the business wants it on.
        """
        data = self.public()
        self.assertFalse(data["maintenance_mode"])
        self.assertEqual(data["apk_update_url"], "")
        self.assertEqual(data["feature_flags"],
                         {"downloads": True, "pure_cinema": True,
                          "chromecast": True, "quality_gate": False,
                          "coins": False})
        # PNL-05: ads default OFF (fail-closed, the app's own rule) and
        # clean-ads-only defaults ON (Monetag first, clean ads only) —
        # so a fresh deployment serves no ad unit id at all.
        # Mega reconciliation: `ads_enabled` is published alongside
        # `enabled` with the same value — the app reads `ads_enabled`
        # (VipRemoteAds), so PNL-05's rename alone would leave the
        # switch defaulting false on the phone forever.
        self.assertEqual(data["ads"],
                         {"enabled": False, "ads_enabled": False,
                          "clean_ads_only": True,
                          "monetag_rewarded_zone_id": "",
                          "adsterra_native_banner_id": ""})

    def test_the_non_flag_controls_round_trip_through_the_save_and_the_public_body(self):
        """Non-flag controls still round-trip through the v1 save: the URL
        the operator sets is the URL the public body serves."""
        answered = self.save({
            "apk_update_url": "https://downloads.example/app/radd-stream.apk",
            "vip_monthly_pkr": 250,
        })
        self.assertEqual(answered[0], 200, answered)
        data = self.public()
        self.assertEqual(data["apk_update_url"],
                         "https://downloads.example/app/radd-stream.apk")
        self.assertEqual(data["vip"]["monthly_pkr"], 250)

    def test_flag_keys_are_refused_by_the_v1_save_and_write_nothing(self):
        """Launch plan Phase 1, D-6: flags are edited in the v2 panel only,
        where the flip is versioned, snapshotted and audited. A v1 save
        carrying a flag key is refused outright — nothing in the row moves,
        not even the non-flag keys sent with it (all-or-nothing)."""
        before = self.public()
        answered = self.save({
            "maintenance_mode": True,
            "apk_update_url": "https://downloads.example/app/radd-stream.apk",
            "feature_downloads": False,
            "feature_pure_cinema": True,
            "feature_chromecast": False,
            "feature_quality_gate": True,
            "ads_enabled": True,
            "clean_ads_only": False,
        })
        self.assertEqual(answered[0], 400, answered)
        data = self.public()
        self.assertEqual(data["feature_flags"], before["feature_flags"])
        self.assertEqual(data["ads"], before["ads"])
        self.assertEqual(data["maintenance_mode"],
                         before["maintenance_mode"])
        self.assertEqual(data["apk_update_url"], before["apk_update_url"])

    def test_a_bad_flag_or_update_url_is_refused_and_writes_nothing(self):
        self.assertEqual(self.save({"maintenance_mode": "maybe"})[0], 400)
        for bad in ("javascript:alert(1)", "ftp://example.com/a.apk",
                    "https://", "//example.com/a.apk",
                    "https://user:pass@example.com/a.apk",
                    "https://example.com/a b.apk"):
            self.assertEqual(self.save({"apk_update_url": bad})[0], 400, bad)
        self.assertFalse(self.public()["maintenance_mode"])
        self.assertEqual(self.public()["apk_update_url"], "")

    # ── UPD-1a: what identifies the file the update banner points at ──────
    def test_the_update_descriptors_default_to_nothing_published(self):
        """A deployment that never typed a checksum publishes `""` and `0`, not an
        absent key and not a `None`.

        The types matter as much as the values: a client that has to distinguish a
        missing key from a zero from an empty string will get that wrong on one of
        its own updates, and the one thing `UPD-1b` must never do is decide that an
        absent field means the same as a verified one."""
        data = self.public()
        self.assertEqual(data["apk_update_sha256"], "")
        self.assertEqual(data["apk_update_size_bytes"], 0)
        self.assertEqual(data["apk_update_version_code"], 0)
        self.assertIsInstance(data["apk_update_sha256"], str)
        self.assertIsInstance(data["apk_update_size_bytes"], int)
        self.assertIsInstance(data["apk_update_version_code"], int)

    def test_an_uppercase_digest_is_stored_lowercase_and_publishes_whole(self):
        """Hex case is not a security property and a comparison is case-sensitive.

        Normalising on the write path is the one place both halves can agree: an
        operator who pastes what `sha256sum` printed in caps, or what a browser
        plugin showed in caps, gets a digest a client can actually match — and it is
        a public descriptor of a public binary, so it is not masked anywhere."""
        digest = "AB6F8B342712ED5853E04A53C6D0F0F6EC69646E411C65BC6808C4A617C99A2C"
        self.assertEqual(self.save({"apk_update_sha256": f"  {digest}  ",
                                    "apk_update_size_bytes": "24000000",
                                    "apk_update_version_code": 42})[0], 200)
        data = self.public()
        self.assertEqual(data["apk_update_sha256"], digest.lower())
        self.assertEqual(data["apk_update_size_bytes"], 24000000)
        self.assertEqual(data["apk_update_version_code"], 42)
        self.assertEqual(self.values()["apk_update_sha256"], digest.lower())
        self.assertNotIn("*", self.values()["apk_update_sha256"],
                         "a digest is not a credential and must not be masked")

    def test_a_digest_that_could_never_match_is_refused_at_the_save(self):
        """The failure this validator exists to prevent is a row that saves and then
        silently never verifies, so the refusal has to be at the write.

        63 and 65 characters are the two ways a paste goes wrong, `z` is a
        non-hexdigit, a mid-string space survives `.strip()`, and `sha512` is a
        digest of the wrong length that would otherwise store fine under a text
        column. Each is refused, and nothing is written."""
        good = "ab6f8b342712ed5853e04a53c6d0f0f6ec69646e411c65bc6808c4a617c99a2c"
        for bad in (good[:-1], good + "0", "z" * 64, good[:32] + " " + good[33:],
                    "0" * 128, "not a digest", True, 5, [good]):
            self.assertEqual(self.save({"apk_update_sha256": bad})[0], 400, repr(bad))
        self.assertEqual(self.public()["apk_update_sha256"], "")

    def test_an_empty_digest_is_legal_and_means_nothing_is_published(self):
        """Clearing a banner's checksum is a supported action, not a corrupted row.

        `""` is the value `UPD-1b` reads as "offer nothing", so the write path must
        accept it; what it must not do is accept a *whitespace* digest that a client
        would then compare against and lose."""
        self.save({"apk_update_sha256": "ab" * 32})
        self.assertEqual(self.save({"apk_update_sha256": ""})[0], 200)
        self.assertEqual(self.public()["apk_update_sha256"], "")
        self.assertEqual(self.save({"apk_update_sha256": "   "})[0], 200)
        self.assertEqual(self.public()["apk_update_sha256"], "")

    def test_a_real_apk_size_saves_where_the_default_ceiling_would_refuse_it(self):
        """`_MAX_INT` is 1,000,000 — one megabyte — so without its own entry the
        size column would 400 on the first paste any real build produces.

        The ceiling is therefore load-bearing in both directions: 5 MB must save,
        and a number past the declared ceiling must not, because a stored size a
        client would compare against a 5 GB paste is not a check either."""
        self.assertEqual(self.save({"apk_update_size_bytes": 5_000_000})[0], 200)
        self.assertEqual(self.public()["apk_update_size_bytes"], 5_000_000)
        self.assertEqual(self.save({"apk_update_version_code": 42})[0], 200)
        for key in ("apk_update_size_bytes", "apk_update_version_code"):
            for bad in (admin_panel._INT_MAX[key] + 1, -1, "twenty"):
                self.assertEqual(self.save({key: bad})[0], 400, (key, bad))
        self.assertEqual(self.public()["apk_update_size_bytes"], 5_000_000,
                         "a refused save must not have rewritten the row")
        self.assertEqual(self.public()["apk_update_version_code"], 42)

    def test_the_update_descriptor_fields_are_editable_on_the_card(self):
        """A setting with no input is a setting nobody saves.

        The field spec, the save path and the projection can all be right while the
        operator still cannot type the checksum in, which is the state where a
        security control exists only in a commit message."""
        page = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                     peer_address="127.0.0.1",
                                     token_header=f"Bearer {TOKEN}")[2].decode()
        for key in ("apk_update_sha256", "apk_update_size_bytes",
                    "apk_update_version_code"):
            self.assertIn(f'id="f-{key}"', page, key)
            self.assertIn(f'id="b-{key}"', page, key)

    def test_an_older_settings_row_gains_the_remote_control_columns(self):
        """A deployment whose row was created before this session must not lose
        its payment settings — and must not 500 because the new columns are
        absent. `CREATE TABLE IF NOT EXISTS` does not migrate, so this asserts
        the ALTER path and that the old value survives it.

        PNL-01 D7/F7: the ALTER path runs at startup
        (`ensure_monetization_schema`), never on the read path — the
        migration below is that startup step, made explicit."""
        self.conn.execute("DROP TABLE IF EXISTS app_remote_config")
        self.conn.execute(
            "CREATE TABLE app_remote_config ("
            " id INTEGER PRIMARY KEY CHECK (id = 1),"
            " pak_till_id TEXT NOT NULL DEFAULT '',"
            " updated_at INTEGER NOT NULL DEFAULT 0)")
        self.conn.execute(
            "INSERT INTO app_remote_config(id, pak_till_id) VALUES(1, '777')")
        self.conn.commit()

        admin_panel.ensure_monetization_schema(self.conn)
        self.conn.commit()
        data = self.public()
        self.assertEqual(data["payments"]["jazzcash"]["till_id"], "777")
        self.assertTrue(data["feature_flags"]["downloads"])
        columns = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(app_remote_config)")}
        self.assertTrue(set(admin_panel._FIELD_BY_KEY) <= columns, columns)

    # ── the engagement knobs ──────────────────────────────────────────────
    def test_the_engagement_block_is_the_ledgers_own_projection(self):
        """One source of truth for the shape *and* the numbers, on an untouched row.

        `engagement.remote_view()` is what that module itself promises a phone at
        `/api/v1/app/remote-config.engagement`, and `admin_panel` builds its block
        by applying the operator's row over it. Asserting the whole dictionary
        equal, rather than a list of fields, means a number added to the ledger's
        projection cannot be missed by the settings surface, and a settings default
        cannot drift from the constant that fills it — one equality, no table."""
        view = engagement.remote_view()
        data = self.public()
        self.assertEqual(data["engagement"], view)
        # The same claim from the field spec's side: every knob's stored default is
        # the number the ledger ships.
        spec = {key: default for key, _label, _kind, default
                in admin_panel.MONETIZATION_FIELDS}
        self.assertEqual(spec["ad_preroll_min_gap_minutes"],
                         view["cadence"]["ad_preroll_min_gap_minutes"])
        self.assertEqual(spec["ad_native_card_every_posters"],
                         view["cadence"]["ad_native_card_every_posters"])
        self.assertEqual(spec["ad_app_open_min_gap_minutes"],
                         view["cadence"]["ad_app_open_min_gap_minutes"])
        self.assertEqual(spec["coin_per_rewarded_ad"], view["wallet"]["coin_per_rewarded_ad"])
        self.assertEqual(spec["rewarded_daily_cap"], view["wallet"]["rewarded_daily_cap"])
        for plan, coin_key, pkr_key in (("day", "coin_redeem_day", "pass_day_pkr"),
                                        ("weekend", "coin_redeem_weekend",
                                         "pass_weekend_pkr"),
                                        ("monthly_vip", "coin_redeem_monthly",
                                         "pass_monthly_vip_pkr")):
            self.assertEqual(spec[coin_key], view["passes"][plan]["coins"], plan)
            self.assertEqual(spec[pkr_key], view["passes"][plan]["pkr"], plan)
            self.assertEqual(view["passes"][plan]["coins"],
                             view["wallet"]["redeem_coin_costs"][plan], plan)
        self.assertEqual(spec["streak_day1_coins"], view["streak"]["grants"]["day1_coins"])
        self.assertEqual(spec["streak_day3_coins"], view["streak"]["grants"]["day3_coins"])
        self.assertEqual(spec["streak_day7_pass_hours"] * 3600,
                         view["streak"]["grants"]["day7_pass_seconds"],
                         "the ladder's day-7 pass is the ledger's own STREAK_PASS_SECONDS")
        self.assertEqual(spec["streak_day_boundary_hour"],
                         view["streak"]["day_boundary_hour"])
        self.assertEqual(spec["streak_tz"], view["streak"]["tz"])
        # The ceilings that would otherwise let a stored number and an enforced
        # one differ: the consumers clamp, `_validated` refuses. Same bounds.
        self.assertEqual(admin_panel._INT_MAX["ad_preroll_min_gap_minutes"],
                         engagement.CAP_MAX["ad_preroll_min_gap_minutes"])
        self.assertEqual(admin_panel._INT_MAX["ad_native_card_every_posters"],
                         engagement.CAP_MAX["ad_native_card_every_posters"])
        self.assertEqual(admin_panel._INT_MAX["ad_app_open_min_gap_minutes"],
                         engagement.CAP_MAX["ad_app_open_min_gap_minutes"])
        # The streak ladder, from its own resolver: a bonus the write path accepts
        # cannot be one `resolve_streak_grants` then clamps behind the operator's
        # back — which is the whole reason the row may not exceed these numbers.
        self.assertEqual(admin_panel._INT_MAX["streak_day1_coins"],
                         engagement.STREAK_GRANT_COINS_MAX)
        self.assertEqual(admin_panel._INT_MAX["streak_day3_coins"],
                         engagement.STREAK_GRANT_COINS_MAX)
        self.assertEqual(admin_panel._INT_MAX["streak_day7_pass_hours"],
                         engagement.STREAK_GRANT_HOURS_MAX)
        # Hour 23 is the largest rollover `_clamp_hour` still honors, so it is the
        # largest one the write path may store; a day cannot start at hour 24.
        self.assertEqual(engagement._clamp_hour(admin_panel._INT_MAX["streak_day_boundary_hour"]),
                         admin_panel._INT_MAX["streak_day_boundary_hour"])
        self.assertNotEqual(engagement._clamp_hour(24), 24)

    def test_a_saved_knob_reaches_the_phone_and_the_card_alike(self):
        self.save({"ad_preroll_min_gap_minutes": "40",
                   "coin_redeem_monthly": "150",
                   "pass_weekend_pkr": 75,
                   "streak_day_boundary_hour": 0,
                   "rewarded_daily_cap": 3,
                   "streak_tz": "Asia/Karachi"})
        data = self.public()
        view = data["engagement"]
        self.assertEqual(view["cadence"]["ad_preroll_min_gap_minutes"], 40)
        self.assertEqual(view["wallet"]["rewarded_daily_cap"], 3)
        self.assertEqual(view["passes"]["monthly_vip"]["coins"], 150)
        self.assertEqual(view["wallet"]["redeem_coin_costs"]["monthly_vip"], 150,
                         "one price per plan, in both places a client may look")
        self.assertEqual(view["passes"]["weekend"]["pkr"], 75)
        # Hour 0 is midnight — a real rollover, not the "use the default" sentinel.
        self.assertEqual(view["streak"]["day_boundary_hour"], 0)
        self.assertEqual(self.values()["ad_preroll_min_gap_minutes"], "40")
        self.assertEqual(self.values()["coin_redeem_monthly"], "150")
        # Keys the body did not send keep their own values, and the untouched part
        # of the projection is still the ledger's.
        base = engagement.remote_view()
        self.assertEqual(view["cadence"]["ad_app_open_min_gap_minutes"],
                         base["cadence"]["ad_app_open_min_gap_minutes"])
        self.assertEqual(view["streak"]["grants"], base["streak"]["grants"])
        self.assertEqual(view["passes"]["day"], base["passes"]["day"])

    # ── the device prober (design §10.2) ──────────────────────────────────
    def test_the_probe_block_publishes_the_shipped_defaults(self):
        """The prober keys ride the same row and the same publish flow:
        an untouched row answers the design's shipped defaults, and the
        field spec's defaults agree with them (one spelling, two readers)."""
        data = self.public()
        self.assertEqual(data["probe"], {
            "enabled": True, "frequency": "daily", "batch_size": 10,
            "daily_cap": 100, "assign_policy": "hot_first",
            "assign_target": "", "min_recheck_interval": 86400})
        spec = {key: default for key, _label, _kind, default
                in admin_panel.MONETIZATION_FIELDS}
        for key, value in (("probe_enabled", True),
                           ("probe_batch_size", 10),
                           ("probe_daily_cap", 100),
                           ("probe_min_recheck_interval", 86400)):
            self.assertEqual(spec[key], value if value is not True else 1)
        self.assertEqual(spec["probe_frequency"], "daily")
        self.assertEqual(spec["probe_assign_policy"], "hot_first")
        self.assertEqual(spec["probe_assign_target"], "")

    def test_a_saved_probe_knob_reaches_the_phone(self):
        self.save({"probe_enabled": 0, "probe_frequency": "weekly",
                   "probe_batch_size": 25, "probe_daily_cap": 0,
                   "probe_assign_policy": "work",
                   "probe_assign_target": "9921",
                   "probe_min_recheck_interval": 3600})
        probe = self.public()["probe"]
        self.assertEqual(probe, {
            "enabled": False, "frequency": "weekly", "batch_size": 25,
            "daily_cap": 0, "assign_policy": "work",
            "assign_target": "9921", "min_recheck_interval": 3600})
        # 0 daily cap stays 0: it means "no probing", not "default".
        self.assertEqual(self.values()["probe_daily_cap"], "0")

    def test_a_bad_probe_value_is_refused_not_stored(self):
        """An enum outside its set and a number past its ceiling are
        refused at the write path — the panel must not save a typo as
        if it were a choice (design §10.2)."""
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_frequency": "hourly"})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_batch_size": 500})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_assign_policy": "sideways"})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        # The row is untouched by the three refusals.
        self.assertEqual(self.public()["probe"]["frequency"], "daily")
        self.assertEqual(self.public()["probe"]["batch_size"], 10)

    def test_a_zero_override_is_the_default_and_never_unlimited(self):
        """The owner's rule for every one of these knobs.

        A cadence of 0 minutes would be "an ad break with no gap"; a coin cost of 0
        would be a free pass. Neither is expressible as a public number: the card
        stores the 0 the operator typed, and the body answers with the shipped
        default — the same answer the consumer's own clamp gives, because this
        project runs the value through `engagement.resolve_caps` rather than a
        copy of its logic."""
        self.save({"ad_preroll_min_gap_minutes": 0,
                   "ad_native_card_every_posters": "0",
                   "coin_redeem_day": 0,
                   "streak_day3_coins": 0,
                   "coin_per_rewarded_ad": 0})
        view = self.public()["engagement"]
        base = engagement.remote_view()
        self.assertEqual(view["cadence"], base["cadence"])
        self.assertEqual(view["passes"]["day"]["coins"], base["passes"]["day"]["coins"])
        self.assertEqual(view["streak"]["grants"]["day3_coins"],
                         base["streak"]["grants"]["day3_coins"])
        self.assertEqual(view["wallet"]["coin_per_rewarded_ad"],
                         base["wallet"]["coin_per_rewarded_ad"])
        # The stored row still holds the operator's 0 — this is a resolution, not a
        # rewrite of what was typed.
        self.conn.rollback()               # end this connection's stale snapshot
        self.assertEqual(int(admin_panel._read_monetization(self.conn)
                             ["ad_preroll_min_gap_minutes"]), 0)

    def test_an_impossible_count_is_refused_and_writes_nothing(self):
        """A value the consumer would clamp or reject cannot be stored, so the card,
        the body and the ledger can never show three different numbers."""
        for key, bad in (("ad_preroll_min_gap_minutes", "1441"),
                         ("ad_native_card_every_posters", "5001"),
                         ("ad_app_open_min_gap_minutes", "-1"),
                         ("streak_day_boundary_hour", "24"),
                         # Past what `resolve_streak_grants` would clamp to, so the
                         # row would otherwise store a bonus the ledger quietly
                         # shrinks: the ceiling is refused here instead.
                         ("streak_day1_coins", str(engagement.STREAK_GRANT_COINS_MAX + 1)),
                         ("streak_day7_pass_hours", str(engagement.STREAK_GRANT_HOURS_MAX + 1)),
                         ("coin_redeem_day", True),
                         ("coin_redeem_day", "twelve"),
                         ("rewarded_daily_cap", "1000001")):
            status, _type, raw = self.save({key: bad})
            self.assertEqual(status, 400, (key, bad, raw))
        self.assertEqual(self.public()["engagement"], engagement.remote_view())

    def test_the_pass_price_is_not_the_subscription_price(self):
        """Two products, two knobs. `pass_monthly_vip_pkr` is the 30-day pass the
        ladder sells; `vip_monthly_pkr` is the subscription `payments.py` prices. A
        save to one must never move the other, and nothing may link them later."""
        self.save({"pass_monthly_vip_pkr": 300})
        data = self.public()
        self.assertEqual(data["engagement"]["passes"]["monthly_vip"]["pkr"], 300)
        self.assertEqual(data["vip"]["monthly_pkr"], 200)
        self.save({"vip_monthly_pkr": 250})
        data = self.public()
        self.assertEqual(data["vip"]["monthly_pkr"], 250)
        self.assertEqual(data["engagement"]["passes"]["monthly_vip"]["pkr"], 300)

    def test_an_older_settings_row_gains_the_engagement_columns(self):
        """The 17-column row a running deployment already holds must pick up the
        knobs on the next startup migration, with their defaults, without
        losing what the operator saved. PNL-01 D7/F7: reads never migrate —
        the migration below is the startup step, made explicit."""
        self.conn.execute("DROP TABLE IF EXISTS app_remote_config")
        keep = ("pak_till_id", "pak_jazzcash_number", "pak_easypaisa_number",
                "pak_raast_id", "vip_monthly_pkr", "vip_yearly_pkr", "monetag_zone_id",
                "adsterra_tag_id", "shrinkme_api_token", "droplink_api_token",
                "feature_link_shorteners", "maintenance_mode", "apk_update_url",
                "feature_downloads", "feature_pure_cinema", "feature_chromecast",
                "feature_quality_gate")
        self.conn.execute("CREATE TABLE app_remote_config ("
                          " id INTEGER PRIMARY KEY CHECK (id = 1),"
                          + ", ".join(f"{name} TEXT NOT NULL DEFAULT ''" for name in keep)
                          + ", updated_at INTEGER NOT NULL DEFAULT 0)")
        self.conn.execute("INSERT INTO app_remote_config(id, vip_monthly_pkr)"
                          " VALUES(1, '425')")
        self.conn.commit()

        admin_panel.ensure_monetization_schema(self.conn)
        self.conn.commit()
        data = self.public()
        self.assertEqual(data["engagement"], engagement.remote_view())
        columns = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(app_remote_config)")}
        self.assertTrue(set(admin_panel._FIELD_BY_KEY) <= columns, columns)

    def test_the_engagement_block_publishes_no_credential(self):
        """The knobs are product prices, not secrets — and the row that holds them
        also holds the operator's payout tokens, so the shape itself is pinned."""
        self.save({"shrinkme_api_token": self.TOKEN_VALUE,
                   "monetag_zone_id": "10293847"})
        body = json.dumps(self.public()["engagement"])
        self.assertNotIn(self.TOKEN_VALUE, body)
        for key in ("shrinkme_api_token", "droplink_api_token",
                    "pak_jazzcash_number", "pak_raast_id"):
            self.assertNotIn(key, body, key)


class ProbeMonitoring(Fixture):
    """The Device prober card: live status, queue, coverage, hosts,
    devices, anomalies, and the editable controls (design §10.5).

    The questions here are different from the save tests: does the
    card show what the server actually enforces, does it count the
    fleet without naming it, and does a hostname anywhere in the
    data stay out of every body the panel can return."""

    FIXED = 1780000000.0  # a fixed "now" so ages and windows are exact

    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        admin_panel.ensure_monetization_schema(self.conn)
        self.conn.commit()
        import ops_db
        self.ops_path = ops_db.ops_path_for_conn(self.conn)
        ops_conn = sqlite3.connect(self.ops_path)
        ops_conn.row_factory = sqlite3.Row
        ops_db.ensure_ops_schema(ops_conn)
        ops_conn.commit()
        self.ops = ops_conn
        self.addCleanup(self.ops.close)

    def save(self, body, peer="127.0.0.1", header=None):
        return admin_panel.route_post("/admin/action/save-monetization", {},
                                      db_path=self.db_path,
                                      peer_address=peer,
                                      token_header=header if header is not None
                                      else f"Bearer {TOKEN}", body=body)

    def data(self, now=None):
        return admin_panel.screen_probe_monitoring(
            self.conn, now=self.FIXED if now is None else now)

    def route(self):
        answered = admin_panel.route_get("/admin/api/probe", {},
                                         db_path=self.db_path, peer_address="127.0.0.1",
                                         token_header=f"Bearer {TOKEN}")
        status, _type, raw = answered
        self.assertEqual(status, 200, answered)
        return json.loads(raw.decode("utf-8"))

    def page(self):
        status, _type, raw = admin_panel.route_get("/admin", {}, db_path=self.db_path,
                                                    peer_address="127.0.0.1",
                                                    token_header=f"Bearer {TOKEN}")
        self.assertEqual(status, 200)
        return raw.decode("utf-8")

    def link_ids(self):
        return [row[0] for row in self.conn.execute(
            "SELECT id FROM cat_links ORDER BY id").fetchall()]

    def report(self, link_id, token_hash, ok, *, at=None, folded=0):
        at = self.FIXED if at is None else at
        self.ops.execute(
            "INSERT INTO device_probe_reports (link_id, ledger_link_id,"
            " device_token_hash, ok, checked_at, created_at, folded)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (link_id, link_id, token_hash, 1 if ok else 0, at, at, folded))
        self.ops.commit()

    def lease(self, link_id, token_hash, *, at=None, expires=None):
        at = self.FIXED if at is None else at
        expires = self.FIXED + 900 if expires is None else expires
        self.ops.execute(
            "INSERT INTO probe_assignments (lease_id, stream_id, link_id,"
            " device_token_hash, acquired_at, expires_at, status)"
            " VALUES (?, ?, ?, ?, ?, ?, 'held')",
            (f"lease-{link_id}-{token_hash[:8]}", f"stream-{link_id}",
             link_id, token_hash, at, expires))
        self.ops.commit()

    def host_health(self, host, *, probes=10, successes=8):
        self.ops.execute(
            "INSERT INTO host_health (host, probes, successes, measured_at)"
            " VALUES (?, ?, ?, ?)", (host, probes, successes, self.FIXED))
        self.ops.commit()

    # ── status ───────────────────────────────────────────────────────────
    def test_the_card_shows_the_shipped_defaults_before_anything_is_saved(self):
        """An untouched row answers the design's shipped defaults, and the
        card lists all seven keys — the operator sees the prober before
        any device has ever reported."""
        data = self.data()
        self.assertTrue(data["available"])
        self.assertTrue(data["ops_available"])
        status = data["status"]
        self.assertTrue(status["enabled"])
        self.assertEqual(status["config_version"], 0)
        self.assertEqual(status["config"], {
            "enabled": True, "frequency": "daily", "batch_size": 10,
            "daily_cap": 100, "assign_policy": "hot_first",
            "assign_target": "", "min_recheck_interval": 86400})
        self.assertFalse(status["daily_cap_means_no_probing"])
        self.assertEqual({field["key"] for field in data["controls"]},
                         set(admin_panel._PROBE_MONITOR_KEYS))
        # No projection yet, so the queue has no links to count — the
        # counts fail open to None, never a crash (see the pending test
        # for the counted shape).

    # ── queue + coverage ─────────────────────────────────────────────────
    def test_pending_counts_links_never_checked(self):
        """A projected link with no evidence is pending, never checked,
        and has no oldest-evidence age — the empty state is a count,
        not a crash."""
        self.ingest()
        data = self.data()
        self.assertEqual(data["queue"]["pending"], 1)
        self.assertEqual(data["coverage"]["total_links"], 1)
        self.assertEqual(data["coverage"]["never_checked"], 1)
        self.assertEqual(data["coverage"]["checked_24h"], 0)
        self.assertEqual(data["coverage"]["checked_24h_pct"], 0.0)
        self.assertIsNone(data["coverage"]["oldest_evidence_age_s"])

    def test_assigned_counts_live_leases_only(self):
        """An expired lease is not an assignment: only leases whose
        expiry is still in the future count, and two tokens on the
        same link are two devices."""
        self.ingest()
        link_id = self.link_ids()[0]
        self.lease(link_id, "a" * 64)
        self.lease(link_id, "b" * 64, expires=self.FIXED - 10)
        data = self.data()
        self.assertEqual(data["queue"]["assigned"], 1)
        self.assertEqual(data["queue"]["assigned_devices"], 1)
        self.lease(link_id, "c" * 64)
        data = self.data()
        self.assertEqual(data["queue"]["assigned"], 2)
        self.assertEqual(data["queue"]["assigned_devices"], 2)

    def test_checked_today_splits_device_from_sweep(self):
        """A link with a device report counts as device-checked; one
        with evidence but no device report counts as sweep-checked;
        a link with both counts once, on the device side."""
        self.ingest(title="First Film")
        self.ingest(title="Second Film")
        first, second = self.link_ids()
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok)"
            " VALUES (?, ?, 1)", (first, self.FIXED))
        self.conn.commit()
        self.report(second, "d" * 64, True)
        checked = self.data()["queue"]["checked_today"]
        self.assertEqual(checked, {"device_links": 1, "sweep_links": 1,
                                   "total_links": 2})
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok)"
            " VALUES (?, ?, 1)", (second, self.FIXED))
        self.conn.commit()
        checked = self.data()["queue"]["checked_today"]
        self.assertEqual(checked, {"device_links": 1, "sweep_links": 1,
                                   "total_links": 2})

    # ── hosts + devices ──────────────────────────────────────────────────
    def test_hosts_show_rank_and_device_reports_without_names(self):
        """The per-host row carries the rank, the circuit state and the
        fleet's own reports — and a needle hostname never reaches the
        body. The route itself is the proof: the provenance gate would
        500 a leak, so a 200 with no needle in the JSON is the test."""
        import hashlib
        import time
        now = time.time()
        self.ingest(sources=({"source_url": "https://hubcloud.example/file/1",
                              "quality": "1080p", "status": "active"},))
        link_id = self.link_ids()[0]
        self.host_health("hubcloud.example", probes=10, successes=8)
        self.report(link_id, "c" * 64, True, at=now)
        self.report(link_id, "d" * 64, False, at=now)
        # The counts are read at the same `now` the rows were seeded
        # at; the route re-reads at real time, so the two agree.
        data = self.data(now=now)
        self.assertEqual(len(data["hosts"]), 1)
        host = data["hosts"][0]
        self.assertEqual(host["host_hash"],
                         hashlib.sha256(b"hubcloud.example").hexdigest()[:12])
        self.assertIsInstance(host["rank"], float)
        self.assertEqual(host["consecutive_failures"], 0)
        self.assertFalse(host["circuit_open"])
        self.assertEqual(host["device_reports_24h"], 2)
        self.assertEqual(host["device_ok_rate_24h"], 0.5)
        self.assertNotIn("hubcloud", json.dumps(data))
        # And the route itself answers 200 with no needle in the body.
        routed = self.route()
        self.assertEqual(len(routed["hosts"]), 1)
        self.assertNotIn("hubcloud", json.dumps(routed))

    def test_disagreeing_tokens_need_five_reports(self):
        """One wrong report is noise, not a pattern: a token joins the
        disagreement list only after five reports, and the list carries
        the stored hash — never a raw token, never a bare `token` key."""
        self.ingest()
        link_id = self.link_ids()[0]
        # The projector leaves a fresh link `unchecked` — no verdict to
        # disagree with. Mark it served, as the sweep would, so a
        # device that calls it dead is disagreeing with the crowd.
        self.conn.execute(
            "UPDATE cat_links SET state = 'active' WHERE id = ?", (link_id,))
        self.conn.commit()
        token = "e" * 64
        for _ in range(4):
            self.report(link_id, token, False)
        self.assertEqual(self.data()["devices"]["disagreeing_tokens"], [])
        self.report(link_id, token, False)
        disagreeing = self.data()["devices"]["disagreeing_tokens"]
        self.assertEqual(len(disagreeing), 1)
        entry = disagreeing[0]
        self.assertEqual(set(entry), {"token_hash", "reports_24h",
                                      "disagreements", "ok_rate_24h"})
        self.assertEqual(entry["token_hash"], token)
        self.assertEqual(entry["reports_24h"], 5)
        self.assertEqual(entry["disagreements"], 5)
        self.assertEqual(entry["ok_rate_24h"], 0.0)

    def test_flood_flag_needs_fifty_reports_in_an_hour(self):
        """The flood heuristic is a count, not a feeling: 49 failing
        reports in an hour flag nothing, the 50th flags the host."""
        self.ingest(sources=({"source_url": "https://hubcloud.example/file/1",
                              "quality": "1080p", "status": "active"},))
        link_id = self.link_ids()[0]
        for i in range(49):
            self.report(link_id, f"{i:064d}", False, at=self.FIXED - 1800)
        self.assertEqual(self.data()["anomalies"]["flood_flags"], [])
        self.report(link_id, "f" * 64, False, at=self.FIXED - 1800)
        flags = self.data()["anomalies"]["flood_flags"]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["reports_1h"], 50)
        self.assertEqual(flags[0]["failure_rate_1h"], 1.0)

    def test_quarantine_is_zero_with_an_explicit_note(self):
        """No token-quarantine store exists yet (design §11.5 item 1):
        the card says 0 and says why, instead of inventing a list."""
        quarantined = self.data()["devices"]["quarantined"]
        self.assertEqual(quarantined["count"], 0)
        self.assertEqual(quarantined["tokens"], [])
        self.assertIn("not yet implemented", quarantined["note"])

    # ── route + page ─────────────────────────────────────────────────────
    def test_the_route_serves_the_section_and_the_page_renders_it(self):
        """`GET /admin/api/probe` answers the section, and the full
        page carries the card with its editable controls and the
        Focus shortcut — the section is visible, not just routable."""
        data = self.route()
        self.assertTrue(data["available"])
        self.assertEqual({field["key"] for field in data["controls"]},
                         set(admin_panel._PROBE_MONITOR_KEYS))
        page = self.page()
        self.assertIn("Device prober", page)
        self.assertIn('data-key="probe_enabled"', page)
        self.assertIn("saveProbeFocus", page)
        self.assertIn("Focus this work", page)

    # ── controls agree with the write path ───────────────────────────────
    def test_a_saved_knob_is_reflected_in_monitoring(self):
        """The card reads the live row fresh: a knob saved through the
        panel is the knob the monitoring shows, and the config
        version moves with it."""
        status, _type, _raw = self.save({"probe_batch_size": 25})
        self.assertEqual(status, 200)
        data = self.data()
        self.assertEqual(data["status"]["config"]["batch_size"], 25)
        self.assertEqual(data["status"]["config_version"], 1)

    def test_a_bad_value_is_refused_and_leaves_the_status_unchanged(self):
        """The controls refuse what the write path refuses: a bad enum
        and a number past its ceiling change nothing the card shows."""
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_frequency": "hourly"})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_batch_size": 500})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        config = self.data()["status"]["config"]
        self.assertEqual(config["frequency"], "daily")
        self.assertEqual(config["batch_size"], 10)

    def test_a_hostname_target_is_never_printed(self):
        """The write path refuses a needle hostname as a target, so it
        can never be stored through the panel — and if one ever reached
        the row another way, every read scrubs it. Both halves are
        asserted: the refusal, and the scrub on a directly-stored
        needle."""
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_assign_policy": "host",
                        "probe_assign_target": "hubcloud"})
        self.assertIsNone(saved)
        self.assertTrue(errors)
        self.assertEqual(self.data()["status"]["config"]["assign_target"], "")
        # A non-needle target saves fine.
        saved, errors = admin_panel._save_monetization(
            self.conn, {"probe_assign_policy": "host",
                        "probe_assign_target": "cdn.example"})
        self.assertIsNotNone(saved)
        self.assertFalse(errors)
        self.assertEqual(self.data()["status"]["config"]["assign_target"],
                         "cdn.example")
        # If a needle ever reached the row another way, every read
        # scrubs it — the stored value is the needle, the bodies are not.
        self.conn.execute(
            "UPDATE app_remote_config SET probe_assign_target = 'hubcloud'"
            " WHERE id = 1")
        self.conn.commit()
        with admin_panel._session(self.db_path) as conn:
            stored = admin_panel._read_monetization(conn)["probe_assign_target"]
        self.assertEqual(stored, "hubcloud")
        data = self.route()
        self.assertEqual(data["status"]["config"]["assign_target"], "")
        self.assertNotIn("hubcloud", json.dumps(data))
        self.assertNotIn("hubcloud", self.page())


class Fleet(Fixture):
    """The Scraper Management card, its queue action and its audit journal.

    The panel's wider promise is that JSON bodies carry no provenance; the fleet
    is the one card whose HTML may name the engines the operator configured, so
    both halves are asserted here: the JSON screen stays opaque, the loopback page
    names the 30 configured crawlers, and a run can only be queued for a handle
    that maps onto that fixed tuple.
    """

    ACTION = admin_panel.RUN_SCRAPER_PATH

    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        self.status_dir = Path(self.tmp.name)
        for patcher in (
                mock.patch.object(admin_panel, "_status_dir",
                                  lambda: self.status_dir),
                mock.patch.object(admin_panel, "_running_sites", lambda: set())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, path="/admin/api/fleet"):
        return admin_panel.route_get(path, {}, db_path=self.db_path,
                                     peer_address="127.0.0.1",
                                     token_header=f"Bearer {TOKEN}")

    def payload(self, path="/admin/api/fleet"):
        status, _type, raw = self.get(path)
        self.assertEqual(status, 200, raw[:200])
        return json.loads(raw.decode("utf-8"))

    def post(self, body, peer="127.0.0.1", header=f"Bearer {TOKEN}",
             path=None, db_path=None):
        return admin_panel.route_post(path or self.ACTION, {}, db_path=db_path or self.db_path,
                                      peer_address=peer, token_header=header,
                                      body=body)

    def crawler_for(self, site):
        return next(crawler for crawler, name in admin_panel._CRAWLER_SITES.items()
                    if name == site)

    def test_the_fleet_is_exactly_the_thirty_one_configured_crawlers(self):
        data = self.payload()
        self.assertEqual(data["total"], 31)
        self.assertEqual(len(data["crawlers"]), 31)
        self.assertEqual([row["crawler_id"] for row in data["crawlers"]],
                         [f"crawler-{i:02d}" for i in range(1, 32)])
        self.assertEqual(len(set(admin_panel.FLEET_SITES)), 31)
        # B3: the original 18 keep their handles — crawler-01..18 mean the
        # same sites they always did; the 12 new sites append after them.
        self.assertEqual(admin_panel._CRAWLER_SITES["crawler-01"], "10xflix")
        self.assertEqual(admin_panel._CRAWLER_SITES["crawler-18"], "world4ufree")
        self.assertEqual(admin_panel._CRAWLER_SITES["crawler-19"], "harpalgeo")
        self.assertEqual(admin_panel._CRAWLER_SITES["crawler-30"], "hindianimeszone")
        # Phase C (2026-12-10): movies4u appends last — no handle moves.
        self.assertEqual(admin_panel._CRAWLER_SITES["crawler-31"], "movies4u")

    def test_the_fleet_json_names_no_site_and_no_url(self):
        """The JSON screen is a machine surface like every other: handles only.
        A client that is not the loopback HTML page cannot learn the fleet."""
        self.ingest()
        blob = json.dumps(self.payload()).lower()
        for site in admin_panel.FLEET_SITES:
            self.assertNotIn(site, blob)
        for key in redact.PROVENANCE:
            self.assertNotIn(f'"{key}"', blob, key)

    def test_the_html_card_names_the_fleet_and_offers_both_actions(self):
        status, _type, raw = admin_panel.route_get(
            "/admin", {}, db_path=self.db_path, peer_address="127.0.0.1",
            token_header=f"Bearer {TOKEN}")
        self.assertEqual(status, 200, raw[:200])
        page = raw.decode("utf-8")
        for site in admin_panel.FLEET_SITES:
            self.assertIn(site, page)
        for label in ("Scraper management", "Recent scraper audit", "Sync now",
                      "Crawl", "Maintenance Mode", "Pure Cinema", "Chromecast",
                      "Background Downloads", "JazzCash Merchant Till ID",
                      "EasyPaisa Mobile Number", "Raast Instant ID"):
            self.assertIn(label, page, label)
        self.assertIn('id="crawl-limit"', page)
        self.assertIn(admin_panel.RUN_SCRAPER_PATH, page)
        self.assertNotIn(TOKEN, page, "the page embedded the bearer token")

    def test_a_status_file_drives_last_sync_and_progress(self):
        (self.status_dir / "vegamovies_status.json").write_text(json.dumps({
            "completed": 4, "total": 10, "failed": 1, "releases": 4,
            "sources": 9, "updated_at": "2026-10-27T00:00:00Z",
        }), encoding="utf-8")
        crawler = self.crawler_for("vegamovies")
        row = next(item for item in self.payload()["crawlers"]
                   if item["crawler_id"] == crawler)
        self.assertEqual((row["done"], row["total"], row["failed"]), (4, 10, 1))
        self.assertEqual(row["percent"], 40)
        self.assertEqual(row["last_sync_at"], 1793059200)
        self.assertEqual(row["state"], "idle")

    def test_a_running_process_is_reported_active(self):
        with mock.patch.object(admin_panel, "_running_sites",
                               lambda: {"vegamovies"}):
            crawler = self.crawler_for("vegamovies")
            data = self.payload()
        row = next(item for item in data["crawlers"]
                   if item["crawler_id"] == crawler)
        self.assertEqual(row["state"], "active")
        self.assertEqual(data["active"], 1)

    def test_a_valid_sync_or_crawl_is_queued_and_audited(self):
        calls = []

        def fake_spawn(site, mode, limit, crawler_id, audit_id, db_path):
            calls.append((site, mode, limit, crawler_id, audit_id))
            return 4321

        with mock.patch.object(admin_panel, "_spawn_fleet_run", fake_spawn):
            for site, mode in (("katmoviehd", "sync"), ("vegamovies", "crawl")):
                crawler = self.crawler_for(site)
                status, _type, raw = self.post(
                    {"crawler": crawler, "mode": mode, "limit": 7})
                self.assertEqual(status, 202, raw[:200])
                body = json.loads(raw.decode())
                self.assertTrue(body["accepted"])
                self.assertEqual(body["job"]["crawler_id"], crawler)
                self.assertEqual(body["job"]["action"], mode)
            audit = self.payload()["recent_audit"]
        self.assertEqual([(c[0], c[1], c[2]) for c in calls],
                         [("katmoviehd", "sync", 7), ("vegamovies", "crawl", 7)])
        self.assertEqual([row["action"] for row in audit], ["crawl", "sync"])
        self.assertEqual([row["crawler_id"] for row in audit],
                         [self.crawler_for("vegamovies"),
                          self.crawler_for("katmoviehd")])

    def test_a_bad_handle_mode_limit_or_extra_key_is_refused_before_any_spawn(self):
        called = []
        with mock.patch.object(admin_panel, "_spawn_fleet_run",
                               lambda *a, **k: called.append(a) or 1):
            for body in ({"crawler": "crawler-99"},
                         {"crawler": "vegamovies"},          # name is not a handle
                         {"crawler": "crawler-01", "mode": "nuke"},
                         {"crawler": "crawler-01", "limit": 0},
                         {"crawler": "crawler-01", "limit": 5000},
                         {"crawler": "crawler-01", "limit": "seven"},
                         {"crawler": "crawler-01", "limit": True},
                         {"crawler": "crawler-01", "extra": "x"}):
                status, content_type, raw = self.post(body)
                self.assertEqual(status, 400, (body, raw[:200]))
                self.assertEqual(content_type, admin_panel.CONTENT_PROBLEM)
                self.assertEqual(json.loads(raw)["code"], "invalid_params")
        self.assertEqual(called, [])
        self.assertEqual(self.payload()["recent_audit"], [])

    def test_the_action_is_gated_like_every_other_admin_route(self):
        body = {"crawler": "crawler-01", "mode": "sync"}
        with mock.patch.object(admin_panel, "_spawn_fleet_run",
                               lambda *a, **k: 1):
            self.assertEqual(self.post(body, peer="10.0.0.5")[0], 403)
            self.assertEqual(self.post(body, header="Bearer wrong")[0], 401)
        self.assertEqual(self.payload()["recent_audit"], [])

    def test_a_crawler_with_a_live_run_is_not_queued_twice(self):
        crawler = self.crawler_for("vegamovies")
        with mock.patch.object(admin_panel, "_running_sites",
                               lambda: {"vegamovies"}):
            status, _type, raw = self.post({"crawler": crawler, "mode": "sync"})
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("in progress", json.loads(raw)["detail"])
        self.assertEqual(self.payload()["recent_audit"], [])

    def test_a_spawn_failure_is_recorded_and_never_echoes_the_exception(self):
        crawler = self.crawler_for("rogmovies")

        def boom(*_args, **_kwargs):
            raise OSError("secret /srv/path/leak")

        with mock.patch.object(admin_panel, "_spawn_fleet_run", boom):
            status, _type, raw = self.post({"crawler": crawler, "mode": "crawl"})
        self.assertEqual(status, 500)
        self.assertNotIn("secret", raw.decode())
        row = self.payload()["recent_audit"][0]
        self.assertEqual(row["status"], "failed")

    def test_every_crawler_has_a_fixed_command_in_both_modes(self):
        for site in admin_panel.FLEET_SITES:
            for mode in admin_panel.FLEET_MODES:
                command = admin_panel._fleet_command(site, mode, 5)
                self.assertIsInstance(command, list)
                self.assertEqual(command[0], admin_panel.sys.executable)
                self.assertNotIn(";", command)
                self.assertTrue(command[1].endswith((".py",)))
                for piece in command:
                    self.assertNotIn(" ", piece)
        self.assertEqual(admin_panel._fleet_command("multimovies", "crawl", 5)[2:],
                         ["--limit-roots", "5"])
        with self.assertRaises(ValueError):
            admin_panel._fleet_command("not-a-site", "sync", 5)

    def test_the_public_remote_config_carries_no_fleet_data(self):
        with admin_panel._session(self.db_path) as conn:
            public = admin_panel.remote_config(conn)
        blob = json.dumps(public).lower()
        self.assertNotIn("crawler", blob)
        for site in admin_panel.FLEET_SITES:
            self.assertNotIn(site, blob)

    def test_the_public_remote_config_carries_config_version(self):
        """The version the v2 panel stamps onto the served row on every
        catalog write, so a phone can tell which publish it is serving.
        0 on a row that predates stamping; the stamped value after.

        PNL-01 D7: the table is created by the startup migration
        (`ensure_monetization_schema`), which also creates the
        config_version column defaulting to 0 — reads never migrate."""
        with admin_panel._session(self.db_path) as conn:
            admin_panel.ensure_monetization_schema(conn)
            public = admin_panel.remote_config(conn)
        self.assertEqual(public["config_version"], 0)
        with admin_panel._session(self.db_path) as conn:
            conn.execute("UPDATE app_remote_config SET config_version=7 WHERE id=1")
            conn.commit()
            stamped = admin_panel.remote_config(conn)
        self.assertEqual(stamped["config_version"], 7)

    def test_the_body_actions_consume_a_body(self):
        self.assertTrue(admin_panel.takes_body(admin_panel.RUN_SCRAPER_PATH))
        self.assertTrue(admin_panel.takes_body(admin_panel.SAVE_MONETIZATION_PATH))
        self.assertTrue(admin_panel.takes_body(admin_panel.TRIGGER_REQUEST_CRAWL_PATH))
        self.assertTrue(admin_panel.takes_body(admin_panel.REQUEST_INDEXED_PATH))
        self.assertTrue(admin_panel.takes_body(admin_panel.REQUEST_DECLINED_PATH))
        self.assertFalse(admin_panel.takes_body("/admin/api/links/1/evidence"))


class Requests(Fixture):
    """The movie-request queue: list, trigger one bounded sync, close the row.

    The trigger is the honest half of the page: it queues one run for one site
    the operator picks, through the same `_queue_crawler_run` the fleet page
    uses — it never claims to search all 30 scrapers for the title.
    """

    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"RADD_ADMIN_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        self.state = Path(self.tmp.name) / "user_state.db"
        self.state_conn = accounts.connect(self.state)
        self.addCleanup(self.state_conn.close)
        engagement.connect(self.state).close()
        self.key = accounts.new_sync_key()
        self.account_id = accounts.create_account(
            self.state_conn, key=self.key)["account_id"]
        engagement.grant_coins(self.state_conn, self.account_id, amount=1000,
                               reason="admin_grant",
                               idempotency_key="fund-requests")
        self.request_id = engagement.request_movie(
            self.state_conn, self.account_id, title="Dune: Part Three",
            notes="please")["id"]
        for patcher in (mock.patch.object(admin_panel, "_running_sites",
                                          lambda: set()),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, path, peer="127.0.0.1", header=f"Bearer {TOKEN}"):
        return admin_panel.route_get(path, {}, db_path=self.db_path,
                                     peer_address=peer, token_header=header,
                                     state_db_path=self.state)

    def payload(self, path):
        status, _type, raw = self.get(path)
        self.assertEqual(status, 200, raw[:200])
        return json.loads(raw.decode("utf-8"))

    def post(self, path, body, peer="127.0.0.1", header=f"Bearer {TOKEN}"):
        return admin_panel.route_post(path, {}, db_path=self.db_path,
                                      peer_address=peer, token_header=header,
                                      body=body, state_db_path=self.state)

    def csrf(self, action, request_id):
        return admin_panel._csrf_token(action, request_id)

    def crawler_for(self, site):
        return next(handle for handle, name
                    in admin_panel._CRAWLER_SITES.items() if name == site)

    def status_of(self, request_id):
        row = self.state_conn.execute(
            "SELECT status FROM movie_requests WHERE id = ?",
            (request_id,)).fetchone()
        return str(row["status"])

    def audit(self):
        with admin_panel._session(self.db_path) as conn:
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name = 'admin_fleet_audit'").fetchone()
            if exists is None:
                return []
            return conn.execute(
                "SELECT crawler_id, action, status FROM admin_fleet_audit"
                " ORDER BY id").fetchall()

    def trigger_body(self, request_id=None, site="multimovies", **extra):
        body = {"request_id": str(request_id or self.request_id),
                "crawler": self.crawler_for(site),
                "mode": "sync", "limit": 25,
                "csrf": self.csrf("trigger-request-crawl",
                                  request_id or self.request_id)}
        body.update(extra)
        return body

    def mark_body(self, segment, request_id=None, **extra):
        target = request_id or self.request_id
        body = {"request_id": str(target),
                "csrf": self.csrf(segment, target)}
        body.update(extra)
        return body

    # ── the screen ───────────────────────────────────────────────────────
    def test_the_json_screen_lists_the_open_request_with_its_balance(self):
        data = self.payload("/admin/api/requests")
        self.assertTrue(data["available"])
        self.assertEqual(data["open_count"], 1)
        row = data["open"][0]
        self.assertEqual(row["title"], "Dune: Part Three")
        self.assertEqual(row["status"], "open")
        self.assertEqual(row["balance"], 700)
        self.assertTrue(str(row["hint"]).startswith("acct-"))
        self.assertEqual(data["recent"][0]["id"], self.request_id)
        blob = json.dumps(data).lower()
        for site in admin_panel.FLEET_SITES:
            self.assertNotIn(site, blob)
        self.assertEqual([row["crawler_id"] for row in data["crawlers"]],
                         [f"crawler-{i:02d}" for i in range(1, 32)])

    def test_the_html_page_lists_the_request_and_offers_all_three_actions(self):
        status, content_type, raw = self.get("/admin/requests")
        self.assertEqual(status, 200, raw[:200])
        self.assertEqual(content_type, admin_panel.CONTENT_HTML)
        text = raw.decode("utf-8")
        self.assertIn("Dune: Part Three", text)
        self.assertIn("Trigger crawler", text)
        self.assertIn("Indexed", text)
        self.assertIn("Decline", text)
        self.assertIn("does not search", text)
        self.assertIn("multimovies", text)

    def test_the_page_is_not_mounted_on_the_public_port(self):
        import viewer
        self.assertTrue(admin_panel.ADMIN_PREFIX
                        in viewer.OPERATOR_ONLY_PREFIXES)

    # ── the trigger ──────────────────────────────────────────────────────
    def test_a_trigger_queues_one_bounded_sync_for_the_picked_site(self):
        calls = []

        def fake_spawn(site, mode, limit, crawler_id, audit_id, db_path):
            calls.append((site, mode, limit, crawler_id, audit_id))
            return 4321

        with mock.patch.object(admin_panel, "_spawn_fleet_run", fake_spawn):
            status, _type, raw = self.post(
                admin_panel.TRIGGER_REQUEST_CRAWL_PATH, self.trigger_body())
        self.assertEqual(status, 200, raw[:200])
        body = json.loads(raw.decode())
        self.assertTrue(body["ok"])
        # The receipt carries the handle only, like the fleet receipt: a site
        # name in a JSON body would fail the whole answer closed.
        self.assertEqual(body["crawler_id"], self.crawler_for("multimovies"))
        self.assertNotIn("site", body)
        self.assertIsInstance(body["audit_id"], int)
        self.assertEqual(calls, [("multimovies", "sync", 25,
                                  self.crawler_for("multimovies"),
                                  body["audit_id"])])
        self.assertEqual(
            [(row["crawler_id"], row["action"], row["status"])
             for row in self.audit()],
            [(self.crawler_for("multimovies"), "sync", "running")])
        # The trigger never closes the request by itself.
        self.assertEqual(self.status_of(self.request_id), "open")

    def test_a_trigger_for_a_busy_site_is_refused_before_any_spawn(self):
        called = []
        with mock.patch.object(admin_panel, "_running_sites",
                               lambda: {"multimovies"}):
            with mock.patch.object(admin_panel, "_spawn_fleet_run",
                                   lambda *a, **k: called.append(a) or 1):
                status, _type, raw = self.post(
                    admin_panel.TRIGGER_REQUEST_CRAWL_PATH, self.trigger_body())
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("in progress", json.loads(raw)["detail"])
        self.assertEqual(called, [])
        self.assertEqual(self.audit(), [])

    def test_a_trigger_with_a_bad_handle_token_or_extra_key_is_refused(self):
        with mock.patch.object(admin_panel, "_spawn_fleet_run",
                               lambda *a, **k: 1):
            for body, code in (
                    (self.trigger_body(crawler="crawler-99"), "invalid_params"),
                    (self.trigger_body(crawler="multimovies"), "invalid_params"),
                    (self.trigger_body(csrf="nope"), "forbidden"),
                    (self.trigger_body(extra="x"), "invalid_params")):
                status, _type, raw = self.post(
                    admin_panel.TRIGGER_REQUEST_CRAWL_PATH, body)
                self.assertEqual(status, 400 if code == "invalid_params" else 403,
                                 (body, raw[:200]))
                self.assertEqual(json.loads(raw)["code"], code)
            missing = self.trigger_body(request_id=9999)
            status, _type, raw = self.post(
                admin_panel.TRIGGER_REQUEST_CRAWL_PATH, missing)
            self.assertEqual(status, 404, raw[:200])
        self.assertEqual(self.audit(), [])

    def test_a_trigger_for_a_closed_request_is_refused(self):
        self.post(admin_panel.REQUEST_INDEXED_PATH,
                  self.mark_body("mark-request-indexed"))
        self.assertEqual(self.status_of(self.request_id), "indexed")
        with mock.patch.object(admin_panel, "_spawn_fleet_run",
                               lambda *a, **k: 1):
            status, _type, raw = self.post(
                admin_panel.TRIGGER_REQUEST_CRAWL_PATH, self.trigger_body())
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("already closed", json.loads(raw)["detail"])
        self.assertEqual(self.audit(), [])

    def test_the_trigger_form_post_answers_with_the_refreshed_page(self):
        body = self.trigger_body()
        body["_form"] = "1"
        with mock.patch.object(admin_panel, "_spawn_fleet_run",
                               lambda *a, **k: 4321):
            status, content_type, raw = self.post(
                admin_panel.TRIGGER_REQUEST_CRAWL_PATH, body)
        self.assertEqual(status, 200, raw[:200])
        self.assertEqual(content_type, admin_panel.CONTENT_HTML)
        self.assertIn("crawl queued for multimovies", raw.decode("utf-8"))

    # ── the closes ───────────────────────────────────────────────────────
    def test_marking_indexed_closes_the_row_and_a_second_mark_changes_nothing(self):
        status, _type, raw = self.post(
            admin_panel.REQUEST_INDEXED_PATH,
            self.mark_body("mark-request-indexed"))
        self.assertEqual(status, 200, raw[:200])
        review = json.loads(raw.decode())["review"]
        self.assertEqual(review, {"id": self.request_id, "status": "indexed",
                                  "changed": True})
        self.assertEqual(self.status_of(self.request_id), "indexed")
        status, _type, raw = self.post(
            admin_panel.REQUEST_DECLINED_PATH,
            self.mark_body("mark-request-declined"))
        self.assertEqual(status, 200, raw[:200])
        review = json.loads(raw.decode())["review"]
        self.assertEqual(review, {"id": self.request_id, "status": "indexed",
                                  "changed": False})
        self.assertEqual(self.status_of(self.request_id), "indexed")

    def test_marking_declined_closes_the_row(self):
        status, _type, raw = self.post(
            admin_panel.REQUEST_DECLINED_PATH,
            self.mark_body("mark-request-declined"))
        self.assertEqual(status, 200, raw[:200])
        self.assertEqual(json.loads(raw.decode())["review"]["status"], "declined")
        self.assertEqual(self.status_of(self.request_id), "declined")

    def test_a_wrong_token_cannot_probe_for_a_row(self):
        missing = _without_request_id(self.post(
            admin_panel.REQUEST_INDEXED_PATH,
            self.mark_body("mark-request-indexed", request_id=9999,
                           csrf="nope")))
        real = _without_request_id(self.post(
            admin_panel.REQUEST_INDEXED_PATH,
            self.mark_body("mark-request-indexed", csrf="nope")))
        self.assertEqual(missing, real)
        self.assertEqual(missing[0], 403)

    def test_the_review_form_post_answers_with_the_refreshed_page(self):
        body = self.mark_body("mark-request-indexed")
        body["_form"] = "1"
        status, content_type, raw = self.post(
            admin_panel.REQUEST_INDEXED_PATH, body)
        self.assertEqual(status, 200, raw[:200])
        self.assertEqual(content_type, admin_panel.CONTENT_HTML)
        self.assertIn("marked indexed", raw.decode("utf-8"))

    # ── the gate ─────────────────────────────────────────────────────────
    def test_a_remote_peer_never_sees_the_queue_or_closes_a_row(self):
        refused = self.get("/admin/requests", peer="203.0.113.9")
        self.assertEqual(refused[0], 403)
        self.assertNotIn("Dune", refused[2].decode())
        refused = self.post(admin_panel.REQUEST_INDEXED_PATH,
                            self.mark_body("mark-request-indexed"),
                            peer="10.0.0.5")
        self.assertEqual(refused[0], 403)
        self.assertEqual(self.status_of(self.request_id), "open")


def _without_request_id(triple):
    """A refusal with its per-call id removed, so two answers can be compared for
    equality of *information* rather than equality of a random token."""
    status, content_type, raw = triple
    try:
        body = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return status, content_type, raw
    body.pop("request_id", None)
    return status, content_type, json.dumps(body, sort_keys=True).encode("utf-8")


class OperatorLogin(unittest.TestCase):
    """The human credential, as plain calls: no port, no database, no catalog read.

    These are the four answers the landing review asked for, written down as
    refusals rather than as prose: what is stored (a salted KDF digest), what a failed
    attempt costs (a rate bucket plus one derive, and nothing at all once locked),
    whether the cookie reopened the token-free `/` on the operator port (it did not),
    and where escaping is decided (the guard in `test_html_escape_guard.py`).

    Behaviour tests mint a **pbkdf2** digest at the lowest round count
    `parse_password_hash` accepts, because a suite that pays a full scrypt derive per
    assertion is a suite that will get deleted for being slow. The one place the real
    default parameters are proved is `test_the_stored_form_is_a_salted_kdf_digest`,
    and it pays that cost once.
    """

    NAME = "rehan"
    PASSWORD = "correct horse operator"
    SESSION_KEY = "session-signing-key-for-tests"

    def setUp(self):
        admin_panel.reset_login_lockouts()
        self.addCleanup(admin_panel.reset_login_lockouts)
        self.hash = admin_panel.mint_password_hash(
            self.PASSWORD, kdf="pbkdf2-sha256", rounds=1_000)
        # Empty strings, not absent keys: every secret here is read as
        # `os.environ.get(NAME) or ""`, so "" is genuinely "not configured" and the
        # patch reverts cleanly whatever the surrounding suite left in the shell.
        patcher = mock.patch.dict("os.environ", {
            admin_panel.PASSWORD_HASH_ENV: self.hash,
            admin_panel.ADMIN_USERNAME_ENV: self.NAME,
            admin_panel.SESSION_SECRET_ENV: self.SESSION_KEY,
            admin_panel.TOKEN_ENV: "",
            admin_panel.PLAINTEXT_PASSWORD_ENV: "",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def attempt(self, username=None, password=None, **kw):
        kw.setdefault("peer_address", "127.0.0.1")
        return admin_panel.authenticate(self.NAME if username is None else username,
                                        self.PASSWORD if password is None else password,
                                        **kw)

    # ── (a) what is stored ────────────────────────────────────────────────── #

    def test_the_stored_form_is_a_salted_kdf_digest_and_never_the_password(self):
        spec = admin_panel.mint_password_hash(self.PASSWORD)
        self.assertTrue(spec.startswith(f"$scrypt$N={admin_panel.SCRYPT_N},"
                                        f"r={admin_panel.SCRYPT_R},"
                                        f"p={admin_panel.SCRYPT_P}$"), spec)
        self.assertNotIn(self.PASSWORD, spec)
        parsed = admin_panel.parse_password_hash(spec)
        self.assertEqual(admin_panel.SALT_BYTES, len(parsed["salt"]))
        self.assertEqual(admin_panel.DK_BYTES, len(parsed["dk"]))
        self.assertTrue(admin_panel.verify_password(self.PASSWORD, spec))
        self.assertFalse(admin_panel.verify_password(self.PASSWORD + "x", spec))
        # A fresh salt per mint, so two operators who choose the same password do not
        # store the same string and nobody can pre-compute a table against this box.
        other = admin_panel.mint_password_hash(self.PASSWORD)
        self.assertNotEqual(spec, other)
        self.assertTrue(admin_panel.verify_password(self.PASSWORD, other))

    def test_a_deployer_who_sets_only_a_plaintext_password_gets_503_not_a_weaker_compare(self):
        """`RADD_ADMIN_PASSWORD` is refused, never read. The fallback that "convenience"
        configs expect — compare the env plaintext if no hash is set — is precisely the
        unsalted compare the landing review said was a refusal, not a merge."""
        with mock.patch.dict("os.environ", {admin_panel.PASSWORD_HASH_ENV: "",
                                            admin_panel.PLAINTEXT_PASSWORD_ENV:
                                                self.PASSWORD}):
            self.assertEqual("", admin_panel.password_hash_spec())
            ok, refusal, cookie = self.attempt()
        self.assertFalse(ok)
        self.assertEqual(503, refusal[0])
        self.assertIsNone(cookie)

    def test_the_password_hash_can_never_be_used_as_a_machine_credential(self):
        """The stored digest is a legitimate session key and a legitimate environment
        entry; if it also satisfied `Bearer`, one readable env dump would hand out a
        token that works in every tool, and a rotated token would silently still work."""
        self.assertEqual("", admin_panel.bearer_secret())
        self.assertFalse(admin_panel.bearer_matches(f"Bearer {self.hash}"))
        self.assertEqual(self.SESSION_KEY, admin_panel.session_signing_secret())
        refusal = admin_panel._gate("127.0.0.1", f"Bearer {self.hash}")
        self.assertIsNotNone(refusal)
        self.assertEqual(401, _without_request_id(refusal)[0])

    def test_parse_password_hash_refuses_every_malformed_shape_without_raising(self):
        junk = ["", "   ", "hunter2", "$", "$$", "$scrypt$",
                "$scrypt$N=16384,r=8,p=1$AAAA", "$pbkdf2-sha256$999$AAAA$BBBB",
                "$md5$1$AAAAAAAA$BBBBBBBB", "$scrypt$N=3,r=8,p=1$AAAAAAAA$BBBBBBBB",
                "$scrypt$N=0,r=8,p=1$AAAAAAAA$BBBBBBBB",
                "$scrypt$N=16384,r=8,p=1$AAA$BBB", "$scrypt$r=8$AAAAAAAA$BBBBBBBB"]
        for spec in junk:
            with self.subTest(spec=spec):
                self.assertIsNone(admin_panel.parse_password_hash(spec))
                self.assertFalse(admin_panel.verify_password(self.PASSWORD, spec))

    # ── (b) what a failed attempt costs ───────────────────────────────────── #

    def test_a_wrong_password_a_wrong_username_and_no_password_answer_the_same_bytes(self):
        answers = [_without_request_id(self.attempt(**case)[1]) for case in (
            {"password": "not-it"}, {"username": "someone-else"},
            {"password": ""}, {"username": "", "password": ""})]
        self.assertEqual(401, answers[0][0])
        self.assertEqual([answers[0]] * 4, answers,
                         "a refusal now says which half was wrong")

    def test_five_wrong_answers_lock_the_name_and_the_sixth_never_derives(self):
        for index in range(admin_panel.LOGIN_FAIL_LIMIT):
            ok, refusal, _cookie = self.attempt(password=f"wrong-{index}", now=1_000.0)
            self.assertFalse(ok, index)
            self.assertEqual(401, refusal[0], index)
        with mock.patch.object(admin_panel, "verify_password",
                               side_effect=AssertionError("derived while locked")):
            ok, refusal, cookie = self.attempt(now=1_001.0)
        self.assertFalse(ok)
        self.assertEqual(429, refusal[0])
        self.assertIsNone(cookie)
        self.assertIn(b"Too many failed attempts", refusal[2])

    def test_the_lockout_expires_by_itself_and_a_success_clears_the_counter(self):
        for index in range(admin_panel.LOGIN_FAIL_LIMIT):
            self.attempt(password=f"wrong-{index}", now=1_000.0)
        self.assertEqual(429, self.attempt(now=1_001.0)[1][0])
        later = 1_000.0 + admin_panel.LOGIN_LOCK_SECONDS + 1
        self.assertEqual(401, self.attempt(password="still-wrong", now=later)[1][0],
                         "waiting out the window left the name one keystroke from a "
                         "second lockout")
        ok, refusal, _cookie = self.attempt(now=later + 1)
        self.assertTrue(ok)
        for index in range(admin_panel.LOGIN_FAIL_LIMIT - 1):
            self.assertEqual(401, self.attempt(password=f"again-{index}",
                                               now=later + 2)[1][0], index)

    def test_the_login_route_pays_into_a_rate_bucket_as_much_as_the_lockout_does(self):
        """The lockout is per *username* and the bucket is per *address*: a caller
        cycling through names must still be stopped. An unbucketed login route is a
        brute-force door, and this is the door."""
        for path in (admin_panel.LOGIN_PATH, admin_panel.OPERATOR_LOGIN_PATH,
                     admin_panel.LOGOUT_PATH, admin_panel.OPERATOR_LOGOUT_PATH):
            # `_bucket_for` reads no handler state, so it is asked directly rather
            # than through a socket: the route must be named before any request is.
            self.assertEqual("auth", viewer.DashboardHandler._bucket_for(
                None, path, "POST"), path)
            self.assertEqual("auth", viewer.DashboardHandler._bucket_for(
                None, path, "GET"), path)
        limit, window = redact.BUCKET_LIMITS["auth"]
        self.assertLessEqual(limit, 10, limit)
        self.assertLessEqual(window, 60.0, window)
        limiter = redact.RateLimiter()
        verdicts = [limiter.check("auth", "bucket-probe") for _ in range(limit)]
        self.assertTrue(all(v["allowed"] for v in verdicts))
        stalled = limiter.check("auth", "bucket-probe")
        self.assertFalse(stalled["allowed"])
        self.assertGreater(stalled["retry_after"], 0)
        # A different address keeps its own budget: one operator's proxy must not
        # lock out the next one on the strength of a shared counter.
        self.assertTrue(limiter.check("auth", "other-probe")["allowed"])

    def test_a_wrong_username_still_pays_for_the_derive(self):
        """The point of running the KDF before the username compare is that nothing
        about the name is measurable: bytes, headers and cost are the same answer for
        "no such operator" and "wrong password". If anyone reorders this to save a
        millisecond, this test says so."""
        calls = []
        real = admin_panel.verify_password

        def counted(password, spec):
            calls.append(password)
            return real(password, spec)

        with mock.patch.object(admin_panel, "verify_password", side_effect=counted):
            self.assertEqual(401, self.attempt(username="nobody-here")[1][0])
            self.assertEqual(401, self.attempt(password="not-it")[1][0])
        self.assertEqual(2, len(calls), calls)
        self.assertEqual([self.PASSWORD, "not-it"], calls,
                         "one of these two attempts skipped the KDF, so the wall "
                         "clock now distinguishes the name from the password")

    # ── (c) the session, and the port it may not reopen ───────────────────── #

    def test_the_session_cookie_carries_the_attributes_it_is_documented_with(self):
        ok, _refusal, cookie = self.attempt()
        self.assertTrue(ok)
        self.assertIn(f"{admin_panel.OPERATOR_COOKIE}=", cookie)
        for attribute in admin_panel.OPERATOR_COOKIE_ATTRS.split("; "):
            self.assertIn(attribute, cookie, cookie)
        self.assertIn(f"Max-Age={admin_panel.OPERATOR_SESSION_TTL}", cookie)
        self.assertNotIn("Secure", cookie,
                         "this deployment is plain HTTP; the mitigation is the proxy "
                         "refusal in viewer.py, not a flag that would break the panel")
        self.assertNotIn(self.PASSWORD, cookie)

    def test_a_session_value_expires_and_a_forged_expiry_breaks_the_signature(self):
        minted = admin_panel.mint_operator_session(self.SESSION_KEY, now=1_000.0)
        self.assertTrue(admin_panel.operator_session_valid(minted, self.SESSION_KEY,
                                                           now=1_000.0))
        expiry, _, signature = minted.partition(".")
        self.assertFalse(admin_panel.operator_session_valid(
            minted, self.SESSION_KEY, now=1_000.0 + admin_panel.OPERATOR_SESSION_TTL + 1))
        forged = f"{int(expiry) + 10_000}.{signature}"
        self.assertFalse(admin_panel.operator_session_valid(forged, self.SESSION_KEY,
                                                            now=1_000.0))
        self.assertFalse(admin_panel.operator_session_valid(minted, "another-key",
                                                            now=1_000.0))
        self.assertFalse(admin_panel.operator_session_valid(minted, "", now=1_000.0))
        for junk in ("", ".", "abc.def", "9999999999.", "x" * 4):
            self.assertFalse(admin_panel.operator_session_valid(junk, self.SESSION_KEY,
                                                                now=1_000.0), junk)

    def test_the_operator_port_still_refuses_everything_without_a_credential(self):
        """Gate (c). The measured defect was `/` on 8081 answering 200 with no token;
        a cookie session must not have reopened it, and it did not: the gate is the
        same call for every path on that port, and `/` has no exemption."""
        refusal, minted = admin_panel.gate_operator_port("127.0.0.1")
        self.assertIsNotNone(refusal)
        self.assertEqual(401, _without_request_id(refusal)[0])
        self.assertIsNone(minted)
        html_refusal, _ = admin_panel.gate_operator_port("127.0.0.1", accepts_html=True)
        self.assertEqual(401, html_refusal[0])
        self.assertEqual(admin_panel.CONTENT_HTML, html_refusal[1])
        self.assertIn(b'type="password"', html_refusal[2])
        self.assertNotIn(b"admin/api", html_refusal[2],
                         "the refusal page now lists what hides behind the gate")
        self.assertEqual(401, _without_request_id(html_refusal)[0])

    def test_a_signed_in_cookie_gates_the_port_and_a_remote_peer_never_gets_in(self):
        ok, _refusal, cookie = self.attempt()
        self.assertTrue(ok)
        value = admin_panel.cookie_value(cookie, admin_panel.OPERATOR_COOKIE)
        refusal, _minted = admin_panel.gate_operator_port(
            "127.0.0.1", cookie=f"{admin_panel.OPERATOR_COOKIE}={value}")
        self.assertIsNone(refusal)
        for peer in ("10.0.0.9", "92.4.95.252", ""):
            refusal, minted = admin_panel.gate_operator_port(
                peer, cookie=f"{admin_panel.OPERATOR_COOKIE}={value}")
            self.assertEqual(403, _without_request_id(refusal)[0], peer)
            self.assertIsNone(minted, peer)

    def test_a_bearer_request_is_handed_a_session_once_and_nothing_is_in_the_url(self):
        """The existing machine credential keeps working and now also hands out the
        cookie, so a tool that speaks `Bearer` never needs a URL credential either."""
        with mock.patch.dict("os.environ", {admin_panel.TOKEN_ENV: TOKEN,
                                            admin_panel.SESSION_SECRET_ENV: ""}):
            refusal, cookie = admin_panel.gate_operator_port(
                "127.0.0.1", authorization=f"Bearer {TOKEN}")
            self.assertIsNone(refusal)
            self.assertTrue(cookie, cookie)
            value = admin_panel.cookie_value(cookie, admin_panel.OPERATOR_COOKIE)
            self.assertTrue(admin_panel.operator_session_valid(value, TOKEN))
            # The hash is not a token, so it must not take this branch either.
            refusal, minted = admin_panel.gate_operator_port(
                "127.0.0.1", authorization=f"Bearer {self.hash}")
            self.assertEqual(401, _without_request_id(refusal)[0])
            self.assertIsNone(minted)
        page = admin_panel.login_form_page(admin_panel.LOGIN_PATH)
        self.assertNotIn("?token=", page)
        self.assertNotIn("&token=", page)
        self.assertIn('method="post"', page)
        self.assertIn(f'action="{admin_panel.LOGIN_PATH}"', page)

    def test_logout_deletes_the_cookie_with_the_same_attributes_and_never_reuses_it(self):
        ok, _refusal, cookie = self.attempt()
        self.assertTrue(ok)
        _triple, headers = admin_panel.logout_response(admin_panel.LOGOUT_PATH,
                                                       peer_address="127.0.0.1")
        set_cookie = dict(headers)["Set-Cookie"]
        self.assertTrue(set_cookie.startswith(f"{admin_panel.OPERATOR_COOKIE}=; "))
        self.assertIn("Max-Age=0", set_cookie)
        self.assertTrue(set_cookie.endswith(admin_panel.OPERATOR_COOKIE_ATTRS))
        self.assertEqual(dict(headers)["Location"], admin_panel.LOGIN_PATH)
        self.assertFalse(admin_panel.operator_session_valid(
            admin_panel.cookie_value(set_cookie, admin_panel.OPERATOR_COOKIE),
            self.SESSION_KEY))
        refusal, _minted = admin_panel.gate_operator_port("127.0.0.1", cookie=set_cookie)
        self.assertEqual(401, _without_request_id(refusal)[0])

    # ── the mount's own refusals ──────────────────────────────────────────── #

    def test_the_login_page_is_reachable_without_a_credential_from_loopback_only(self):
        triple, headers = admin_panel.login_page(admin_panel.LOGIN_PATH,
                                                 peer_address="127.0.0.1")
        self.assertEqual(200, triple[0])
        self.assertIn("no-store", dict(headers)["Cache-Control"])
        self.assertIn(b"<form", triple[2])
        self.assertNotIn(self.PASSWORD, triple[2].decode("utf-8"))
        triple, _headers = admin_panel.login_page(admin_panel.LOGIN_PATH,
                                                  peer_address="203.0.113.7")
        self.assertEqual(403, triple[0])
        self.assertNotIn(b"<form", triple[2],
                         "a remote caller was handed a login box to aim a tool at")

    def test_a_login_body_with_any_extra_key_is_refused_before_it_is_checked(self):
        for body in ({"username": self.NAME, "password": self.PASSWORD, "admin": True},
                     {"username": self.NAME, "password": self.PASSWORD, "token": "x"},
                     {"password": self.PASSWORD, "role": "owner"},
                     "not-a-dict", None):
            with self.subTest(body=body):
                triple, headers = admin_panel.login_submit(
                    admin_panel.LOGIN_PATH, body, peer_address="127.0.0.1")
                self.assertEqual(400, triple[0], body)
                self.assertIn("no-store", dict(headers)["Cache-Control"])

    def test_a_half_filled_login_body_is_a_wrong_credential_not_a_bad_request(self):
        """`{}` and `{"username": …}` carry no forbidden key, so they are answered as
        an unsuccessful sign-in. Making them 400 would tell a prober which field names
        the form accepts, and it would give an empty body a different shape than a
        wrong one for no security reason."""
        for body in ({}, {"username": self.NAME}, {"password": "x"}):
            with self.subTest(body=body):
                triple, _headers = admin_panel.login_submit(
                    admin_panel.LOGIN_PATH, body, peer_address="127.0.0.1")
                self.assertEqual(401, triple[0], body)

    def test_a_failed_login_never_redirects_and_a_success_never_echoes_the_password(self):
        triple, headers = admin_panel.login_submit(
            admin_panel.LOGIN_PATH, {"username": self.NAME, "password": "not-it"},
            peer_address="127.0.0.1")
        self.assertEqual(401, triple[0])
        self.assertNotIn("Location", dict(headers),
                         "a redirect on a bad password is how a login page becomes an "
                         "open redirect")
        triple, headers = admin_panel.login_submit(
            admin_panel.LOGIN_PATH, {"username": self.NAME, "password": self.PASSWORD},
            peer_address="127.0.0.1")
        self.assertEqual(303, triple[0])
        self.assertEqual(admin_panel.LOGIN_TARGETS[admin_panel.LOGIN_PATH],
                         dict(headers)["Location"])
        self.assertIn("Set-Cookie", dict(headers))
        for name, value in headers:
            self.assertNotIn(self.PASSWORD, f"{name} {value}")
        browser, _headers = admin_panel.login_submit(
            admin_panel.LOGIN_PATH, {"username": self.NAME, "password": "late-wrong"},
            peer_address="127.0.0.1", accepts_html=True)
        self.assertEqual(401, browser[0])
        self.assertEqual(admin_panel.CONTENT_HTML, browser[1])
        self.assertIn(b"<form", browser[2])

    def test_the_mint_cli_never_takes_the_password_as_an_argument(self):
        """A secret in argv is readable by any process on the box through `/proc`, and
        by `ps`, and by whatever collects it. So the argument is ignored on purpose and
        this test mints from a pipe with a *different* value in argv."""
        decoy = "value-that-must-never-be-the-secret"
        printed = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(self.PASSWORD + "\n")), \
                mock.patch.object(sys, "stdout", printed):
            self.assertEqual(0, admin_panel.main(["hash-password", decoy]))
        spec = printed.getvalue().strip()
        self.assertTrue(admin_panel.verify_password(self.PASSWORD, spec), spec)
        self.assertFalse(admin_panel.verify_password(decoy, spec),
                         "the CLI read the password off argv")
        for argv, secret in ((["hash-password"], "\n"),
                             ([], self.PASSWORD + "\n"),
                             (["--pbkdf2", "hash-password"], "")):
            with mock.patch.object(sys, "stdin", io.StringIO(secret)), \
                    mock.patch.object(sys, "stdout", io.StringIO()), \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                self.assertEqual(2, admin_panel.main(argv), argv)


if __name__ == "__main__":
    unittest.main(verbosity=2)
