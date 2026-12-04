#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for link-state propagation — `Fast_Fetch/link_state.py`.

These exist because of one measured fact (``HANDOFF_audit.md`` §5 / defect D7):
**every row** of ``download_sources`` says ``status = 'active'``, and
``/api/v1/stats`` therefore reported ``active_sources == sources`` by
construction. The rule this file protects is that a link is only called live
after something knocked on it, that knocking on it never deletes it, and that a
sweep over millions of rows can be interrupted at any batch and resumed.

No network is used or allowed: ``link_health.probe``/``probe_many`` are patched to
explode, and every verdict comes from a fake prober built out of real
``link_health.ProbeResult`` objects. The fixture ledger is created by
``fast_fetch.init_db`` so these tests run against the production schema, not a
caricature of it.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import catalog_v2            # noqa: E402
import fast_fetch            # noqa: E402
import link_health           # noqa: E402
import link_state            # noqa: E402
import serve_verify          # noqa: E402
import tiers                 # noqa: E402


def live(url, *, status=200, ranges=True, protocol="progressive", size=2_000_000_000,
         speed=40.0, latency=120, cors=True) -> link_health.ProbeResult:
    """A probe that says: this server answers, plays, and resumes."""
    return link_health.ProbeResult(
        url=url, ok=True, http_status=status, protocol=protocol,
        content_type="video/mp4", size_bytes=size, accepts_ranges=ranges,
        resumable=ranges, cors_open=cors, latency_ms=latency,
        download_speed_mbps=min(speed, 20.0), streamable=True, downloadable=True,
        checked_at=1_730_000_000.0)


def failed(url, *, status=0, error="conn_error", protocol="unusable") -> link_health.ProbeResult:
    return link_health.ProbeResult(url=url, ok=False, http_status=status,
                                   protocol=protocol, error=error,
                                   checked_at=1_730_000_000.0)


def answered_but_not_media(url, *, status=200) -> link_health.ProbeResult:
    """A bridge page: the endpoint is alive, the bytes are HTML."""
    return link_health.ProbeResult(url=url, ok=False, http_status=status,
                                   protocol="html_page", content_type="text/html",
                                   latency_ms=300, error="not_media",
                                   checked_at=1_730_000_000.0)


#: The fake prober's fixed "today" (see live()/failed()): a stored run dated
#: one day back is yesterday, so a new failure corroborates it into a flip.
FAKE_TODAY = 1_730_000_000.0


class FakeProber:
    """Deterministic, network-free prober that records every row it was asked about."""

    def __init__(self, answers: dict, *, unknown="skip", explode_after: int | None = None):
        self.answers = dict(answers)
        self.unknown = unknown
        self.calls: list[list[int]] = []
        self.explode_after = explode_after

    def __call__(self, rows) -> list:
        self.calls.append([int(row["id"]) for row in rows])
        if self.explode_after is not None and len(self.calls) > self.explode_after:
            raise KeyboardInterrupt("operator hit ctrl-c mid-batch")
        out = []
        for row in rows:
            url = row.get("final_url") or row.get("source_url") or ""
            answer = self.answers.get(url, self.unknown)
            if answer == "skip":
                out.append(None)
            elif callable(answer):
                out.append(answer(url))
            else:
                out.append(answer)
        return out

    @property
    def probed_urls(self) -> list[str]:
        urls = []
        for batch in self.calls:
            urls.extend(batch)
        return urls


class LedgerTestCase(unittest.TestCase):
    """One temp catalog holding the mix the audit found missing: live, dead,
    expired, alive-but-not-media, an un-probeable magnet, and never-checked rows."""

    LIVE = "https://cdn.example.com/movie-1080p.mp4"
    RESUMABLE_LIVE = "https://mirror.example.com/movie-1080p.mp4"
    DEAD = "https://gone.example.com/movie.mp4"
    EXPIRED = "https://token.example.com/movie.mp4?sig=old"
    PAGE = "https://bridge.example.com/get/abc"
    BLOCKED = "http://127.0.0.1:8080/internal"
    MAGNET = "magnet:?xt=urn:btih:deadbeef"
    LATE1 = "https://late1.test/a.mkv"
    LATE2 = "https://late2.test/b.mkv"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "catalog.db"
        self._patch = unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path)
        self._patch.start()
        fast_fetch.init_db(self.db_path)
        # Nothing in this file may reach the network. Not "should not": cannot.
        self._no_net = [
            unittest.mock.patch.object(link_health, "probe",
                                       side_effect=AssertionError("network use in a test")),
            unittest.mock.patch.object(link_health, "probe_many",
                                       side_effect=AssertionError("network use in a test")),
        ]
        for patcher in self._no_net:
            patcher.start()
        self.conn = link_state.connect(self.db_path)
        link_state.ensure_schema(self.conn)
        self.rows = self._seed()

    def tearDown(self):
        self.conn.close()
        for patcher in self._no_net:
            patcher.stop()
        self._patch.stop()
        self.tmp.cleanup()

    def _seed(self) -> dict[str, int]:
        """Two prints of one movie, nine ledger links, exactly the mix the audit says
        is missing from production: a live CDN that ignores Range, a live resumable
        mirror, a 404, a 403 token, a 200-HTML bridge, a target the SSRF guard
        refuses, a magnet, and two links past the first batch boundary (so an
        interrupted run has somewhere to resume from)."""
        conn = self.conn
        conn.execute(
            "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
            " source_site, is_18_plus) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            ("https://site.test/movie/", "movie", "Movie (2024)", "Movie", 2024, "movie",
             "testsite"))
        post_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        releases = {}
        for label, quality in (("1080p", "1080p"), ("720p", "720p")):
            conn.execute(
                "INSERT INTO releases (post_id, release_title, quality, codec, size,"
                " source_site, origin_url) VALUES (?, ?, ?, 'x265', '2.1GB', 'testsite', ?)",
                (post_id, f"Movie {label}", quality, f"https://site.test/{label}/"))
            releases[label] = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        plan = [
            (releases["1080p"], "hubcloud_10g", "Direct", self.LIVE, "active"),
            (releases["1080p"], "pixeldrain", "Mirror", self.RESUMABLE_LIVE, "active"),
            (releases["1080p"], "fsl_r2", "Gone", self.DEAD, "active"),
            (releases["1080p"], "fastdl", "Token", self.EXPIRED, "active"),
            (releases["1080p"], "greenmotors", "Bridge", self.PAGE, "active"),
            (releases["720p"], "internal", "Blocked", self.BLOCKED, "active"),
            (releases["720p"], "torrent", "Magnet", self.MAGNET, "active"),
            # Two links the sweep must reach only after a resume: they start after
            # the first batch boundary, so an interrupted run has somewhere to land.
            (releases["720p"], "vegadrive", "Late 1", self.LATE1, "active"),
            (releases["720p"], "vegadrive", "Late 2", self.LATE2, "active"),
        ]
        ids = {}
        for release_id, service, name, url, status in plan:
            conn.execute(
                "INSERT INTO download_sources (release_id, source_name, service, resource_id,"
                " source_url, final_url, playback_type, is_temporary, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (release_id, name, service, f"res-{len(ids)}", url, url,
                 "download" if service == "torrent" else "direct", status))
            ids[url] = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        return {"post": post_id, "1080p": releases["1080p"], "720p": releases["720p"],
                "ids": ids}

    # ── helpers ────────────────────────────────────────────────────────────── #
    def row(self, url: str) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT * FROM download_sources WHERE id = ?", (self.rows["ids"][url],)).fetchone()

    def snapshot(self) -> list[tuple]:
        """Every ledger row, all columns — the proof that nothing was deleted or
        silently blanked."""
        return list(self.conn.execute(
            "SELECT * FROM download_sources ORDER BY id"))

    def seed_run(self, url, *, fail_hard=0, fail_flaky=0, first_at=None,
                 last_at=None):
        """Give one ledger row a stored failure run, as if an earlier sweep
        held it: the second failure this sweep probes is the corroborating
        one. The run columns exist because setUp ran ensure_schema."""
        self.conn.execute(
            "UPDATE download_sources SET fail_hard = ?, fail_flaky = ?,"
            " fail_first_at = ?, fail_last_at = ? WHERE id = ?",
            (int(fail_hard), int(fail_flaky), first_at, last_at,
             self.rows["ids"][url]))
        self.conn.commit()

    def prober(self, **overrides) -> FakeProber:
        answers = {
            self.LIVE: live(self.LIVE, ranges=False, speed=12.0),
            self.RESUMABLE_LIVE: live(self.RESUMABLE_LIVE),
            self.DEAD: failed(self.DEAD, status=404, error="http_404"),
            self.EXPIRED: failed(self.EXPIRED, status=403, error="http_403"),
            self.PAGE: answered_but_not_media(self.PAGE),
            self.BLOCKED: failed(self.BLOCKED, error="blocked_target"),
            self.LATE1: live(self.LATE1),
            self.LATE2: failed(self.LATE2, status=502, error="http_502"),
        }
        answers.update(overrides)
        return FakeProber(answers)

    def run_sweep(self, prober=None, **kwargs) -> dict:
        kwargs.setdefault("scope", "test")
        kwargs.setdefault("batch_size", 4)
        kwargs.setdefault("stale_after_seconds", None)
        return link_state.propagate(self.conn, prober=prober or self.prober(), **kwargs)


