#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for `Fast_Fetch/prefetch_worker.py` and its run mode (gap A7).

The worker keeps the top-200 Tier-1 links warm in `resolved_cache`, but the
code alone never ran: its load ceiling parked it permanently while the box
idled at load 6-8. Gap A7 wires the run mode — a systemd timer + oneshot
service with a tuned ceiling (4.0) and a bounded wait (300s) — and these
tests pin that mode:

* a sweep warms the cache (a `source='pool'` row is banked, then served, and
  a second sweep skips the warm row without re-resolving);
* the load gate waits, proceeds when quiet, and yields the sweep after the
  max wait instead of hanging;
* a failed resolve banks nothing, and the in-process backoff holds;
* flagged posts — and public posts sharing a flagged work's canonical_key —
  are never selected, so the worker never resolves an adult link;
* the shipped systemd units describe the run mode (timer cadence, service
  command, deprioritisation, DB path);
* the CLI `--dry-run` plans a real sweep against a scratch DB without
  touching the network or banking a row.

No network, no production DB: every test runs against an in-memory SQLite
fixture (or a scratch temp file for the CLI test) with a stubbed resolver.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_fetch  # noqa: E402
import ops_db  # noqa: E402
import prefetch_worker  # noqa: E402
import resolved_cache  # noqa: E402
import tiers  # noqa: E402


def setUpModule():
    """Branch 2: ``record_resolved_cache`` now probes the URL at bank
    time. This suite banks fixture URLs offline, so the probe is faked
    as passing for every existing test — the refusal itself is proven
    by ``test_refused_bank_counts_as_failed_row`` below, which
    overrides this patch per test."""
    global _probe_patcher
    _probe_patcher = mock.patch.object(
        resolved_cache, "_media_probe", return_value=(True, None))
    _probe_patcher.start()


def tearDownModule():
    _probe_patcher.stop()


#: The only tables the worker's queries touch, with the columns `tiers`
#: reads when it ranks a release's links.
_SCHEMA = """
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, clean_title TEXT, title TEXT,
    is_18_plus INTEGER, canonical_key TEXT);
CREATE TABLE releases (
    id INTEGER PRIMARY KEY, post_id INTEGER, quality TEXT, codec TEXT,
    size TEXT, size_bytes INTEGER, resolution TEXT, quality_label TEXT,
    languages TEXT);
CREATE TABLE download_sources (
    id INTEGER PRIMARY KEY, release_id INTEGER, kind TEXT, status TEXT,
    source_url TEXT, final_url TEXT, service TEXT, source_name TEXT,
    http_status INTEGER, is_resumable INTEGER, rank_score INTEGER,
    file_size_bytes INTEGER, mime_type TEXT, playable INTEGER,
    streamable INTEGER, speed_mbps REAL, latency_ms INTEGER,
    last_checked_at TEXT);
"""


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    resolved_cache.init_resolved_cache(conn)
    return conn


def _ledger_file(tmp) -> Path:
    """A file-backed ledger with NO resolved_cache table (plan §3.1):
    the worker must never create one there — cache state lives in the
    ops file beside it (`<tmp>/radd_ops.db`)."""
    path = Path(tmp) / "ledger.db"
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA)
    conn.commit()
    conn.close()
    return path


def _ops_count(ledger_path) -> int:
    """Rows in the ops file's resolved_cache for a ledger path."""
    with ops_db.ops_read(ledger_path=str(ledger_path)) as ops_conn:
        return ops_conn.execute(
            "SELECT COUNT(*) FROM resolved_cache").fetchone()[0]


def _ops_row(ledger_path, link_id):
    """One ops-file cache row for a link id, or None."""
    with ops_db.ops_read(ledger_path=str(ledger_path)) as ops_conn:
        return ops_conn.execute(
            "SELECT link_id, url, source FROM resolved_cache"
            " WHERE link_id = ?", (link_id,)).fetchone()


def _add_public_post(conn, post_id=1, release_id=10, source_id=100):
    """One public work with a single playable direct link."""
    conn.execute(
        "INSERT INTO posts VALUES (?, ?, ?, 0, ?)",
        (post_id, "Test Film One", "Test Film One", "test-film-one"))
    conn.execute(
        "INSERT INTO releases VALUES (?, ?, '1080p', NULL, NULL, NULL, NULL, NULL, NULL)",
        (release_id, post_id))
    conn.execute(
        """INSERT INTO download_sources
           (id, release_id, kind, status, source_url, service, source_name,
            http_status, is_resumable, file_size_bytes, mime_type)
           VALUES (?, ?, 'direct', 'active',
                   'https://pixeldrain.com/api/file/TEST100',
                   'pixeldrain', 'Pixeldrain', 200, 1, 2000000000, 'video/mp4')""",
        (source_id, release_id))
    conn.commit()


def _add_flagged_post(conn, post_id=2, release_id=20, source_id=200,
                      canonical_key="flagged-film"):
    conn.execute(
        "INSERT INTO posts VALUES (?, ?, ?, 1, ?)",
        (post_id, "Flagged Film", "Flagged Film", canonical_key))
    conn.execute(
        "INSERT INTO releases VALUES (?, ?, '1080p', NULL, NULL, NULL, NULL, NULL, NULL)",
        (release_id, post_id))
    conn.execute(
        """INSERT INTO download_sources
           (id, release_id, kind, status, source_url, service, source_name,
            http_status, is_resumable, file_size_bytes, mime_type)
           VALUES (?, ?, 'direct', 'active',
                   'https://pixeldrain.com/api/file/TEST200',
                   'pixeldrain', 'Pixeldrain', 200, 1, 2000000000, 'video/mp4')""",
        (source_id, release_id))
    conn.commit()


def _add_twin_post(conn, post_id=3, release_id=30, source_id=300,
                   canonical_key="flagged-film"):
    """A public post sharing a flagged work's canonical_key: also excluded."""
    conn.execute(
        "INSERT INTO posts VALUES (?, ?, ?, 0, ?)",
        (post_id, "Flagged Film", "Flagged Film", canonical_key))
    conn.execute(
        "INSERT INTO releases VALUES (?, ?, '1080p', NULL, NULL, NULL, NULL, NULL, NULL)",
        (release_id, post_id))
    conn.execute(
        """INSERT INTO download_sources
           (id, release_id, kind, status, source_url, service, source_name,
            http_status, is_resumable, file_size_bytes, mime_type)
           VALUES (?, ?, 'direct', 'active',
                   'https://pixeldrain.com/api/file/TEST300',
                   'pixeldrain', 'Pixeldrain', 200, 1, 2000000000, 'video/mp4')""",
        (source_id, release_id))
    conn.commit()


@contextmanager
def _yield_conn(conn):
    yield conn


def _fake_resolve_factory(calls):
    """A resolver that always succeeds with a direct file, recording calls."""
    def _resolve(source_id, v2=True, background=False, allow_pow_solve=False,
                 want="either"):
        calls.append((source_id, v2, allow_pow_solve))
        return {"success": True, "id": source_id,
                "url": "https://pixeldrain.com/api/file/TEST100",
                "service": "pixeldrain", "is_temporary": False,
                "is_resumable": True, "mime_type": "video/mp4",
                "file_size_bytes": 2_000_000_000}
    return _resolve


