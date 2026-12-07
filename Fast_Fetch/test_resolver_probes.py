#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the H4 R9 serve-time resolver probe.

The audit behind this slice: no dead resolution is ever *banked* — every
bank path goes through a probe (``resolve_live_source`` Stage-1/Stage-2/
fresh, ``verify_candidate``, the pool fill, and ``record_resolved_cache``
refusing stale envelopes) — but the stream/download routes *serve* a banked
URL on a clock horizon alone, up to 24 h for a permanent direct file, with
no liveness evidence after the probe that banked it. What this pins:

* the recheck (``serve_verify.recheck_banked``): a row banked within the
  600 s fresh-verdict window serves at once with no probe; an older row is
  re-probed once with the existing capped prober (5 s, ranged GET, the same
  HEAD-liar fallback and clearance the resolver uses). A verifying probe
  serves the row and refreshes it (``resolved_at``/``reverify_after`` move
  to now); an endpoint-answered failure (404, page, empty file, expired
  URL) refuses it; a probe that gets no HTTP answer at all serves the row
  anyway (fail-open — a network blip says nothing about the link) without
  refreshing it, so the next press re-probes. A download additionally
  refuses a playlist even when the probe passes;
* the route half (``viewer._servable_banked_hit``): lookup + recheck in one
  call — on the play path an aging row is served AT ONCE and re-probed in
  the background (fail-open serve, 2026-12-03): a refused row is
  invalidated, so the NEXT press reads as a cache miss and the live
  resolver below re-resolves and fails over instead of 302-ing a dead
  winner; the download path keeps the blocking re-probe, so a dead aging
  row still reads as a miss there. A fresh row is returned untouched, and
  a missing row is still None;
* the bank law, pinned again here: a stale (unre-resolvable) envelope is
  never banked, whoever the caller is.

No network, no production DB: every test runs against a scratch SQLite
file with an injected stub prober. The stub returns the same dict shape
``link_health.probe`` returns (``ok`` / ``http_status`` / ``protocol`` /
``content_type`` / ``size_bytes`` / ``error``).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_fetch  # noqa: E402
import ops_db  # noqa: E402
import resolved_cache  # noqa: E402
import serve_verify  # noqa: E402
import viewer  # noqa: E402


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


NOW = 1_800_000_000.0
LEDGER_ID = 7
FILE_URL = "https://pixeldrain.com/api/file/s2yMcLkb"
PLAYLIST_URL = "https://pixeldrain.com/api/file/master.m3u8"
EXPIRED_URL = "https://pixeldrain.com/api/file/s2yMcLkb?expires=1700000000"


def ok_file(url, timeout=None):
    return {"ok": True, "http_status": 200, "protocol": "progressive",
            "content_type": "video/mp4", "size_bytes": 12345, "error": ""}


def ok_playlist(url, timeout=None):
    return {"ok": True, "http_status": 200, "protocol": "hls",
            "content_type": "application/vnd.apple.mpegurl",
            "size_bytes": 5000, "error": ""}


def dead_404(url, timeout=None):
    return {"ok": False, "http_status": 404, "protocol": "",
            "content_type": "text/html", "size_bytes": 0, "error": ""}


def webview_page(url, timeout=None):
    return {"ok": True, "http_status": 200, "protocol": "html_page",
            "content_type": "text/html", "size_bytes": 100, "error": ""}


def empty_file(url, timeout=None):
    return {"ok": True, "http_status": 200, "protocol": "progressive",
            "content_type": "video/mp4", "size_bytes": 0, "error": ""}


def no_answer(url, timeout=None):
    return {"ok": False, "http_status": 0, "protocol": "",
            "content_type": "", "size_bytes": 0, "error": "transport"}


def raising_prober(url, timeout=None):
    raise RuntimeError("prober blew up")


class CountingProber:
    """A prober that records every call and answers from a fixed verdict."""

    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = []

    def __call__(self, url, timeout=None):
        self.calls.append((url, timeout))
        if callable(self.verdict):
            return self.verdict(url, timeout=timeout)
        return dict(self.verdict)


class ResolverProbesFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "wire.db"
        orig_db_path = fast_fetch.DB_PATH
        fast_fetch.DB_PATH = self.db_path
        self.addCleanup(setattr, fast_fetch, "DB_PATH", orig_db_path)
        # The background recheck opens its own connection through
        # viewer.get_db(), which reads viewer.DB_PATH — patch it to the
        # same scratch file, or the recheck would run against the repo's
        # own database instead of this fixture.
        orig_viewer_db_path = viewer.DB_PATH
        viewer.DB_PATH = self.db_path
        self.addCleanup(setattr, viewer, "DB_PATH", orig_viewer_db_path)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        # G3: the resolved cache lives in the ops file, not the ledger —
        # create it there (the ledger connection stays the catalog half
        # only: download_sources for the lookup guard / refresh reads).
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            resolved_cache.init_resolved_cache(ops)
        self.conn.execute(
            "INSERT INTO download_sources (id, release_id, service,"
            " source_url, final_url, playback_type, status, is_temporary)"
            " VALUES (?, 1, 'pixeldrain', ?, ?, 'direct', 'active', 0)",
            (LEDGER_ID, FILE_URL, FILE_URL))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    # ---- harness ------------------------------------------------------
    def bank(self, *, url=FILE_URL, mime="video/mp4", age=0,
             expires_in=86400.0, is_temporary=0):
        resolved_at = NOW - age
        # G3: the bank lands in the ops file; the ledger connection is
        # the size guard's `ledger_conn`.
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            resolved_cache.record_resolved_cache(
                ops, LEDGER_ID,
                {"url": url, "mime_type": mime, "service": "pixeldrain",
                 "expires_in": expires_in, "is_temporary": is_temporary},
                now=resolved_at, ledger_conn=self.conn)
        return resolved_at

    def lookup(self, *, want="watch"):
        with ops_db.ops_read(ledger_path=self.db_path) as ops:
            return resolved_cache.lookup_cache(ops, LEDGER_ID, want=want,
                                               now=NOW,
                                               ledger_conn=self.conn)

    def row(self):
        with ops_db.ops_read(ledger_path=self.db_path) as ops:
            ops.row_factory = sqlite3.Row
            return ops.execute(
                "SELECT resolved_at, reverify_after, fail_count"
                " FROM resolved_cache WHERE link_id = ?",
                (LEDGER_ID,)).fetchone()

    def recheck(self, hit, **kwargs):
        """``serve_verify.recheck_banked`` with a writable ops connection.

        G3: the recheck's refresh lands in the ops file, so the call
        takes a short ops write (committed on exit) instead of the
        ledger connection the pre-G3 fixture passed.
        """
        with ops_db.ops_write(ledger_path=self.db_path) as ops:
            return serve_verify.recheck_banked(hit, conn=ops, **kwargs)

    def _blocking_prober(self, verdict, entered, released):
        """A prober that blocks until `released` is set, then answers.

        The fail-open proof: a `_servable_banked_hit` that returns while
        this prober is still blocked cannot have waited on the re-probe.
        The 10 s wait is a backstop, never the plan — the test releases it
        as soon as the serve has returned.
        """
        def probe(url, timeout=None):
            entered.set()
            released.wait(10.0)
            return verdict(url, timeout=timeout)
        return probe

    def _wait_for_async(self, predicate, *, timeout=5.0):
        """Wait until `predicate` holds AND the background recheck for
        this link has fully finished (its in-flight entry cleared), so
        the next test cannot inherit a stale dedup entry for the same
        ledger id."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate() and viewer._ASYNC_RECHECK_IN_FLIGHT.get(
                    (LEDGER_ID, "watch")) is None:
                return True
            time.sleep(0.05)
        return predicate() and viewer._ASYNC_RECHECK_IN_FLIGHT.get(
            (LEDGER_ID, "watch")) is None


class RecheckBankedTests(ResolverProbesFixture):
    def test_fresh_row_serves_without_a_probe(self):
        """A row banked 60 s ago is still inside the 600 s fresh window:
        served at once, and the prober is never called."""
        self.bank(age=60)
        prober = CountingProber(ok_file)
        hit = self.lookup()
        self.assertIsNotNone(hit)
        check = self.recheck(hit, now=NOW,
                                            prober=prober)
        self.assertTrue(check["serve"])
        self.assertEqual(check["reason"], "fresh")
        self.assertFalse(check["refreshed"])
        self.assertEqual(prober.calls, [])

    def test_boundary_600s_is_fresh_601s_is_probed(self):
        """The fresh window is exactly VERIFIED_FRESHNESS_S: 600 s old
        serves unprobed, 601 s old pays one probe."""
        self.bank(age=600)
        prober = CountingProber(ok_file)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=prober)
        self.assertTrue(check["serve"])
        self.assertEqual(prober.calls, [])
        self.bank(age=601)
        prober = CountingProber(ok_file)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=prober)
        self.assertTrue(check["serve"])
        self.assertEqual(len(prober.calls), 1)

    def test_aged_row_with_verifying_probe_serves_and_refreshes(self):
        """An hour-old row that still plays is served, and its clock moves
        to now — the next press inside the window is instant again."""
        old_resolved_at = self.bank(age=3600)
        old_reverify = self.row()["reverify_after"]
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=ok_file)
        self.assertTrue(check["serve"])
        self.assertEqual(check["reason"], "reprobed")
        self.assertTrue(check["refreshed"])
        self.conn.commit()
        row = self.row()
        self.assertEqual(row["resolved_at"], NOW)
        self.assertGreater(row["resolved_at"], old_resolved_at)
        # The horizon is expiry-bound (the measured expiry caps it), so it
        # does not move — but the refresh must never shrink it, and the row
        # stays servable.
        self.assertGreaterEqual(row["reverify_after"], old_reverify)
        self.assertIsNotNone(self.lookup())

    def test_aged_row_with_404_is_refused_and_not_refreshed(self):
        """An hour-old row whose file is gone is NOT served, and its clock
        is untouched — the caller falls through to the live resolver."""
        old_resolved_at = self.bank(age=3600)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=dead_404)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "http_404")
        self.assertFalse(check["refreshed"])
        self.assertEqual(self.row()["resolved_at"], old_resolved_at)

    def test_aged_row_with_no_answer_serves_but_is_not_refreshed(self):
        """A probe that gets no HTTP answer at all says nothing about the
        link: the row is served anyway (fail-open), but its clock does NOT
        move, so the next press re-probes."""
        old_resolved_at = self.bank(age=3600)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=no_answer)
        self.assertTrue(check["serve"])
        self.assertEqual(check["reason"], "transport")
        self.assertFalse(check["refreshed"])
        self.assertEqual(self.row()["resolved_at"], old_resolved_at)

    def test_aged_row_serving_a_page_is_refused(self):
        """A 200 that is a bridge/soft-404 page is not media: refused."""
        self.bank(age=3600)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=webview_page)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "webview")

    def test_aged_row_with_empty_file_is_refused(self):
        """Content-Length 0 on a video URL is dead without reading a body."""
        self.bank(age=3600)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=empty_file)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "empty_file")

    def test_playlist_is_refused_for_download_but_not_for_watch(self):
        """A download needs a single file: a verifying playlist probe still
        refuses the row for a download caller, while a watch caller serves
        it."""
        self.bank(url=PLAYLIST_URL,
                  mime="application/vnd.apple.mpegurl", age=3600)
        hit = self.lookup()
        self.assertEqual(hit["kind"], "playlist")
        check = self.recheck(hit, want="download",
                                            now=NOW,
                                            prober=ok_playlist)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "playlist_for_download")
        check = self.recheck(hit, want="watch",
                                            now=NOW,
                                            prober=ok_playlist)
        self.assertTrue(check["serve"])

    def test_expired_url_is_refused_without_a_probe(self):
        """An explicit expiry in the URL that has passed is evidence
        without a probe: refused, and the prober is never called."""
        self.bank(url=EXPIRED_URL, age=3600)
        prober = CountingProber(ok_file)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=prober)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "expired_url")
        self.assertEqual(prober.calls, [])

    def test_prober_fault_is_fail_open(self):
        """A prober that raises is 'no answer': serve, do not refresh."""
        old_resolved_at = self.bank(age=3600)
        hit = self.lookup()
        check = self.recheck(hit, now=NOW,
                                            prober=raising_prober)
        self.assertTrue(check["serve"])
        self.assertEqual(check["reason"], "transport")
        self.assertFalse(check["refreshed"])
        self.assertEqual(self.row()["resolved_at"], old_resolved_at)

    def test_row_without_a_url_is_refused(self):
        """A hit with no URL cannot be served at all."""
        check = self.recheck(
            {"link_id": LEDGER_ID, "url": "", "resolved_at": NOW - 3600,
             "expires_at": None, "category": "B", "kind": "file"},
            now=NOW, prober=ok_file)
        self.assertFalse(check["serve"])
        self.assertEqual(check["reason"], "no_url")

    def test_verified_row_serves_without_a_connection_but_is_not_refreshed(self):
        """With no connection the verdict is the same — only the refresh
        is skipped, because there is nowhere to write it."""
        self.bank(age=3600)
        hit = self.lookup()
        check = serve_verify.recheck_banked(hit, now=NOW, prober=ok_file)
        self.assertTrue(check["serve"])
        self.assertFalse(check["refreshed"])


class ServableBankedHitTests(ResolverProbesFixture):
    def test_fresh_row_is_returned_without_a_probe(self):
        """The route helper returns a fresh row untouched, probe-free."""
        self.bank(age=60)
        prober = CountingProber(ok_file)
        hit = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                           want="watch", now=NOW,
                                           prober=prober)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["url"], FILE_URL)
        self.assertEqual(prober.calls, [])

    def test_aged_dead_row_serves_now_but_not_on_the_next_press(self):
        """Fail-open serve (stream-slowness fix, 2026-12-03): an aged row
        whose file 404s is still served on THIS press — the player must
        not wait on the re-probe — and the background recheck invalidates
        it, so the NEXT press reads as a cache miss and falls through to
        the live resolver and its failover."""
        self.bank(age=3600)
        entered, released = threading.Event(), threading.Event()
        prober = self._blocking_prober(dead_404, entered, released)
        started = time.monotonic()
        hit = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                           want="watch", now=NOW,
                                           prober=prober)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(hit, "this press serves at once")
        self.assertEqual(hit["url"], FILE_URL)
        self.assertLess(elapsed, 2.0,
                        "the serve must not wait on the blocked re-probe")
        released.set()
        gone = self._wait_for_async(lambda: self.row() is None)
        self.assertTrue(gone, "the background recheck must invalidate")
        again = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                            want="watch", now=NOW,
                                            prober=dead_404)
        self.assertIsNone(again, "the next press must miss the cache")

    def test_aged_live_row_is_returned_and_refreshed_in_background(self):
        """Fail-open serve (stream-slowness fix, 2026-12-03): an aged row
        that still plays is returned at once, and the background recheck
        refreshes its clock to the press's pinned NOW — the recheck
        inherits the request's clock, so the refresh is exact, not a race
        with the wall clock."""
        old_resolved_at = self.bank(age=3600)
        old_reverify = self.row()["reverify_after"]
        entered, released = threading.Event(), threading.Event()
        prober = self._blocking_prober(ok_file, entered, released)
        started = time.monotonic()
        hit = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                           want="watch", now=NOW,
                                           prober=prober)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(hit)
        self.assertEqual(hit["url"], FILE_URL)
        self.assertLess(elapsed, 2.0,
                        "the serve must not wait on the blocked re-probe")
        released.set()
        refreshed = self._wait_for_async(
            lambda: (row := self.row()) is not None
            and row["resolved_at"] == NOW)
        self.assertTrue(refreshed,
                        "the background recheck must refresh the clock")
        row = self.row()
        self.assertEqual(row["resolved_at"], NOW)
        self.assertGreater(row["resolved_at"], old_resolved_at)
        self.assertGreaterEqual(row["reverify_after"], old_reverify)

    def test_aged_playlist_row_is_a_miss_for_download(self):
        """A playlist row is never a download candidate: the lookup
        itself refuses it for want='download'."""
        self.bank(url=PLAYLIST_URL,
                  mime="application/vnd.apple.mpegurl", age=3600)
        hit = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                           want="download", now=NOW,
                                           prober=ok_playlist)
        self.assertIsNone(hit)

    def test_missing_row_is_none(self):
        """No banked row is still a miss, probe or no probe."""
        hit = viewer._servable_banked_hit(self.conn, LEDGER_ID,
                                           want="watch", now=NOW,
                                           prober=ok_file)
        self.assertIsNone(hit)


class BankLawTests(ResolverProbesFixture):
    def test_stale_envelope_is_never_banked(self):
        """The bank law, pinned again here: a v1 stale envelope (a URL we
        could NOT re-resolve) is never bankable, whoever the caller is."""
        stored = resolved_cache.record_resolved_cache(
            self.conn, LEDGER_ID,
            {"url": FILE_URL, "mime_type": "video/mp4",
             "service": "pixeldrain", "stale": True},
            now=NOW)
        self.assertIsNone(stored)
        self.assertIsNone(self.lookup())


class ResolveDeadlineTests(unittest.TestCase):
    """The per-candidate resolve bound (Phase 2, 2026-12-08): a caller
    sets one candidate's deadline on its thread and every resolver
    fetch caps its own timeout at the remaining time, so a slow host
    cannot eat the whole prepare call. No deadline set means
    unchanged behaviour."""

    def _resolvers(self):
        hr = fast_fetch._embed_resolvers()
        self.assertIsNotNone(hr, "host_resolvers must load")
        return hr

    def test_cap_is_identity_without_a_deadline(self):
        hr = self._resolvers()
        self.assertEqual(hr._cap_fetch_timeout(15), 15)
        self.assertEqual(hr._cap_fetch_timeout(2.5), 2.5)

    def test_cap_limits_timeout_to_the_remaining_deadline(self):
        hr = self._resolvers()
        now = time.monotonic()
        with hr.resolve_deadline_scope(now + 2.0):
            capped = hr._cap_fetch_timeout(15)
            self.assertLessEqual(capped, 2.0)
            self.assertGreater(capped, 1.0)
            # A nested scope takes the earlier deadline.
            with hr.resolve_deadline_scope(now + 1.0):
                nested = hr._cap_fetch_timeout(15)
                self.assertLessEqual(nested, 1.0)
                self.assertGreater(nested, 0.0)
            # The outer deadline is restored on exit.
            restored = hr._cap_fetch_timeout(15)
            self.assertLessEqual(restored, 2.0)
            self.assertGreater(restored, 1.0)
        # And cleared after the scope exits: the next resolve on this
        # thread fetches with its own timeout, not a stale bound.
        self.assertEqual(hr._cap_fetch_timeout(15), 15)

    def test_cap_never_below_a_real_timeout(self):
        hr = self._resolvers()
        with hr.resolve_deadline_scope(time.monotonic() - 1.0):
            self.assertEqual(hr._cap_fetch_timeout(15), 0.05)

    def test_http_request_passes_the_capped_timeout(self):
        # The bound is honoured where the network actually happens:
        # http_request hands the keep-alive pool a timeout capped at
        # the deadline's remainder, not its own 15 s default.
        hr = self._resolvers()
        seen = {}

        def _capture(url, **kwargs):
            seen.update(kwargs)
            return (0, "", {}, url)

        with mock.patch.object(hr._KEEPALIVE, "fetch",
                               side_effect=_capture):
            hr.http_request("https://example.com/x")
            self.assertEqual(seen.get("timeout"), hr.DEFAULT_TIMEOUT)
            with hr.resolve_deadline_scope(time.monotonic() + 2.0):
                hr.http_request("https://example.com/x")
                self.assertLessEqual(seen.get("timeout"), 2.0)
                self.assertGreater(seen.get("timeout"), 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