class ClassifyTests(unittest.TestCase):
    """The status table in the module docstring, enforced row by row."""

    def test_every_branch_of_the_published_table(self):
        cases = [
            (live("https://a/x.mp4"), "active"),
            (failed("https://a", status=404, error="http_404"), "dead"),
            (failed("https://a", status=410, error="http_410"), "dead"),
            (failed("https://a", status=451, error="http_451"), "dead"),
            (failed("https://a", status=500, error="http_500"), "expired"),
            # H4 R10: a 5xx is an intermediary's answer, not the link's death
            # (the serve side already calls these "flaky") — expired is
            # re-resolved, never quarantined
            (failed("https://a", status=502, error="http_502"), "expired"),
            (failed("https://a", status=522, error="http_522"), "expired"),
            (failed("https://a", status=403, error="http_403"), "expired"),
            (failed("https://a", status=429, error="http_429"), "expired"),
            # transport: our side failed to reach the endpoint, so no verdict
            # is earned — measured 2026-11-15, timeout + dns + reset killed
            # 4,986 of the live catalog's 10,871 dead rows (46%)
            (failed("https://a", error="timeout"), "unverified"),
            (failed("https://a", error="dns"), "unverified"),
            (failed("https://a", error="tls"), "unverified"),
            (failed("https://a", error="conn_reset"), "unverified"),
            (failed("https://a", error="conn_error:ValueError"), "unverified"),
            (failed("https://a", error="redirect_loop"), "dead"),
            (failed("https://a", error="empty_body"), "dead"),
            # no HTTP answer, no protocol, an error no vocabulary
            # recognises: nothing was measured — a client-side timeout
            # string such as "Playback did not start" must never earn
            # "dead" (One Piece S04E92, 2026-12-02)
            (failed("https://a", error="Playback did not start"), "unverified"),
            # ...but a sample that did measure a protocol keeps its verdict
            (failed("https://a", error="Playback did not start",
                    protocol="hls"), "dead"),
            # alive but not media: liveness is true, playability is the other axis
            (answered_but_not_media("https://a"), "active"),
            # we never looked, so we have no verdict and must not claim one
            (failed("https://a", error="blocked_target"), "unverified"),
            (failed("https://a", error="blocklisted"), "unverified"),
            (failed("https://a", error="invalid_url"), "unverified"),
            (None, "unverified"),
        ]
        for payload, expected in cases:
            self.assertEqual(link_state.classify(payload), expected,
                             getattr(payload, "error", payload))

    def test_transport_vocabulary_matches_resolved_cache(self):
        """link_state and resolved_cache share one transport vocabulary.

        A timeout must never be "dead" in the ledger and "not a strike" in
        the cache circuit at the same time; the equality pins the shared set.
        """
        import resolved_cache

        self.assertEqual(link_state._TRANSPORT_ERRORS,
                         resolved_cache.TRANSPORT_CAUSES)

    def test_effective_status_refuses_an_unprobed_active(self):
        unprobed = {"status": "active", "checked_at": None,
                    "last_checked_at": None, "http_status": None}
        probed = dict(unprobed, checked_at=1.0)
        legacy = dict(unprobed, last_checked_at="2026-10-01 00:00:00", http_status=206)
        self.assertEqual(link_state.effective_status(unprobed), "unverified")
        self.assertEqual(link_state.effective_status(probed), "active")
        self.assertEqual(link_state.effective_status(legacy), "active",
                         "a fast_fetch.run_health_check measurement counts as evidence")
        for status in ("dead", "expired", "unverified"):
            self.assertEqual(link_state.effective_status({"status": status}), status,
                             "a written-down failure is never softened")
        self.assertEqual(link_state.projected_state(unprobed), "unchecked")
        self.assertEqual(link_state.projected_state(probed), "active")

    def test_magnet_and_empty_urls_are_never_probed(self):
        self.assertFalse(link_state.should_probe({"final_url": "magnet:?xt=urn:btih:x"}))
        self.assertFalse(link_state.should_probe({"final_url": "", "source_url": ""}))
        self.assertFalse(link_state.should_probe({"final_url": "ftp://h/a.mkv"}))
        self.assertTrue(link_state.should_probe({"final_url": "https://h/a.mkv"}))

    def test_no_verdict_produces_no_write(self):
        """A link we refused to look at keeps its unverified state and gets no
        timestamp, so a later run with a legitimate reason can still check it."""
        row = {"id": 1, "source_url": "http://x", "final_url": "http://x"}
        self.assertIsNone(link_state.verdict_for(row, failed("http://x", error="blocked_target")))
        self.assertIsNotNone(link_state.verdict_for(row, failed("http://x", status=404,
                                                               error="http_404")))


