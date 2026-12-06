#!/usr/bin/env python3
"""Tests for Player Fix v2 server work (diagnosis §6.2/§6.3/§6.4 + research
fold-in): serve-time verification (cached-first, bounded live probe only
when never-checked), warm-all-bands, the 2-hard/3-flaky strike rule,
quarantine-then-delete, the host circuit breaker + measured host priority,
and the stratified sweep (oldest-first, sibling promotion, poison guard).

Offline: fake resolvers/probers stand in for the network, temp SQLite
files stand in for the catalog. No production file is touched.

    python3 -S Fast_Fetch/test_serve_verify.py
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys_path = str(Path(__file__).parent.resolve())
import sys
sys.path.insert(0, sys_path)

import api_v2            # noqa: E402
import catalog_api       # noqa: E402
import catalog_v2        # noqa: E402
import fast_fetch        # noqa: E402
import link_health       # noqa: E402
import link_sweep        # noqa: E402
import ops_db            # noqa: E402
import panel_feed        # noqa: E402
import redact            # noqa: E402
import resolved_cache    # noqa: E402
import serve_verify      # noqa: E402
import tiers             # noqa: E402
import viewer            # noqa: E402


def setUpModule():
    """Branch 2: ``record_resolved_cache`` now probes the URL at bank
    time. This suite banks fixture URLs offline, so the probe is faked
    as passing — the refusal itself is proven by
    ``test_resolved_cache.TestBankRefusesNonMedia``."""
    global _probe_patcher
    _probe_patcher = mock.patch.object(
        resolved_cache, "_media_probe", return_value=(True, None))
    _probe_patcher.start()


def tearDownModule():
    _probe_patcher.stop()


NOW = 1_791_000_000.0
DAY = 86400.0


def _mem_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _probe_dict(url, **over):
    fields = {"ok": False, "http_status": 0, "protocol": "unusable",
              "content_type": "", "size_bytes": 0, "error": ""}
    fields.update(over)
    return dict(fields)


def _journal_rows(conn, link_id, entries):
    """entries: (days_ago, ok, http_status, error)."""
    for days_ago, ok, status, error in entries:
        conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol,"
            " http_status, content_type, size_bytes, latency_ms, speed_mbps,"
            " accepts_ranges, error, url) VALUES (?, ?, ?, '', ?, '', 0, 0, 0.0,"
            " 0, ?, '')",
            (link_id, NOW - days_ago * DAY, ok, status, error))
    conn.commit()


def _quarantine_db():
    conn = _mem_conn()
    conn.execute(
        "CREATE TABLE cat_links (id INTEGER PRIMARY KEY, ledger_link_id INT,"
        " state TEXT DEFAULT 'unchecked', url TEXT, final_url TEXT,"
        " release_id INT, last_evidence_at REAL, rank_score INT DEFAULT 0)")
    conn.execute(
        "CREATE TABLE cat_link_evidence (id INTEGER PRIMARY KEY, link_id INT,"
        " probed_at REAL, ok INT, protocol TEXT, http_status INT,"
        " content_type TEXT, size_bytes INT, latency_ms INT, speed_mbps REAL,"
        " accepts_ranges INT, error TEXT, url TEXT)")
    conn.execute(
        "CREATE TABLE download_sources (id INTEGER PRIMARY KEY, source_url TEXT,"
        " service TEXT)")
    conn.execute(
        "CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT)")
    return conn


class PureHelpersTests(unittest.TestCase):
    def test_normalise_url_dedupes_tracking_and_order(self):
        first = serve_verify.normalise_url(
            "https://EXAMPLE.com/p?a=1&b=2&utm_source=x#frag")
        second = serve_verify.normalise_url(
            "https://example.com/p?b=2&a=1&fbclid=zzz")
        self.assertEqual(first, second)
        self.assertNotIn("utm_source", first)
        self.assertNotIn("#", first)
        self.assertEqual(serve_verify.normalise_url("not a url"), "")
        self.assertEqual(serve_verify.normalise_url("magnet:?xt=urn:btih:abc"), "")

    def test_url_expiry_past_only_reads_expiry_params(self):
        self.assertTrue(serve_verify.url_expiry_past(
            "https://cdn.example/f.mp4?expires=%d" % int(NOW - 10), now=NOW))
        self.assertFalse(serve_verify.url_expiry_past(
            "https://cdn.example/f.mp4?expires=%d" % int(NOW + 3600), now=NOW))
        # `t` is the SIGNING time (MovieBox), never an expiry — a past `t`
        # must not condemn a fresh signature.
        self.assertFalse(serve_verify.url_expiry_past(
            "https://cdn.example/f.mp4?sign=abc&t=%d" % int(NOW - 3600),
            now=NOW))
        self.assertFalse(serve_verify.url_expiry_past(
            "https://cdn.example/f.mp4", now=NOW))

    def test_classify_failure_splits_hard_flaky_transport(self):
        self.assertEqual(serve_verify.classify_failure(404, "http_404"), "hard")
        self.assertEqual(serve_verify.classify_failure(410, ""), "hard")
        self.assertEqual(serve_verify.classify_failure(0, "dns"), "hard")
        self.assertEqual(serve_verify.classify_failure(0, "timeout"), "flaky")
        self.assertEqual(serve_verify.classify_failure(429, "http_429"), "flaky")
        self.assertEqual(serve_verify.classify_failure(500, ""), "flaky")
        self.assertEqual(serve_verify.classify_failure(0, "tls"), "transport")
        self.assertEqual(serve_verify.classify_failure(0, "conn_reset"),
                         "transport")
        self.assertEqual(serve_verify.classify_failure(0, "blocklisted"),
                         "no_verdict")

    def test_batch_is_poisoned_only_over_half_no_answer(self):
        answered = [_probe_dict("u", ok=True, http_status=200,
                                protocol="progressive")]
        self.assertFalse(serve_verify.batch_is_poisoned([]))
        self.assertFalse(serve_verify.batch_is_poisoned(
            answered * 3 + [_probe_dict("u", error="timeout")] * 2))
        self.assertTrue(serve_verify.batch_is_poisoned(
            answered * 2 + [_probe_dict("u", error="timeout")] * 3))

    def test_is_fresh_verified_reads_the_stamp(self):
        self.assertTrue(serve_verify.is_fresh_verified(
            {"verified_at": NOW - 60}, now=NOW))
        self.assertFalse(serve_verify.is_fresh_verified(
            {"verified_at": NOW - 3600}, now=NOW))
        self.assertFalse(serve_verify.is_fresh_verified({}, now=NOW))

    def test_is_known_good_trusts_hot_measured_verdicts_only(self):
        hot = {"status": "active", "http_status": 200,
               "last_checked_at": NOW - 3600}
        self.assertTrue(serve_verify.is_known_good(hot, now=NOW))
        stale = {"status": "active", "http_status": 200,
                 "last_checked_at": NOW - 8 * DAY}
        self.assertFalse(serve_verify.is_known_good(stale, now=NOW))
        unchecked = {"status": "unchecked", "http_status": 0,
                     "last_checked_at": None}
        self.assertFalse(serve_verify.is_known_good(unchecked, now=NOW))
        dead = {"status": "dead", "http_status": 404,
                "last_checked_at": NOW - 60}
        self.assertFalse(serve_verify.is_known_good(dead, now=NOW))

    def test_recheck_due_follows_the_ttl_tiers(self):
        self.assertTrue(serve_verify.recheck_due(
            {"last_checked_at": None}, now=NOW))
        failing = {"status": "dead", "last_checked_at": NOW - 21 * 3600}
        self.assertTrue(serve_verify.recheck_due(failing, now=NOW))
        fresh_fail = {"status": "dead", "last_checked_at": NOW - 3600}
        self.assertFalse(serve_verify.recheck_due(fresh_fail, now=NOW))

    def test_thresholds_default_without_a_panel(self):
        knobs = serve_verify.thresholds()
        self.assertEqual(knobs["min_hard"], 2)
        self.assertEqual(knobs["min_flaky"], 3)
        self.assertEqual(knobs["min_days"], 2)


class FinalUrlTests(unittest.TestCase):
    def _prober(self, mapping):
        def probe(url, timeout=5.0):
            return _probe_dict(url, **mapping(url))
        return probe

    def test_progressive_200_verifies(self):
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4",
            prober=self._prober(lambda u: {"ok": True, "http_status": 200,
                                           "protocol": "progressive",
                                           "content_type": "video/mp4",
                                           "size_bytes": 1000}))
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_html_page_200_is_a_soft_404_not_a_file(self):
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4",
            prober=self._prober(lambda u: {"ok": True, "http_status": 200,
                                           "protocol": "html_page",
                                           "content_type": "text/html",
                                           "size_bytes": 4000}))
        self.assertFalse(ok)
        self.assertEqual(reason, "webview")

    def test_404_is_hard_and_429_is_rate_limited(self):
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4",
            prober=self._prober(lambda u: {"ok": False, "http_status": 404,
                                           "error": "http_404"}))
        self.assertFalse(ok)
        self.assertEqual(reason, "http_404")
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4",
            prober=self._prober(lambda u: {"ok": False, "http_status": 429,
                                           "error": "http_429"}))
        self.assertFalse(ok)
        self.assertEqual(reason, "http_429")

    def test_empty_200_is_dead_without_a_body_read(self):
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4",
            prober=self._prober(lambda u: {"ok": True, "http_status": 200,
                                           "protocol": "progressive",
                                           "content_type": "video/mp4",
                                           "size_bytes": 0}))
        self.assertFalse(ok)
        self.assertEqual(reason, "empty_file")

    def test_expired_url_is_dead_without_a_probe(self):
        calls = []
        ok, reason, _ = serve_verify.verify_final_url(
            "https://cdn.example/f.mp4?expires=%d" % int(NOW - 5),
            prober=lambda url, timeout=5.0: calls.append(url) or _probe_dict(url),
            now=NOW)
        self.assertFalse(ok)
        self.assertEqual(reason, "expired_url")
        self.assertEqual(calls, [])


class RecheckBankedTests(unittest.TestCase):
    """`recheck_banked` on an aging banked row (stream-404 fix, 2026-12-02).

    A 5xx probe is a host blip, not a dead link — the row is served.
    Genuine endpoint evidence (404 / 410 / expired / empty file) still
    refuses. The hit is aging (resolved 1 h ago, past the 600 s fresh
    window) so the probe actually runs; `now=NOW` pins the clock.
    """

    def _hit(self, **over):
        hit = {"link_id": 77, "url": "https://cdn.example/f.mp4",
               "resolved_at": NOW - 3600, "expires_at": None,
               "category": "B", "kind": "file"}
        hit.update(over)
        return hit

    def _prober(self, **fields):
        def probe(url, timeout=5.0):
            return _probe_dict(url, **fields)
        return probe

    def test_503_serves_as_transport_without_refresh(self):
        result = serve_verify.recheck_banked(
            self._hit(), prober=self._prober(
                ok=False, http_status=503, error="http_503"), now=NOW)
        self.assertTrue(result["serve"], result)
        self.assertEqual(result["reason"], "transport")
        self.assertFalse(result["refreshed"])

    def test_500_and_599_boundaries_serve(self):
        for status in (500, 599):
            result = serve_verify.recheck_banked(
                self._hit(), prober=self._prober(
                    ok=False, http_status=status,
                    error="http_%d" % status), now=NOW)
            self.assertTrue(result["serve"], (status, result))
            self.assertEqual(result["reason"], "transport")

    def test_404_still_refuses(self):
        result = serve_verify.recheck_banked(
            self._hit(), prober=self._prober(
                ok=False, http_status=404, error="http_404"), now=NOW)
        self.assertFalse(result["serve"], result)
        self.assertEqual(result["reason"], "http_404")

    def test_410_still_refuses(self):
        result = serve_verify.recheck_banked(
            self._hit(), prober=self._prober(
                ok=False, http_status=410, error="http_410"), now=NOW)
        self.assertFalse(result["serve"], result)
        self.assertEqual(result["reason"], "http_410")

    def test_expired_url_still_refuses_without_a_probe(self):
        calls = []

        def probe(url, timeout=5.0):
            calls.append(url)
            return _probe_dict(url)

        result = serve_verify.recheck_banked(
            self._hit(url="https://cdn.example/f.mp4?expires=%d"
                      % int(NOW - 5)),
            prober=probe, now=NOW)
        self.assertFalse(result["serve"], result)
        self.assertEqual(result["reason"], "expired_url")
        self.assertEqual(calls, [])

    def test_empty_file_still_refuses(self):
        result = serve_verify.recheck_banked(
            self._hit(), prober=self._prober(
                ok=True, http_status=200, protocol="progressive",
                content_type="video/mp4", size_bytes=0), now=NOW)
        self.assertFalse(result["serve"], result)
        self.assertEqual(result["reason"], "empty_file")


class RecheckRefreshBackfillTests(unittest.TestCase):
    """The recheck refresh backfills `expires_at` (stream-404 follow-up).

    A temporary row banked before the bank-path ceiling (fa152c47) still
    carries expires_at NULL, so the 403 carve-out stays dead for it. A
    successful re-probe just proved the URL plays now, so the refresh
    backfills the same ceiling the bank path stores (resolved_at + the
    temporary-token trust ceiling). Permanent rows keep NULL, and an
    existing expiry is never overwritten. Rows are seeded by direct
    INSERT so the pre-fix NULL survives (``record_resolved_cache``
    would already apply the ceiling to a temporary row).
    """

    def setUp(self):
        self.conn = _mem_conn()
        self.addCleanup(self.conn.close)
        resolved_cache._ensure_schema(self.conn)
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " is_temporary INTEGER)")

    def _seed(self, link_id, *, is_temporary, expires_at, category):
        self.conn.execute(
            "INSERT INTO download_sources (id, is_temporary) VALUES (?, ?)",
            (link_id, 1 if is_temporary else 0))
        self.conn.execute(
            "INSERT INTO resolved_cache (link_id, url, category, kind,"
            " resolved_at, expires_at, reverify_after)"
            " VALUES (?, ?, ?, 'file', ?, ?, ?)",
            (link_id, "https://cdn.example/f.mp4", category,
             NOW - 3600, expires_at, NOW - 60))
        self.conn.commit()

    def _hit(self, link_id, *, expires_at, category):
        return {"link_id": link_id, "url": "https://cdn.example/f.mp4",
                "resolved_at": NOW - 3600, "expires_at": expires_at,
                "category": category, "kind": "file"}

    def _ok_prober(self, url, timeout=5.0):
        return _probe_dict(url, ok=True, http_status=200,
                           protocol="progressive", content_type="video/mp4",
                           size_bytes=1000)

    def _row(self, link_id):
        return self.conn.execute(
            "SELECT resolved_at, expires_at, reverify_after"
            " FROM resolved_cache WHERE link_id = ?",
            (link_id,)).fetchone()

    def test_temporary_row_with_null_expiry_backfills_ceiling(self):
        self._seed(77, is_temporary=True, expires_at=None, category="B")
        result = serve_verify.recheck_banked(
            self._hit(77, expires_at=None, category="B"),
            prober=self._ok_prober, conn=self.conn, now=NOW)
        self.assertTrue(result["serve"], result)
        self.assertEqual(result["reason"], "reprobed")
        self.assertTrue(result["refreshed"], result)
        row = self._row(77)
        self.assertEqual(row["resolved_at"], NOW)
        self.assertEqual(
            row["expires_at"],
            NOW + resolved_cache._temporary_cap_seconds())
        self.assertGreater(row["reverify_after"], NOW)

    def test_permanent_row_keeps_null_expiry(self):
        self._seed(78, is_temporary=False, expires_at=None, category="A")
        result = serve_verify.recheck_banked(
            self._hit(78, expires_at=None, category="A"),
            prober=self._ok_prober, conn=self.conn, now=NOW)
        self.assertTrue(result["serve"], result)
        self.assertTrue(result["refreshed"], result)
        self.assertIsNone(self._row(78)["expires_at"])

    def test_temporary_row_with_existing_expiry_keeps_it(self):
        self._seed(79, is_temporary=True, expires_at=NOW + 3600,
                   category="B")
        result = serve_verify.recheck_banked(
            self._hit(79, expires_at=NOW + 3600, category="B"),
            prober=self._ok_prober, conn=self.conn, now=NOW)
        self.assertTrue(result["serve"], result)
        self.assertTrue(result["refreshed"], result)
        self.assertEqual(self._row(79)["expires_at"], NOW + 3600)


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "cand.db"
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " source_url TEXT, service TEXT, last_failed_at REAL,"
            " failure_class TEXT, failure_resolver_v INTEGER)")
        resolved_cache._ensure_schema(self.conn)
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY, ledger_link_id INT,"
            " state TEXT DEFAULT 'unchecked', url TEXT, final_url TEXT,"
            " release_id INT, last_evidence_at REAL, rank_score INT DEFAULT 0)")
        self.conn.execute(
            "CREATE TABLE cat_link_evidence (id INTEGER PRIMARY KEY, link_id INT,"
            " probed_at REAL, ok INT, protocol TEXT, http_status INT,"
            " content_type TEXT, size_bytes INT, latency_ms INT, speed_mbps REAL,"
            " accepts_ranges INT, error TEXT, url TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT)")
        self.conn.execute(
            "INSERT INTO download_sources (id, source_url, service) VALUES"
            " (11, 'https://good.example/bridge', 'svc'),"
            " (22, 'https://dead.example/bridge', 'svc')")
        self.conn.execute(
            "INSERT INTO cat_links (id, ledger_link_id, state, url, final_url)"
            " VALUES (1, 11, 'unchecked', 'https://good.example/bridge', ''),"
            " (2, 22, 'unchecked', 'https://dead.example/bridge', '')")
        self.conn.commit()
        for patcher in (mock.patch.object(fast_fetch, "DB_PATH", self.db_path),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _ok_prober(self, url, timeout=5.0):
        return _probe_dict(url, ok=True, http_status=200,
                           protocol="progressive", content_type="video/mp4",
                           size_bytes=1000)

    def test_fresh_banked_resolution_verifies_without_a_resolver(self):
        resolved_cache.record_resolved_cache(
            self.conn, 11, {"url": "https://good.example/f.mp4",
                            "resolved_at": time.time()})
        self.conn.commit()
        calls = []
        result = serve_verify.verify_candidate(
            11, resolver=lambda sid: calls.append(sid) or {"success": False},
            prober=self._ok_prober, conn=self.conn)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["reason"], "banked")
        self.assertEqual(calls, [])

    def test_stale_banked_resolution_falls_through_to_a_live_probe(self):
        resolved_cache.record_resolved_cache(
            self.conn, 11, {"url": "https://good.example/f.mp4",
                            "resolved_at": time.time() - 3600})
        self.conn.commit()
        result = serve_verify.verify_candidate(
            11, resolver=lambda sid: {"success": True,
                                      "url": "https://good.example/f.mp4"},
            prober=self._ok_prober, conn=self.conn)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["reason"], "ok")

    def test_403_re_signs_once_and_plays_on_the_fresh_signature(self):
        calls = []
        urls = ["https://good.example/old.mp4?sign=stale",
                "https://good.example/new.mp4?sign=fresh"]

        def resolver(sid):
            calls.append(sid)
            return {"success": True, "url": urls[len(calls) - 1]}

        def prober(url, timeout=5.0):
            if "old.mp4" in url:
                return _probe_dict(url, ok=False, http_status=403,
                                   error="http_403")
            return self._ok_prober(url, timeout)

        result = serve_verify.verify_candidate(
            11, resolver=resolver, prober=prober, conn=self.conn)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["final_url"], urls[1])
        self.assertEqual(len(calls), 2)

    def test_403_twice_records_hard_failure_evidence(self):
        result = serve_verify.verify_candidate(
            22, resolver=lambda sid: {"success": True,
                                      "url": "https://dead.example/f.mp4"},
            prober=lambda url, timeout=5.0: _probe_dict(
                url, ok=False, http_status=403, error="http_403"),
            conn=self.conn)
        self.assertFalse(result["verified"])
        self.assertEqual(result["reason"], "http_403")
        self.conn.commit()
        journal = int(self.conn.execute(
            "SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0])
        self.assertEqual(journal, 1)
        failed_at = self.conn.execute(
            "SELECT last_failed_at FROM download_sources WHERE id = 22"
            ).fetchone()[0]
        self.assertIsNotNone(failed_at)

    def test_transport_failure_records_nothing(self):
        result = serve_verify.verify_candidate(
            11, resolver=lambda sid: (_ for _ in ()).throw(
                ConnectionError("down")),
            prober=self._ok_prober, conn=self.conn)
        self.assertFalse(result["verified"])
        self.assertEqual(result["reason"], "transport")
        self.conn.commit()
        journal = int(self.conn.execute(
            "SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0])
        self.assertEqual(journal, 0)
        failed_at = self.conn.execute(
            "SELECT last_failed_at FROM download_sources WHERE id = 11"
            ).fetchone()[0]
        self.assertIsNone(failed_at)

    def test_open_circuit_skips_the_host_without_a_resolve(self):
        for _ in range(3):
            serve_verify.record_host_failure(self.conn, "dead.example")
        self.conn.commit()
        self.assertTrue(serve_verify.circuit_open(
            self.conn, "dead.example"))
        calls = []
        result = serve_verify.verify_candidate(
            22, resolver=lambda sid: calls.append(sid) or {"success": True,
                                                           "url": "x"},
            prober=self._ok_prober, conn=self.conn)
        self.assertFalse(result["verified"])
        self.assertEqual(result["reason"], "host_circuit_open")
        self.assertEqual(calls, [])

    def test_cached_only_candidate_returns_unchecked_without_a_resolve(self):
        # Detail fast path: no fresh banked resolution, no open circuit,
        # no live probe — the link is "unchecked", not failed, and the
        # resolver is never called.
        calls = []
        result = serve_verify.verify_candidate(
            11, resolver=lambda sid: calls.append(sid) or {"success": False},
            prober=self._ok_prober, conn=self.conn, live=False)
        self.assertFalse(result["verified"])
        self.assertEqual(result["reason"], "unchecked")
        self.assertEqual(calls, [])

    def test_cached_only_candidate_still_serves_a_fresh_banked_resolution(self):
        resolved_cache.record_resolved_cache(
            self.conn, 11, {"url": "https://good.example/f.mp4",
                            "resolved_at": time.time()})
        self.conn.commit()
        result = serve_verify.verify_candidate(
            11, resolver=lambda sid: (_ for _ in ()).throw(
                AssertionError("live resolve on fast path")),
            prober=self._ok_prober, conn=self.conn, live=False)
        self.assertTrue(result["verified"])
        self.assertEqual(result["reason"], "banked")


class HostPriorityTests(unittest.TestCase):
    def setUp(self):
        self.conn = _mem_conn()
        self.addCleanup(self.conn.close)

    def test_probe_outcomes_feed_the_live_rate(self):
        serve_verify.record_host_failure(self.conn, "a.example")
        serve_verify.record_host_failure(self.conn, "a.example")
        serve_verify.record_host_success(self.conn, "a.example")
        self.conn.commit()
        self.assertAlmostEqual(
            serve_verify.host_live_rate(self.conn, "a.example"), 1 / 3)
        self.assertIsNone(serve_verify.host_live_rate(self.conn, "nope.example"))
        self.assertEqual(
            serve_verify.host_rank_score(self.conn, "nope.example"), 0.5)

    def test_seed_host_ranking_opens_dead_and_marks_weak(self):
        out = serve_verify.seed_host_ranking(self.conn, [
            {"host": "dead.example", "probes": 10, "successes": 0},
            {"host": "weak.example", "probes": 10, "successes": 2},
            {"host": "good.example", "probes": 10, "successes": 9},
            {"host": "tiny.example", "live_rate": 0.0, "probes": 1},
            {"host": "", "probes": 5, "successes": 0},
        ], now=NOW)
        self.assertEqual(out, {"hosts_seeded": 4, "circuits_opened": 1})
        self.assertTrue(serve_verify.circuit_open(
            self.conn, "dead.example", now=NOW))
        self.assertFalse(serve_verify.circuit_open(
            self.conn, "weak.example", now=NOW))
        row = self.conn.execute(
            "SELECT consecutive_failures FROM host_health"
            " WHERE host = 'weak.example'").fetchone()
        self.assertEqual(row[0], 2)
        self.assertAlmostEqual(
            serve_verify.host_live_rate(self.conn, "good.example"), 0.9)
        self.assertFalse(serve_verify.circuit_open(
            self.conn, "tiny.example", now=NOW))

    def test_host_health_table_migrates_old_schema(self):
        self.conn.execute(
            "CREATE TABLE host_health (host TEXT PRIMARY KEY,"
            " consecutive_failures INTEGER NOT NULL DEFAULT 0,"
            " opened_until REAL NOT NULL DEFAULT 0,"
            " backoff_s REAL NOT NULL DEFAULT 120)")
        self.conn.execute(
            "INSERT INTO host_health (host) VALUES ('old.example')")
        self.assertTrue(serve_verify._ensure_host_health(self.conn))
        cols = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(host_health)").fetchall()}
        self.assertTrue({"probes", "successes", "measured_at"} <= cols)
        serve_verify.record_host_failure(self.conn, "old.example")
        self.assertEqual(
            serve_verify.host_live_rate(self.conn, "old.example"), 0.0)


class ProbeCsvRankingTests(unittest.TestCase):
    """The Salaar check's CSV shape, in miniature: bridge-domain keys,
    soft-404s counted dead, no-answer rows never counted."""
    SOURCES = (
        "source_id,source_url\n"
        "1,https://fastdl.beer/cloud/aaa\n"
        "2,https://fastdl.beer/cloud/bbb\n"
        "3,https://mobilejsr.com/x\n"
        "4,https://mobilejsr.com/y\n"
        "5,https://mobilejsr.com/z\n"
        "6,https://vcloud.beer/cloud/q\n"
        "7,https://hubcloud.pw/cloud/w\n"
        "8,https://clicknupload.cam/f\n"
        "9,https://1fichier.com/?abc\n"
        "10,https://streamtape.to/v\n"
        "11,https://streamtape.xyz/v\n"
        "12,https://filebee.xyz/f\n"
        "13,https://fastdl.beer/cloud/ccc\n"
    )
    CHECKS = (
        "source_id,host_or_site,quality_band,url_probed,http_code,"
        "content_type,verdict,elapsed_ms,error\n"
        "1,fastdl,720p,https://video-downloads.googleusercontent.com/f1,"
        "200,video/mkv,alive,100,\n"
        "2,fastdl,480p,https://video-downloads.googleusercontent.com/f2,"
        "200,video/mkv,alive,100,\n"
        "3,mobilejsr,720p,https://mobilejsr.com/x,404,text/html,dead,50,\n"
        "4,mobilejsr,720p,https://mobilejsr.com/y,404,text/html,dead,50,\n"
        "5,mobilejsr,1080p,https://mobilejsr.com/z,404,text/html,dead,50,\n"
        "6,google_cdn,720p,https://video-downloads.googleusercontent.com/f3,"
        "200,video/mkv,alive,100,\n"
        "7,hubcloud,720p,https://hubcloud.pw/cloud/w,200,text/html,"
        "page_alive,100,\n"
        "8,clicknupload,720p,https://clicknupload.cam/f,200,text/html,"
        "page_alive,100,soft404-marker:file not found\n"
        "9,1fichier,1080p,https://1fichier.com/?abc,404,text/html,dead,50,\n"
        "10,streamtape,720p,https://streamtape.to/v,206,video/mp4,alive,80,\n"
        "11,streamtape,720p,https://streamtape.xyz/v,404,text/html,dead,50,\n"
        "12,filepress,720p,https://filebee.xyz/f,403,text/html,unknown,50,"
        "http 403\n"
        "13,fastdl,720p,https://video-downloads.googleusercontent.com/f4,"
        "400,,expired,100,token expired\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sources = Path(self.tmp.name) / "sources.csv"
        self.checks = Path(self.tmp.name) / "checks.csv"
        self.sources.write_text(self.SOURCES, encoding="utf-8")
        self.checks.write_text(self.CHECKS, encoding="utf-8")

    def test_ranking_is_keyed_by_bridge_domain_not_label(self):
        ranking = serve_verify.ranking_from_probe_csvs(
            self.checks, self.sources)
        by_host = {row["host"]: row for row in ranking}
        # fastdl's files live on googleusercontent, but the RUNTIME key
        # is the bridge domain — fastdl.beer, not the file host.
        self.assertIn("fastdl.beer", by_host)
        self.assertNotIn("video-downloads.googleusercontent.com", by_host)
        self.assertEqual(by_host["fastdl.beer"]["probes"], 2)
        self.assertEqual(by_host["fastdl.beer"]["successes"], 2)
        # The expired Google token is recorded but never counted: a dead
        # signature is a re-sign, not a dead link.
        self.assertEqual(by_host["fastdl.beer"]["expired"], 1)
        # google_cdn's alive row is a vcloud.beer bridge, not fastdl's.
        self.assertEqual(by_host["vcloud.beer"]["probes"], 1)
        self.assertEqual(by_host["vcloud.beer"]["successes"], 1)
        # Best-measured hosts first: fastdl.beer (2/2) heads the list.
        self.assertEqual(ranking[0]["host"], "fastdl.beer")

    def test_soft404_counts_dead_and_unknown_counts_nothing(self):
        ranking = serve_verify.ranking_from_probe_csvs(
            self.checks, self.sources)
        by_host = {row["host"]: row for row in ranking}
        soft = by_host["clicknupload.cam"]
        self.assertEqual((soft["probes"], soft["successes"], soft["dead"]),
                         (1, 0, 1))
        # filebee (all-unknown) has nothing measured: omitted entirely.
        self.assertNotIn("filebee.xyz", by_host)
        # hubcloud.pw (page up, file unproven) is likewise unmeasured.
        self.assertNotIn("hubcloud.pw", by_host)
        # One dead probe is recorded, not a circuit: below the threshold.
        self.assertEqual(by_host["1fichier.com"]["probes"], 1)

    def test_without_sources_join_falls_back_to_probed_domain(self):
        ranking = serve_verify.ranking_from_probe_csvs(self.checks)
        by_host = {row["host"]: row for row in ranking}
        self.assertIn("video-downloads.googleusercontent.com", by_host)
        self.assertEqual(
            by_host["video-downloads.googleusercontent.com"]["successes"], 3)

    def test_sources_join_accepts_several_files(self):
        # The multi-title check reuses Salaar's rows, whose sources live
        # in a second file: the join must merge both.
        extra = Path(self.tmp.name) / "extra-sources.csv"
        extra.write_text(
            "source_id,source_url\n"
            "14,https://fastdl.beer/cloud/ddd\n", encoding="utf-8")
        checks = Path(self.tmp.name) / "checks2.csv"
        checks.write_text(
            self.CHECKS
            + "14,fastdl,720p,https://video-downloads.googleusercontent.com/f5,"
            "200,video/mkv,alive,100,\n",
            encoding="utf-8")
        ranking = serve_verify.ranking_from_probe_csvs(
            checks, [self.sources, extra])
        by_host = {row["host"]: row for row in ranking}
        self.assertEqual(by_host["fastdl.beer"]["probes"], 3)
        self.assertEqual(by_host["fastdl.beer"]["successes"], 3)

    def test_seed_from_csvs_opens_the_dead_host_only(self):
        conn = _mem_conn()
        self.addCleanup(conn.close)
        out = serve_verify.seed_from_probe_csvs(
            conn, self.checks, self.sources, now=NOW)
        self.assertEqual(out["hosts_seeded"], 7)
        self.assertEqual(out["circuits_opened"], 1)
        self.assertTrue(serve_verify.circuit_open(
            conn, "mobilejsr.com", now=NOW))
        self.assertFalse(serve_verify.circuit_open(
            conn, "1fichier.com", now=NOW))
        self.assertEqual(
            serve_verify.host_rank_score(conn, "fastdl.beer"), 1.0)
        self.assertEqual(
            serve_verify.host_rank_score(conn, "mobilejsr.com"), 0.0)
        # An unmeasured host stays neutral — the seed never invents one.
        self.assertEqual(
            serve_verify.host_rank_score(conn, "hubcloud.pw"), 0.5)

    def test_grand_scale_720p_order_is_measured_not_asserted(self):
        # Phase C item 4 (§5): the 720p serve order — 5centscdn, mp4moviez,
        # fsl_r2, then hubcloud as a backup — must come out of the measured
        # alive rates, not out of a hardcoded list. This rebuilds the
        # grand-scale 720p rates in miniature (5centscdn 96/110 = 87%,
        # mp4moviez 49/59 = 83%, fsl_r2 12/28 = 43%, hubcloud page-alive
        # only, mobilejsr 410/514 dead) and asserts the ranking reproduces
        # the order. The per-band table in tiers.BAND_SERVICE_PRIORITY is
        # the same order, pinned by test_tiers.BandServicePriorityTests.
        rows = []
        sources = ["source_id,source_url"]
        sid = 100
        plan = (("5centscdn", 9, 1, "dead"), ("mp4moviez", 8, 2, "dead"),
                ("fsl_r2", 4, 6, "dead"), ("hubcloud", 0, 10, "page_alive"),
                ("mobilejsr", 0, 10, "dead"))
        for host, alive, other, verdict in plan:
            total = alive + other
            for i in range(total):
                sid += 1
                sources.append(f"{sid},https://{host}/x{sid}")
                v = "alive" if i < alive else verdict
                code = "200" if v == "alive" else ("404" if v == "dead" else "200")
                ctype = "video/mkv" if v == "alive" else "text/html"
                rows.append(f"{sid},{host},720p,https://{host}/x{sid},{code},"
                            f"{ctype},{v},100,")
        checks = Path(self.tmp.name) / "checks720.csv"
        checks.write_text(
            "source_id,host_or_site,quality_band,url_probed,http_code,"
            "content_type,verdict,elapsed_ms,error\n" + "\n".join(rows) + "\n",
            encoding="utf-8")
        srcs = Path(self.tmp.name) / "sources720.csv"
        srcs.write_text("\n".join(sources) + "\n", encoding="utf-8")
        ranking = serve_verify.ranking_from_probe_csvs(checks, srcs)
        hosts = [row["host"] for row in ranking]
        self.assertEqual(hosts[:3], ["5centscdn", "mp4moviez", "fsl_r2"])
        self.assertEqual(hosts[-1], "mobilejsr")
        # hubcloud is page-alive only: unmeasured, so it is omitted, not ranked.
        self.assertNotIn("hubcloud", hosts)
        by_host = {row["host"]: row for row in ranking}
        self.assertEqual(by_host["mobilejsr"]["successes"], 0)


class StrikeQuarantineTests(unittest.TestCase):
    def setUp(self):
        self.conn = _quarantine_db()
        self.addCleanup(self.conn.close)
        for link_id, ledger_id in ((1, 101), (2, 102), (3, 103), (4, 104),
                                   (5, 105), (6, 106)):
            self.conn.execute(
                "INSERT INTO cat_links (id, ledger_link_id, state, url)"
                " VALUES (?, ?, 'dead', ?)",
                (link_id, ledger_id, "https://h.example/%d" % link_id))
            self.conn.execute(
                "INSERT INTO download_sources (id, source_url, service)"
                " VALUES (?, ?, 'svc')",
                (ledger_id, "https://h.example/%d" % link_id))
        self.conn.commit()

    def _strikes(self):
        _journal_rows(self.conn, 1, [(2, 0, 404, "http_404"),
                                     (0, 0, 404, "http_404")])
        _journal_rows(self.conn, 2, [(0, 0, 404, "http_404"),
                                     (0, 0, 404, "http_404")])
        _journal_rows(self.conn, 3, [(2, 0, 429, "http_429"),
                                     (1, 0, 429, "http_429"),
                                     (0, 0, 429, "http_429")])
        _journal_rows(self.conn, 4, [(3, 0, 404, "http_404"),
                                     (2, 0, 404, "http_404"),
                                     (1, 1, 200, ""),
                                     (0, 0, 404, "http_404")])
        _journal_rows(self.conn, 5, [(2, 0, 0, "timeout"),
                                     (1, 0, 0, "timeout"),
                                     (0, 0, 0, "timeout")])

    def test_strike_rule_counts_hard_flaky_and_resets(self):
        self._strikes()
        self.assertTrue(serve_verify.should_quarantine(
            serve_verify.strike_state(self.conn, 1)))
        self.assertFalse(serve_verify.should_quarantine(
            serve_verify.strike_state(self.conn, 2)),
            "two hard failures on the SAME day are one bad afternoon")
        self.assertTrue(serve_verify.should_quarantine(
            serve_verify.strike_state(self.conn, 3)))
        self.assertFalse(serve_verify.should_quarantine(
            serve_verify.strike_state(self.conn, 4)),
            "one success resets the run")
        self.assertTrue(serve_verify.should_quarantine(
            serve_verify.strike_state(self.conn, 5)))

    def test_quarantine_then_delete_never_deletes_unquarantined(self):
        self._strikes()
        first = serve_verify.quarantine_and_delete_dead_links(
            self.conn, delete=True)
        states = {row[0]: row[1] for row in self.conn.execute(
            "SELECT id, state FROM cat_links")}
        self.assertEqual(first["newly_quarantined"], 3)
        self.assertEqual(first["deleted"], 0,
                         "quarantine precedes delete, even when asked")
        self.assertEqual(states[1], "quarantined")
        self.assertEqual(states[2], "dead")
        self.assertEqual(states[4], "dead")
        second = serve_verify.quarantine_and_delete_dead_links(
            self.conn, delete=True)
        self.assertEqual(second["deleted"], 3)
        remaining = [row[0] for row in self.conn.execute(
            "SELECT id FROM cat_links")]
        self.assertEqual(sorted(remaining), [2, 4, 6])
        ledger = [row[0] for row in self.conn.execute(
            "SELECT id FROM download_sources")]
        self.assertEqual(sorted(ledger), [102, 104, 106])

    def test_expired_links_are_never_quarantined_or_deleted(self):
        self.conn.execute(
            "UPDATE cat_links SET state = 'expired' WHERE id = 6")
        _journal_rows(self.conn, 6, [(2, 0, 404, "http_404"),
                                     (0, 0, 404, "http_404")])
        out = serve_verify.quarantine_and_delete_dead_links(
            self.conn, delete=True)
        self.assertEqual(out["newly_quarantined"], 0)
        self.assertEqual(out["deleted"], 0)
        state = self.conn.execute(
            "SELECT state FROM cat_links WHERE id = 6").fetchone()[0]
        self.assertEqual(state, "expired")


class TiersQuarantineTests(unittest.TestCase):
    def _link(self, **over):
        link = {"stream_id": "h", "kind": "direct", "playable": True,
                "status": "active", "is_resumable": True,
                "is_temporary": False,
                "file_size_bytes": 2_000_000_000}
        link.update(over)
        return link

    def test_quarantined_scores_zero_and_never_plays(self):
        link = self._link(status="quarantined")
        self.assertEqual(tiers.score(link, "720p"), 0)
        self.assertFalse(tiers.playable(link, "720p"))

    def test_for_release_drops_quarantined_copies_entirely(self):
        release = {"quality": "720p", "codec": "x264", "size": "1.5GB",
                   "release_title": "Dune 720p", "languages": ""}
        only_bad = tiers.for_release(
            release, [self._link(status="quarantined")])
        self.assertEqual(only_bad["tiers"], [])
        mixed = tiers.for_release(
            release, [self._link(status="quarantined"),
                      self._link(stream_id="good")])
        self.assertEqual(len(mixed["tiers"]), 1)
        self.assertEqual(mixed["tiers"][0]["link"]["stream_id"], "good")


class GetDbOptimizeTests(unittest.TestCase):
    """viewer.get_db() runs PRAGMA optimize on close (Session 153): the
    close path must stay clean even when optimize has nothing to do."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "viewer.db"
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("CREATE INDEX idx_t_v ON t (v)")
        conn.execute("INSERT INTO t VALUES (1, 'a'), (2, 'b')")
        conn.commit()
        conn.close()
        for patcher in (mock.patch.object(viewer, "DB_PATH", self.db_path),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_close_is_clean_and_the_connection_reopens(self):
        with viewer.get_db() as conn:
            rows = conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        self.assertEqual(rows, 2)
        with viewer.get_db() as conn:
            rows = conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        self.assertEqual(rows, 2)

    def test_optimize_runs_on_a_real_connection(self):
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA optimize")
        finally:
            conn.close()


class OptionGroupsVerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "viewer.db"
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
                     " source_url TEXT, service TEXT)")
        conn.commit()
        conn.close()
        for patcher in (mock.patch.object(viewer, "DB_PATH", self.db_path),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _link(self, stream_id, kind="direct"):
        return {"stream_id": stream_id, "kind": kind, "playable": True,
                "status": "active", "is_resumable": True,
                "is_temporary": False, "file_size_bytes": 2_000_000_000,
                "mime_type": "video/mp4"}

    def _release(self, quality, stream_ids):
        rel = {"season": "", "episode": "", "quality": quality,
               "codec": "x264", "size": "1.5GB",
               "release_title": "Dune %s" % quality, "languages": ""}
        projected = dict(rel)
        projected["sources"] = [self._link(sid) for sid in stream_ids]
        return rel, projected

    def _groups(self, releases, **kwargs):
        rels, projected = zip(*releases)
        return viewer._option_groups(list(rels), list(projected), **kwargs)

    def _verifier_for(self, good):
        def verifier(link, conn):
            ok = link["stream_id"] in good
            return {"verified": ok, "reason": "ok" if ok else "http_404",
                    "verified_at": NOW if ok else None}
        return verifier

    def test_dead_winner_falls_to_the_next_candidate_in_band(self):
        groups = self._groups(
            [self._release("720p", ["bad", "good"])],
            verify=True, _verifier=self._verifier_for({"good"}))
        tier = groups[0]["tiers"][0]
        self.assertEqual(tier["band"], "720p")
        self.assertEqual(tier["link"]["stream_id"], "good")
        self.assertEqual(tier["link"]["verified_at"], NOW)

    def test_a_band_with_no_verified_link_is_hidden(self):
        groups = self._groups(
            [self._release("720p", ["good"]),
             self._release("480p", ["bad"])],
            verify=True, _verifier=self._verifier_for({"good"}))
        self.assertEqual([t["band"] for t in groups[0]["tiers"]], ["720p"])
        self.assertEqual(groups[0]["auto"]["band"], "720p")

    def test_a_verified_gated_tier_stays_gated(self):
        groups = self._groups(
            [self._release("1080p", ["good1080"]),
             self._release("720p", ["good720"])],
            verify=True, _verifier=self._verifier_for(
                {"good1080", "good720"}))
        by_band = {t["band"]: t for t in groups[0]["tiers"]}
        self.assertTrue(by_band["1080p"]["gated"])
        self.assertEqual(groups[0]["auto"]["band"], "720p")

    def test_poisoned_batch_leaves_the_ladder_untouched(self):
        def transport(link, conn):
            return {"verified": False, "reason": "transport"}
        groups = self._groups(
            [self._release("720p", ["a"]), self._release("480p", ["b"])],
            verify=True, _verifier=transport)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]],
                         ["720p", "480p"])
        self.assertNotIn("verified_at", groups[0]["tiers"][0]["link"])

    def test_a_hanging_candidate_times_out_and_its_band_hides(self):
        import time as _time

        def verifier(link, conn):
            if link["stream_id"] == "slow":
                _time.sleep(0.4)
                return {"verified": True, "reason": "ok",
                        "verified_at": NOW}
            return {"verified": True, "reason": "ok", "verified_at": NOW}

        groups = self._groups(
            [self._release("720p", ["fast"]),
             self._release("480p", ["slow"])],
            verify=True, verify_timeout=0.1, _verifier=verifier)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]], ["720p"])

    def test_host_priority_orders_the_winner(self):
        # G3: host_health lives in the ops file — seed the ranking
        # there, not in the ledger.
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            serve_verify.seed_host_ranking(ops, [
                {"host": "weak.example", "probes": 10, "successes": 0},
                {"host": "good.example", "probes": 10, "successes": 10},
            ], now=NOW)
        hosts = {"weak-link": "weak.example", "good-link": "good.example"}

        def verifier(link, conn):
            return {"verified": True, "reason": "ok", "verified_at": NOW}

        groups = self._groups(
            [self._release("720p", ["weak-link", "good-link"])],
            verify=True, _verifier=verifier,
            _host_of=lambda link: hosts[link["stream_id"]])
        # The first candidate by score is the weak host's link; the
        # measured ranking promotes the good host's link to winner.
        self.assertEqual(groups[0]["tiers"][0]["link"]["stream_id"],
                         "good-link")

    def test_unchecked_candidate_keeps_its_band(self):
        # Detail fast path: a candidate with no cached verdict either
        # way is not known dead, only never checked — its band stays,
        # and the press re-verifies it live.
        def unchecked(link, conn):
            return {"verified": False, "reason": "unchecked"}
        groups = self._groups(
            [self._release("720p", ["a"]),
             self._release("480p", ["b"])],
            verify=True, _verifier=unchecked)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]],
                         ["720p", "480p"])
        self.assertEqual(groups[0]["tiers"][0]["link"]["stream_id"], "a")
        self.assertNotIn("verified_at", groups[0]["tiers"][0]["link"])
        self.assertEqual(groups[0]["auto"]["band"], "720p")

    def test_unchecked_winner_yields_to_a_verified_backup(self):
        def mixed(link, conn):
            if link["stream_id"] == "warm":
                return {"verified": True, "reason": "ok",
                        "verified_at": NOW}
            return {"verified": False, "reason": "unchecked"}
        groups = self._groups(
            [self._release("720p", ["cold", "warm"])],
            verify=True, _verifier=mixed)
        tier = groups[0]["tiers"][0]
        self.assertEqual(tier["link"]["stream_id"], "warm")
        self.assertEqual(tier["link"]["verified_at"], NOW)
        self.assertEqual(tier["backup_handles"], ["cold"])

    def test_dead_band_is_hidden_but_unchecked_band_stays(self):
        def mixed(link, conn):
            if link["stream_id"] == "dead":
                return {"verified": False, "reason": "http_404"}
            return {"verified": False, "reason": "unchecked"}
        groups = self._groups(
            [self._release("720p", ["dead"]),
             self._release("480p", ["cold"])],
            verify=True, _verifier=mixed)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]], ["480p"])

    def _token(self, source_id):
        os.environ["RADD_STREAM_SECRET"] = "test-secret-for-serve-verify"
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        viewer._SIGNING_SECRET = None
        self.addCleanup(setattr, viewer, "_SIGNING_SECRET", None)
        return redact.mint_token(source_id, viewer.signing_secret())

    def test_cached_only_verifier_never_resolves_live(self):
        conn = sqlite3.connect(str(self.db_path))
        self.addCleanup(conn.close)
        token = self._token(111)
        with mock.patch.object(
                viewer, "_resolve_coalesced",
                side_effect=AssertionError("live resolve on fast path")):
            result = viewer._verify_tier_link(
                {"stream_id": token}, conn, live=False)
        self.assertEqual(result["verified"], False)
        self.assertEqual(result["reason"], "unchecked")
        self.assertEqual(result["source_id"], 111)

    def test_cached_only_verifier_reports_a_dead_ledger_row(self):
        conn = sqlite3.connect(str(self.db_path))
        self.addCleanup(conn.close)
        conn.execute("ALTER TABLE download_sources ADD COLUMN status TEXT")
        conn.execute("ALTER TABLE download_sources ADD COLUMN http_status INT")
        conn.execute(
            "ALTER TABLE download_sources ADD COLUMN last_checked_at TEXT")
        conn.execute(
            "INSERT INTO download_sources (id, source_url, service, status,"
            " http_status, last_checked_at) VALUES (111,"
            " 'https://dead.example/x', 'svc', 'dead', 404,"
            " '2026-11-13 00:00:00')")
        conn.commit()
        token = self._token(111)
        with mock.patch.object(
                viewer, "_resolve_coalesced",
                side_effect=AssertionError("live resolve on fast path")):
            result = viewer._verify_tier_link(
                {"stream_id": token}, conn, live=False)
        self.assertEqual(result["verified"], False)
        self.assertEqual(result["reason"], "dead")

    def test_cached_verify_applies_real_ledger_verdicts_in_option_groups(self):
        # 2026-11-15, One Piece detail 504: `_option_groups` opened one
        # connection per scope and verified through a thread pool — but a
        # connection opened on the main thread cannot be used from a worker
        # (sqlite3 check_same_thread), so every cached lookup failed
        # silently and read "unchecked": dead bands were never hidden and
        # no winner was ever stamped, while the pool + connection churn
        # cost ~10 s on a 1,180-scope title. The production path (no
        # injected verifier) now verifies inline on one connection: the
        # cached verdicts must actually apply — a dead band hides, a
        # cached-good winner is stamped, an unchecked band stays.
        conn = sqlite3.connect(str(self.db_path))
        self.addCleanup(conn.close)
        conn.execute("ALTER TABLE download_sources ADD COLUMN status TEXT")
        conn.execute("ALTER TABLE download_sources ADD COLUMN http_status INT")
        conn.execute(
            "ALTER TABLE download_sources ADD COLUMN last_checked_at TEXT")
        now_text = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        conn.execute(
            "INSERT INTO download_sources (id, source_url, service, status,"
            " http_status, last_checked_at) VALUES (111,"
            " 'https://good.example/x', 'svc', 'active', 200, ?)",
            (now_text,))
        conn.execute(
            "INSERT INTO download_sources (id, source_url, service, status,"
            " http_status, last_checked_at) VALUES (112,"
            " 'https://dead.example/x', 'svc', 'dead', 404,"
            " '2026-11-13 00:00:00')")
        conn.commit()
        good, dead, cold = (self._token(111), self._token(112),
                            self._token(113))
        groups = self._groups(
            [self._release("720p", [good]),
             self._release("480p", [dead]),
             self._release("360p", [cold])],
            verify=True)
        self.assertEqual([t["band"] for t in groups[0]["tiers"]],
                         ["720p", "sd"])
        winner = groups[0]["tiers"][0]["link"]
        self.assertEqual(winner["stream_id"], good)
        self.assertIsNotNone(winner.get("verified_at"))
        self.assertEqual(groups[0]["auto"]["band"], "720p")