class TestSweepWarmsCache(unittest.TestCase):
    def _run(self, tmp, calls, **over):
        """Run one sweep against the file ledger in `tmp`.

        The ledger is file-backed (a mode=ro open cannot read an
        in-memory DB) and RADD_DB_PATH points the worker at it, so the
        ops file lands beside it in the same temp dir — no shared
        state between tests, no writes to the repo's own DB path.
        """
        kwargs = dict(limit=1, min_fresh=3600.0, load_ceiling=4.0,
                      fail_backoff=900.0, dry_run=False, verbose=False,
                      max_wait_seconds=300.0, _failure_backoff={})
        kwargs.update(over)
        ledger = Path(tmp) / "ledger.db"
        with mock.patch.dict(os.environ,
                             {"RADD_DB_PATH": str(ledger)}), \
             mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=_fake_resolve_factory(calls)), \
             mock.patch.object(prefetch_worker, "current_load",
                               return_value=0.1):
            return prefetch_worker.prefetch_once(**kwargs)

    def test_sweep_warms_then_skips_warm_rows(self):
        """The proof gap A7 needs: a sweep banks a pool row, a second sweep
        serves it and does not re-resolve."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            calls: list = []
            stats = self._run(tmp, calls)
            self.assertEqual(stats["posts"], 1)
            self.assertEqual(stats["tier1"], 1)
            self.assertEqual(stats["resolved"], 1)
            self.assertEqual(stats["failed"], 0)
            self.assertEqual(calls, [(100, True, True)],
                             "the worker must resolve under the honest v2 contract "
                             "— and, as a background worker, it opts into the "
                             "filemoon PoW mint (API-06), so a press never solves")
            row = _ops_row(ledger, 100)
            self.assertIsNotNone(row, "the sweep must bank a cache row")
            self.assertEqual(row["source"], "pool")
            self.assertTrue(row["url"].endswith("/TEST100"))
            with ops_db.ops_read(ledger_path=str(ledger)) as ops_conn:
                self.assertIsNotNone(
                    resolved_cache.lookup_cache(ops_conn, 100),
                    "a banked row must serve immediately")
            stats2 = self._run(tmp, calls)
            self.assertEqual(stats2["warm"], 1, "the second sweep must skip the warm row")
            self.assertEqual(stats2["resolved"], 0)
            self.assertEqual(len(calls), 1, "a warm row must not be re-resolved")

    def test_failed_resolve_banks_nothing_and_backs_off(self):
        """A v2 refusal is not cacheable, and the in-process backoff holds
        the link for the rest of the sweep cycle."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            calls: list = []
            backoff: dict[int, float] = {}
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=lambda sid, v2=True, background=False, allow_pow_solve=False, want="either": (
                                       calls.append((sid, v2)),
                                       {"success": False, "code": "no_playable_source",
                                        "reason": "re_resolve_failed"})[1]), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=300.0,
                    _failure_backoff=backoff)
                self.assertEqual(stats["failed"], 1)
                self.assertEqual(stats["resolved"], 1)
                self.assertEqual(_ops_count(ledger), 0,
                                 "a failed resolve must bank nothing")
                stats2 = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=300.0,
                    _failure_backoff=backoff)
                self.assertEqual(stats2["resolved"], 0,
                                 "the backoff must hold the failed link")
                self.assertEqual(len(calls), 1)

    def test_refused_bank_counts_as_failed_row(self):
        """Branch 2 (self-healing): a resolve that banks nothing because
        the bank refused a non-media URL counts as a failed row — same
        as no_playable_source — so the backoff holds the link instead
        of retrying it hot. The named regression is the v2.0.0
        incident: HTML saved as .mkv and reported success."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            calls: list = []
            backoff: dict[int, float] = {}

            def _html_resolve(sid, v2=True, background=False,
                              allow_pow_solve=False, want="either"):
                calls.append((sid, v2))
                return {"success": True, "id": sid,
                        "url": "https://media.example.test/file.mkv",
                        "service": "pixeldrain", "is_temporary": False,
                        "is_resumable": True, "mime_type": "video/mp4",
                        "file_size_bytes": 2_000_000_000}

            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_html_resolve), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1), \
                 mock.patch.object(resolved_cache, "_media_probe",
                                   return_value=(False, None)):
                stats = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=300.0,
                    _failure_backoff=backoff)
                self.assertEqual(stats["failed"], 1)
                self.assertEqual(stats["resolved"], 1)
                self.assertEqual(_ops_count(ledger), 0,
                                 "a refused bank must write no row")
                stats2 = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=300.0,
                    _failure_backoff=backoff)
                self.assertEqual(stats2["resolved"], 0,
                                 "the backoff must hold the failed link")
                self.assertEqual(len(calls), 1)

    def test_post_with_no_playable_link_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.execute("INSERT INTO posts VALUES (4, 'No Links', 'No Links', 0, 'no-links')")
            conn.commit()
            conn.close()
            calls: list = []
            stats = self._run(tmp, calls)
            self.assertEqual(stats["posts"], 1)
            self.assertEqual(stats["skipped_no_link"], 1)
            self.assertEqual(calls, [])


def _add_post(conn, post_id, title="Film"):
    conn.execute("INSERT INTO posts VALUES (?, ?, ?, 0, ?)",
                 (post_id, title, title, "film-%d" % post_id))
    conn.commit()


def _add_release(conn, post_id, release_id, source_id, quality,
                 kind="direct", service="pixeldrain", source_url=None):
    conn.execute(
        "INSERT INTO releases VALUES (?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL)",
        (release_id, post_id, quality))
    conn.execute(
        """INSERT INTO download_sources
           (id, release_id, kind, status, source_url, service, source_name,
            http_status, is_resumable, file_size_bytes, mime_type)
           VALUES (?, ?, ?, 'active', ?, ?, ?, 200, 1, 2000000000, 'video/mp4')""",
        (source_id, release_id, kind,
         source_url or "https://pixeldrain.com/api/file/TEST%d" % source_id,
         service, service.capitalize()))
    conn.commit()


class TestFillLinks(unittest.TestCase):
    def test_start_plus_auto_rungs(self):
        """A fill warms the rung the player presses first (480p) AND the
        auto rung (1080p) — warming the Tier-1 winner alone would leave
        the 480p first press cold."""
        conn = _make_conn()
        _add_post(conn, 1, "Multi Band")
        _add_release(conn, 1, 10, 100, "480p")
        _add_release(conn, 1, 11, 101, "720p")
        _add_release(conn, 1, 12, 102, "1080p")
        self.assertEqual(
            prefetch_worker.fill_links_for_post(conn, tiers, 1), [100, 102])

    def test_single_band_dedupes_to_one_link(self):
        """No 480p rung: the start rung falls back to auto, so one link."""
        conn = _make_conn()
        _add_post(conn, 1)
        _add_release(conn, 1, 10, 100, "1080p")
        self.assertEqual(
            prefetch_worker.fill_links_for_post(conn, tiers, 1), [100])

    def test_download_only_warms_nothing(self):
        conn = _make_conn()
        _add_post(conn, 1)
        _add_release(conn, 1, 10, 100, "1080p", kind="download")
        self.assertEqual(
            prefetch_worker.fill_links_for_post(conn, tiers, 1), [])

    def test_huge_post_scans_at_most_fill_max_releases(self):
        """E92 (2026-12-03): a series post with thousands of releases must
        not pay a ladder per release — the fill scans at most
        FILL_MAX_RELEASES and still warms the start + auto rungs."""
        conn = _make_conn()
        _add_post(conn, 1, "Huge Series")
        for i in range(250):
            _add_release(conn, 1, 10 + i, 100 + i,
                         ("480p", "720p", "1080p")[i % 3])
        calls = []
        real_for_release = tiers.for_release

        def _counted(release, links):
            calls.append(1)
            return real_for_release(release, links)

        with mock.patch.object(tiers, "for_release",
                               side_effect=_counted):
            links = prefetch_worker.fill_links_for_post(conn, tiers, 1)
        self.assertEqual(links, [100, 102])
        self.assertEqual(len(calls), prefetch_worker.FILL_MAX_RELEASES)

    def test_best_band_past_the_cap_is_a_missed_warm_not_an_error(self):
        """When the best band lives past the cap, the fill warms the best
        band among the scanned releases — a missed warm, never a crash
        or a wrong link."""
        conn = _make_conn()
        _add_post(conn, 1, "Huge Series")
        for i in range(250):
            quality = "480p" if i < 200 else "1080p"
            _add_release(conn, 1, 10 + i, 100 + i, quality)
        self.assertEqual(
            prefetch_worker.fill_links_for_post(conn, tiers, 1), [100])


class TestFillSweep(unittest.TestCase):
    def _run(self, tmp, calls, **over):
        kwargs = dict(limit=10, min_fresh=3600.0, load_ceiling=4.0,
                      fail_backoff=900.0, dry_run=False, verbose=False,
                      max_wait_seconds=300.0, _failure_backoff={},
                      mode="fill", pins=())
        kwargs.update(over)
        ledger = Path(tmp) / "ledger.db"
        with mock.patch.dict(os.environ,
                             {"RADD_DB_PATH": str(ledger)}), \
             mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=_fake_resolve_factory(calls)), \
             mock.patch.object(prefetch_worker, "current_load",
                               return_value=0.1):
            return prefetch_worker.prefetch_once(**kwargs)

    def test_pins_go_first(self):
        """Pins resolve in pin order, not priority order."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_post(conn, 1, "Low")
            _add_release(conn, 1, 10, 100, "1080p")
            _add_post(conn, 2, "High")
            _add_release(conn, 2, 20, 200, "1080p")
            _add_release(conn, 2, 21, 201, "1080p")
            conn.close()
            calls: list = []
            stats = self._run(tmp, calls, pins=(1, 2), limit=2)
            self.assertEqual(stats["pins"], 2)
            self.assertEqual([c[0] for c in calls], [100, 200])

    def test_flagged_pin_is_dropped(self):
        """A pin is an operator's wish, never a bypass of the adult law."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            _add_flagged_post(conn)
            conn.close()
            calls: list = []
            stats = self._run(tmp, calls, pins=(2, 1), limit=2)
            self.assertEqual(stats["pins"], 1)
            self.assertEqual([c[0] for c in calls], [100])

    def test_hubcloud_family_resolves_last(self):
        """A hubcloud-family link resolves last even when its title has the
        higher priority — its FSL/FSLv2 clock must start as late as
        possible."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_post(conn, 1, "Hub")
            _add_release(conn, 1, 10, 100, "1080p", service="hubcloud",
                         source_url="https://hubcloud.example/file/1")
            _add_release(conn, 1, 11, 101, "1080p", service="hubcloud",
                         source_url="https://hubcloud.example/file/2")
            _add_post(conn, 2, "Pixel")
            _add_release(conn, 2, 20, 200, "1080p")
            conn.close()
            calls: list = []
            self._run(tmp, calls, limit=2)
            self.assertEqual([c[0] for c in calls], [200, 100])

    def test_fill_warmup_cap_bounds_links(self):
        """The cap slices links, start rung first: a cap of 1 keeps the
        480p link and drops the auto rung."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_post(conn, 1, "Multi")
            _add_release(conn, 1, 10, 100, "480p")
            _add_release(conn, 1, 11, 101, "1080p")
            conn.close()
            calls: list = []
            stats = self._run(tmp, calls, limit=1, warmup_count=1)
            self.assertEqual(stats["links"], 1)
            self.assertEqual([c[0] for c in calls], [100])


class TestParsePins(unittest.TestCase):
    def test_caps_at_twenty_and_dedupes(self):
        pins = prefetch_worker.parse_pins(",".join(str(i) for i in range(1, 23)))
        self.assertEqual(len(pins), 20)
        self.assertEqual(pins[0], 1)
        self.assertEqual(prefetch_worker.parse_pins("5, 5, 7"), (5, 7))

    def test_bad_entries_dropped(self):
        self.assertEqual(prefetch_worker.parse_pins("12, nope, -4, 0, 9"),
                         (12, 9))
        self.assertEqual(prefetch_worker.parse_pins(""), ())
        self.assertEqual(prefetch_worker.parse_pins(None), ())


class TestPrefetchLock(unittest.TestCase):
    def test_second_acquire_fails_until_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "prefetch.lock")
            first = prefetch_worker._try_flock(path)
            self.assertIsNotNone(first)
            self.assertIsNone(prefetch_worker._try_flock(path))
            first.close()
            third = prefetch_worker._try_flock(path)
            self.assertIsNotNone(third)
            third.close()

    def test_autocrawl_wait_returns_false_when_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "autocrawl.lock")
            held = prefetch_worker._try_flock(path)
            self.assertIsNotNone(held)
            try:
                with mock.patch.object(prefetch_worker, "LOAD_POLL_SECONDS", 0.01):
                    self.assertFalse(
                        prefetch_worker.wait_for_autocrawl_lock(path, 0.05))
            finally:
                held.close()
            self.assertTrue(prefetch_worker.wait_for_autocrawl_lock(path, 0.05))

    def test_guarded_sweep_yields_when_locked(self):
        """A held family lock yields the run without resolving anything;
        once free, the same guarded call runs the sweep."""
        calls: list = []
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            lock = str(Path(tmp) / "prefetch.lock")
            held = prefetch_worker._try_flock(lock)
            self.assertIsNotNone(held)
            args = argparse.Namespace(
                dry_run=False, lock_path=lock,
                autocrawl_lock_path=str(Path(tmp) / "nope.lock"),
                max_autocrawl_wait_seconds=300.0, min_fresh=3600.0,
                load_ceiling=4.0, fail_backoff=900.0, verbose=False,
                max_wait_seconds=0.05, db=str(ledger))
            try:
                with mock.patch.object(fast_fetch, "resolve_live_source",
                                       side_effect=_fake_resolve_factory(calls)):
                    stats = prefetch_worker._run_one_sweep(
                        args=args, limit=1, workers=1, warmup_count=None,
                        failure_backoff={}, pins=(), fill=False)
                self.assertIsNone(stats, "a held lock must yield the run")
                self.assertEqual(calls, [])
            finally:
                held.close()
            with mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_fake_resolve_factory(calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker._run_one_sweep(
                    args=args, limit=1, workers=1, warmup_count=None,
                    failure_backoff={}, pins=(), fill=False)
            self.assertIsNotNone(stats)
            self.assertEqual(stats["resolved"], 1)
            self.assertEqual([c[0] for c in calls], [100])


class TestAdultExclusion(unittest.TestCase):
    def test_flagged_and_twin_posts_are_never_selected(self):
        """Adult law, at the query: a flagged post is out, and so is every
        public post sharing its canonical_key — the worker never even
        resolves a link for a flagged work, let alone caches one."""
        conn = _make_conn()
        _add_flagged_post(conn)
        _add_twin_post(conn)
        self.assertEqual(prefetch_worker.select_priority_posts(conn, 10), [])
        calls: list = []
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            lconn = sqlite3.connect(ledger)
            _add_flagged_post(lconn)
            _add_twin_post(lconn)
            lconn.close()
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_fake_resolve_factory(calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker.prefetch_once(
                    limit=10, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=300.0,
                    _failure_backoff={})
            self.assertEqual(stats["posts"], 0)
            self.assertEqual(calls, [], "no adult link may ever be resolved")


class TestLoadGate(unittest.TestCase):
    def test_wait_proceeds_when_quiet(self):
        with mock.patch.object(prefetch_worker, "current_load", return_value=0.1):
            self.assertEqual(
                prefetch_worker.wait_for_quiet_machine(4.0), (False, False, False))

    def test_wait_blocks_then_proceeds(self):
        # current_load is read twice per gated round (the loop condition and
        # the log line), so the stub returns high once, then quiet forever.
        state = {"first": True}

        def _load():
            if state["first"]:
                state["first"] = False
                return 9.0
            return 0.1

        with mock.patch.object(prefetch_worker, "current_load",
                               side_effect=_load), \
             mock.patch.object(prefetch_worker, "LOAD_POLL_SECONDS", 0.01):
            self.assertEqual(
                prefetch_worker.wait_for_quiet_machine(4.0), (True, False, False))

    def test_wait_yields_after_max_wait(self):
        """A busy box must not hang a timer-driven sweep: after the max wait
        the gate reports timed_out and the caller yields."""
        with mock.patch.object(prefetch_worker, "current_load", return_value=9.0), \
             mock.patch.object(prefetch_worker, "LOAD_POLL_SECONDS", 0.01):
            blocked, stopping, timed_out = prefetch_worker.wait_for_quiet_machine(
                4.0, max_wait_seconds=0.05)
        self.assertTrue(blocked)
        self.assertFalse(stopping)
        self.assertTrue(timed_out)

    def test_sweep_yields_on_busy_box(self):
        """The sweep-level consequence: gated=1, nothing resolved, nothing
        banked, and the next timer firing retries."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            calls: list = []
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_fake_resolve_factory(calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=9.0), \
                 mock.patch.object(prefetch_worker, "LOAD_POLL_SECONDS", 0.01):
                stats = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0, fail_backoff=900.0,
                    dry_run=False, verbose=False, max_wait_seconds=0.05,
                    _failure_backoff={})
            self.assertEqual(stats["gated"], 1)
            self.assertEqual(stats["resolved"], 0)
            self.assertEqual(calls, [])
            self.assertEqual(_ops_count(ledger), 0)