class ParkedTests(LedgerTestCase):
    """Self-healing Branch 3: a parked domain is a migration, not a death.

    The vCloud case (proven 2026-11-24, caught by the user): vcloud.lol
    answers HTTP 200 with a parking page while the same codes are live on
    vcloud.my. Before this branch the sweep classified that 200 as ACTIVE
    forever — the parking page was never proved, because the HEAD chain
    never sees a body. The parked verdict is earned only by the ranged-GET
    fallback (see ``test_fast_probe``), so these tests pin the ledger side:
    the verdict, the fold, and the projection.
    """

    PARKED_URL = "https://vcloud.lol/drive/abc123"
    PARKED_BODY = (b"<!doctype html><html><head><title>Buy this domain</title>"
                   b"</head><body><h1>This domain is for sale</h1></body></html>")

    def parked_payload(self):
        return link_health.ProbeResult(
            url=self.PARKED_URL, ok=False, http_status=200, protocol="html_page",
            content_type="text/html", error="parked", checked_at=1_730_000_000.0)

    def test_parked_verdict_beats_the_200_active_branch(self):
        self.assertEqual(link_state.classify(self.parked_payload()), "parked")
        self.assertEqual(
            link_state.classify({"ok": False, "error": "parked", "http_status": 200}),
            "parked")
        # Generic HTML is NOT parked — the honest scope (design Q6): only a
        # true parking marker earns the verdict; a bridge page stays active.
        self.assertEqual(link_state.classify(answered_but_not_media("https://a")),
                         "active")
        # A Cloudflare-challenge page is blocked, never parked.
        self.assertEqual(link_state.classify(
            {"ok": False, "error": "http_403", "http_status": 403}), "expired")

    def test_is_parked_body_fires_on_every_marker_and_nothing_else(self):
        for marker in link_state.PARKED_BODY_MARKERS:
            body = b"<html><head><title>" + marker.encode() + b"</title></head></html>"
            self.assertEqual(link_state.is_parked_body(body),
                             "parked-marker:" + marker,
                             "marker %r must be detected" % marker)
        self.assertIsNone(link_state.is_parked_body(b""))
        self.assertIsNone(link_state.is_parked_body(b"\x00\x00\x00\x18ftypmp42"))
        self.assertIsNone(link_state.is_parked_body(
            b"<html><head><title>Just a moment...</title></head></html>"),
            "a Cloudflare challenge is blocked, not parked")
        self.assertIsNone(link_state.is_parked_body(
            b"<html><head><title>Welcome to the movie page</title></head></html>"))
        late = b"<html>" + b"x" * 5000 + b"this domain is for sale</html>"
        self.assertIsNone(link_state.is_parked_body(late),
                          "only the first 4096 bytes are scanned — a marker "
                          "deeper than that is not proved by this body")

    def test_every_parked_marker_is_also_in_domain_resolver(self):
        """One vocabulary for parking: a marker the sweep trusts must be one
        the domain resolver already treats as parked."""
        import domain_resolver

        missing = [m for m in link_state.PARKED_BODY_MARKERS
                   if m not in domain_resolver.PARKED_MARKERS]
        self.assertEqual(missing, [],
                         "parked markers unknown to domain_resolver: %r" % missing)
        for banned in ("just a moment", "attention required", "verify you are human"):
            self.assertNotIn(banned, link_state.PARKED_BODY_MARKERS,
                             "a challenge phrase must never be a parking marker")

    def test_state_for_folds_parked_to_unchecked_and_the_ledger_keeps_the_truth(self):
        self.assertEqual(link_state.state_for("parked"), "unchecked")
        self.assertEqual(link_state.state_for("active"), "active")
        self.assertEqual(link_state.effective_status({"status": "parked"}), "parked")
        parked_row = {"status": "parked", "checked_at": 1.0}
        self.assertEqual(link_state.projected_state(parked_row), "unchecked")
        self.assertEqual(link_state.verdict_for(
            {"id": 1, "source_url": self.PARKED_URL, "final_url": self.PARKED_URL},
            self.parked_payload())["status"], "parked")

    def test_parked_row_propagates_and_projects_unchecked(self):
        self.conn.execute(
            "INSERT INTO download_sources (release_id, source_name, service, resource_id,"
            " source_url, final_url, playback_type, is_temporary, status)"
            " VALUES (?, 'Parked', 'vcloud', 'res-parked', ?, ?, 'direct', 0, 'active')",
            (self.rows["720p"], self.PARKED_URL, self.PARKED_URL))
        parked_id = self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.conn.commit()
        self.run_sweep(prober=self.prober(**{self.PARKED_URL: self.parked_payload()}))
        row = self.conn.execute(
            "SELECT status, probe_error, http_status FROM download_sources WHERE id = ?",
            (parked_id,)).fetchone()
        self.assertEqual(row["status"], "parked", "the ledger keeps the parked truth")
        self.assertEqual(row["probe_error"], "parked")
        self.assertEqual(row["http_status"], 200)
        catalog_v2.project(self.conn, verbose=False)
        projected = self.conn.execute(
            "SELECT state FROM cat_links WHERE ledger_link_id = ?", (parked_id,)).fetchone()
        self.assertEqual(projected["state"], "unchecked",
                         "the projection folds parked to unchecked — never a "
                         "verified winner, never counted as dead")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_links WHERE state = 'parked'").fetchone()[0],
            0, "no projected link may ever carry the ledger-only word")


