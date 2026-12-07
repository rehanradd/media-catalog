#!/usr/bin/env python3
"""Offline unit tests for the device-probe pure logic (`device_probes.py`).

Covers token hashing, remote-config resolution/clamping, probe-result
validation (stable error vocabulary only, free text dropped), the
assignment queue ordering, and the two-token quorum rule. No socket,
no live DB, no fixture catalog: the queue tests build a minimal
`cat_links`/`cat_works` pair in a temp file.

Run from the repo root (the gate) or from Fast_Fetch/:
    python3 -S Fast_Fetch/test_device_probes.py
Stdlib only, `unittest`.
"""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path

import device_probes


class DeviceTokenTests(unittest.TestCase):
    def test_a_uuid_hashes_to_its_sha256(self):
        token = str(uuid.uuid4())
        self.assertEqual(device_probes.device_token_hash(token),
                         hashlib.sha256(token.encode("utf-8")).hexdigest())

    def test_a_non_uuid_is_not_an_identity(self):
        for bad in (None, "", "  ", "not-a-uuid", "12345",
                    "urn:uuid:zz"):
            self.assertIsNone(device_probes.device_token_hash(bad), bad)

    def test_two_tokens_hash_differently(self):
        self.assertNotEqual(
            device_probes.device_token_hash(str(uuid.uuid4())),
            device_probes.device_token_hash(str(uuid.uuid4())))


class ProbeConfigTests(unittest.TestCase):
    def test_missing_row_is_the_shipped_defaults(self):
        self.assertEqual(device_probes.resolve_probe_config(None),
                         device_probes.PROBE_DEFAULTS)
        self.assertEqual(device_probes.read_probe_config(_NoTableConn()),
                         device_probes.PROBE_DEFAULTS)

    def test_a_bad_value_falls_back_never_crashes(self):
        values = {"probe_enabled": "maybe", "probe_frequency": "hourly",
                  "probe_batch_size": 0, "probe_daily_cap": -5,
                  "probe_assign_policy": "sideways",
                  "probe_assign_target": "  hubcloud  ",
                  "probe_min_recheck_interval": 5}
        resolved = device_probes.resolve_probe_config(values)
        self.assertEqual(resolved["probe_enabled"], 1)
        self.assertEqual(resolved["probe_frequency"], "daily")
        self.assertEqual(resolved["probe_batch_size"], 10)
        self.assertEqual(resolved["probe_daily_cap"], 100)
        self.assertEqual(resolved["probe_assign_policy"], "hot_first")
        self.assertEqual(resolved["probe_assign_target"], "hubcloud")
        self.assertEqual(resolved["probe_min_recheck_interval"], 3600)

    def test_daily_cap_zero_means_no_probing_not_default(self):
        resolved = device_probes.resolve_probe_config(
            {"probe_daily_cap": 0})
        self.assertEqual(resolved["probe_daily_cap"], 0)

    def test_bounds_clamp_to_the_nearest_edge(self):
        resolved = device_probes.resolve_probe_config(
            {"probe_batch_size": 500, "probe_daily_cap": 5000,
             "probe_min_recheck_interval": 99999999})
        self.assertEqual(resolved["probe_batch_size"], 10)
        self.assertEqual(resolved["probe_daily_cap"], 1000)
        self.assertEqual(resolved["probe_min_recheck_interval"], 2592000)

    def test_a_good_row_passes_through_unchanged(self):
        values = {"probe_enabled": 0, "probe_frequency": "weekly",
                  "probe_batch_size": 25, "probe_daily_cap": 50,
                  "probe_assign_policy": "oldest_first",
                  "probe_assign_target": "hubcloud",
                  "probe_min_recheck_interval": 7200}
        self.assertEqual(device_probes.resolve_probe_config(values), values)


class _NoTableConn:
    """A connection whose config read always fails, like a predated DB."""

    def execute(self, *args, **kwargs):
        raise sqlite3.OperationalError("no such table: app_remote_config")