class TestRunModeUnits(unittest.TestCase):
    """The shipped systemd units must describe the decided run mode."""

    def _read(self, name):
        path = Path(__file__).resolve().parent / name
        self.assertTrue(path.is_file(), f"{name} must ship beside the worker")
        return path.read_text(encoding="utf-8")

    def test_defaults_match_the_run_mode(self):
        self.assertEqual(prefetch_worker.LOAD_CEILING, 4.0,
                         "the ceiling default must be the tuned value, not the "
                         "2.0 that parked the worker permanently")
        self.assertEqual(prefetch_worker.MAX_WAIT_SECONDS, 300.0)

    def test_service_unit(self):
        src = self._read("radd-prefetch.service")
        self.assertIn("Type=oneshot", src)
        self.assertIn("WorkingDirectory=/opt/radd-stream", src)
        self.assertIn("User=ubuntu", src)
        self.assertIn(
            "RADD_DB_PATH=/home/ubuntu/radd-stream-data/merged_catalog_20261025.db", src)
        self.assertIn("prefetch_worker.py --once --limit 200 --load-ceiling 4.0", src)
        self.assertIn("--max-wait-seconds 300", src)
        self.assertIn("Nice=19", src, "background work must not steal the API's CPU")
        self.assertIn("IOSchedulingClass=idle", src)
        self.assertIn("TimeoutStartSec=7200", src,
                      "a full cold sweep may run over an hour")

    def test_timer_unit(self):
        src = self._read("radd-prefetch.timer")
        self.assertIn("OnCalendar=*-*-* 00,06,12,18:30:00", src,
                      "every 6h: the shortest cache horizon")
        self.assertIn("Persistent=true", src)
        self.assertIn("RandomizedDelaySec=600", src)
        self.assertIn("WantedBy=timers.target", src)
        self.assertNotIn("03:40", src, "must not collide with the catalog backup")
        for hour in ("02", "08", "14", "20"):
            self.assertNotIn(f"{hour}:00", src,
                             "must not collide with the autocrawl slots")

    def test_fill_units(self):
        """Fill at 18:00 (top 200, workers 2) and top-up at 21:00 (top 100,
        waits up to 45 min for the autocrawl merge). The sweep units stay
        untouched — the fill and the sweep serialise through the shared
        flock, they never merge into one unit."""
        fill_svc = self._read("radd-prefetch-fill.service")
        self.assertIn("--once --fill --limit 200 --workers 2", fill_svc)
        self.assertIn("--load-ceiling 4.0", fill_svc)
        self.assertIn("TimeoutStartSec=7200", fill_svc)
        self.assertIn("Nice=19", fill_svc)
        self.assertIn("IOSchedulingClass=idle", fill_svc)
        self.assertIn(
            "RADD_DB_PATH=/home/ubuntu/radd-stream-data/merged_catalog_20261025.db",
            fill_svc)
        fill_timer = self._read("radd-prefetch-fill.timer")
        self.assertIn("OnCalendar=*-*-* 18:00:00", fill_timer)
        self.assertIn("Persistent=true", fill_timer)
        topup_svc = self._read("radd-prefetch-topup.service")
        self.assertIn("--once --topup --workers 2", topup_svc)
        self.assertIn("--max-autocrawl-wait-seconds 2700", topup_svc)
        topup_timer = self._read("radd-prefetch-topup.timer")
        self.assertIn("OnCalendar=*-*-* 21:00:00", topup_timer)
        self.assertIn("Persistent=true", topup_timer)


