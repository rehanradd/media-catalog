#!/usr/bin/env python3
"""Per-URL request headers for the play/download bundle (app fix #1, server half).

The app parses ``http_headers`` on every play candidate and sends those
headers verbatim on every request path; the server sent none, so a
header-gated host could never play. These tests pin the server half:

* the header table (``per_url_headers.headers_for_link``): the measured
  Referer/Origin each gated host needs, and ``{}`` for a host that needs
  none — including the KissKH Referer and vidrock Origin fixtures the
  app contract names;
* the cookie rule: no Cookie is ever served unless the caller holds a
  live session value right now — no stored, hardcoded or placeholder
  cookie, and no stale one;
* the wiring: ``catalog_api._link_view`` carries ``http_headers`` on
  every candidate (so the play bundle's candidates, stream candidates,
  alternates, download options and the tiers' link all carry it — the
  ladder keeps the view itself), with the rest of the view byte-identical;
* the download descriptor: ``api_v2._prepare_embed_rows`` reads the
  serving rows' embed pages, so ``/api/v2/download/prepare`` qualities
  carry the same headers;
* the provenance sweep still flags a real upstream host, but tolerates
  the one deliberate publication (``http_headers`` values).

Stdlib only. Run from the repo root (`python3 -S
Fast_Fetch/test_per_url_headers.py`) or from Fast_Fetch/ — imports are
top-level, exactly like the other suites.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

import api_v2
import catalog_api
import per_url_headers
import sweep_public_edge
import tiers


class HeaderTableTests(unittest.TestCase):
    """The table: each gated host's measured headers, and {} otherwise."""

    def test_kisskh_embed_needs_its_page_as_referer(self):
        # App G1 fixture: KissKH needs Referer. The embed page is the
        # value — the file host checks the request came from the page.
        headers = per_url_headers.headers_for_link(
            service="kisskh",
            embed_url="https://kisskh.asia/Drama/Example?id=42",
            final_url="https://cdn.example.net/hls/master.m3u8")
        self.assertEqual(
            headers, {"Referer": "https://kisskh.asia/Drama/Example?id=42"})

    def test_kisskh_matches_by_host_when_the_service_is_a_hostname(self):
        # The kisskh importer stores service = the source host, so the
        # host rule — not the bare service name — is what fires live.
        headers = per_url_headers.headers_for_link(
            service="kisskh.asia",
            embed_url="https://kisskh.asia/Drama/Example?id=42")
        self.assertEqual(
            headers, {"Referer": "https://kisskh.asia/Drama/Example?id=42"})

    def test_vidrock_needs_the_embed_origin(self):
        # App G1 fixture: vidrock needs Origin — the embed origin, not
        # the file's own host.
        headers = per_url_headers.headers_for_link(
            service="vidrock",
            embed_url="https://vidrock.net/embed/movie/tt1234567",
            final_url="https://files.vidrockcdn.example/v.mp4")
        self.assertEqual(headers, {"Origin": "https://vidrock.net"})

    def test_vidrift_needs_the_fixed_embed_referer(self):
        headers = per_url_headers.headers_for_link(
            service="vidrift",
            embed_url="https://embed.vidrift.net/embed/movie/abc",
            final_url="https://embed.vidrift.net/hls/abc/master.m3u8")
        self.assertEqual(headers, {"Referer": "https://embed.vidrift.net/"})

    def test_cineverse_file_is_a_vidrift_stream(self):
        headers = per_url_headers.headers_for_link(
            service="cineverse",
            embed_url="https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?x=1",
            final_url="https://embed.vidrift.net/hls/abc/master.m3u8")
        self.assertEqual(headers, {"Referer": "https://embed.vidrift.net/"})

    def test_doodstream_needs_the_landed_embed_page_as_referer(self):
        headers = per_url_headers.headers_for_link(
            service="doodstream",
            embed_url="https://doodstream.com/e/abc123",
            final_url="https://doodcdn.example/v.mp4?token=x")
        self.assertEqual(headers, {"Referer": "https://doodstream.com/e/abc123"})

    def test_doodstream_brand_host_still_matches(self):
        # The brand host rotates (doodstream -> playmogo); the resolver's
        # own host matcher is what the table mirrors.
        headers = per_url_headers.headers_for_link(
            service="doodstream",
            embed_url="https://playmogo.com/e/abc123")
        self.assertEqual(headers, {"Referer": "https://playmogo.com/e/abc123"})

    def test_vidout_needs_the_page_as_referer(self):
        headers = per_url_headers.headers_for_link(
            service="vidout",
            embed_url="https://vidout.pages.dev/movie/tt1375666",
            final_url="https://cdn.vidout.example/hls/master.m3u8")
        self.assertEqual(headers,
                         {"Referer": "https://vidout.pages.dev/movie/tt1375666"})

    def test_iqsmart_and_filmu_need_their_fixed_referers(self):
        self.assertEqual(
            per_url_headers.headers_for_link(
                service="iqsmart",
                embed_url="https://iqsmartgames.com/embed/abc"),
            {"Referer": "https://hanerix.com/"})
        self.assertEqual(
            per_url_headers.headers_for_link(
                service="filmu",
                embed_url="https://filmu.in/embed/movie/abc"),
            {"Referer": "https://vidly.pro/"})

    def test_a_host_that_needs_none_gets_empty(self):
        self.assertEqual(per_url_headers.headers_for_link(
            service="pixeldrain",
            embed_url="https://pixeldrain.com/u/abc123",
            final_url="https://pixeldrain.com/api/file/abc123"), {})
        self.assertEqual(per_url_headers.headers_for_link(
            service="gdrive",
            embed_url="https://drive.google.com/file/d/abc/view"), {})
        self.assertEqual(per_url_headers.headers_for_link(), {})
        self.assertEqual(per_url_headers.headers_for_link(
            service="", embed_url="", final_url=""), {})

    def test_a_direct_link_names_no_page_so_no_referer(self):
        # The stored URL IS the file (url == final_url): there is no
        # embed page to name, so the header is omitted rather than
        # invented — naming the file as its own Referer would fail the
        # very gate the header exists to pass.
        self.assertEqual(per_url_headers.headers_for_link(
            service="doodstream",
            embed_url="https://doodcdn.example/v.mp4",
            final_url="https://doodcdn.example/v.mp4"), {})
        self.assertEqual(per_url_headers.headers_for_link(
            service="kisskh",
            embed_url="https://kisskh.asia/file.mp4",
            final_url=""), {})

    def test_a_static_referer_needs_no_embed_page(self):
        # Fixed-origin rules do not name a per-link page, so a missing
        # embed URL still serves the value the probe measured.
        self.assertEqual(per_url_headers.headers_for_link(service="vidrift"),
                         {"Referer": "https://embed.vidrift.net/"})
        self.assertEqual(per_url_headers.headers_for_link(
            service="vidrift", embed_url=None, final_url=None),
            {"Referer": "https://embed.vidrift.net/"})

    def test_an_embed_rule_with_no_page_serves_nothing(self):
        self.assertEqual(per_url_headers.headers_for_link(service="vidout"), {})
        self.assertEqual(per_url_headers.headers_for_link(
            service="vidrock", embed_url="not a url"), {})

    def test_service_matching_is_case_insensitive(self):
        self.assertEqual(per_url_headers.headers_for_link(service="Vidrift"),
                         {"Referer": "https://embed.vidrift.net/"})

    def test_each_call_returns_a_fresh_dict(self):
        first = per_url_headers.headers_for_link(service="vidrift")
        first["Referer"] = "https://mutated.example/"
        second = per_url_headers.headers_for_link(service="vidrift")
        self.assertEqual(second, {"Referer": "https://embed.vidrift.net/"})