class PropagationTests(LedgerTestCase):
    def test_verdicts_land_on_the_right_rows_and_nothing_is_deleted(self):
        before = self.snapshot()
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        summary = self.run_sweep()

        self.assertEqual(summary["rows_updated"], 7, "seven links got a real verdict")
        self.assertEqual(self.row(self.LIVE)["status"], "active")
        self.assertEqual(self.row(self.RESUMABLE_LIVE)["status"], "active")
        self.assertEqual(self.row(self.RESUMABLE_LIVE)["is_resumable"], 1)
        self.assertEqual(self.row(self.RESUMABLE_LIVE)["cors_open"], 1)
        self.assertEqual(self.row(self.RESUMABLE_LIVE)["http_status"], 200)
        self.assertEqual(self.row(self.LIVE)["is_resumable"], 0,
                         "the prober said this one ignores Range")
        self.assertEqual(self.row(self.DEAD)["status"], "dead")
        self.assertEqual(self.row(self.DEAD)["http_status"], 404)
        self.assertEqual(self.row(self.DEAD)["probe_error"], "http_404")
        self.assertEqual(self.row(self.EXPIRED)["status"], "expired")
        self.assertEqual(self.row(self.PAGE)["status"], "active",
                         "the bridge answers 200 — that is liveness, not playability")
        self.assertEqual(self.row(self.PAGE)["probe_error"], "not_media")
        self.assertEqual(self.row(self.PAGE)["protocol"], "html_page")

        # The dead link is still in the ledger, with its URL and resource id intact.
        gone = self.row(self.DEAD)
        self.assertEqual(gone["final_url"], self.DEAD)
        self.assertIsNotNone(gone["resource_id"])
        self.assertIsNotNone(gone["checked_at"])
        self.assertIsNotNone(gone["last_checked_at"])
        self.assertEqual(
            str(gone["last_checked_at"]),
            time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(gone["checked_at"])),
            "the text stamp tiers._seconds_since() reads and the epoch stamp we store "
            "are the same instant")
        self.assertIsNotNone(tiers._seconds_since(gone["last_checked_at"]),
                            "the stamp must parse, or the ladder loses its freshness term")

        after = self.snapshot()
        self.assertEqual(len(after), len(before), "zero data loss: no row was deleted")
        self.assertEqual([row[0] for row in before], [row[0] for row in after],
                         "same ids, same order")
        # columns the sweep must not blank out
        for index, (old, new) in enumerate(zip(before, after)):
            self.assertEqual(old[:9], new[:9], f"identity columns of row {old[0]} changed")

    def test_completed_run_feeds_host_health(self):
        """The sweep is the only scheduled measurement job, so it must keep
        host_health fresh: one probe outcome per verdict, keyed by the link's
        own host. Regression for the 2026-11-17 finding (103.5h stale while
        the sweep ran fine every 6h)."""
        summary = self.run_sweep()
        # H4 R10: late2 answers 502 — an intermediary's answer, so its host
        # counts as answered (expired), not failed; only the 404 is a failure.
        self.assertEqual(summary["host_health"],
                         {"hosts": 7, "successes": 6, "failures": 1})
        health = {row["host"]: row for row in self.conn.execute(
            "SELECT * FROM host_health")}
        self.assertEqual(set(health), {
            "cdn.example.com", "mirror.example.com", "gone.example.com",
            "token.example.com", "bridge.example.com", "late1.test",
            "late2.test"})
        # Answered (active or expired) closes the circuit; dead counts a failure.
        for host in ("cdn.example.com", "mirror.example.com",
                     "token.example.com", "bridge.example.com", "late1.test",
                     "late2.test"):
            self.assertEqual(health[host]["probes"], 1, host)
            self.assertEqual(health[host]["successes"], 1, host)
            self.assertEqual(health[host]["consecutive_failures"], 0, host)
        for host in ("gone.example.com",):
            self.assertEqual(health[host]["probes"], 1, host)
            self.assertEqual(health[host]["successes"], 0, host)
            self.assertEqual(health[host]["consecutive_failures"], 1, host)
        for row in health.values():
            self.assertGreater(row["measured_at"], 0)
        # No row for a link we never probed.
        self.assertNotIn("127.0.0.1", health)

    def test_unprobeable_and_unanswered_rows_are_left_alone(self):
        self.run_sweep()
        magnet = self.row(self.MAGNET)
        self.assertEqual(magnet["status"], "active", "no verdict, so no rewrite")
        self.assertIsNone(magnet["checked_at"])
        blocked = self.row(self.BLOCKED)
        self.assertIsNone(blocked["checked_at"],
                          "blocked_target is not a measurement of the link")

    def test_run_is_idempotent(self):
        first = self.run_sweep()
        snapshot = self.snapshot()
        second_prober = self.prober()
        second = link_state.propagate(self.conn, scope="test", prober=second_prober,
                                      batch_size=4, stale_after_seconds=None, resume=False)
        # Only the row we could not answer is offered again (the blocked target);
        # every measured row is skipped, so a rerun costs one request, not 2.3M.
        self.assertEqual(second["rows_checked"], 1)
        self.assertEqual(second["rows_updated"], 0)
        self.assertEqual(self.snapshot(), snapshot)
        self.assertGreater(first["rows_updated"], 0)

    def test_reprobe_everything_writes_the_same_truth_twice(self):
        self.run_sweep()
        snapshot = self.snapshot()
        link_state.propagate(self.conn, scope="test", prober=self.prober(), batch_size=4,
                             only_unchecked=False, stale_after_seconds=None, resume=False)
        # 1-10: the verdict (status + probe facts) is idempotent, but the
        # run counters legitimately advance on a repeated failure (the held
        # 404's fail_hard goes 1 -> 2), so the comparison excludes them.
        stripped = [{key: value for key, value in dict(row).items()
                     if key not in ("fail_hard", "fail_flaky", "fail_first_at",
                                    "fail_last_at")}
                    for row in self.snapshot()]
        before = [{key: value for key, value in dict(row).items()
                   if key not in ("fail_hard", "fail_flaky", "fail_first_at",
                                  "fail_last_at")}
                  for row in snapshot]
        self.assertEqual(stripped, before,
                         "re-probing is idempotent, not a drift source")

    def test_interrupted_mid_batch_resumes_without_reprobing(self):
        prober = FakeProber(self.prober().answers, explode_after=1)
        with self.assertRaises(KeyboardInterrupt):
            link_state.propagate(self.conn, scope="test", prober=prober, batch_size=2,
                                 stale_after_seconds=None)
        cursor = self.conn.execute(
            "SELECT * FROM link_state_cursor WHERE scope = 'test'").fetchone()
        self.assertEqual(cursor["state"], "interrupted")
        self.assertGreater(cursor["last_id"], 0, "the cursor stopped where the work stopped")
        committed = set(prober.calls[0])
        self.assertEqual(len(committed), 2)
        checked = ("SELECT COUNT(*) AS n FROM download_sources WHERE checked_at IS NOT NULL")
        self.assertEqual(self.conn.execute(checked).fetchone()["n"], 2,
                         "only the committed batch survived the interrupt")

        # resume with the SAME prober, so its call log proves what was re-read
        prober.explode_after = None
        resumed = link_state.propagate(self.conn, scope="test", prober=prober,
                                       batch_size=2, stale_after_seconds=None)
        self.assertEqual(resumed["state"], "complete")
        re_read = [row_id for batch in prober.calls[1:] for row_id in batch]
        self.assertEqual(set(re_read) & committed, set(),
                         "the resume starts at the cursor: committed work is never redone")
        self.assertEqual(self.conn.execute(checked).fetchone()["n"], 7)
        for url in (self.LIVE, self.RESUMABLE_LIVE, self.DEAD, self.EXPIRED, self.PAGE,
                    self.LATE1, self.LATE2):
            self.assertIsNotNone(self.row(url)["checked_at"], url)
        self.assertIsNone(self.row(self.MAGNET)["checked_at"], "not a probeable link")

    def test_max_batches_takes_a_slice_and_leaves_the_cursor_for_next_time(self):
        first = self.run_sweep(max_batches=1)
        self.assertEqual(first["batches"], 1)
        self.assertEqual(first["state"], "running")
        self.assertEqual(first["rows_checked"], 4)
        checked = ("SELECT COUNT(*) AS n FROM download_sources WHERE checked_at IS NOT NULL")
        self.assertEqual(self.conn.execute(checked).fetchone()["n"], 4)
        second = self.run_sweep()
        self.assertLessEqual(second["batches"], 2, "resumed at the cursor, not at id 0")
        self.assertEqual(second["rows_checked"], 4)
        self.assertEqual(self.conn.execute(checked).fetchone()["n"], 7)
        cursor = self.conn.execute(
            "SELECT state FROM link_state_cursor WHERE scope = 'test'").fetchone()
        self.assertEqual(cursor["state"], "complete")

    def test_pages_are_bounded_and_no_write_lock_is_held_between_batches(self):
        seen = []

        def watch(summary):
            seen.append(self.conn.in_transaction)

        self.run_sweep(batch_size=2, progress=watch)
        self.assertTrue(seen)
        self.assertFalse(any(seen), "each batch must COMMIT before the next page is read")
        batches = self.conn.execute(
            "SELECT rows_checked FROM link_state_cursor WHERE scope = 'test'").fetchone()[0]
        self.assertGreaterEqual(batches, 4, "2 rows per page over 9 links")

    def test_batch_size_is_clamped(self):
        rows, _ = link_state.iter_pending(self.conn, batch_size=999_999, only_unchecked=False)
        self.assertLessEqual(len(rows), link_state.MAX_BATCH_SIZE)