class TestCliDryRun(unittest.TestCase):
    def test_dry_run_plans_without_banking_or_network(self):
        """The real CLI path, end to end on a scratch DB: --dry-run prints
        the plan, exits 0, and leaves resolved_cache empty."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "scratch.db"
            conn = sqlite3.connect(db)
            conn.executescript(_SCHEMA)
            conn.commit()
            _add_public_post(conn)
            conn.close()
            script = Path(__file__).resolve().parent / "prefetch_worker.py"
            proc = subprocess.run(
                [sys.executable, "-S", str(script), "--once", "--dry-run",
                 "--db", str(db)],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("would resolve source #100", proc.stdout)
            conn = sqlite3.connect(db)
            has_cache = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'resolved_cache'").fetchone()
            conn.close()
            self.assertIsNone(has_cache,
                              "a dry run must not write the ledger")
            self.assertEqual(_ops_count(db), 0,
                             "a dry run must bank nothing")

    def test_fill_dry_run_plans_both_rungs(self):
        """--fill --dry-run plans the start rung AND the auto rung, banks
        nothing, and never touches the network."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "scratch.db"
            conn = sqlite3.connect(db)
            conn.executescript(_SCHEMA)
            conn.commit()
            _add_post(conn, 5, "Multi Band")
            _add_release(conn, 5, 50, 500, "480p")
            _add_release(conn, 5, 51, 501, "1080p")
            conn.close()
            script = Path(__file__).resolve().parent / "prefetch_worker.py"
            proc = subprocess.run(
                [sys.executable, "-S", str(script), "--once", "--fill",
                 "--dry-run", "--db", str(db)],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("would resolve source #500", proc.stdout)
            self.assertIn("would resolve source #501", proc.stdout)
            conn = sqlite3.connect(db)
            has_cache = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'resolved_cache'").fetchone()
            conn.close()
            self.assertIsNone(has_cache,
                              "a dry run must not write the ledger")
            self.assertEqual(_ops_count(db), 0,
                             "a dry run must bank nothing")

    def test_topup_dry_run_covers_top_100(self):
        """--topup --dry-run plans the top 100 titles (FILL_TOPUP_LIMIT),
        not the old top 50: measured 2026-11-17, ranks 51-100 go cold by
        21:00 and the top-up is their only re-warm before the peak tail."""
        self.assertEqual(prefetch_worker.FILL_TOPUP_LIMIT, 100)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "scratch.db"
            conn = sqlite3.connect(db)
            conn.executescript(_SCHEMA)
            conn.commit()
            for i in range(1, 121):
                _add_post(conn, i, "Film %d" % i)
                _add_release(conn, i, 1000 + i, 2000 + i, "1080p")
            conn.close()
            script = Path(__file__).resolve().parent / "prefetch_worker.py"
            proc = subprocess.run(
                [sys.executable, "-S", str(script), "--once", "--topup",
                 "--dry-run", "--db", str(db)],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("selected 100 priority titles", proc.stdout)
            conn = sqlite3.connect(db)
            has_cache = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'resolved_cache'").fetchone()
            conn.close()
            self.assertIsNone(has_cache,
                              "a dry run must not write the ledger")
            self.assertEqual(_ops_count(db), 0,
                             "a dry run must bank nothing")


class TestOpsRetarget(unittest.TestCase):
    """Plan §3.1: the cache lives in the ops file, never the ledger."""

    def test_first_run_creates_ops_file_and_leaves_ledger_alone(self):
        """A ledger that never had resolved_cache + no ops file: the
        sweep still runs, banks into the ops file, and the ledger gains
        no cache table — a lookup on a missing table is a miss, not an
        exception."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            _add_public_post(conn)
            conn.close()
            self.assertFalse((Path(tmp) / "radd_ops.db").exists())
            calls: list = []
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_fake_resolve_factory(calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker.prefetch_once(
                    limit=1, min_fresh=3600.0, load_ceiling=4.0,
                    fail_backoff=900.0, dry_run=False, verbose=False,
                    max_wait_seconds=300.0, _failure_backoff={})
            self.assertEqual(stats["resolved"], 1)
            self.assertTrue((Path(tmp) / "radd_ops.db").is_file(),
                            "the first run creates the ops file")
            self.assertEqual(_ops_count(ledger), 1)
            conn = sqlite3.connect(ledger)
            try:
                self.assertFalse(
                    prefetch_worker._ledger_has_table(conn, "resolved_cache"),
                    "banking must not create the cache table on the ledger")
                self.assertTrue(
                    prefetch_worker._ledger_has_table(conn, "posts"))
            finally:
                conn.close()

    def test_resolved_cache_conn_read_misses_and_write_banks(self):
        """_resolved_cache_conn: write=False answers lookups without the
        flock (a miss on a fresh ops file); write=True banks one row
        under it."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.execute(
                "INSERT INTO posts VALUES (1, 'Film', 'Film', 0, 'film-1')")
            conn.commit()
            with prefetch_worker._resolved_cache_conn(conn) as ops_conn:
                self.assertIsNone(
                    resolved_cache.lookup_cache(ops_conn, 100))
            with prefetch_worker._resolved_cache_conn(
                    conn, write=True) as ops_conn:
                stored = resolved_cache.record_resolved_cache(
                    ops_conn, 100,
                    {"url": "https://pixeldrain.com/api/file/TEST100",
                     "service": "pixeldrain", "is_temporary": False,
                     "is_resumable": True, "mime_type": "video/mp4",
                     "file_size_bytes": 2_000_000_000},
                    source="pool", ledger_conn=conn)
                self.assertIsNotNone(stored)
            conn.close()
            self.assertEqual(_ops_count(ledger), 1)
            self.assertIsNotNone(_ops_row(ledger, 100))

    def test_demand_pins_read_ops_and_exclude_flagged(self):
        """Demand aggregates in the ops file, the adult exclusion reads
        the ledger: a hot flagged work and its hot unflagged twin are
        both dropped, the hot public work survives."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_public_post(conn, post_id=1)
            _add_flagged_post(conn, post_id=2)
            _add_twin_post(conn, post_id=3)
            conn.commit()
            with ops_db.ops_write(ledger_path=str(ledger)) as ops_conn:
                for work_id in (1, 2, 3):
                    for _ in range(resolved_cache.DEMAND_MIN_PRESSES):
                        resolved_cache.note_cold_press(
                            ops_conn, work_id=work_id, band="1080p")
            with ops_db.ops_read(ledger_path=str(ledger)) as ops_conn:
                self.assertEqual(
                    prefetch_worker._demand_pin_ids(ops_conn, conn), (1,))
            conn.close()


#: The live DB's projection tables (cat_works / cat_releases / cat_links),
#: plus the source tables the worker reads when it banks rows. The live
#: ledger has no merged `releases` table — the banked-size guard and the
#: H4 R7 guard both fail open on it by design.
_LIVE_SCHEMA = """
CREATE TABLE cat_works (
    id INTEGER PRIMARY KEY, work_key TEXT, title TEXT, year INTEGER,
    is_18_plus INTEGER, available_stream INTEGER, available_download INTEGER,
    best_quality_score INTEGER, imdb_rating REAL, imdb_id TEXT, tmdb_id INTEGER,
    updated_at REAL);
CREATE TABLE cat_releases (
    id INTEGER PRIMARY KEY, work_id INTEGER, resolution TEXT,
    quality_label TEXT, codec TEXT, size_bytes INTEGER, quality_score INTEGER);
CREATE TABLE cat_links (
    id INTEGER PRIMARY KEY, release_id INTEGER, work_id INTEGER,
    ledger_link_id INTEGER, kind TEXT, playability TEXT, state TEXT,
    service TEXT, source_name TEXT, http_status INTEGER, resumable INTEGER,
    rank_score INTEGER, speed_mbps REAL, latency_ms INTEGER,
    ephemeral INTEGER, last_evidence_at REAL, content_type TEXT,
    url TEXT, final_url TEXT);
CREATE TABLE download_sources (
    id INTEGER PRIMARY KEY, release_id INTEGER, kind TEXT, status TEXT,
    source_url TEXT, final_url TEXT, service TEXT, source_name TEXT,
    http_status INTEGER, is_resumable INTEGER, rank_score INTEGER,
    file_size_bytes INTEGER, mime_type TEXT, playable INTEGER,
    streamable INTEGER, speed_mbps REAL, latency_ms INTEGER,
    last_checked_at TEXT);
CREATE TABLE posts (
    id INTEGER PRIMARY KEY, clean_title TEXT, title TEXT, year INTEGER,
    is_18_plus INTEGER, canonical_key TEXT, imdb_id TEXT, tmdb_id INTEGER);
"""


def _live_ledger_file(tmp) -> Path:
    """A file-backed ledger with the LIVE schema (cat_* tables)."""
    path = Path(tmp) / "live.db"
    conn = sqlite3.connect(path)
    conn.executescript(_LIVE_SCHEMA)
    conn.commit()
    conn.close()
    return path


def _add_live_work(conn, work_id, title, links=1, adult=0, stream=1,
                   score=900, rating=8.0, imdb=None, tmdb=None):
    """One live work with a single 1080p release and `links` direct links.

    Link ledger ids are 1000*work_id + i; the release is 100*work_id.
    Each link also gets a download_sources row (the banked-size guard
    reads it) carrying the release's labeled size, so a bank is never
    refused by the guard."""
    conn.execute(
        "INSERT INTO cat_works (id, work_key, title, year, is_18_plus,"
        " available_stream, available_download, best_quality_score,"
        " imdb_rating, imdb_id, tmdb_id, updated_at)"
        " VALUES (?, ?, ?, 2024, ?, ?, 1, ?, ?, ?, ?, 0)",
        (work_id, "movie:%s:2024" % title.lower(), title, adult, stream,
         score, rating, imdb, tmdb))
    release_id = 100 * work_id
    conn.execute(
        "INSERT INTO cat_releases (id, work_id, resolution, quality_label,"
        " codec, size_bytes, quality_score)"
        " VALUES (?, ?, '1080p', '1080p', 'h264', 2000000000, 900)",
        (release_id, work_id))
    for i in range(links):
        ledger_id = 1000 * work_id + i
        conn.execute(
            "INSERT INTO cat_links (id, release_id, work_id, ledger_link_id,"
            " kind, playability, state, service, source_name, http_status,"
            " resumable, rank_score, speed_mbps, latency_ms, ephemeral,"
            " last_evidence_at, content_type)"
            " VALUES (?, ?, ?, ?, 'cdn_direct', 'stream', 'active',"
            " 'pixeldrain', 'pixeldrain', 200, 1, 900, 50.0, 100, 0, 0,"
            " 'video/mp4')",
            (ledger_id, release_id, work_id, ledger_id))
        conn.execute(
            "INSERT INTO download_sources (id, release_id, kind, status,"
            " source_url, final_url, service, source_name, http_status,"
            " is_resumable, rank_score, file_size_bytes, mime_type,"
            " playable, streamable)"
            " VALUES (?, ?, 'direct', 'active', ?, ?, 'pixeldrain',"
            " 'pixeldrain', 200, 1, 900, 2000000000, 'video/mp4', 1, 1)",
            (ledger_id, release_id,
             "https://pixeldrain.com/api/file/TEST%d" % ledger_id,
             "https://pixeldrain.com/api/file/TEST%d" % ledger_id))
    conn.commit()


def _add_live_link(conn, work_id, release_id, ledger_id, kind="cdn_direct",
                   state="active", content_type="video/mp4", rank=900,
                   playability="stream"):
    """One extra cat_link (+ download_sources row) on an existing release."""
    conn.execute(
        "INSERT INTO cat_links (id, release_id, work_id, ledger_link_id,"
        " kind, playability, state, service, source_name, http_status,"
        " resumable, rank_score, speed_mbps, latency_ms, ephemeral,"
        " last_evidence_at, content_type)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 'pixeldrain', 'pixeldrain', 200, 1,"
        " ?, 50.0, 100, 0, 0, ?)",
        (ledger_id, release_id, work_id, ledger_id, kind, playability,
         state, rank, content_type))
    conn.execute(
        "INSERT INTO download_sources (id, release_id, kind, status,"
        " source_url, final_url, service, source_name, http_status,"
        " is_resumable, rank_score, file_size_bytes, mime_type,"
        " playable, streamable)"
        " VALUES (?, ?, ?, 'active', ?, ?, 'pixeldrain',"
        " 'pixeldrain', 200, 1, ?, 2000000000, ?, 1, 1)",
        (ledger_id, release_id, kind,
         "https://pixeldrain.com/api/file/TEST%d" % ledger_id,
         "https://pixeldrain.com/api/file/TEST%d" % ledger_id,
         rank, content_type))
    conn.commit()


def _live_fake_resolve_factory(calls, by_id=None):
    """A resolver that records (source_id, want) and returns a direct file
    unless `by_id` maps the id to a different result (e.g. a playlist)."""
    def _resolve(source_id, v2=True, background=False, allow_pow_solve=False,
                 want="either"):
        calls.append((source_id, want))
        if by_id and source_id in by_id:
            return by_id[source_id]
        return {"success": True, "id": source_id,
                "url": "https://pixeldrain.com/api/file/TEST%d" % source_id,
                "service": "pixeldrain", "is_temporary": False,
                "is_resumable": True, "mime_type": "video/mp4",
                "file_size_bytes": 2_000_000_000}
    return _resolve


class TestLiveSelection(unittest.TestCase):
    """Warm-200: the set is computed from the live DB, never hard-coded."""

    def test_selection_picks_200_no_duplicates_all_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            for i in range(1, 251):
                _add_live_work(conn, i, "Film %d" % i, links=1)
            ids = [int(r["work_id"]) for r in
                   prefetch_worker.select_priority_works_live(conn, limit=200)]
            self.assertEqual(len(ids), 200)
            self.assertEqual(len(set(ids)), 200, "no duplicate works")
            self.assertTrue(all(1 <= wid <= 250 for wid in ids),
                            "every pick is a live work")

    def test_selection_excludes_adult_and_unstreamable(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Adult Film", links=50, adult=1)
            _add_live_work(conn, 2, "No Stream", links=50, stream=0)
            _add_live_work(conn, 3, "Plain Film", links=1)
            ids = [int(r["work_id"]) for r in
                   prefetch_worker.select_priority_works_live(conn, limit=200)]
            self.assertEqual(ids, [3],
                             "an adult or unstreamable work is never warmed, "
                             "however many links it has")

    def test_selection_ranks_by_links_then_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Few Links", links=1, score=900)
            _add_live_work(conn, 2, "Many Links", links=5, score=100)
            ids = [int(r["work_id"]) for r in
                   prefetch_worker.select_priority_works_live(conn, limit=200)]
            self.assertEqual(ids, [2, 1],
                             "link count outranks quality score")

    def test_selection_returns_empty_when_nothing_streamable(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "No Stream", links=10, stream=0)
            self.assertEqual(
                prefetch_worker.select_priority_works_live(conn, limit=200),
                [])

    def test_demand_maps_merged_presses_to_live_works_first(self):
        """A merged post id pressed often maps to its live work via imdb_id
        and is pinned ahead of the catalog-strength fill."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Hot Film", links=1, imdb="tt29355505")
            _add_live_work(conn, 2, "Cold Film", links=50)
            conn.execute(
                "INSERT INTO posts (id, clean_title, title, year,"
                " is_18_plus, canonical_key, imdb_id, tmdb_id)"
                " VALUES (72, 'toy story 5', 'Toy Story 5', 2026, 0,"
                " 'toy story 5', 'tt29355505', 1084244)")
            conn.commit()
            with ops_db.ops_write(ledger_path=str(ledger)) as ops_conn:
                for _ in range(resolved_cache.DEMAND_MIN_PRESSES):
                    resolved_cache.note_cold_press(
                        ops_conn, work_id=72, band="1080p")
            with ops_db.ops_read(ledger_path=str(ledger)) as ops_conn:
                demand = prefetch_worker._demand_live_work_ids(ops_conn, conn)
            self.assertEqual(demand, (1,),
                             "merged post 72 must map to live work 1")
            pinned = prefetch_worker.select_priority_works_live(
                conn, len(demand), only_ids=demand)
            self.assertEqual([int(r["work_id"]) for r in pinned], [1],
                             "the demanded work is pinnable under the same "
                             "exclusion")

    def test_demand_maps_watch_observations_work_keys(self):
        """A work_key a user actually watched maps directly, no id
        translation needed."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Watched Film", links=1)
            _add_live_work(conn, 2, "Unwatched Film", links=50)
            state_path = Path(tmp) / "user_state.db"
            state = sqlite3.connect(state_path)
            state.execute(
                "CREATE TABLE watch_observations (account_id INTEGER"
                " NOT NULL, work_key TEXT NOT NULL,"
                " season_number INTEGER NOT NULL DEFAULT 0,"
                " episode_number INTEGER NOT NULL DEFAULT 0,"
                " first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL,"
                " max_position_seconds REAL NOT NULL DEFAULT 0,"
                " PRIMARY KEY (account_id, work_key, season_number,"
                " episode_number))")
            state.execute(
                "INSERT INTO watch_observations (account_id, work_key,"
                " first_seen_at, last_seen_at, max_position_seconds)"
                " VALUES (1, 'movie:watched film:2024', 0, 100, 300)")
            state.commit()
            with ops_db.ops_read(ledger_path=str(ledger)) as ops_conn:
                demand = prefetch_worker._demand_live_work_ids(
                    ops_conn, conn, user_state_conn=state)
            state.close()
            self.assertEqual(demand, (1,))
            pinned = prefetch_worker.select_priority_works_live(
                conn, len(demand), only_ids=demand)
            self.assertEqual([int(r["work_id"]) for r in pinned], [1])


class TestLiveBandLinks(unittest.TestCase):
    """Warm-200: per-band winners and file backups from cat_releases/cat_links."""

    def test_three_bands_with_file_backup_for_playlist_winner(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=1)  # 1080p direct, id 1000
            # 720p: an HLS winner + a direct file backup.
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (720, 1, '720p', '720p', 'h264', 1000000000, 800)")
            _add_live_link(conn, 1, 720, 7200, kind="hls_manifest",
                           content_type="application/vnd.apple.mpegurl",
                           rank=950)
            _add_live_link(conn, 1, 720, 7201, kind="direct", rank=900)
            # 480p direct.
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (480, 1, '480p', '480p', 'h264', 500000000, 700)")
            _add_live_link(conn, 1, 480, 4800, kind="direct", rank=900)
            bands = prefetch_worker.live_band_links(conn, tiers, 1)
            self.assertEqual([b["band"] for b in bands],
                             ["1080p", "720p", "480p"])
            by_band = {b["band"]: b for b in bands}
            self.assertEqual(by_band["1080p"]["winner"], 1000)
            self.assertEqual(by_band["1080p"]["winner_kind"], "direct")
            self.assertEqual(by_band["720p"]["winner"], 7200)
            self.assertEqual(by_band["720p"]["winner_kind"], "hls_manifest")
            self.assertEqual(by_band["720p"]["file_backups"], [7201],
                             "the playlist winner needs a file backup so "
                             "download prepare can hit the bank")
            self.assertEqual(by_band["480p"]["file_backups"], [])

    def test_projection_kinds_translate_to_tiers_kinds(self):
        """The live projection speaks cdn_direct/cloud_page/bridge/embed/
        download_only; the ladder speaks direct/url/download. A
        cdn_direct file wins as a direct, a resolve_required cloud_page
        plays as a url, and an embed, a bridge and a download_only page
        never win a play band (Doraemon 2026 / _link_playable)."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            # 1080p: cdn_direct file (winner) + cloud_page (url backup).
            _add_live_link(conn, 1, 100, 1000, kind="cdn_direct",
                           playability="stream", rank=900)
            _add_live_link(conn, 1, 100, 1001, kind="cloud_page",
                           playability="resolve_required", rank=800)
            # 720p: only an embed, a bridge and a download_only page —
            # none of them can play, so the band does not exist.
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (720, 1, '720p', '720p', 'h264', 1000000000, 800)")
            _add_live_link(conn, 1, 720, 7200, kind="embed",
                           playability="resolve_required", rank=950)
            _add_live_link(conn, 1, 720, 7201, kind="bridge",
                           playability="none", rank=900)
            _add_live_link(conn, 1, 720, 7202, kind="download_only",
                           playability="download", rank=900)
            bands = prefetch_worker.live_band_links(conn, tiers, 1)
            self.assertEqual([b["band"] for b in bands], ["1080p"],
                             "the 720p band has no playable copy")
            self.assertEqual(bands[0]["winner"], 1000)
            self.assertEqual(bands[0]["winner_kind"], "direct",
                             "cdn_direct translates to direct")
            self.assertEqual(bands[0]["file_backups"], [1001],
                             "a resolve_required cloud_page is a url backup "
                             "that can yield a file on resolve")

    def test_download_only_work_has_no_bands(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (101, 1, '1080p', '1080p', 'h264', 2000000000, 900)")
            _add_live_link(conn, 1, 101, 1000, kind="download_only",
                           playability="download", rank=900)
            self.assertEqual(prefetch_worker.live_band_links(conn, tiers, 1), [],
                             "a download-only print is never a play rung")

    def test_dead_links_are_never_winners(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (101, 1, '1080p', '1080p', 'h264', 2000000000, 900)")
            _add_live_link(conn, 1, 101, 1000, kind="direct",
                           state="dead", rank=900)
            self.assertEqual(prefetch_worker.live_band_links(conn, tiers, 1), [],
                             "a dead link must never be warmed")

    def test_work_with_no_links_has_no_bands(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            self.assertEqual(prefetch_worker.live_band_links(conn, tiers, 1), [])


class TestLiveWarmsCache(unittest.TestCase):
    """Warm-200: a live sweep banks a row per band and skips warm rows."""

    def _run_live(self, ledger, calls, by_id=None, limit=200, **over):
        backoff: dict[int, float] = {}
        with mock.patch.dict(os.environ,
                             {"RADD_DB_PATH": str(ledger)}), \
             mock.patch.object(fast_fetch, "resolve_live_source",
                               side_effect=_live_fake_resolve_factory(
                                   calls, by_id=by_id)), \
             mock.patch.object(prefetch_worker, "current_load",
                               return_value=0.1):
            return prefetch_worker.prefetch_once(
                limit=limit, min_fresh=3600.0, load_ceiling=4.0,
                fail_backoff=900.0, dry_run=False, verbose=False,
                max_wait_seconds=300.0, _failure_backoff=backoff,
                live=True, **over)

    def test_live_sweep_banks_a_row_per_band_and_skips_warm(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=1)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (480, 1, '480p', '480p', 'h264', 500000000, 700)")
            _add_live_link(conn, 1, 480, 4800, kind="direct", rank=900)
            calls: list = []
            stats = self._run_live(ledger, calls)
            self.assertEqual(stats["resolved"], 2, "one resolve per band")
            self.assertEqual(stats["failed"], 0)
            self.assertEqual(calls, [(1000, "watch"), (4800, "watch")])
            for link_id in (1000, 4800):
                row = _ops_row(ledger, link_id)
                self.assertIsNotNone(row, f"link {link_id} must be banked")
                self.assertEqual(row[2], "pool",
                                 "live warm rows carry source='pool'")
            calls2: list = []
            stats2 = self._run_live(ledger, calls2)
            self.assertEqual(calls2, [],
                             "a second sweep must not re-resolve warm rows")
            self.assertEqual(stats2["warm"], 2)

    def test_live_sweep_warms_a_demanded_work_first(self):
        """End to end: a work real users pressed (demand) is warmed
        before a higher-link-count work — demand pins, catalog strength
        fills."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Hot Film", links=1, imdb="tt29355505")
            _add_live_work(conn, 2, "Cold Film", links=50)
            conn.execute(
                "INSERT INTO posts (id, clean_title, title, year,"
                " is_18_plus, canonical_key, imdb_id, tmdb_id)"
                " VALUES (72, 'toy story 5', 'Toy Story 5', 2026, 0,"
                " 'toy story 5', 'tt29355505', 1084244)")
            conn.commit()
            with ops_db.ops_write(ledger_path=str(ledger)) as ops_conn:
                for _ in range(resolved_cache.DEMAND_MIN_PRESSES):
                    resolved_cache.note_cold_press(
                        ops_conn, work_id=72, band="1080p")
            calls: list = []
            stats = self._run_live(ledger, calls, limit=2)
            self.assertEqual(stats["resolved"], 2)
            self.assertEqual(calls[0], (1000, "watch"),
                             "the demanded work's link is resolved first")
            self.assertEqual(calls[1], (2000, "watch"))

    def test_live_sweep_banks_a_file_row_for_a_playlist_winner(self):
        """An HLS winner banks a playlist row for play AND a file row for
        download — otherwise download prepare would still pay a cold
        resolve for that band."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (720, 1, '720p', '720p', 'h264', 1000000000, 800)")
            _add_live_link(conn, 1, 720, 7200, kind="hls_manifest",
                           content_type="application/vnd.apple.mpegurl",
                           rank=950)
            _add_live_link(conn, 1, 720, 7201, kind="direct", rank=900)
            playlist = {"success": True, "id": 7200,
                        "url": "https://example.test/hls/7200.m3u8",
                        "service": "pixeldrain", "is_temporary": False,
                        "is_resumable": True,
                        "mime_type": "application/vnd.apple.mpegurl",
                        "file_size_bytes": 1_000_000_000}
            calls: list = []
            stats = self._run_live(ledger, calls, by_id={7200: playlist})
            self.assertEqual(stats["resolved"], 2)
            self.assertEqual(stats["failed"], 0)
            self.assertEqual(stats["download_rows"], 1,
                             "the file backup is a download row")
            self.assertEqual(calls, [(7200, "watch"), (7201, "download")])
            winner = _ops_row(ledger, 7200)
            self.assertIsNotNone(winner)
            backup = _ops_row(ledger, 7201)
            self.assertIsNotNone(backup, "the file backup must be banked")
            with ops_db.ops_read(ledger_path=str(ledger)) as ops_conn:
                kinds = {r[0]: r[1] for r in ops_conn.execute(
                    "SELECT link_id, kind FROM resolved_cache"
                    " WHERE link_id IN (7200, 7201)")}
            self.assertEqual(kinds[7200], "playlist")
            self.assertEqual(kinds[7201], "file",
                             "download prepare only serves kind='file'")

    def test_live_sweep_fails_over_to_a_backup_when_the_winner_fails(self):
        """Band failover: the winner is a dead 'active' link (stored
        evidence lies), the backup resolves — the band still warms.
        The resolver's own failover is per-release, so a winner on a
        dead release can never reach a working copy on another
        release; the warmer walks the band's backups itself."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (101, 1, '1080p', '1080p', 'h264', 2000000000, 900)")
            # Winner: rank 950 (scores first). Backup: rank 900.
            _add_live_link(conn, 1, 101, 1000, kind="cdn_direct", rank=950)
            _add_live_link(conn, 1, 101, 1001, kind="cdn_direct", rank=900)
            calls: list = []

            def _flaky(sid, v2=True, background=False,
                       allow_pow_solve=False, want="either"):
                calls.append((sid, want))
                if sid == 1000:
                    return {"success": False, "code": "no_playable_source",
                            "reason": "re_resolve_failed"}
                return {"success": True, "id": sid,
                        "url": "https://pixeldrain.com/api/file/TEST%d" % sid,
                        "service": "pixeldrain", "is_temporary": False,
                        "is_resumable": True, "mime_type": "video/mp4",
                        "file_size_bytes": 2_000_000_000}

            backoff: dict[int, float] = {}
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_flaky), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker.prefetch_once(
                    limit=200, min_fresh=3600.0, load_ceiling=4.0,
                    fail_backoff=900.0, dry_run=False, verbose=False,
                    max_wait_seconds=300.0, _failure_backoff=backoff,
                    live=True)
            self.assertEqual(stats["failed"], 1,
                             "the dead winner counts once")
            self.assertGreaterEqual(stats["failover"], 1,
                                    "the backup was tried")
            self.assertEqual(calls[0], (1000, "watch"))
            self.assertIn((1001, "watch"), calls,
                          "the backup is resolved after the winner fails")
            self.assertIsNotNone(_ops_row(ledger, 1001),
                                 "the backup banks the band")
            self.assertIsNone(_ops_row(ledger, 1000),
                              "a failed winner banks nothing")

    def test_live_sweep_banks_nothing_for_a_failed_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=1)
            calls: list = []
            backoff: dict[int, float] = {}
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(
                     fast_fetch, "resolve_live_source",
                     side_effect=lambda sid, v2=True, background=False,
                     allow_pow_solve=False, want="either": (
                         calls.append((sid, want)),
                         {"success": False, "code": "no_playable_source",
                          "reason": "re_resolve_failed"})[1]), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1):
                stats = prefetch_worker.prefetch_once(
                    limit=200, min_fresh=3600.0, load_ceiling=4.0,
                    fail_backoff=900.0, dry_run=False, verbose=False,
                    max_wait_seconds=300.0, _failure_backoff=backoff,
                    live=True)
            self.assertEqual(stats["failed"], 1)
            self.assertEqual(stats["resolved"], 1)
            self.assertEqual(_ops_count(ledger), 0,
                             "a failed resolve must bank nothing")
            self.assertEqual(calls, [(1000, "watch")])

    def test_live_sweep_never_resolves_a_dead_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=0)
            conn.execute(
                "INSERT INTO cat_releases (id, work_id, resolution,"
                " quality_label, codec, size_bytes, quality_score)"
                " VALUES (101, 1, '1080p', '1080p', 'h264', 2000000000, 900)")
            _add_live_link(conn, 1, 101, 1000, kind="direct",
                           state="dead", rank=900)
            calls: list = []
            stats = self._run_live(ledger, calls)
            self.assertEqual(stats["resolved"], 0)
            self.assertEqual(calls, [])
            self.assertEqual(_ops_count(ledger), 0)


class TestGateStop(unittest.TestCase):
    """Warm-200: a live run yields while a gate holds the sweep."""

    def test_gate_holds_sweep(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = Path(tmp) / "fast-probe-sweep.stop"
            self.assertFalse(prefetch_worker._gate_holds_sweep(str(stop)))
            stop.write_text("gate\n", encoding="utf-8")
            self.assertTrue(prefetch_worker._gate_holds_sweep(str(stop)))

    def test_live_main_yields_when_gate_stop_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=1)
            stop = Path(tmp) / "fast-probe-sweep.stop"
            stop.write_text("gate\n", encoding="utf-8")
            calls: list = []
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_live_fake_resolve_factory(
                                       calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1), \
                 mock.patch.object(prefetch_worker, "log") as log_mock:
                rc = prefetch_worker.main(
                    ["--once", "--live", "--db", str(ledger),
                     "--gate-stop-file", str(stop)])
            self.assertEqual(rc, 0, "yielding is a clean exit, not a failure")
            self.assertEqual(calls, [],
                             "a gated run must resolve nothing")
            self.assertEqual(_ops_count(ledger), 0,
                             "a gated run must bank nothing")
            logged = " ".join(str(c[0][0]) for c in log_mock.call_args_list)
            self.assertIn("gate holds the sweep", logged)

    def test_live_main_runs_when_no_gate_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = _live_ledger_file(tmp)
            conn = sqlite3.connect(ledger)
            conn.row_factory = sqlite3.Row
            _add_live_work(conn, 1, "Film", links=1)
            stop = Path(tmp) / "fast-probe-sweep.stop"
            calls: list = []
            with mock.patch.dict(os.environ,
                                 {"RADD_DB_PATH": str(ledger)}), \
                 mock.patch.object(fast_fetch, "resolve_live_source",
                                   side_effect=_live_fake_resolve_factory(
                                       calls)), \
                 mock.patch.object(prefetch_worker, "current_load",
                                   return_value=0.1), \
                 mock.patch.object(prefetch_worker, "log"):
                rc = prefetch_worker.main(
                    ["--once", "--live", "--db", str(ledger),
                     "--gate-stop-file", str(stop)])
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [(1000, "watch")],
                             "no stop file means the run proceeds")


class TestWarm200Units(unittest.TestCase):
    """The shipped warm-200 units must describe the decided run mode."""

    def _read(self, name):
        path = Path(__file__).resolve().parent / name
        self.assertTrue(path.is_file(), f"{name} must ship beside the worker")
        return path.read_text(encoding="utf-8")

    def test_service_unit(self):
        src = self._read("radd-warm200.service")
        self.assertIn("Type=oneshot", src)
        self.assertIn("WorkingDirectory=/opt/radd-stream", src)
        self.assertIn("User=ubuntu", src)
        self.assertIn(
            "RADD_DB_PATH=/home/ubuntu/radd-stream-data/fast_fetch.db", src,
            "the live DB through the symlink, so a swap needs no unit edit")
        self.assertIn(
            "prefetch_worker.py --once --live --limit 200 --workers 2", src)
        self.assertIn("--load-ceiling 4.0", src)
        self.assertIn("Nice=19", src,
                      "background work must not steal the API's CPU")
        self.assertIn("IOSchedulingClass=idle", src)
        self.assertIn("TimeoutStartSec=7200", src,
                      "a full cold warm-200 may run over an hour")

    def test_timer_unit(self):
        src = self._read("radd-warm200.timer")
        self.assertIn(
            "OnCalendar=*-*-* 01,03,05,07,09,11,13,15,17,19,21,23:30:00", src,
            "every 2h, at :30 past odd hours")
        self.assertIn("Persistent=true", src)
        self.assertIn("RandomizedDelaySec=300", src)
        self.assertIn("WantedBy=timers.target", src)
        for hour in ("02", "08", "14", "20"):
            self.assertNotIn(f"{hour}:00", src,
                             "must not collide with the autocrawl slots")
        self.assertNotIn("03:40", src,
                         "must not collide with the catalog backup")
        self.assertNotIn("00:30", src,
                         "must not collide with the merged-catalog sweep")


if __name__ == "__main__":
    unittest.main()