class CookieRuleTests(unittest.TestCase):
    """A Cookie is served only with a live session value in hand."""

    def test_no_cookie_without_a_live_value(self):
        for kwargs in ({}, {"live_cookie": None}, {"live_cookie": ""},
                       {"live_cookie": "   "}):
            headers = per_url_headers.headers_for_link(
                service="vidrift", **kwargs)
            self.assertNotIn("Cookie", headers)
            self.assertEqual(headers, {"Referer": "https://embed.vidrift.net/"})

    def test_a_live_cookie_rides_verbatim_beside_the_referer(self):
        headers = per_url_headers.headers_for_link(
            service="vidrift", live_cookie="fp_dl=abc123; Path=/")
        self.assertEqual(headers, {
            "Referer": "https://embed.vidrift.net/",
            "Cookie": "fp_dl=abc123; Path=/"})

    def test_a_cookie_with_control_characters_is_refused(self):
        # A CR/LF in a value is header injection, never a header.
        headers = per_url_headers.headers_for_link(
            service="vidrift", live_cookie="a=b\r\nEvil: 1")
        self.assertNotIn("Cookie", headers)


class SanitizeTests(unittest.TestCase):
    """The server-side mirror of the app's HttpHeaders.sanitize."""

    def test_forbidden_and_unknown_names_are_dropped(self):
        cleaned = per_url_headers.sanitize_headers({
            "Referer": "https://embed.vidrift.net/",
            "Host": "evil.example",
            "Range": "bytes=0-99",
            "Content-Length": "12",
            "X-Custom": "no",
            "": "blank-name",
            "Origin": "  ",
        })
        self.assertEqual(cleaned, {"Referer": "https://embed.vidrift.net/"})

    def test_a_non_url_referer_and_a_bare_origin_are_dropped(self):
        cleaned = per_url_headers.sanitize_headers({
            "Referer": "not a url",
            "Origin": "vidrock.net",
        })
        self.assertEqual(cleaned, {})

    def test_a_non_dict_input_is_empty(self):
        self.assertEqual(per_url_headers.sanitize_headers(None), {})
        self.assertEqual(per_url_headers.sanitize_headers("Referer: x"), {})