class HonestyStatsTests(LedgerTestCase):
    def test_an_unchecked_catalog_reports_unverified_not_active(self):
        stats = link_state.stats_payload(self.conn)
        self.assertEqual(stats["sources"], 9)
        self.assertEqual(stats["active_sources"], 0,
                         "nothing has been knocked on, so nothing is claimed live")
        self.assertEqual(stats["unverified_sources"], 9)
        self.assertEqual(stats["verification_coverage"], 0.0)

    def test_after_a_sweep_active_sources_is_the_number_of_live_links(self):
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        self.run_sweep()
        stats = link_state.stats_payload(self.conn)
        self.assertEqual(stats["active_sources"], 4)  # 2 cdns + the live bridge page + late1
        # H4 R10: late2 answers 502 — expired, not dead; only the 404 is dead.
        self.assertEqual(stats["dead_sources"], 1, "the 404")
        self.assertEqual(stats["expired_sources"], 2, "the 403 plus late2")
        self.assertEqual(stats["unverified_sources"], 2, "magnet + blocked, by design")
        self.assertEqual(stats["resumable_sources"], 2,
                         "only the mirror and late1 accept Range; the prober said so")
        self.assertAlmostEqual(stats["verification_coverage"], 7 / 9, places=3)
        # the honest numbers must add up to the catalog, not float free of it
        self.assertEqual(sum(stats["by_status"].values()), stats["sources"])

    def test_the_inherited_active_claim_is_downgraded_in_the_ledger(self):
        """``viewer.py:2583`` runs ``SELECT COUNT(*) FROM download_sources WHERE
        status = 'active'`` and cannot be edited here — so the *stored* value has to
        tell the truth. This is the test that the backfill makes viewer's SQL honest."""
        moved = link_state.mark_unverified(self.conn, batch_size=4)
        self.assertEqual(moved["rows_moved"], 9)
        viewer_sql = "SELECT COUNT(*) FROM download_sources WHERE status = 'active'"
        self.assertEqual(self.conn.execute(viewer_sql).fetchone()[0], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM download_sources"
                              " WHERE status = 'unverified'").fetchone()[0], 9)
        # and a sweep afterwards replaces the guess with measurements, not with more guesses
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        self.run_sweep()
        self.assertEqual(self.conn.execute(viewer_sql).fetchone()[0], 4)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM download_sources"
                              " WHERE status = 'unverified'").fetchone()[0], 2)

    def test_mark_unverified_is_batched_resumable_and_never_touches_a_verdict(self):
        # resumable: one bounded page at a time, and the cursor remembers the position
        first = link_state.mark_unverified(self.conn, batch_size=4, max_batches=1,
                                           resume=False, scope="slice")
        self.assertEqual(first["rows_moved"], 4)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM download_sources WHERE status = 'unverified'").fetchone()[0], 4)
        rest = link_state.mark_unverified(self.conn, batch_size=4, scope="slice")
        self.assertEqual(rest["rows_moved"], 5, "resumed after the four already moved")
        self.assertEqual(len(self.snapshot()), 9, "zero data loss: nothing was deleted")

        # The sweep now replaces those guesses with measurements, and a second
        # backfill must leave every recorded verdict alone.
        self.run_sweep()
        dead_before = self.row(self.DEAD)["status"]
        again = link_state.mark_unverified(self.conn, batch_size=3)
        self.assertEqual(again["rows_moved"], 0,
                         "no evidence-free 'active' claim is left to downgrade")
        self.assertEqual(self.row(self.DEAD)["status"], dead_before,
                         "a measured 'dead' is not re-labelled 'unverified'")
        self.assertEqual(self.row(self.LIVE)["status"], "active",
                         "a measured 'active' is not downgraded")

    def test_projection_summary_matches_the_ledger(self):
        summary = link_state.status_summary(self.conn, projection=True)
        self.assertEqual(summary["total"], 0, "no projection built yet")
        catalog_v2.project(self.conn, verbose=False)
        summary = link_state.status_summary(self.conn, projection=True)
        self.assertEqual(summary["by_status"].get("unchecked"), 9)
        self.assertEqual(summary["coverage"], 0.0)


