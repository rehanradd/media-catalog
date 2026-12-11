#!/usr/bin/env python3
"""Serve-gate tests (2026-12-11): proven titles only, flag OFF by default.

Fixture: the real projection schema (`catalog_v2.ensure_schema`) with
hand-built works/prints/links, because the gate reads exactly those
tables. Each work isolates one rule of the proven definition.
"""

from __future__ import annotations

import os
import sqlite3
import unittest

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
os.environ.setdefault("RADD_STREAM_SECRET", "test-serve-gate-secret")
os.environ.pop("RADD_SERVE_GATE", None)

import catalog_api
import catalog_v2
import redact
import serve_gate


def make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    catalog_v2.ensure_schema(conn)
    conn.execute(
        "CREATE TABLE app_remote_config (id INTEGER PRIMARY KEY,"
        " feature_serve_gate INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO app_remote_config (id) VALUES (1)")
    conn.execute(
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT,"
        " is_18_plus INTEGER NOT NULL DEFAULT 0)")
    return conn


def add_work(conn, wid, title, *, year=2024, poster=None, adult=0):
    conn.execute(
        "INSERT INTO cat_works (id, work_key, title, year, work_type,"
        " is_18_plus, poster_url, updated_at) VALUES (?, ?, ?, ?, 'movie',"
        " ?, ?, 1.0)",
        (wid, f"movie:{wid}", title, year, adult,
         poster if poster is not None else f"https://img.test/{wid}.jpg"))


def add_link(conn, wid, *, state="active", playability="both",
             kind="cdn_direct", suspect=0, ledger=1000):
    rid = conn.execute(
        "INSERT INTO cat_releases (work_id, label, identity_suspect,"
        " created_at) VALUES (?, '1080p', ?, 1.0)", (wid, suspect)).lastrowid
    conn.execute(
        "INSERT INTO cat_links (release_id, work_id, ledger_link_id, kind,"
        " url, playability, state) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (rid, wid, ledger, kind, f"https://cdn.test/{wid}/{rid}.mp4",
         playability, state))
    return rid


def build_catalog(conn):
    """One work per rule. Returns {name: work_id}."""
    ids = {}
    # 1 proven: active direct link + core metadata.
    add_work(conn, 1, "Proven Film"); add_link(conn, 1); ids["proven"] = 1
    # 2 unproven: only unchecked links.
    add_work(conn, 2, "Unchecked Film")
    add_link(conn, 2, state="unchecked"); ids["unchecked"] = 2
    # 3 unproven: active but playability 'none' (bridge/dead end).
    add_work(conn, 3, "Bridge Film")
    add_link(conn, 3, playability="none", kind="bridge"); ids["none"] = 3
    # 4 unproven: active resolve_required embed (unplayable kind).
    add_work(conn, 4, "Embed Film")
    add_link(conn, 4, playability="resolve_required", kind="embed")
    ids["embed"] = 4
    # 5 proven via resolver: active resolve_required cloud page.
    add_work(conn, 5, "Resolver Film")
    add_link(conn, 5, playability="resolve_required", kind="cloud_page")
    ids["resolver"] = 5
    # 6 unproven: suspect print only.
    add_work(conn, 6, "Suspect Film"); add_link(conn, 6, suspect=1)
    ids["suspect"] = 6
    # 7 unproven: no poster.
    add_work(conn, 7, "No Poster Film", poster=""); add_link(conn, 7)
    ids["no_poster"] = 7
    # 8 unproven: no year.
    add_work(conn, 8, "No Year Film", year=None); add_link(conn, 8)
    ids["no_year"] = 8
    # 9 adult + proven link: adult rule still hides it.
    add_work(conn, 9, "Adult Film", adult=1); add_link(conn, 9)
    ids["adult"] = 9
    # 10..19 shared wrong poster (>= 10 works, one URL): all unproven.
    for wid in range(10, 20):
        add_work(conn, wid, f"Shared Poster {wid}",
                 poster="https://img.test/shared-wrong.jpg")
        add_link(conn, wid)
    ids["shared"] = 10
    serve_gate.refresh_proven(conn)
    conn.commit()
    return ids


def set_gate(conn, on):
    conn.execute("UPDATE app_remote_config SET feature_serve_gate = ?"
                 " WHERE id = 1", (1 if on else 0,))
    conn.commit()


class ProvenRuleTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_conn()
        self.ids = build_catalog(self.conn)

    def proven(self, wid):
        return self.conn.execute(
            "SELECT proven FROM cat_works WHERE id = ?", (wid,)).fetchone()[0]

    def test_proven_definition(self):
        self.assertEqual(self.proven(self.ids["proven"]), 1)
        self.assertEqual(self.proven(self.ids["resolver"]), 1)
        for name in ("unchecked", "none", "embed", "suspect",
                     "no_poster", "no_year", "shared"):
            self.assertEqual(self.proven(self.ids[name]), 0, name)
        # Adult work can be proven as data; hiding is the adult clause's job.
        self.assertEqual(self.proven(self.ids["adult"]), 1)

    def test_refresh_scoped_to_works(self):
        # Checker proves the unchecked film: scoped refresh flips only it.
        self.conn.execute(
            "UPDATE cat_links SET state = 'active' WHERE work_id = ?",
            (self.ids["unchecked"],))
        serve_gate.refresh_proven(self.conn, [self.ids["unchecked"]])
        self.assertEqual(self.proven(self.ids["unchecked"]), 1)