def _link_row(*, service, url, final_url="", playability="resolve_required",
              kind="video", state="active", ledger_link_id=123):
    """A minimal `cat_links`-shaped dict, as `_link_view` reads it."""
    return {
        "id": 1, "release_id": 10, "work_id": 20,
        "ledger_link_id": ledger_link_id, "service": service,
        "kind": kind, "url": url, "final_url": final_url,
        "playability": playability, "state": state,
        "tier": 1, "protocol": "hls", "content_type": None,
        "ephemeral": 0, "expires_at": None, "resumable": 0,
        "accepts_ranges": 0, "cors_open": 0, "size_bytes": None,
        "rank_score": 100, "http_status": None, "latency_ms": None,
        "speed_mbps": None, "last_evidence_at": None,
    }


class LinkViewTests(unittest.TestCase):
    """`_link_view` carries `http_headers` on every candidate."""

    def test_a_gated_link_view_carries_its_headers(self):
        view = catalog_api._link_view(
            _link_row(service="vidrift",
                      url="https://embed.vidrift.net/embed/movie/abc",
                      final_url="https://embed.vidrift.net/hls/abc/master.m3u8"),
            None, "")
        self.assertEqual(view["http_headers"],
                         {"Referer": "https://embed.vidrift.net/"})

    def test_a_kisskh_link_view_carries_its_page_referer(self):
        view = catalog_api._link_view(
            _link_row(service="kisskh.asia",
                      url="https://kisskh.asia/Drama/Example?id=42"),
            None, "")
        self.assertEqual(
            view["http_headers"],
            {"Referer": "https://kisskh.asia/Drama/Example?id=42"})

    def test_a_transferit_link_view_carries_its_static_referer(self):
        # Repo-learnings item 5 (2026-12-09): the minted MEGA address
        # 403s a bare request, so the bundle serves the same Referer
        # the resolver's own probe carries.
        view = catalog_api._link_view(
            _link_row(service="transferit",
                      url="https://transfer.it/t/AbC123xYz",
                      final_url="https://g.api.mega.co.nz/dl/TOKEN123/video.mp4"),
            None, "")
        self.assertEqual(view["http_headers"],
                         {"Referer": "https://transfer.it/"})

    def test_a_plain_link_view_carries_empty_headers(self):
        view = catalog_api._link_view(
            _link_row(service="pixeldrain",
                      url="https://pixeldrain.com/u/abc123",
                      final_url="https://pixeldrain.com/api/file/abc123",
                      playability="stream"),
            None, "")
        self.assertEqual(view["http_headers"], {})

    def test_the_view_is_otherwise_unchanged(self):
        # Bundle shape unchanged otherwise: the pre-change key set plus
        # exactly `http_headers` — no key lost, none added, no value
        # moved. (The `decrypt` marker stays mega-only.)
        view = catalog_api._link_view(
            _link_row(service="pixeldrain",
                      url="https://pixeldrain.com/u/abc123",
                      final_url="https://pixeldrain.com/api/file/abc123",
                      playability="stream"),
            None, "")
        expected = {
            "link_id", "release_id", "work_id", "stream_id", "label",
            "kind", "playability", "playable", "group", "state", "dead",
            "tier", "protocol", "content_type", "ephemeral", "expires_at",
            "resumable", "accepts_ranges", "cors_open", "size_bytes",
            "rank_score", "http_status", "latency_ms", "speed_mbps",
            "measured", "score_scale", "score_range", "last_evidence_at",
            "probe_error", "http_headers",
        }
        self.assertEqual(set(view), expected)
        self.assertNotIn("decrypt", view)
        self.assertEqual(view["stream_id"], "123")
        self.assertTrue(view["playable"])

    def test_the_tier_link_is_the_same_view_so_it_carries_the_headers(self):
        # `tiers.for_release` keeps the view itself as `tier["link"]`
        # (never a copy), so the ladder's rung carries the headers with
        # no second wiring point.
        view = catalog_api._link_view(
            _link_row(service="vidrift",
                      url="https://embed.vidrift.net/embed/movie/abc",
                      final_url="https://embed.vidrift.net/hls/abc/master.m3u8"),
            None, "")
        ladder = tiers.for_release({"quality": "1080p"}, [view])
        self.assertEqual(len(ladder["tiers"]), 1)
        self.assertIs(ladder["tiers"][0]["link"], view)
        self.assertEqual(ladder["tiers"][0]["link"]["http_headers"],
                         {"Referer": "https://embed.vidrift.net/"})