class ProjectionTests(LedgerTestCase):
    def test_projected_links_default_to_unchecked_and_carry_the_ledger_key(self):
        catalog_v2.project(self.conn, verbose=False)
        links = self.conn.execute(
            "SELECT * FROM cat_links ORDER BY id").fetchall()
        self.assertEqual(len(links), 9)
        self.assertTrue(all(row["ledger_link_id"] in self.rows["ids"].values()
                            for row in links),
                        "every projected link can be traced back to its ledger row")
        self.assertEqual({row["state"] for row in links}, {"unchecked"})

    def test_a_measured_link_projects_active_and_a_dead_one_projects_dead(self):
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        self.run_sweep()
        catalog_v2.project(self.conn, verbose=False)
        states = dict(self.conn.execute(
            "SELECT ledger_link_id, state FROM cat_links").fetchall())
        self.assertEqual(states[self.rows["ids"][self.LIVE]], "active")
        self.assertEqual(states[self.rows["ids"][self.DEAD]], "dead")
        self.assertEqual(states[self.rows["ids"][self.EXPIRED]], "expired")
        self.assertEqual(states[self.rows["ids"][self.MAGNET]], "unchecked")
        live_rank = self.conn.execute(
            "SELECT rank_score FROM cat_links WHERE ledger_link_id = ?",
            (self.rows["ids"][self.RESUMABLE_LIVE],)).fetchone()["rank_score"]
        dead_rank = self.conn.execute(
            "SELECT rank_score FROM cat_links WHERE ledger_link_id = ?",
            (self.rows["ids"][self.DEAD],)).fetchone()["rank_score"]
        self.assertGreater(live_rank, dead_rank)
        self.assertEqual(
            self.conn.execute("SELECT accepts_ranges FROM cat_links").fetchall()[0][0], 0)

    def test_propagation_updates_the_projection_without_a_rebuild(self):
        catalog_v2.project(self.conn, verbose=False)
        evidence_before = self.conn.execute(
            "SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0]
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        self.run_sweep()
        row = self.conn.execute(
            "SELECT * FROM cat_links WHERE ledger_link_id = ?",
            (self.rows["ids"][self.DEAD],)).fetchone()
        self.assertEqual(row["state"], "dead")
        self.assertEqual(row["http_status"], 404)
        self.assertEqual(row["protocol"], "unusable")
        self.assertIsNotNone(row["last_evidence_at"])
        after = self.conn.execute("SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0]
        self.assertGreater(after, evidence_before,
                           "evidence is append-only: an audit trail, not a overwrite")

    def test_legacy_projection_without_the_key_is_matched_by_url(self):
        """A catalog projected before ``ledger_link_id`` existed (catalog_full.db) must
        still receive its verdicts, and gain the key while we are there."""
        catalog_v2.project(self.conn, verbose=False)
        self.conn.execute("UPDATE cat_links SET ledger_link_id = NULL")
        self.conn.commit()
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        self.run_sweep()
        row = self.conn.execute(
            "SELECT state, ledger_link_id FROM cat_links WHERE url = ?",
            (self.DEAD,)).fetchone()
        self.assertEqual(row["state"], "dead")
        self.assertEqual(row["ledger_link_id"], self.rows["ids"][self.DEAD])


class TierLadderTests(LedgerTestCase):
    """The reason the blanket 'active' hurt: `tiers` ranks on status, so an
    unverified catalog hands the player a dead server."""

    def test_for_release_never_hands_a_dead_link_to_the_player(self):
        release = {"quality": "1080p", "codec": "x265", "size": "2.1GB"}
        before = link_state.candidate_links(self.conn, self.rows["1080p"])
        self.assertEqual({row["status"] for row in before}, {"unverified"})
        # A sweep marks the 404 dead and the CDN live; the ladder must then refuse
        # the dead copy as the tier winner and promote a verified one.
        # 1-10: the 404 flips only because the row already carries a
        # first failure from yesterday — a lone first failure holds.
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=FAKE_TODAY - 86400.0, last_at=FAKE_TODAY - 86400.0)
        dead_id = self.rows["ids"][self.DEAD]
        answer = dict.fromkeys(
            [self.LIVE, self.RESUMABLE_LIVE, self.PAGE], live(self.LIVE))
        answer[self.DEAD] = failed(self.DEAD, status=404, error="http_404")
        answer[self.EXPIRED] = failed(self.EXPIRED, status=403, error="http_403")
        link_state.propagate(self.conn, scope="tiers",
                             prober=FakeProber(answer, unknown="skip"),
                             batch_size=9, stale_after_seconds=None)
        after = link_state.candidate_links(self.conn, self.rows["1080p"])
        statuses = {row["id"]: row["status"] for row in after}
        self.assertEqual(statuses[dead_id], "dead")

        ladder = tiers.for_release(release, after)
        tier = ladder["tiers"][0]
        winner = tier["link"]
        self.assertNotEqual(winner["id"], dead_id,
                            "a link the propagation marked dead cannot be the winner")
        self.assertEqual(winner["status"], "active")
        self.assertEqual(tier["mode"], "play")
        self.assertTrue(ladder["auto"]["playable"])
        offered = [winner["id"]] + [row["id"] for row in tier["backups"]]
        self.assertNotIn(dead_id, offered, "neither the winner nor a failover copy is dead")
        self.assertTrue(all(row["status"] == "active" for row in tier["backups"]))
        # zero data loss: collapsing to one winner folds copies away, it never drops them
        self.assertEqual(tier["copies"], len(after))
        self.assertIn(dead_id, [row["id"] for row in after],
                      "the dead copy is still recorded, so the healers can still find it")

    def test_an_unverified_catalog_does_not_earn_the_liveness_bonus(self):
        unverified = dict(playback_type="direct", status="unverified")
        verified = dict(playback_type="direct", status="active")
        dead = dict(playback_type="direct", status="dead")
        scores = [tiers.score(row) for row in (unverified, verified, dead)]
        self.assertLess(scores[0], scores[1])
        self.assertLess(scores[2], scores[0])

    def test_candidate_links_read_the_effective_status_not_the_stored_one(self):
        self.conn.execute(
            "UPDATE download_sources SET status = 'active' WHERE final_url = ?", (self.LIVE,))
        self.conn.commit()
        rows = link_state.candidate_links(self.conn, self.rows["1080p"])
        self.assertEqual({row["status"] for row in rows}, {"unverified"})
        self.run_sweep()
        rows = link_state.candidate_links(self.conn, self.rows["1080p"])
        self.assertNotIn("unverified", {row["status"] for row in rows} - {"unverified"},
                         "after a sweep every probed row carries a real verdict")


class CliTests(LedgerTestCase):
    def test_dry_run_is_a_plan_and_writes_nothing(self):
        """Without ``--apply`` the CLI must not knock on a single URL: pointed at 3M
        rows, a "dry run" that probed would itself be the outage. ``link_health`` is
        patched to raise on any request in this file, so reaching the assertions at
        all is the proof that no request was made."""
        before = self.snapshot()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = link_state.main(["--db", str(self.db_path), "--scope", "cli",
                                    "--max-batches", "1"])
        self.assertEqual(code, 0)
        plan = json.loads(out.getvalue())
        self.assertTrue(plan["plan_only"])
        self.assertEqual(plan["rows_probed"], 0, "a plan makes no request")
        self.assertEqual(plan["rows_updated"], 0)
        self.assertEqual(plan["rows_pending"], 8, "eight http(s) links need a verdict")
        self.assertEqual(self.snapshot(), before, "and the ledger is byte-for-byte unchanged")

    def test_stats_flag_reports_honest_numbers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = link_state.main(["--db", str(self.db_path), "--stats"])
        self.assertEqual(code, 0)
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["total"], 9)
        self.assertEqual(summary["by_status"], {"unverified": 9})
        self.assertEqual(summary["coverage"], 0.0)