class NormalizeResultTests(unittest.TestCase):
    def _raw(self, **overrides):
        raw = {"stream_id": "handle-1", "ok": True, "http_status": 200,
               "protocol": "progressive", "content_type": "video/mp4",
               "size_bytes": 1500000, "latency_ms": 120,
               "speed_mbps": 42.0, "accepts_ranges": True,
               "resumable": True, "cors_open": False,
               "streamable": True, "downloadable": True, "error": "",
               "checked_at": time.time(), "app_version": "2.0.1",
               "device_form": "tablet"}
        raw.update(overrides)
        return raw

    def test_a_good_result_passes_through(self):
        sample = device_probes.normalize_probe_result(self._raw())
        self.assertIsNotNone(sample)
        self.assertTrue(sample["ok"])
        self.assertEqual(sample["device_form"], "tablet")
        self.assertEqual(sample["app_version"], "2.0.1")

    def test_free_text_error_is_dropped_never_stored(self):
        sample = device_probes.normalize_probe_result(
            self._raw(ok=False, error="Playback did not start"))
        self.assertEqual(sample["error"], "")
        sample = device_probes.normalize_probe_result(
            self._raw(ok=False, error="http_404"))
        self.assertEqual(sample["error"], "http_404")
        self.assertEqual(sample["http_status"], 200)  # status kept as sent

    def test_http_error_without_a_status_derives_one(self):
        sample = device_probes.normalize_probe_result(
            self._raw(ok=False, http_status=0, error="http_503"))
        self.assertEqual(sample["http_status"], 503)

    def test_a_result_without_a_plain_outcome_is_dropped(self):
        for bad_ok in (None, "yes", 2, 1.5):
            self.assertIsNone(device_probes.normalize_probe_result(
                self._raw(ok=bad_ok)), bad_ok)
        self.assertIsNotNone(device_probes.normalize_probe_result(
            self._raw(ok=1)))
        self.assertIsNotNone(device_probes.normalize_probe_result(
            self._raw(ok=0)))

    def test_a_result_without_a_handle_is_dropped(self):
        self.assertIsNone(device_probes.normalize_probe_result(
            self._raw(stream_id="")))
        self.assertIsNone(device_probes.normalize_probe_result(
            {"ok": True}))

    def test_an_unknown_protocol_is_unmeasured_not_invented(self):
        sample = device_probes.normalize_probe_result(
            self._raw(protocol="quantum"))
        self.assertEqual(sample["protocol"], "")

    def test_a_future_checked_at_is_now(self):
        now = time.time()
        sample = device_probes.normalize_probe_result(
            self._raw(checked_at=now + 999999), now=now)
        self.assertAlmostEqual(sample["checked_at"], now, delta=2)

    def test_an_unknown_device_form_is_a_phone(self):
        sample = device_probes.normalize_probe_result(
            self._raw(device_form="fridge"))
        self.assertEqual(sample["device_form"], "phone")


class QuorumTests(unittest.TestCase):
    def test_one_token_is_one_voice_not_ten(self):
        token = "hash-a"
        self.assertFalse(device_probes.device_failure_quorum(
            [token] * 10, sweep_corroborated=False))

    def test_two_tokens_are_a_quorum(self):
        self.assertTrue(device_probes.device_failure_quorum(
            ["hash-a", "hash-b"], sweep_corroborated=False))

    def test_a_sweep_verdict_corroborates_one_token(self):
        self.assertTrue(device_probes.device_failure_quorum(
            ["hash-a"], sweep_corroborated=True))
        self.assertFalse(device_probes.device_failure_quorum(
            [], sweep_corroborated=False))


class QueueTests(unittest.TestCase):
    """The assignment queue over a minimal projected catalog."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "queue.db"
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, title TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY,"
            " ledger_link_id INTEGER, work_id INTEGER, url TEXT,"
            " final_url TEXT, source_site TEXT, last_evidence_at REAL)")
        # Work 1 is the shared core (3 links); work 2 is a loner.
        self.conn.execute("INSERT INTO cat_works VALUES (1, 'Shared')")
        self.conn.execute("INSERT INTO cat_works VALUES (2, 'Lone')")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (1, 101, 1,"
            " 'https://hub.example/a', '', 'site-a', NULL)")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (2, 102, 1,"
            " 'https://hub.example/b', '', 'site-a', 1000.0)")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (3, 103, 1,"
            " 'https://cdn.example/c', '', 'site-b', 2000.0)")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (4, 104, 2,"
            " 'https://cdn.example/d', '', 'site-b', NULL)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def _config(self, **overrides):
        config = dict(device_probes.PROBE_DEFAULTS)
        config.update(overrides)
        return config

    def test_never_checked_links_are_candidates(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(), now=100000.0)
        self.assertEqual({row["link_id"] for row in rows}, {1, 2, 3, 4})

    def test_recently_checked_links_are_not_candidates(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(), now=3000.0)
        # Interval 86400: only the never-checked links qualify.
        self.assertEqual({row["link_id"] for row in rows}, {1, 4})

    def test_hot_first_puts_the_shared_work_first(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(), now=100000.0)
        self.assertEqual([row["link_id"] for row in rows], [1, 2, 3, 4])

    def test_oldest_first_is_pure_oldest(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(
                probe_assign_policy="oldest_first"),
            now=100000.0)
        self.assertEqual([row["link_id"] for row in rows], [1, 4, 2, 3])

    def test_host_policy_filters_to_the_named_host(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(
                probe_assign_policy="host", probe_assign_target="hub.example"),
            now=100000.0)
        self.assertEqual({row["link_id"] for row in rows}, {1, 2})

    def test_site_policy_filters_to_the_named_site(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(
                probe_assign_policy="site", probe_assign_target="site-b"),
            now=100000.0)
        self.assertEqual({row["link_id"] for row in rows}, {3, 4})

    def test_work_policy_filters_to_the_named_work(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(
                probe_assign_policy="work", probe_assign_target="2"),
            now=100000.0)
        self.assertEqual([row["link_id"] for row in rows], [4])

    def test_a_non_integer_work_target_is_no_candidates(self):
        rows = device_probes.pick_assignment_candidates(
            self.conn, config=self._config(
                probe_assign_policy="work", probe_assign_target="nope"),
            now=100000.0)
        self.assertEqual(rows, [])

    def test_host_of_url(self):
        self.assertEqual(device_probes.host_of_url(
            "https://hub.example:8443/a/b"), "hub.example")
        self.assertEqual(device_probes.host_of_url("not a url"), "")
        self.assertEqual(device_probes.host_of_url(""), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