class OrderedLinksTests(unittest.TestCase):
    """`_ordered_links` (the bundle's link-building seam) serves headers."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "catalog.db"
        self._old_secret = os.environ.get("RADD_STREAM_SECRET")
        os.environ["RADD_STREAM_SECRET"] = "test-only-secret"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """CREATE TABLE cat_links (
                id INTEGER PRIMARY KEY, release_id INTEGER, work_id INTEGER,
                ledger_link_id INTEGER, source_site TEXT, service TEXT,
                source_name TEXT, kind TEXT, url TEXT, final_url TEXT,
                resource_id TEXT, playability TEXT, state TEXT,
                resumable INTEGER, accepts_ranges INTEGER, cors_open INTEGER,
                ephemeral INTEGER, expires_at REAL, protocol TEXT,
                content_type TEXT, size_bytes INTEGER, latency_ms INTEGER,
                speed_mbps REAL, http_status INTEGER, last_evidence_at REAL,
                rank_score INTEGER, tier INTEGER)""")
        rows = [
            (1, 10, 20, 101, "site-a", "vidrift", "vidrift", "video",
             "https://embed.vidrift.net/embed/movie/abc",
             "https://embed.vidrift.net/hls/abc/master.m3u8", "abc",
             "resolve_required", "active", 0, 0, 0, 0, None, "hls", None,
             None, None, None, None, None, 100, 1),
            (2, 10, 20, 102, "site-b", "pixeldrain", "pixeldrain", "video",
             "https://pixeldrain.com/u/abc123",
             "https://pixeldrain.com/api/file/abc123", "abc123",
             "stream", "active", 0, 0, 0, 0, None, "progressive", None,
             None, None, None, None, None, 90, 1),
        ]
        self.conn.executemany(
            "INSERT INTO cat_links VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        if self._old_secret is None:
            os.environ.pop("RADD_STREAM_SECRET", None)
        else:
            os.environ["RADD_STREAM_SECRET"] = self._old_secret
        self.tmp.cleanup()

    def test_ordered_links_carry_headers_per_link(self):
        views = catalog_api._ordered_links(self.conn, [10])[10]
        self.assertEqual(len(views), 2)
        by_id = {view["link_id"]: view for view in views}
        self.assertEqual(by_id[1]["http_headers"],
                         {"Referer": "https://embed.vidrift.net/"})
        self.assertEqual(by_id[2]["http_headers"], {})
        # A link with no stored tracks carries `tracks: []`, never a
        # missing key — and the headers are the same map the app applies
        # to the track fetch (the subtitle mechanism is the link's own
        # headers: a vidrift track lives on the same host the Referer
        # already names).
        self.assertEqual(by_id[1]["tracks"], [])
        self.assertEqual(by_id[2]["tracks"], [])


class DownloadPrepareTests(unittest.TestCase):
    """The download descriptor's embed lookup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "ledger.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " service TEXT, source_url TEXT)")
        self.conn.executemany(
            "INSERT INTO download_sources VALUES (?, ?, ?)",
            [(7, "vidrift", "https://embed.vidrift.net/embed/movie/abc"),
             (8, "pixeldrain", "https://pixeldrain.com/u/abc123")])
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_embed_rows_come_back_for_the_verified_set(self):
        rows = api_v2._prepare_embed_rows(self.conn, [7, 8, 999])
        self.assertEqual(rows[7],
                         ("vidrift", "https://embed.vidrift.net/embed/movie/abc"))
        self.assertEqual(rows[8],
                         ("pixeldrain", "https://pixeldrain.com/u/abc123"))
        self.assertNotIn(999, rows)

    def test_embed_rows_fail_open(self):
        self.assertEqual(api_v2._prepare_embed_rows(self.conn, []), {})
        broken = sqlite3.connect(":memory:")
        self.assertEqual(api_v2._prepare_embed_rows(broken, [7]), {})
        broken.close()

    def test_a_verified_quality_gets_the_same_headers_as_the_play_candidate(self):
        rows = api_v2._prepare_embed_rows(self.conn, [7, 8])
        service, embed_url = rows[7]
        self.assertEqual(
            per_url_headers.headers_for_link(
                service=service, embed_url=embed_url,
                final_url="https://embed.vidrift.net/hls/abc/master.m3u8"),
            {"Referer": "https://embed.vidrift.net/"})
        service, embed_url = rows[8]
        self.assertEqual(
            per_url_headers.headers_for_link(
                service=service, embed_url=embed_url,
                final_url="https://pixeldrain.com/api/file/abc123"),
            {})