class WarmAllBandsTests(unittest.TestCase):
    def setUp(self):
        os.environ["RADD_STREAM_SECRET"] = "test-secret-for-serve-verify"
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        viewer._SIGNING_SECRET = None
        self.addCleanup(setattr, viewer, "_SIGNING_SECRET", None)

    def _p_dict(self):
        tok1 = redact.mint_token(111, viewer.signing_secret())
        tok2 = redact.mint_token(222, viewer.signing_secret())
        return {"option_groups": [
            {"auto": {"band": "720p", "stream_id": tok1},
             "tiers": [{"band": "720p", "link": {"stream_id": tok1}},
                       {"band": "480p", "link": {"stream_id": tok2}}]}]}

    def test_warm_starts_one_thread_per_band(self):
        started = []
        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=False),
              mock.patch.object(viewer, "_start_preresolve",
                                side_effect=started.append)):
            result = viewer._preresolve_for_detail(self._p_dict())
        self.assertEqual(result["status"], "warming")
        self.assertEqual(result["band"], "720p")
        self.assertEqual(result["bands"], ["720p", "480p"])
        self.assertEqual(started, [111, 222])

    def test_warm_reports_warm_when_every_band_is_cached(self):
        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=True),
              mock.patch.object(viewer, "_start_preresolve") as start):
            result = viewer._preresolve_for_detail(self._p_dict())
        self.assertEqual(result["status"], "warm")
        self.assertEqual(result["bands"], ["720p", "480p"])
        start.assert_not_called()

    def test_no_groups_is_unavailable(self):
        self.assertEqual(viewer._preresolve_for_detail({}),
                         {"status": "unavailable"})

    def _many_tier_dict(self, n_tiers=40):
        groups = []
        bands = ["480p", "720p", "1080p", "2160p"]
        for g in range((n_tiers + 3) // 4):
            tiers = []
            for k in range(4):
                idx = g * 4 + k
                if idx >= n_tiers:
                    break
                tok = redact.mint_token(1000 + idx, viewer.signing_secret())
                tiers.append({"band": bands[idx % 4],
                              "link": {"stream_id": tok}})
            groups.append({"auto": {"band": "720p",
                                    "stream_id": tiers[0]["link"]["stream_id"]},
                           "tiers": tiers})
        return {"option_groups": groups}

    def test_many_tier_detail_starts_at_most_the_cap(self):
        # The 2026-11-17 thread storm: one thread per cold tier, 2,372
        # tiers on One Piece, 12,617 threads from ~5 detail opens. A
        # 40-tier detail now warms at most _PRERESOLVE_MAX_TIERS, and
        # the auto tier warms first.
        started = []

        def _fake_start(source_id):
            started.append(source_id)
            return mock.Mock(name="thread")

        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=False),
              mock.patch.object(viewer, "_start_preresolve",
                                side_effect=_fake_start)):
            result = viewer._preresolve_for_detail(self._many_tier_dict())
        self.assertEqual(result["status"], "warming")
        self.assertEqual(len(started), viewer._PRERESOLVE_MAX_TIERS)
        self.assertEqual(len(result["warming"]), viewer._PRERESOLVE_MAX_TIERS)
        self.assertEqual(len(result["cold"]),
                         40 - viewer._PRERESOLVE_MAX_TIERS)
        self.assertEqual(result["warming"][0], "720p")

    def test_start_preresolve_dedups_an_in_flight_warm(self):
        calls = []

        def _slow(source_id):
            calls.append(source_id)
            time.sleep(0.3)

        with mock.patch.object(viewer, "_resolve_and_bank",
                               side_effect=_slow):
            first = viewer._start_preresolve(987001)
            self.assertIsNotNone(first)
            # Same source while the first warm is still running: no
            # second thread.
            self.assertIsNone(viewer._start_preresolve(987001))
            first.join(timeout=5)
            self.assertFalse(first.is_alive())
            # The finished warm's entry is gone, so a later warm may start.
            third = viewer._start_preresolve(987001)
            self.assertIsNotNone(third)
            third.join(timeout=5)
        self.assertEqual(calls, [987001, 987001])

    def test_warm_lookup_error_skips_the_spawn(self):
        # A cache fault is "unknown", never "cold": no thread spawns
        # for a tier whose warmth cannot be measured.
        with (mock.patch.object(viewer, "_preresolve_is_warm",
                                return_value=None),
              mock.patch.object(viewer, "_start_preresolve") as start):
            result = viewer._preresolve_for_detail(self._p_dict())
        start.assert_not_called()
        self.assertEqual(result["skipped"], ["720p", "480p"])
        self.assertEqual(result["warming"], [])

    def test_is_warm_returns_none_on_db_error(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        with mock.patch.object(
                resolved_cache, "lookup_cache",
                side_effect=sqlite3.Error("disk I/O error")):
            self.assertIsNone(viewer._preresolve_is_warm(111, conn=conn))
        with mock.patch.object(
                resolved_cache, "lookup_cache", return_value={"ok": True}):
            self.assertTrue(viewer._preresolve_is_warm(111, conn=conn))
        with mock.patch.object(
                resolved_cache, "lookup_cache", return_value=None):
            self.assertFalse(viewer._preresolve_is_warm(111, conn=conn))

    def test_shared_warm_conn_body_exception_propagates(self):
        # The 2026-11-17 generator bug: a body exception was caught by
        # the acquisition's except and re-yielded as None, surfacing as
        # "generator didn't stop after throw()" instead of the real error.
        # The file must exist so the shared-connection path (not the
        # no-file fallback) is the one exercised.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "warm.db"
        db_path.touch()
        with mock.patch.object(viewer, "DB_PATH", db_path):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with viewer._shared_warm_conn():
                    raise RuntimeError("boom")

    def test_shared_warm_conn_open_failure_falls_back_to_none(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "warm.db"
        db_path.touch()
        with (mock.patch.object(viewer, "DB_PATH", db_path),
              mock.patch.object(viewer, "get_db",
                                side_effect=sqlite3.Error("cannot open"))):
            with viewer._shared_warm_conn() as conn:
                self.assertIsNone(conn)


class PlayVerifiedTests(unittest.TestCase):
    def setUp(self):
        # G3: the cache lives in the ops file, and
        # _release_has_verified_candidate reads it via
        # ops_read(ledger_conn=conn) — so this fixture is file-backed
        # (an in-memory ledger would resolve the ops file to the
        # config-derived path) and banks through ops_write, the same
        # file the walk reads. The ledger holds cat_links +
        # download_sources only.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "play.db"
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY, release_id INT,"
            " kind TEXT, playability TEXT, state TEXT, final_url TEXT,"
            " url TEXT, ledger_link_id INT)")
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " last_failed_at REAL, failure_resolver_v INTEGER)")
        for release_id, ledger_id in ((1, 11), (2, 22)):
            self.conn.execute(
                "INSERT INTO cat_links (id, release_id, kind, playability,"
                " state, final_url, url, ledger_link_id)"
                " VALUES (?, ?, 'stream', 'both', 'active', '',"
                " 'https://h.example/x', ?)",
                (release_id, release_id, ledger_id))
            self.conn.execute(
                "INSERT INTO download_sources (id, last_failed_at,"
                " failure_resolver_v) VALUES (?, NULL, NULL)", (ledger_id,))
        self.conn.commit()

    def _bank(self, link_id, resolved_at):
        # Bank into the OPS file (where the verified-candidate walk
        # reads), passing the ledger conn for the size guard.
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            resolved_cache.record_resolved_cache(
                ops, link_id, {"url": "https://h.example/f.mp4",
                               "resolved_at": resolved_at},
                ledger_conn=self.conn)

    def test_verified_candidate_needs_a_fresh_banked_resolution(self):
        self.assertFalse(api_v2._release_has_verified_candidate(self.conn, 1))
        self._bank(11, time.time())
        self.assertTrue(api_v2._release_has_verified_candidate(self.conn, 1))
        self._bank(11, time.time() - 3600)
        self.assertFalse(api_v2._release_has_verified_candidate(self.conn, 1))

    def test_play_prefers_the_verified_print(self):
        self._bank(22, time.time())
        bundles = {1: {"ok": True, "playable": True, "release_id": 1,
                       "quality_score": 90},
                   2: {"ok": True, "playable": True, "release_id": 2,
                       "quality_score": 80}}
        with mock.patch.object(
                catalog_api, "play_bundle",
                side_effect=lambda conn, release_id, **kw: bundles[release_id]):
            picked = api_v2._play_first_playable(
                self.conn, [1, 2], episode_id=None, include_adult=False)
        self.assertEqual(picked["release_id"], 2)

    def test_play_falls_back_when_nothing_is_verified(self):
        bundles = {1: {"ok": True, "playable": True, "release_id": 1},
                   2: {"ok": True, "playable": True, "release_id": 2}}
        with mock.patch.object(
                catalog_api, "play_bundle",
                side_effect=lambda conn, release_id, **kw: bundles[release_id]):
            picked = api_v2._play_first_playable(
                self.conn, [1, 2], episode_id=None, include_adult=False)
        self.assertEqual(picked["release_id"], 1)