class SchemaSafetyTests(unittest.TestCase):
    def test_ensure_schema_is_additive_and_idempotent(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        fast_fetch.init_db(path)
        conn = link_state.connect(path)
        added = link_state.ensure_schema(conn)
        self.assertIn("checked_at", added["columns"])
        again = link_state.ensure_schema(conn)
        self.assertEqual(again["columns"], [], "a second run adds nothing")
        self.assertEqual(again["tables"], [])
        conn.close()

    def test_read_only_connection_can_never_write(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        fast_fetch.init_db(path)
        rw = link_state.connect(path)
        rw.execute(
            "INSERT INTO download_sources (release_id, source_name, service, source_url,"
            " final_url, playback_type, status) VALUES"
            " (1, 'x', 'y', 'https://h/a.mkv', 'https://h/a.mkv', 'direct', 'active')")
        rw.commit()
        rw.close()

        conn = link_state.connect(path, read_only=True)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("INSERT INTO domains_config (name, url) VALUES ('x', 'y')")
        with self.assertRaises(sqlite3.OperationalError):
            link_state.ensure_schema(conn)
        # Summarising an UNINSTALLED catalog — no cursor table, no checked_at column,
        # which is exactly the state of the production merged ledger — must still
        # answer honestly instead of believing the stored 'active'.
        self.assertEqual(link_state.status_summary(conn)["total"], 1)
        self.assertEqual(link_state.status_summary(conn)["coverage"], 0.0)
        self.assertEqual(link_state.status_summary(conn)["by_status"], {"unverified": 1})
        self.assertEqual(link_state.stats_payload(conn)["active_sources"], 0)
        self.assertEqual(link_state.stats_payload(conn)["unverified_sources"], 1)
        conn.close()


class ProbeSingleSourceFileSizeTests(unittest.TestCase):
    """A120 P-8: the probe measured a redirect/landing page, not the file.

    `probe_single_source` sends `Range: bytes=0-100` and urllib follows
    redirects, so a bridge page answers 200 with the page's own Content-Length
    (513 B for a 3.05 GB file) and the old code recorded the page's length as
    the file's size. The size is only a file size when the response carries a
    file: a text/* answer or an HLS manifest is a page, never a file, and a 206
    without a Content-Range total only says how long the slice is. No network
    here: `urlopen` is patched to answer canned headers.
    """

    def _fake_response(self, status, headers):
        class FakeResp:
            def __init__(self, status, headers):
                self.status = status
                self.headers = headers

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return FakeResp(status, headers)

    def _probe(self, status, headers):
        src = {"id": 7, "final_url": "https://h/f.mkv"}
        with unittest.mock.patch(
            "urllib.request.urlopen",
            return_value=self._fake_response(status, headers),
        ):
            return fast_fetch.probe_single_source(src)

    def test_an_html_landing_page_has_no_file_size(self):
        got = self._probe(200, {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Length": "513",
        })
        self.assertEqual(got["status"], "active")
        self.assertIsNone(got["file_size_bytes"], "a page's length is not a file size")
        self.assertEqual(got["mime_type"], "text/html")

    def test_a_real_file_keeps_its_content_length(self):
        got = self._probe(200, {
            "Content-Type": "video/mp4",
            "Content-Length": "3050000000",
        })
        self.assertEqual(got["file_size_bytes"], 3_050_000_000)

    def test_a_ranged_reply_reports_the_range_total_not_the_slice(self):
        got = self._probe(206, {
            "Content-Type": "video/mp4",
            "Content-Range": "bytes 0-100/3050000000",
            "Content-Length": "101",
        })
        self.assertEqual(got["file_size_bytes"], 3_050_000_000)

    def test_a_ranged_reply_without_a_total_reports_no_size(self):
        got = self._probe(206, {
            "Content-Type": "video/mp4",
            "Content-Length": "101",
        })
        self.assertIsNone(got["file_size_bytes"], "101 is the slice, not the file")

    def test_an_hls_manifest_has_no_file_size(self):
        got = self._probe(200, {
            "Content-Type": "application/x-mpegURL",
            "Content-Length": "4321",
        })
        self.assertIsNone(got["file_size_bytes"], "a playlist's length is not a file size")


class VerdictForFileSizeFloorTests(unittest.TestCase):
    """Data flag 4 (2026-11-29): the sweep's write path floors too.

    The sweep's own prober is already Range-aware
    (``link_health._total_size``), so it never produced a 513 — but
    ``verdict_for`` is the write path, and the floor belongs there so
    no future prober can bank a slice length, a page length, or an
    error body as a file size. A video file smaller than 1 MiB is
    unknown, never a bogus count; a plausible size passes through.
    """

    ROW = {"id": 1, "source_url": "https://h/a.mkv",
           "final_url": "https://h/a.mkv"}

    def _verdict_size(self, size_bytes):
        got = link_state.verdict_for(self.ROW, live("https://h/a.mkv",
                                                    size=size_bytes))
        self.assertIsNotNone(got)
        return got["file_size_bytes"]

    def test_513_is_floored_to_unknown(self):
        self.assertIsNone(self._verdict_size(513))

    def test_sub_mib_is_floored_to_unknown(self):
        self.assertIsNone(self._verdict_size(1048575))

    def test_exactly_one_mib_passes_through(self):
        self.assertEqual(self._verdict_size(1048576), 1048576)

    def test_plausible_size_passes_through(self):
        self.assertEqual(self._verdict_size(2000000000), 2000000000)

    def test_floor_constant_matches_current_hosts(self):
        import current_hosts
        self.assertEqual(link_state.MIN_PLAUSIBLE_FILE_BYTES,
                         current_hosts.MIN_PLAUSIBLE_FILE_BYTES)


class CorroborationTests(unittest.TestCase):
    """1-10: no link flips to dead on a single failure.

    A flip needs a second, independent, verdict-bearing failure on a
    different UTC day — 2 HARD or 3 FLAKY, the thresholds serve_verify
    already uses for quarantine. A first failure is recorded (probe facts
    + run counters) but changes no state; the link stays serveable until
    the run resolves. ``expired`` needs no corroboration; a bare client
    report never counts.
    """

    T0 = 1_730_000_000.0            # the fake prober's "today" (2024-10-27)
    YESTERDAY = T0 - 86400.0

    def _row(self, **over):
        row = {"id": 1, "source_url": "https://gone.example.com/movie.mp4",
               "final_url": "https://gone.example.com/movie.mp4",
               "status": "active", "fail_hard": 0, "fail_flaky": 0,
               "fail_first_at": None, "fail_last_at": None}
        row.update(over)
        return row

    def test_first_hard_failure_holds_state_but_records_facts(self):
        item = link_state.verdict_for(
            self._row(), failed("https://gone.example.com/movie.mp4",
                                status=404, error="http_404"))
        self.assertIsNotNone(item)
        self.assertEqual(item["status"], "active", "facts move, state doesn't")
        self.assertEqual(item["verdict"], "dead", "the probe's own verdict")
        self.assertEqual(item["http_status"], 404)
        self.assertEqual(item["probe_error"], "http_404")
        self.assertEqual(item["fail_hard"], 1)
        self.assertEqual(item["fail_first_at"], self.T0)
        self.assertEqual(item["fail_last_at"], self.T0)
        self.assertEqual(item["checked_at"], self.T0)

    def test_second_hard_failure_next_day_flips_dead(self):
        row = self._row(fail_hard=1, fail_first_at=self.YESTERDAY,
                        fail_last_at=self.YESTERDAY)
        item = link_state.verdict_for(
            row, failed("https://gone.example.com/movie.mp4",
                        status=404, error="http_404"))
        self.assertEqual(item["status"], "dead")
        self.assertEqual(item["fail_hard"], 2)

    def test_second_hard_failure_same_day_holds(self):
        row = self._row(fail_hard=1, fail_first_at=self.T0, fail_last_at=self.T0)
        item = link_state.verdict_for(
            row, failed("https://gone.example.com/movie.mp4",
                        status=404, error="http_404"))
        self.assertEqual(item["status"], "active", "same day is one bad afternoon")
        self.assertEqual(item["fail_hard"], 2)

    def test_three_flaky_across_two_days_flip(self):
        # redirect_loop is flaky (serve_verify) and dead (link_state.classify):
        # the only flaky kind the ledger run can advance on.
        url = "https://gone.example.com/movie.mp4"
        day1 = link_health.ProbeResult(url=url, ok=False, http_status=0,
                                       protocol="unusable", error="redirect_loop",
                                       checked_at=self.T0)
        day2 = link_health.ProbeResult(url=url, ok=False, http_status=0,
                                       protocol="unusable", error="redirect_loop",
                                       checked_at=self.T0 + 86400.0)
        run = (0, 0, None, None)
        run = link_state.advance_run(run, day1)
        self.assertEqual(run, (0, 1, self.T0, self.T0))
        self.assertFalse(link_state.corroborated_dead(*run))
        run = link_state.advance_run(run, day1)
        self.assertEqual(run, (0, 2, self.T0, self.T0))
        self.assertFalse(link_state.corroborated_dead(*run))
        run = link_state.advance_run(run, day2)
        self.assertEqual(run, (0, 3, self.T0, self.T0 + 86400.0))
        self.assertTrue(link_state.corroborated_dead(*run))

    def test_mixed_run_never_flips(self):
        row = self._row(fail_hard=1, fail_first_at=self.YESTERDAY,
                        fail_last_at=self.YESTERDAY)
        item = link_state.verdict_for(
            row, failed("https://gone.example.com/movie.mp4", error="redirect_loop"))
        self.assertEqual(item["status"], "active")
        self.assertEqual((item["fail_hard"], item["fail_flaky"]), (1, 1))

    def test_success_resets_the_run(self):
        row = self._row(fail_hard=1, fail_first_at=self.YESTERDAY,
                        fail_last_at=self.YESTERDAY)
        item = link_state.verdict_for(row, live("https://gone.example.com/movie.mp4"))
        self.assertEqual(item["status"], "active")
        self.assertEqual((item["fail_hard"], item["fail_flaky"],
                          item["fail_first_at"], item["fail_last_at"]),
                         (0, 0, None, None))

    def test_no_verdict_probe_leaves_run_untouched(self):
        row = self._row(fail_hard=1, fail_first_at=self.YESTERDAY,
                        fail_last_at=self.YESTERDAY)
        self.assertIsNone(link_state.verdict_for(
            row, failed("https://gone.example.com/movie.mp4", error="blocked_target")))

    def test_expired_needs_no_corroboration(self):
        row = self._row(fail_hard=1, fail_first_at=self.YESTERDAY,
                        fail_last_at=self.YESTERDAY)
        item = link_state.verdict_for(
            row, failed("https://gone.example.com/movie.mp4",
                        status=401, error="http_401"))
        self.assertEqual(item["status"], "expired")
        self.assertEqual((item["fail_hard"], item["fail_first_at"]),
                         (1, self.YESTERDAY),
                         "an expired probe neither counts nor resets the run")

    def test_bare_client_report_never_counts(self):
        self.assertIsNone(link_state.verdict_for(
            self._row(), failed("https://gone.example.com/movie.mp4",
                                error="Playback did not start")))

    def test_rule_agrees_with_strike_state(self):
        """The same run, counted two ways, must agree on every row of the
        table: the ledger's counters (corroborated_dead) and the journal's
        strike walk (strike_state + should_quarantine)."""
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE cat_link_evidence (id INTEGER PRIMARY KEY,"
            " link_id INTEGER, probed_at REAL, ok INTEGER, http_status INTEGER,"
            " error TEXT)")
        cases = [
            # (hard, flaky, days, expected)
            (0, 0, 1, False), (1, 0, 1, False), (1, 0, 2, False),
            (2, 0, 1, False), (2, 0, 2, True),
            (0, 2, 2, False), (0, 3, 1, False), (0, 3, 2, True),
            (1, 1, 2, False), (1, 2, 2, False), (2, 3, 2, True),
        ]
        for index, (hard, flaky, days, expected) in enumerate(cases):
            link_id = index + 1
            first = self.T0
            last = self.T0 + (86400.0 if days == 2 else 0.0)
            rows = []
            for day in range(days):
                stamp = self.T0 + day * 86400.0
                rows += [(stamp, 0, 404, "http_404")] * (hard // days
                        + (1 if day < hard % days else 0))
                rows += [(stamp, 0, 0, "redirect_loop")] * (flaky // days
                        + (1 if day < flaky % days else 0))
            for probed_at, ok, status, error in rows:
                conn.execute(
                    "INSERT INTO cat_link_evidence (link_id, probed_at, ok,"
                    " http_status, error) VALUES (?, ?, ?, ?, ?)",
                    (link_id, probed_at, ok, status, error))
            conn.commit()
            ledger = link_state.corroborated_dead(hard, flaky, first, last)
            journal = serve_verify.should_quarantine(
                serve_verify.strike_state(conn, link_id))
            self.assertEqual(ledger, expected,
                             f"ledger hard={hard} flaky={flaky} days={days}")
            self.assertEqual(journal, expected,
                             f"journal hard={hard} flaky={flaky} days={days}")
        conn.close()


class CorroborationSweepTests(LedgerTestCase):
    """The hold, end to end through propagate: a first 404 writes facts and
    counters, and the row keeps the status it had."""

    def test_first_404_holds_through_the_sweep(self):
        summary = self.run_sweep()
        self.assertEqual(summary["rows_updated"], 7)
        dead = self.row(self.DEAD)
        self.assertEqual(dead["status"], "active", "held, not flipped")
        self.assertEqual(dead["http_status"], 404)
        self.assertEqual(dead["probe_error"], "http_404")
        self.assertEqual(dead["fail_hard"], 1)
        self.assertIsNotNone(dead["fail_first_at"])
        self.assertIsNotNone(dead["checked_at"])

    def test_second_404_next_day_flips_through_the_sweep(self):
        self.seed_run(self.DEAD, fail_hard=1,
                      first_at=CorroborationTests.YESTERDAY,
                      last_at=CorroborationTests.YESTERDAY)
        self.run_sweep()
        dead = self.row(self.DEAD)
        self.assertEqual(dead["status"], "dead")
        self.assertEqual(dead["fail_hard"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