class GateOffTests(unittest.TestCase):
    """Flag OFF (default) = current behaviour, byte for byte."""

    def setUp(self):
        self.conn = make_conn()
        self.ids = build_catalog(self.conn)

    def test_default_off(self):
        self.assertFalse(serve_gate.gate_on(self.conn))
        self.assertEqual(serve_gate.work_clause(self.conn, "w"), "1 = 1")
        self.assertEqual(serve_gate.post_clause(self.conn, "p"), "1 = 1")

    def test_browse_shows_unproven_when_off(self):
        result = catalog_api.browse(self.conn, limit=100)
        titles = {item["title"] for item in result["items"]}
        self.assertIn("Unchecked Film", titles)
        self.assertIn("Proven Film", titles)
        self.assertNotIn("Adult Film", titles)

    def test_detail_shows_unproven_when_off(self):
        result = catalog_api.work_detail(self.conn, work_id=self.ids["unchecked"])
        self.assertTrue(result["ok"])


class GateOnTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_conn()
        self.ids = build_catalog(self.conn)
        set_gate(self.conn, True)

    def test_browse_and_search_show_only_proven(self):
        result = catalog_api.browse(self.conn, limit=100)
        titles = {item["title"] for item in result["items"]}
        self.assertEqual(titles, {"Proven Film", "Resolver Film"})
        found = catalog_api.search(self.conn, q="Unchecked Film")
        self.assertEqual(found["items"], [])
        found = catalog_api.search(self.conn, q="Proven Film")
        self.assertEqual([i["title"] for i in found["items"]], ["Proven Film"])

    def test_suggest_hides_unproven(self):
        result = catalog_api.suggest(self.conn, q="Unchecked")
        self.assertEqual(result["items"], [])

    def test_detail_not_found_for_unproven_and_adult(self):
        for name in ("unchecked", "suspect", "adult", "shared"):
            result = catalog_api.work_detail(self.conn, work_id=self.ids[name])
            self.assertFalse(result["ok"], name)
        result = catalog_api.work_detail(self.conn, work_id=self.ids["proven"])
        self.assertTrue(result["ok"])

    def test_operator_bypass(self):
        result = catalog_api.browse(self.conn, limit=100, include_adult=True)
        titles = {item["title"] for item in result["items"]}
        self.assertIn("Unchecked Film", titles)
        self.assertIn("Adult Film", titles)

    def test_play_bundle_consistent_with_gate(self):
        rid = self.conn.execute(
            "SELECT id FROM cat_releases WHERE work_id = ?",
            (self.ids["unchecked"],)).fetchone()[0]
        bundle = catalog_api.play_bundle(
            self.conn, release_id=rid, legacy_release_id=False)
        self.assertFalse(bundle["ok"])
        rid = self.conn.execute(
            "SELECT id FROM cat_releases WHERE work_id = ?",
            (self.ids["proven"],)).fetchone()[0]
        bundle = catalog_api.play_bundle(
            self.conn, release_id=rid, legacy_release_id=False)
        self.assertTrue(bundle["ok"])

    def test_v1_post_clause(self):
        # Post folded into proven work shows; unproven/unmapped hidden.
        for pid, wid in ((101, self.ids["proven"]),
                         (102, self.ids["unchecked"])):
            self.conn.execute(
                "INSERT INTO posts (id, title) VALUES (?, ?)", (pid, f"P{pid}"))
            self.conn.execute(
                "INSERT INTO cat_work_sites (work_id, source_site, post_id,"
                " page_url) VALUES (?, 'site', ?, ?)",
                (wid, pid, f"https://site.test/{pid}"))
        self.conn.execute(
            "INSERT INTO posts (id, title) VALUES (103, 'Unmapped')")
        clause = redact.post_visibility_clause(self.conn, "p")
        shown = {row[0] for row in self.conn.execute(
            f"SELECT p.id FROM posts p WHERE {clause}")}
        self.assertEqual(shown, {101})

    def test_counts_match_shown(self):
        state = catalog_api.catalog_state(self.conn)
        self.assertEqual(state["counts"]["works"], 2)


class GateConfigTests(unittest.TestCase):
    def test_missing_config_fails_open(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.assertFalse(serve_gate.gate_on(conn))
        self.assertEqual(serve_gate.work_clause(conn, "w"), "1 = 1")

    def test_env_override(self):
        conn = make_conn()
        build_catalog(conn)
        os.environ["RADD_SERVE_GATE"] = "1"
        try:
            self.assertTrue(serve_gate.gate_on(conn))
        finally:
            os.environ.pop("RADD_SERVE_GATE", None)


if __name__ == "__main__":
    unittest.main()