class SweepCarveOutTests(unittest.TestCase):
    """The provenance sweep tolerates the one deliberate publication."""

    def _sweep(self):
        sweep = sweep_public_edge.Sweep(8090, 8091)
        # The harvested needles, narrowed to the host under test: the
        # brand scan must not flag the Referer value itself.
        sweep.brand_re = re.compile(r"vidrift", re.I)
        sweep.plain_re = re.compile(r"(?!x)x")
        return sweep

    def test_http_headers_values_do_not_flag(self):
        sweep = self._sweep()
        body = json.dumps({
            "ok": True,
            "candidates": [{
                "link_id": 5, "stream_id": "s.x", "playable": True,
                "http_headers": {"Referer": "https://embed.vidrift.net/",
                                 "Origin": "https://example.com"},
            }],
        })
        sweep.assert_clean("public /api/v2/play", body)
        self.assertEqual(sweep.failures, [])

    def test_an_upstream_host_anywhere_else_still_flags(self):
        sweep = self._sweep()
        body = json.dumps({
            "ok": True,
            "candidates": [{
                "link_id": 5, "stream_id": "s.x", "playable": True,
                "http_headers": {"Referer": "https://embed.vidrift.net/"},
                "play_url": "https://evil.example/x.mp4",
            }],
        })
        sweep.assert_clean("public /api/v2/play", body)
        self.assertTrue(
            any("evil.example" in failure for failure in sweep.failures),
            sweep.failures)

    def test_a_non_json_body_scans_unchanged(self):
        sweep = self._sweep()
        sweep.assert_clean("export", "see https://evil.example/x for more")
        self.assertTrue(
            any("evil.example" in failure for failure in sweep.failures),
            sweep.failures)


if __name__ == "__main__":
    unittest.main(verbosity=2)