def _sweep_catalog(path, hosts):
    """Hand-built cat_links with evidence ages: hosts maps host -> list of
    (link_id, last_evidence_at-or-None, release_id, path)."""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE cat_links (id INTEGER PRIMARY KEY, release_id INT,"
        " work_id INT, ledger_link_id INT, url TEXT, final_url TEXT,"
        " service TEXT, state TEXT DEFAULT 'unchecked',"
        " playability TEXT DEFAULT 'both', rank_score INT DEFAULT 0,"
        " last_evidence_at REAL)")
    conn.execute("CREATE TABLE cat_projection_meta"
                 " (key TEXT PRIMARY KEY, value TEXT)")
    rows = []
    for host, links in hosts.items():
        for link_id, evidence_at, release_id, slug in links:
            rows.append((link_id, release_id, 1, 1000 + link_id,
                         "https://%s/%s" % (host, slug), "", "svc",
                         "unchecked", "both", 100 - link_id, evidence_at))
    conn.executemany("INSERT INTO cat_links VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     rows)
    conn.commit()
    conn.row_factory = sqlite3.Row
    return conn


class SweepFoldInTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (
                mock.patch.object(link_sweep, "_read_mem",
                                  return_value=(8192.0, 4096.0)),
                mock.patch.object(link_sweep, "_load_average",
                                  return_value=0.5)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_draw_is_oldest_first_not_random(self):
        cat = _sweep_catalog(Path(self.tmp.name) / "cat.db", {
            "a.example": [(1, None, 1, "p0"), (2, 100.0, 1, "p1"),
                          (3, 200.0, 1, "p2"), (4, 300.0, 1, "p3")],
            "b.example": [(5, None, 2, "p0"), (6, 50.0, 2, "p1")]})
        self.addCleanup(cat.close)
        sample, plan = link_sweep.draw_sample(cat, 3, seed=7)
        # Population 6, limit 3 -> a:2, b:1; oldest first per host.
        self.assertEqual([r["link_id"] for r in sample], [1, 2, 5])
        self.assertEqual(plan["allocation"], {"a.example": 2, "b.example": 1})

    def test_draw_dedupes_the_same_file_under_two_urls(self):
        cat = _sweep_catalog(Path(self.tmp.name) / "cat.db", {
            "a.example": [(1, None, 1, "p?a=1&b=2&utm_source=x"),
                          (2, None, 1, "p?b=2&a=1"),
                          (3, None, 1, "other")]})
        self.addCleanup(cat.close)
        sample, _plan = link_sweep.draw_sample(cat, 10, seed=7)
        self.assertEqual([r["link_id"] for r in sample], [1, 3])

    def test_failing_sample_promotes_its_siblings(self):
        cat = _sweep_catalog(Path(self.tmp.name) / "cat.db", {
            "a.example": [(1, None, 1, "p0"), (2, None, 1, "p1")],
            "b.example": [(3, None, 2, "p0")]})
        self.addCleanup(cat.close)
        staging = sqlite3.connect(str(Path(self.tmp.name) / "sweep.db"))
        staging.row_factory = sqlite3.Row
        self.addCleanup(staging.close)
        probed = []

        def prober(items):
            out = []
            for item in items:
                probed.append(item["url"])
                if item["url"].endswith("/p0") and "a.example" in item["url"]:
                    out.append(link_health.ProbeResult(
                        url=item["url"], ok=False, http_status=404,
                        protocol="unusable", error="http_404",
                        checked_at=NOW))
                else:
                    out.append(link_health.ProbeResult(
                        url=item["url"], ok=True, http_status=200,
                        protocol="progressive", checked_at=NOW))
            return out

        summary = link_sweep.run_sample(cat, staging, limit=1, prober=prober)
        self.assertEqual(summary["state"], "complete")
        self.assertIn("https://a.example/p1", probed,
                      "the dead sample's same-movie sibling must be checked")
        self.assertEqual(summary["siblings_promoted"], 1)
        self.assertEqual(summary["links_done"], 2)

    def test_poisoned_batch_records_nothing_and_pauses(self):
        cat = _sweep_catalog(Path(self.tmp.name) / "cat.db", {
            "a.example": [(1, None, 1, "p0"), (2, None, 1, "p1")]})
        self.addCleanup(cat.close)
        staging = sqlite3.connect(str(Path(self.tmp.name) / "sweep.db"))
        staging.row_factory = sqlite3.Row
        self.addCleanup(staging.close)

        def prober(items):
            return [link_health.ProbeResult(
                url=item["url"], ok=False, http_status=0,
                protocol="unusable", error="timeout", checked_at=NOW)
                for item in items]

        summary = link_sweep.run_sample(cat, staging, limit=10, prober=prober)
        self.assertEqual(summary["state"], "paused_network")
        self.assertEqual(summary["links_done"], 0)
        evidenced = int(staging.execute(
            "SELECT COUNT(*) FROM link_sweep_evidence").fetchone()[0])
        self.assertEqual(evidenced, 0)


class MergeCountersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "cat.db"
        for patcher in (mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
                        mock.patch.object(viewer, "DB_PATH", self.db_path),
                        mock.patch.object(link_sweep, "_read_mem",
                                          return_value=(8192.0, 4096.0)),
                        mock.patch.object(link_sweep, "_load_average",
                                          return_value=0.5)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cat = self._real_catalog(self.db_path)
        self.addCleanup(self.cat.close)
        self.staging = sqlite3.connect(str(Path(self.tmp.name) / "sweep.db"))
        self.staging.row_factory = sqlite3.Row
        self.addCleanup(self.staging.close)

    def _real_catalog(self, path):
        fast_fetch.init_db(path)
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        for title, slug in (("Alpha Film", "alpha-film"),
                            ("Beta Film", "beta-film")):
            data = {
                "url": "https://cdn.example/movie/%s/" % slug,
                "slug": slug, "title": "%s (2024)" % title,
                "clean_title": title, "year": 2024,
                "content_type": "movie",
                "poster_url": "https://cdn/poster.jpg",
                "genres": '["Action"]', "synopsis": "%s synopsis" % title,
                "is_18_plus": 0, "source_site": "cdn.example",
                "industry": "Bollywood", "country": "India",
                "language": "Hindi",
                "canonical_key": fast_fetch.generate_canonical_key(title, 2024),
                "releases": [{"release_title": "%s 1080p" % title,
                              "quality": "1080p", "codec": "x264",
                              "size": "1.5GB", "languages": '["Hindi"]',
                              "season": "", "episode": "",
                              "intermediate_url": "", "origin_url": "",
                              "source_site": "cdn.example",
                              "sources": [{"source_url":
                                          "https://cdn.example/%s.mp4" % slug,
                                          "quality": "1080p",
                                          "status": "active"}]}],
            }
            fast_fetch.save_scraped_data(data, enrich_metadata=False,
                                         ensure_db=False)
        conn.commit()
        catalog_v2.project(conn, rev=1, verbose=False)
        conn.commit()
        return conn

    def _result(self, url, **over):
        fields = {"url": url, "ok": False, "http_status": 0,
                  "protocol": "unusable", "content_type": "",
                  "size_bytes": 0, "accepts_ranges": False,
                  "resumable": False, "cors_open": False, "latency_ms": 0,
                  "download_speed_mbps": 0.0, "streamable": False,
                  "downloadable": False, "redirects_to": "", "error": "",
                  "checked_at": NOW}
        fields.update(over)
        return link_health.ProbeResult(**fields)

    def test_merge_stamps_newly_dead_and_quarantine_counters(self):
        def mapping(url):
            if "alpha-film" in url:
                return self._result(url, ok=True, protocol="progressive",
                                    http_status=200)
            return self._result(url, http_status=404, error="http_404")

        # 1-10: one 404 only holds a link, so the beta link first earns a
        # day-1 404 (folded in advance, held) and the sample's day-2 404
        # corroborates it. The same run earns the death and the
        # quarantine: flip and quarantine can never disagree.
        beta_url = "https://cdn.example/beta-film.mp4"
        catalog_v2.apply_evidence(self.cat, [self._result(
            beta_url, http_status=404, error="http_404",
            checked_at=NOW - 86400)])
        link_sweep.run_sample(self.cat, self.staging, limit=10,
                              prober=lambda items: [
                                  mapping(i["url"]) for i in items])
        outcome = link_sweep.merge(self.cat, self.staging)
        self.assertEqual(outcome["newly_marked_dead"], 1)
        self.assertEqual(outcome["quarantined"], 1,
                         "two 404s on separate days earn the quarantine too")
        self.assertEqual(outcome["deleted"], 0)
        stamp = outcome["stamp"]
        self.assertEqual(stamp["newly_marked_dead"], 1)
        self.assertIn("quarantined", stamp)
        self.assertIn("deleted", stamp)


class KnobsTests(unittest.TestCase):
    def test_warmup_count_default_is_200_for_the_top_200(self):
        self.assertEqual(panel_feed.TUNING_KNOBS["warmup_count"],
                         (200, 0, 200))

    def test_quarantine_thresholds_are_operator_knobs(self):
        self.assertEqual(panel_feed.TUNING_KNOBS["quarantine_min_failures"],
                         (3, 1, 10))
        self.assertEqual(panel_feed.TUNING_KNOBS["quarantine_min_days"],
                         (2, 1, 30))


class FailOpenServeTests(unittest.TestCase):
    """Fail-open serve (stream-slowness fix, 2026-12-03).

    An aging banked row on the play path is served at once and re-probed
    in the background, so a press never waits on the re-probe behind the
    sweep's write lock. A fresh row serves with no re-probe at all, and
    the download path keeps the blocking re-probe. The background thread
    opens its own connection to a FILE database (``viewer.DB_PATH`` is
    patched to the temp file), so the fixture is a temp file, not
    ``:memory:`` — a second connection to ``:memory:`` would see an empty
    database. The probe is faked; the clock is pinned at NOW for the
    request, while the background thread runs on the real clock — so the
    assertions are on relative changes (refreshed / deleted), never on an
    absolute timestamp.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "failopen.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        # G3: the cache table lives in the ops file (ensured by the
        # ops_write in `_seed`); the ledger holds download_sources only.
        self.conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " is_temporary INTEGER, last_failed_at REAL,"
            " failure_resolver_v INTEGER)")
        self._db_patch = mock.patch.object(viewer, "DB_PATH", self.db_path)
        self._db_patch.start()
        self.addCleanup(self._db_patch.stop)

    def _seed(self, link_id, *, resolved_at, reverify_after,
              is_temporary=False, category="B"):
        # G3: the catalog half (download_sources) stays in the ledger;
        # the cache row lives in the ops file beside it.
        self.conn.execute(
            "INSERT INTO download_sources (id, is_temporary) VALUES (?, ?)",
            (link_id, 1 if is_temporary else 0))
        self.conn.commit()
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            ops.execute(
                "INSERT INTO resolved_cache (link_id, url, category, kind,"
                " mime_type, file_size_bytes, resolved_at, expires_at,"
                " reverify_after, is_resumable, http_status, source)"
                " VALUES (?, 'https://cdn.example/f.mp4', ?, 'file',"
                " 'video/mp4', 1000, ?, NULL, ?, 1, 200, 'jit')",
                (link_id, category, resolved_at, reverify_after))

    def _row(self, link_id):
        with ops_db.ops_read(ledger_path=self.db_path) as ops:
            return ops.execute(
                "SELECT resolved_at, reverify_after FROM resolved_cache"
                " WHERE link_id = ?", (link_id,)).fetchone()

    def _prober(self, **fields):
        calls = []

        def probe(url, timeout=5.0):
            calls.append(url)
            return _probe_dict(url, **fields)

        probe.calls = calls
        return probe

    def _ok_prober(self):
        return self._prober(ok=True, http_status=200,
                            protocol="progressive",
                            content_type="video/mp4", size_bytes=1000)

    def _blocking_prober(self, entered, released, **fields):
        """A prober that blocks until `released` is set, then answers.

        The fail-open proof: a `_servable_banked_hit` that returns while
        this prober is still blocked cannot have waited on the re-probe.
        (A plain `calls == []` assertion right after the call is a race:
        the background thread may run the probe before the test thread
        reaches the assert.) The 10 s wait is a backstop — the test
        releases it as soon as the serve has returned.
        """
        def probe(url, timeout=5.0):
            entered.set()
            released.wait(10.0)
            return _probe_dict(url, **fields)

        return probe

    def _refuse_prober(self):
        return self._prober(ok=False, http_status=404, error="http_404")

    def _wait_for(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()

    def test_aging_row_served_immediately_and_refreshed_in_background(self):
        self._seed(77, resolved_at=NOW - 3600, reverify_after=NOW + 3600)
        entered, released = threading.Event(), threading.Event()
        prober = self._blocking_prober(
            entered, released, ok=True, http_status=200,
            protocol="progressive", content_type="video/mp4",
            size_bytes=1000)
        diagnosis, timing = {}, {}
        started = time.monotonic()
        hit = viewer._servable_banked_hit(
            self.conn, 77, want="watch", now=NOW, prober=prober,
            diagnosis=diagnosis, timing=timing)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(hit, "an aging row must serve at once")
        self.assertLess(elapsed, 2.0,
                        "the serve must not wait on the blocked re-probe")
        self.assertEqual(diagnosis.get("recheck"), "async")
        self.assertEqual(timing.get("recheck_ms"), 0.0)
        released.set()
        refreshed = self._wait_for(
            lambda: (row := self._row(77)) is not None
            and row["resolved_at"] == NOW)
        self.assertTrue(refreshed, "the background recheck must refresh")
        self.assertGreater(self._row(77)["reverify_after"], NOW)

    def test_dead_aging_row_not_served_on_next_request(self):
        self._seed(78, resolved_at=NOW - 3600, reverify_after=NOW + 3600)
        entered, released = threading.Event(), threading.Event()
        prober = self._blocking_prober(
            entered, released, ok=False, http_status=404, error="http_404")
        started = time.monotonic()
        hit = viewer._servable_banked_hit(
            self.conn, 78, want="watch", now=NOW, prober=prober)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(hit, "this press still serves at once")
        self.assertLess(elapsed, 2.0,
                        "the serve must not wait on the blocked re-probe")
        released.set()
        gone = self._wait_for(lambda: self._row(78) is None)
        self.assertTrue(gone, "the background recheck must invalidate")
        diagnosis = {}
        again = viewer._servable_banked_hit(
            self.conn, 78, want="watch", now=NOW, prober=self._refuse_prober(),
            diagnosis=diagnosis)
        self.assertIsNone(again, "the next press must miss the cache")
        self.assertEqual(diagnosis.get("lookup"), "no_row")

    def test_fresh_row_serves_at_once_with_no_recheck(self):
        self._seed(79, resolved_at=NOW - 60, reverify_after=NOW + 3600)
        prober = self._refuse_prober()
        diagnosis = {}
        hit = viewer._servable_banked_hit(
            self.conn, 79, want="watch", now=NOW, prober=prober,
            diagnosis=diagnosis)
        self.assertIsNotNone(hit)
        self.assertEqual(prober.calls, [],
                         "a fresh row must not be probed at all")
        self.assertEqual(diagnosis.get("recheck"), "fresh")
        time.sleep(0.3)
        self.assertEqual(prober.calls, [])
        self.assertEqual(self._row(79)["resolved_at"], NOW - 60)
        self.assertIsNone(
            viewer._ASYNC_RECHECK_IN_FLIGHT.get((79, "watch")))

    def test_download_path_keeps_blocking_recheck(self):
        self._seed(80, resolved_at=NOW - 3600, reverify_after=NOW + 3600)
        prober = self._refuse_prober()
        diagnosis = {}
        hit = viewer._servable_banked_hit(
            self.conn, 80, want="download", now=NOW, prober=prober,
            diagnosis=diagnosis)
        self.assertIsNone(hit, "a dead aging row must not serve a download")
        self.assertEqual(prober.calls, ["https://cdn.example/f.mp4"],
                         "the download re-probe must run on the request")
        self.assertEqual(diagnosis.get("recheck"), "http_404")
        self.assertIsNone(
            viewer._ASYNC_RECHECK_IN_FLIGHT.get((80, "download")))

    def test_transport_failure_in_background_changes_nothing(self):
        self._seed(81, resolved_at=NOW - 3600, reverify_after=NOW + 3600)
        prober = self._prober(ok=False, http_status=0, error="timeout")
        hit = viewer._servable_banked_hit(
            self.conn, 81, want="watch", now=NOW, prober=prober)
        self.assertIsNotNone(hit)
        time.sleep(0.5)
        row = self._row(81)
        self.assertIsNotNone(row, "a transport verdict must not delete")
        self.assertEqual(row["resolved_at"], NOW - 3600)
        self.assertEqual(row["reverify_after"], NOW + 3600)


class CoalescingWaitTests(unittest.TestCase):
    """The coalescing wait (stream-slowness fix, 2026-12-03).

    The old 12 s bound timed a waiter out while the leader was still
    working under the sweep's write lock, and the waiter then started its
    OWN competing resolve, amplifying the lock contention. The bound is
    now 25 s — under nginx's 60 s proxy read timeout for /api/v1/stream
    and under the player's 50 s watchdog — and a waiter joins the leader.
    """

    def test_wait_bound_is_25_seconds(self):
        self.assertEqual(viewer._RESOLVE_WAIT_SECONDS, 25.0)
        self.assertLess(viewer._RESOLVE_WAIT_SECONDS, 50.0,
                        "under the player's 50 s watchdog")
        self.assertLess(viewer._RESOLVE_WAIT_SECONDS, 60.0,
                        "under nginx's 60 s stream read timeout")

    def test_waiter_joins_leader_instead_of_resolving_twice(self):
        calls = []
        release = threading.Event()
        leader_answer = {"success": True,
                         "url": "https://cdn.example/winner.mp4"}

        def fake_resolve(source_id, **kwargs):
            calls.append(source_id)
            self.assertTrue(release.wait(5.0), "leader must be released")
            return dict(leader_answer)

        source_id = 987654
        with mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=fake_resolve):
            results = []

            def press():
                results.append(viewer._resolve_coalesced(
                    source_id, want="watch"))

            leader = threading.Thread(target=press)
            waiter = threading.Thread(target=press)
            leader.start()
            time.sleep(0.2)  # the leader must claim the slot first
            waiter.start()
            time.sleep(0.2)
            release.set()
            leader.join(10.0)
            waiter.join(10.0)
        self.assertFalse(leader.is_alive())
        self.assertFalse(waiter.is_alive())
        self.assertEqual(calls, [source_id],
                         "the waiter must not start its own resolve")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], leader_answer)
        self.assertEqual(results[1], leader_answer)


class StreamTimingLogTests(unittest.TestCase):
    """Per-step timing on the stream log lines (stream-slowness fix).

    The [stream-404] line carries lookup / recheck / resolve / bank ms,
    and a successful press past 5 s emits a [stream-slow] line with the
    same timing. A fast press logs nothing. A custom handler captures
    the records — ``assertLogs`` cannot express the no-line case.
    """

    def _capture(self, fn):
        records = []

        class _Sink(logging.Handler):
            def emit(self, record):
                records.append(record)

        logger = logging.getLogger("radd_stream.stream_404")
        sink = _Sink()
        logger.addHandler(sink)
        try:
            fn()
        finally:
            logger.removeHandler(sink)
        return records

    def test_404_line_carries_per_step_timing(self):
        started_at = time.monotonic() - 6.2
        timing = {"lookup_ms": 12.3, "recheck_ms": 0.0,
                  "resolve_ms": 6123.4}
        records = self._capture(lambda: viewer._log_stream_404(
            source_id=77, client_ip="127.0.0.1", diagnosis={"lookup": "hit",
                                                            "recheck": "async"},
            res={"reason": "re_resolve_failed", "fail_cause": 503},
            timing=timing, started_at=started_at))
        self.assertEqual(len(records), 1)
        line = records[0].getMessage()
        self.assertIn("[stream-404]", line)
        self.assertIn("lookup_ms=12.3", line)
        self.assertIn("recheck_ms=0.0", line)
        self.assertIn("resolve_ms=6123.4", line)
        self.assertIn("bank_ms=-", line)
        self.assertIn("total_ms=", line)
        self.assertGreater(float(timing["total_ms"]), 6000.0)

    def test_slow_line_emitted_only_past_five_seconds(self):
        timing = {"lookup_ms": 10.0, "recheck_ms": 0.0,
                  "resolve_ms": 6100.0, "bank_ms": 5.0, "warm_ms": 0.5}
        slow = self._capture(lambda: viewer._log_stream_slow(
            source_id=77, client_ip="127.0.0.1", timing=dict(timing),
            started_at=time.monotonic() - 6.2, outcome="302"))
        self.assertEqual(len(slow), 1)
        line = slow[0].getMessage()
        self.assertIn("[stream-slow]", line)
        self.assertIn("outcome=302", line)
        self.assertIn("resolve_ms=6100.0", line)
        # E92 (2026-12-03): the warm dispatch cost is on the line so a
        # future slow press names the step that held the response.
        self.assertIn("warm_ms=0.5", line)
        fast = self._capture(lambda: viewer._log_stream_slow(
            source_id=77, client_ip="127.0.0.1", timing=dict(timing),
            started_at=time.monotonic() - 0.1, outcome="302"))
        self.assertEqual(fast, [], "a fast press must log nothing")


class DownloadDescriptorFailoverTests(unittest.TestCase):
    """The download descriptor names a failover substitution.

    Stream-slowness fix, 2026-12-03: the public wire never names a
    ledger row id (provenance law), so the identity is an opaque handle
    for the row that actually served (``resolved_stream_id``), the flag
    that it was a substitution (``failover``), and the substituted file's
    quality (``resolved_quality``). A caller that pressed one quality and
    sees ``failover`` with a different ``resolved_quality`` knows the
    file was substituted and can refuse it instead of downloading the
    wrong file. All three are omitted when the pressed copy served.
    """

    SECRET = "test-stream-secret"

    def setUp(self):
        os.environ["RADD_STREAM_SECRET"] = self.SECRET
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        viewer._SIGNING_SECRET = None
        self.addCleanup(setattr, viewer, "_SIGNING_SECRET", None)

    def _res(self, **over):
        res = {"success": True, "id": 10,
               "url": "https://cdn.example/f.mp4",
               "mime_type": "video/mp4", "file_size_bytes": 1000,
               "is_resumable": True, "is_temporary": False}
        res.update(over)
        return res

    def test_pressed_copy_carries_no_failover_fields(self):
        token = redact.mint_token(10, self.SECRET)
        descriptor = viewer.download_descriptor(10, self._res(),
                                                token=token)
        self.assertEqual(descriptor["stream_id"], token)
        self.assertNotIn("failover", descriptor)
        self.assertNotIn("resolved_stream_id", descriptor)
        self.assertNotIn("resolved_quality", descriptor)

    def test_failover_winner_is_named_opaquely(self):
        token = redact.mint_token(10, self.SECRET)
        descriptor = viewer.download_descriptor(
            10, self._res(failover=True, failover_row_id=12,
                          failover_release_id=2,
                          failover_quality="1080p"),
            token=token)
        self.assertTrue(descriptor["failover"])
        self.assertEqual(descriptor["resolved_quality"], "1080p")
        resolved = descriptor["resolved_stream_id"]
        self.assertNotEqual(resolved, token,
                            "the winner's handle must differ from the press")
        self.assertEqual(
            redact.parse_token(resolved, self.SECRET, signed_only=True), 12)

    def test_cache_link_id_banks_under_the_winner_row(self):
        self.assertEqual(
            viewer._cache_link_id(self._res(failover=True,
                                            failover_row_id=12), 10), 12)
        self.assertEqual(viewer._cache_link_id(self._res(), 10), 10)
        self.assertEqual(
            viewer._cache_link_id(self._res(failover_row_id=None), 10), 10)


if __name__ == "__main__":
    print("fixture: %s (offline — fake resolvers/probers, temp DBs)"
          % Path(__file__).name)
    unittest.main(verbosity=2)
