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

    def test_a_frankfurt_result_names_a_link_id_not_a_handle(self):
        raw = self._raw()
        raw.pop("stream_id")
        raw["link_id"] = 123
        sample = device_probes.normalize_probe_result(raw, frankfurt=True)
        self.assertIsNotNone(sample)
        self.assertEqual(sample["link_id"], 123)
        self.assertEqual(sample["stream_id"], "")

    def test_a_frankfurt_result_without_a_link_id_is_dropped(self):
        self.assertIsNone(device_probes.normalize_probe_result(
            self._raw(), frankfurt=True))
        self.assertIsNone(device_probes.normalize_probe_result(
            self._raw(link_id=0), frankfurt=True))
        self.assertIsNone(device_probes.normalize_probe_result(
            self._raw(link_id="nope"), frankfurt=True))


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


class FrankfurtQueueTests(unittest.TestCase):
    """The Frankfurt blitz queue (link-priority design §3.4).

    255 works: 1..250 are warmable (`available_stream = 1`, ranked by
    `best_quality_score`, so 1..200 are the warm top-200 and 201..250
    the demanded rest); 251/252/254/255 are not warmable
    (`available_stream = 0`), so their links fall to the unchecked /
    stale tiers; 253 is adult and must never appear. Work 1's link is
    stale (a warm title still outranks an unchecked cold one); work
    254's link has no release row (band ""). Works 256-258/264 carry
    kinds Frankfurt must never be assigned (bridge, cloud_page, embed,
    unknown); 259-261/263 sit on WARP-only or residential-only hosts
    (1fichier, VidBolt, FilePress, and a 1fichier `final_url`); 262 is
    the cold control that still queues.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = time.time()
        self.db = Path(self.tmp.name) / "frankfurt.db"
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY,"
            " work_key TEXT, title TEXT, is_18_plus INTEGER NOT NULL"
            " DEFAULT 0, available_stream INTEGER NOT NULL DEFAULT 0,"
            " best_quality_score REAL, imdb_rating REAL, updated_at REAL,"
            " release_count INTEGER NOT NULL DEFAULT 0, first_seen_at REAL)")
        self.conn.execute(
            "CREATE TABLE cat_releases (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, quality_label TEXT, resolution TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY,"
            " ledger_link_id INTEGER, work_id INTEGER, release_id INTEGER,"
            " url TEXT, final_url TEXT, source_site TEXT,"
            " last_evidence_at REAL, kind TEXT,"
            " state TEXT NOT NULL DEFAULT 'unchecked',"
            " playability TEXT NOT NULL DEFAULT 'unknown',"
            " rank_score INTEGER NOT NULL DEFAULT 0, latency_ms INTEGER)")
        for work_id in range(1, 251):
            self.conn.execute(
                "INSERT INTO cat_works VALUES (?, ?, ?, 0, 1, ?, 8.0, ?, 0, NULL)",
                (work_id, "w:%d" % work_id, "Work %d" % work_id,
                 1000 - work_id, self.now))
            quality = "1080p" if work_id == 1 else "720p"
            self.conn.execute(
                "INSERT INTO cat_releases VALUES (?, ?, ?, '')",
                (work_id, work_id, quality))
            evidence = None
            if work_id == 1:
                evidence = self.now - 2 * 86400
            kind = ("hls_manifest" if work_id == 1 else
                    "dash_manifest" if work_id == 2 else
                    "download_only" if work_id == 3 else "cdn_direct")
            self.conn.execute(
                "INSERT INTO cat_links VALUES (?, ?, ?, ?, ?, '',"
                " 'site-a', ?, ?, 'unchecked', 'unknown', 0, NULL)",
                (work_id, 10000 + work_id, work_id, work_id,
                 "https://hub.example/w%d" % work_id, evidence, kind))
        # Tier 3: unchecked, not warmable.
        self.conn.execute(
            "INSERT INTO cat_works VALUES (251, 'w:251', 'Cold A',"
            " 0, 0, 0, 0, ?, 0, NULL)", (self.now,))
        self.conn.execute(
            "INSERT INTO cat_releases VALUES (251, 251, '480p', '')")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (251, 10251, 251, 251,"
            " 'https://hub.example/w251', '', 'site-a', NULL, 'cdn_direct', 'unchecked', 'unknown', 0, NULL)")
        # Tier 4: stale, not warmable.
        self.conn.execute(
            "INSERT INTO cat_works VALUES (252, 'w:252', 'Cold B',"
            " 0, 0, 0, 0, ?, 0, NULL)", (self.now,))
        self.conn.execute(
            "INSERT INTO cat_releases VALUES (252, 252, '480p', '')")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (252, 10252, 252, 252,"
            " 'https://hub.example/w252', '', 'site-a', ?, 'cdn_direct',"
            " 'unchecked', 'unknown', 0, NULL)",
            (self.now - 2 * 86400,))
        # Adult: never a candidate, however unchecked.
        self.conn.execute(
            "INSERT INTO cat_works VALUES (253, 'w:253', 'Adult',"
            " 1, 1, 9999, 9.9, ?, 0, NULL)", (self.now,))
        self.conn.execute(
            "INSERT INTO cat_releases VALUES (253, 253, '1080p', '')")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (253, 10253, 253, 253,"
            " 'https://hub.example/w253', '', 'site-a', NULL, 'cdn_direct', 'unchecked', 'unknown', 0, NULL)")
        # Tier 3 with no release row: the band is "".
        self.conn.execute(
            "INSERT INTO cat_works VALUES (254, 'w:254', 'No Release',"
            " 0, 0, 0, 0, ?, 0, NULL)", (self.now,))
        self.conn.execute(
            "INSERT INTO cat_links VALUES (254, 10254, 254, NULL,"
            " 'https://hub.example/w254', '', 'site-a', NULL, 'cdn_direct', 'unchecked', 'unknown', 0, NULL)")
        # Tier 3 with no ledger id: never assigned, only queued.
        self.conn.execute(
            "INSERT INTO cat_works VALUES (255, 'w:255', 'No Ledger',"
            " 0, 0, 0, 0, ?, 0, NULL)", (self.now,))
        self.conn.execute(
            "INSERT INTO cat_releases VALUES (255, 255, '480p', '')")
        self.conn.execute(
            "INSERT INTO cat_links VALUES (255, NULL, 255, 255,"
            " 'https://hub.example/w255', '', 'site-a', NULL, 'cdn_direct', 'unchecked', 'unknown', 0, NULL)")
        # Never assignable: unresolvable kinds, WARP-only /
        # residential-only hosts, and the cold control (262) that
        # still queues. All unchecked, none warmable.
        def cold(work_id, title, kind, url, final_url=""):
            self.conn.execute(
                "INSERT INTO cat_works VALUES (?, ?, ?, 0, 0, 0, 0, ?, 0, NULL)",
                (work_id, "w:%d" % work_id, title, self.now))
            self.conn.execute(
                "INSERT INTO cat_releases VALUES (?, ?, '480p', '')",
                (work_id, work_id))
            self.conn.execute(
                "INSERT INTO cat_links VALUES (?, ?, ?, ?, ?, ?,"
                " 'site-a', NULL, ?, 'unchecked', 'unknown', 0, NULL)",
                (work_id, 10000 + work_id, work_id, work_id, url,
                 final_url, kind))

        cold(256, "Bridge", "bridge", "https://hub.example/bridge")
        cold(257, "Cloud Page", "cloud_page", "https://hub.example/page")
        cold(258, "Embed", "embed", "https://vidbolt.xyz/embed/1")
        cold(259, "1fichier", "cdn_direct", "https://1fichier.com/abc123")
        cold(260, "VidBolt", "cdn_direct", "https://vidbolt.xyz/movie/1")
        cold(261, "FilePress", "download_only",
             "https://new4.filepress.lat/file/" + "a" * 24)
        cold(262, "Cold Control", "cdn_direct", "https://hub.example/w262")
        cold(263, "Fichier Final", "cdn_direct", "https://hub.example/w263",
             "https://1fichier.com/filexyz")
        cold(264, "Unknown Kind", "unknown", "https://hub.example/w264")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def _config(self, **overrides):
        config = dict(device_probes.PROBE_DEFAULTS)
        config.update(overrides)
        return config

    def _queue(self):
        return device_probes.pick_frankfurt_candidates(
            self.conn, config=self._config(), now=self.now)

    def test_blitz_order_proves_zero_active_works_first(self):
        # Every fixture work is zero-active with an unchecked link,
        # so all queue in tier 1 (release_count ties break by id).
        rows = self._queue()
        got = [row["link_id"] for row in rows]
        expected = list(range(1, 253)) + [254, 255, 262]
        self.assertEqual(got, expected)
        self.assertEqual({row["tier"] for row in rows}, {1})

    def test_adult_works_are_never_candidates(self):
        rows = self._queue()
        self.assertNotIn(253, {row["link_id"] for row in rows})

    def test_bridge_cloud_page_embed_and_unknown_kinds_are_never_assigned(self):
        rows = self._queue()
        got = {row["link_id"] for row in rows}
        self.assertFalse({256, 257, 258, 264} & got)

    def test_warp_only_and_1fichier_hosts_are_never_assigned(self):
        rows = self._queue()
        got = {row["link_id"] for row in rows}
        self.assertFalse({259, 260, 261, 263} & got)
        self.assertIn(262, got)  # the cold control still queues

    def test_frankfurt_blocked_host(self):
        blocked = device_probes.frankfurt_blocked_host
        for url in ("https://vidbolt.xyz/movie/1",
                    "https://sub.vidbolt.pro/e/1",
                    "https://1fichier.com/abc",
                    "https://dl.1fichier.com/abc",
                    "https://new4.filepress.lat/file/" + "a" * 24,
                    "https://filebee.io/file/abc"):
            self.assertTrue(blocked(url), url)
        for url in ("https://hub.example/w1",
                    "https://notfilepress.com/file/1",
                    "https://1fichier.com.evil.com/x",
                    "https://vidbolt.xyz.evil.com/x",
                    "", "not a url"):
            self.assertFalse(blocked(url), url)

    def test_band_comes_from_the_release_quality(self):
        rows = {row["link_id"]: row for row in self._queue()}
        self.assertEqual(rows[1]["band"], "1080p")
        self.assertEqual(rows[2]["band"], "720p")
        self.assertEqual(rows[254]["band"], "")

    def test_pool_is_capped_by_limit(self):
        rows = device_probes.pick_frankfurt_candidates(
            self.conn, config=self._config(), now=self.now, limit=5)
        self.assertEqual([row["link_id"] for row in rows], [1, 2, 3, 4, 5])

    def test_ranked_works_are_cached_for_the_ttl_then_recomputed(self):
        # The ranked pick is a ~14-31 s GROUP BY; the assign endpoint
        # calls it on every batch, so the queue caches it for
        # FRANKFURT_RANK_TTL_S. Prove the cache holds within the TTL
        # and recomputes after it, by promoting work 250 to the top
        # of the rank between calls. (The rank decides tier membership
        # — top-200 vs demanded — not the order inside a tier, so the
        # assertion is on the tier, not the position.)
        first = device_probes._frankfurt_ranked_ids(self.conn, now=self.now)
        self.assertEqual(first[0], 1)  # best_quality_score 999
        self.assertEqual(first[199], 200)
        self.conn.execute(
            "UPDATE cat_works SET best_quality_score = 9999 WHERE id = 250")
        self.conn.commit()
        cached = device_probes._frankfurt_ranked_ids(
            self.conn, now=self.now + 10)
        self.assertEqual(cached, first)  # within TTL: the stale rank holds
        recomputed = device_probes._frankfurt_ranked_ids(
            self.conn, now=self.now + device_probes.FRANKFURT_RANK_TTL_S + 1)
        self.assertEqual(recomputed[0], 250)  # past TTL: the new rank wins
        # The queue no longer tiers by popularity rank: work 250 is
        # zero-active, so it queues in tier 1 regardless of rank.
        rows = {row["link_id"]: row for row in
                device_probes.pick_frankfurt_candidates(
                    self.conn, config=self._config(),
                    now=self.now + device_probes.FRANKFURT_RANK_TTL_S + 1)}
        self.assertEqual(rows[250]["tier"], 1)


class FrankfurtIssueTests(FrankfurtQueueTests):
    """Leasing real rows to Frankfurt (design §3.4)."""

    def setUp(self):
        super().setUp()
        import ops_db

        self.ops_db = Path(self.tmp.name) / "ops.db"
        self.ops_conn = sqlite3.connect(self.ops_db)
        ops_db.ensure_ops_schema(self.ops_conn)
        self.ops_conn.commit()

    def tearDown(self):
        self.ops_conn.close()
        super().tearDown()

    def _issue(self, limit):
        return device_probes.issue_frankfurt_assignment(
            self.conn, self.ops_conn, config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=limit)

    def test_assignments_are_real_rows_not_handles(self):
        batch = self._issue(2)
        self.assertEqual(len(batch), 2)
        for item in batch:
            self.assertNotIn("stream_id", item)
            self.assertIn("link_id", item)
            self.assertIn("url", item)
            self.assertTrue(item["url"].startswith("https://"))
            self.assertIn("band", item)
            self.assertIn("lease_id", item)
            self.assertAlmostEqual(item["expires_at"], self.now + 900,
                                   delta=1)
        self.assertEqual({item["link_id"] for item in batch}, {1, 2})

    def test_prepicked_pool_still_excludes_leased_links(self):
        # The route picks the pool before taking the ops flock; the
        # lease exclusion must still happen inside the transaction,
        # so two issues from the SAME pre-picked pool never overlap.
        pool = device_probes.pick_frankfurt_candidates(
            self.conn, config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=device_probes.PROBE_CANDIDATE_POOL)
        first = device_probes.issue_frankfurt_assignment(
            self.conn, self.ops_conn,
            config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=50, pool=pool)
        second = device_probes.issue_frankfurt_assignment(
            self.conn, self.ops_conn,
            config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=50, pool=pool)
        self.assertEqual(len(first), 50)
        self.assertEqual(len(second), 50)
        self.assertFalse({item["link_id"] for item in first}
                         & {item["link_id"] for item in second})

    def test_a_frankfurt_leased_link_is_not_reassigned(self):
        first = self._issue(50)
        second = self._issue(50)
        self.assertEqual(len(first), 50)
        self.assertEqual(len(second), 50)
        self.assertFalse({item["link_id"] for item in first}
                         & {item["link_id"] for item in second})

    def test_a_device_leased_link_is_not_assigned_to_frankfurt(self):
        # Direct insert on the same ops connection the issue call
        # reads: a device lease for the first candidate link.
        self.ops_conn.execute(
            "INSERT INTO probe_assignments (lease_id, stream_id,"
            " link_id, device_token_hash, acquired_at, expires_at,"
            " status) VALUES (?, 'handle-2', 2, ?, ?, ?, 'held')",
            ("lease-device", "hash-device", self.now, self.now + 900))
        self.ops_conn.commit()
        batch = self._issue(3)
        self.assertNotIn(2, {item["link_id"] for item in batch})
        self.assertEqual({item["link_id"] for item in batch}, {1, 3, 4})

    def test_limit_clamps_to_1_to_150(self):
        self.assertEqual(len(self._issue(500)), 150)

    def test_limit_zero_clamps_to_1(self):
        self.assertEqual(len(self._issue(0)), 1)

    def test_limit_none_defaults_to_150(self):
        self.assertEqual(len(self._issue(None)), 150)

    def test_a_reported_but_unfolded_link_is_not_reassigned(self):
        # The report/fold race (live blitz: 85% duplicate checks —
        # 2,050 reports for 303 distinct links, worst link 24 times):
        # a report releases its lease at once, but the evidence only
        # reaches `last_evidence_at` when the fold runs, up to 2 min
        # later. In that window the link is unleased AND still looks
        # stale, so the next assign re-picks it. Excluding links with
        # an unfolded report closes the window.
        first = self._issue(2)
        self.assertEqual({item["link_id"] for item in first}, {1, 2})
        # Simulate the report landing: lease -> 'reported', row folded=0.
        self.ops_conn.execute(
            "UPDATE probe_assignments SET status = 'reported'"
            " WHERE link_id = 2")
        self.ops_conn.execute(
            "INSERT INTO device_probe_reports (link_id,"
            " ledger_link_id, device_token_hash, ok, http_status,"
            " protocol, content_type, size_bytes, latency_ms,"
            " speed_mbps, accepts_ranges, resumable, cors_open,"
            " streamable, downloadable, error, checked_at,"
            " app_version, device_form, source, folded, created_at)"
            " VALUES (2, 2, 'frankfurt', 1, 206, 'progressive',"
            " 'video/mp4', 1500000, 120, 42.0, 1, 1, 0, 1, 1, '', ?,"
            " '2.0.0-test', 'phone', 'frankfurt', 0, ?)",
            (self.now, self.now))
        self.ops_conn.commit()
        second = self._issue(3)
        self.assertNotIn(2, {item["link_id"] for item in second})
        # Link 1 is still leased, so the batch moves on to 3, 4, 5.
        self.assertEqual({item["link_id"] for item in second}, {3, 4, 5})
        # Once the fold marks it folded, the link is assignable again.
        # (Links 3, 4, 5 were leased by the second batch, so the third
        # batch is 2, 6, 7.)
        self.ops_conn.execute(
            "UPDATE device_probe_reports SET folded = 1 WHERE link_id = 2")
        self.ops_conn.commit()
        third = self._issue(3)
        self.assertEqual({item["link_id"] for item in third}, {2, 6, 7})

    def test_a_link_without_a_ledger_id_is_never_assigned(self):
        self.conn.execute(
            "DELETE FROM cat_links WHERE ledger_link_id IS NOT NULL")
        self.conn.commit()
        self.assertEqual(self._issue(50), [])


class FrankfurtPriorityTests(unittest.TestCase):
    """Assign priority: zero-working first, parked all-dead, diverse hosts.

    first_seen_at is TEXT 'YYYY-MM-DD HH:MM:SS' in production (both
    catalogs); the fixture stores it that way so a str-vs-float tier
    comparison can never pass here and crash live again.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = time.time()
        self.conn = sqlite3.connect(Path(self.tmp.name) / "prio.db")
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, work_key TEXT,"
            " title TEXT, is_18_plus INTEGER NOT NULL DEFAULT 0,"
            " release_count INTEGER NOT NULL DEFAULT 0, first_seen_at TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_releases (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, quality_label TEXT, resolution TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY,"
            " ledger_link_id INTEGER, work_id INTEGER, release_id INTEGER,"
            " url TEXT, final_url TEXT, source_site TEXT,"
            " last_evidence_at REAL, kind TEXT, state TEXT,"
            " playability TEXT, rank_score INTEGER, latency_ms INTEGER)")
        self._link = 0

    def _work(self, work_id, releases=1, first_seen=None):
        if isinstance(first_seen, (int, float)):
            first_seen = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.gmtime(first_seen))
        self.conn.execute(
            "INSERT INTO cat_works VALUES (?, ?, ?, 0, ?, ?)",
            (work_id, "w:%d" % work_id, "Work %d" % work_id, releases,
             first_seen))

    def _add(self, work_id, state="unchecked", playability="stream",
             host="a.example", score=0, evidence=None):
        self._link += 1
        self.conn.execute(
            "INSERT INTO cat_links VALUES (?, ?, ?, NULL, ?, '', 's', ?,"
            " 'cdn_direct', ?, ?, ?, NULL)",
            (self._link, 20000 + self._link, work_id,
             "https://%s/%d" % (host, self._link), evidence, state,
             playability, score))
        return self._link

    def _queue(self):
        self.conn.commit()
        return device_probes.pick_frankfurt_candidates(
            self.conn, config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now)

    def test_tier_order_and_most_releases_first(self):
        self._work(1, releases=5)               # zero-active, fewer
        self._add(1)
        self._work(2, releases=50)              # zero-active, most
        self._add(2)
        self._work(3, releases=1, first_seen=self.now - 3600)  # new
        self._add(3, state="active", evidence=self.now - 90000)
        self._add(3)                            # unproven extra
        self._work(4, releases=9)               # plays, no download
        self._add(4, state="active", evidence=self.now - 90000)
        self._add(4, playability="download")
        self._work(5, releases=9)               # fully proven, aging
        self._add(5, state="active", playability="both",
                  evidence=self.now - 90000)
        self._work(6, releases=9)               # long tail unchecked
        self._add(6, state="active", playability="both",
                  evidence=self.now - 60)
        tail = self._add(6)
        rows = self._queue()
        works = [row["work_id"] for row in rows]
        self.assertEqual(works[:2], [2, 1])     # most releases first
        self.assertEqual([row["tier"] for row in rows],
                         [1, 1, 2, 2, 3, 3, 4, 5])
        self.assertEqual(rows[-1]["link_id"], tail)

    def test_all_dead_work_is_parked(self):
        self._work(1, releases=99)
        self._add(1, state="dead", evidence=self.now - 90000)
        self._add(1, state="expired", evidence=self.now - 90000)
        self._work(2, releases=1)
        live = self._add(2)
        rows = self._queue()
        self.assertEqual([row["link_id"] for row in rows], [live])

    def test_best_host_first_inside_a_work(self):
        self._work(1, releases=3)
        self._add(1, host="slow.example", score=100)
        best = self._add(1, host="fast.example", score=900)
        rows = self._queue()
        self.assertEqual(rows[0]["link_id"], best)

    def test_batch_is_one_link_per_work_host_first(self):
        import ops_db
        self._work(1, releases=3)
        self._add(1, host="a.example", score=900)
        self._add(1, host="a.example", score=800)
        other_host = self._add(1, host="b.example", score=100)
        self.conn.commit()
        ops = sqlite3.connect(Path(self.tmp.name) / "ops.db")
        self.addCleanup(ops.close)
        ops_db.ensure_ops_schema(ops)
        batch = device_probes.issue_frankfurt_assignment(
            self.conn, ops, config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=2)
        self.assertIn(other_host, {item["link_id"] for item in batch})
        # Lease uniqueness: a second batch never repeats a held link.
        batch2 = device_probes.issue_frankfurt_assignment(
            self.conn, ops, config=dict(device_probes.PROBE_DEFAULTS),
            now=self.now, limit=2)
        self.assertFalse({i["link_id"] for i in batch}
                         & {i["link_id"] for i in batch2})


if __name__ == "__main__":
    unittest.main(verbosity=2)
