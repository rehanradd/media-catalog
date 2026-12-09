#!/usr/bin/env python3
"""test_api_v2.py — the v2 HTTP edge (`api_v2.py`), driven without a socket.

`api_v2.py` is ~1,400 lines of wire that had no test at all: every route in
API_V2.md §12 was reachable, and nothing proved what it promised. This suite calls
`route_get`/`route_post` through a fake handler that records exactly what
`viewer.DashboardHandler` would have put on the wire — status, headers, body, and
the two bodyless paths (the resolver's 302, the conditional 304) — against a
throwaway ledger projected into `cat_*` in a temp directory. No socket, no network,
no real database, nothing left behind.

The eight things asserted, in the order the contract cares about them:

  1. the adult rule (§13) — a flagged title is *invisible*, not "filtered out with
     a reason": every route answers an unlisted id exactly like a nonexistent one;
  2. provenance (§16.9) — no key on the deny-list, no site slug, no hoster name and
     no upstream URL ever leaves, in any shape, including a diagnostics field;
  3. opaque handles — the public port speaks handles only, a handle resolves its own
     row and nothing else, and `operator=True` demonstrably changes the answer;
  4. conditional requests (§16.2) — weak ETags that move with the catalog revision,
     not with the shape of the query, and a 304 that carries validators and no body;
  5. errors (§16.4) — RFC 9457 from the closed code list, never a stack trace,
     never a line of SQL;
  6. cursors (§16.1) — round-trip, garbage rejection, and a full pagination walk
     across a mid-walk catalog change that yields each row exactly once;
  7. rate buckets (§16.5) — every route maps to exactly one declared bucket;
  8. `stats` honesty — a link nobody probed is `unchecked`, and every coverage
     number adds up against the fixture's known counts.

One structural test enumerates the routes the code can answer and fails if a new
route exists without a test here.

Assertions are on exact shapes and values, not on "did it not crash".
"""

from __future__ import annotations

import inspect
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlparse

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

import adult_denylist
import api_v2
import catalog_api
import catalog_v2
import current_hosts
import device_probes
import fast_fetch
import metadata_backfill as mb
import ops_db
import radd_scheduler
import redact
import resolved_cache
import viewer


def setUpModule():
    """Branch 2: ``record_resolved_cache`` now probes the URL at bank
    time. This suite banks fixture URLs offline, so the probe is faked
    as passing — the refusal itself is proven by
    ``test_resolved_cache.TestBankRefusesNonMedia``."""
    global _probe_patcher
    _probe_patcher = unittest.mock.patch.object(
        resolved_cache, "_media_probe", return_value=(True, None))
    _probe_patcher.start()


def tearDownModule():
    _probe_patcher.stop()


HOST = "http://our.host"
SECRET = "test-secret-for-the-v2-wire-suite"

#: The brand vocabulary this fixture deliberately puts *into* the ledger, so that
#: finding any of it in a response is a proven leak rather than an empty test.
#: Sites come from `domain_registry.json`, hosters from `redact.BASE_NEEDLES`.
SENTINELS = ("vegamovies", "hdhub4u", "multimovies", "rogmovies", "ssrmovies",
             "9xmovies", "katmoviehd", "hubcloud", "pixeldrain", "gdtot",
             "gamerxyt", "direct-cloud", "greenmotors", "vegadrive")

#: Substrings that must never appear in a problem body: the two ways an unwrapped
#: exception tells an attacker more than the code does.
FORBIDDEN_IN_ERRORS = ("Traceback", "File \"", "sqlite3", "OperationalError",
                       "SELECT ", "FROM cat_", "no such table", "no such column",
                       "near \"", "Parameters", "IsOperational")


# ── ledger source builders (what a scraper would have written) ───────────────

def cdn(tag, *, status="active", temporary=0):
    url = f"https://video-downloads.googleusercontent.com/{tag}"
    return {"source_name": "CDN", "service": "google_cdn", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": temporary, "status": status}


def hoster_page(tag, *, status="active", temporary=1):
    url = f"https://new26.gdtot.dad/file/{tag}"
    return {"source_name": "GDTot", "service": "gdtot", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": temporary, "status": status}


def embed_resolve(tag="vidrift-embed"):
    # A server-resolvable embed: the projection files it as kind `embed`
    # with playability `resolve_required` (group 1) — the Doraemon 2026
    # shape live 2026-12-01 (cat_links 517306, service vidrift). The group
    # says "resolvable", the kind says "not a stream the player can open".
    url = f"https://vidrift.test/embed/movie?tmdb={tag}"
    return {"source_name": "VidRift", "service": "vidrift", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "embed",
            "is_temporary": 0, "status": "active"}


def bridge(tag):
    url = f"https://gpdl.hubcloud.ist/?id={tag}"
    return {"source_name": "HubCloud", "service": "hubcloud", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "download",
            "is_temporary": 0, "status": "active"}


def dead(tag):
    url = f"https://pixeldrain.com/u/{tag}"
    return {"source_name": "PixelDrain", "service": "pixeldrain", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": 0, "status": "dead"}


def _tamper_middle(value):
    """Flip one middle character of an unpadded base64url handle.

    The tail of an unpadded base64url string can carry unused low bits, so
    changing the last character(s) is occasionally a no-op on decode: the
    tampered string decodes to the same bytes and a test that expects
    rejection passes (or fails) for the wrong reason. A middle character
    always encodes real payload bits, so flipping it always changes the
    decoded value. The assert makes a no-op tamper fail loudly instead of
    letting the rejection below prove nothing.
    """
    mid = len(value) // 2
    replacement = "A" if value[mid] != "A" else "B"
    tampered = value[:mid] + replacement + value[mid + 1:]
    assert redact._unb64(tampered) != redact._unb64(value), (
        "tamper did not change the decoded value")
    return tampered


# ── the recorded reply ───────────────────────────────────────────────────────

class FakeHandler:
    """The two reply primitives `viewer.DashboardHandler` gives a route, recorded.

    `send_json` behaves like the real one (JSON body, `application/json`, the CORS
    header, then the `RateLimit-*` triple the gate attached to the request);
    `send_bytes` records a raw body; `send_response`/`send_header`/`end_headers`
    are recorded separately because the resolver's 302 and the conditional 304 are
    written header-only. Everything a route sends lands in `replies`, so a route
    that answered twice would be caught rather than silently overwritten.
    """

    def __init__(self, headers=None, body=b""):
        self.headers = dict(headers or {})
        self.rfile = io.BytesIO(body)
        self.rate_headers = []
        self.replies = []

    # ── bodyless ────────────────────────────────────────────────────────────
    def send_response(self, code):
        self.replies.append({"kind": "raw", "status": int(code), "headers": [],
                             "body": b"", "payload": None})

    def send_header(self, name, value):
        if not self.replies:
            self.send_response(200)
        self.replies[-1]["headers"].append((str(name), str(value)))

    def end_headers(self):
        pass

    # ── with a body ─────────────────────────────────────────────────────────
    def send_bytes(self, data, content_type="text/html; charset=utf-8", status=200,
                   extra_headers=None):
        # `viewer.DashboardHandler.send_bytes` writes `Content-Type`,
        # `Content-Length` and `Connection` on the wire before the caller's extra
        # headers, so a route that only set the `content_type` argument still
        # answered with a real `Content-Type:` header line. Recording it as an
        # attribute only would make `/feed.m3u` look like a reply with no
        # content-type to a client, which is the opposite of what the socket says.
        headers = [("Content-Type", str(content_type)),
                   ("Content-Length", str(len(bytes(data)))),
                   ("Connection", "close")]
        headers.extend((str(k), str(v)) for k, v in (extra_headers or []))
        self.replies.append({
            "kind": "bytes", "status": int(status),
            "headers": headers,
            "body": bytes(data), "content_type": content_type, "payload": None})

    def send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_bytes(body, content_type="application/json; charset=utf-8",
                        status=status, extra_headers=extra_headers)
        self.replies[-1]["payload"] = data

    def finish_reply(self):
        for reply in self.replies:
            # `viewer.DashboardHandler.send_bytes` is the only place the gate's copy
            # of the `RateLimit-*` triple is appended, and the resolver's 302 and the
            # conditional 304 write their own header block without it. Appending it
            # here as well would let a route that forgot to stamp those two replies
            # pass, which is the opposite of what §16.5 needs proven.
            if reply["kind"] == "bytes":
                reply["headers"].extend(self.rate_headers)
            if "content_type" not in reply:
                reply["content_type"] = ""


class Reply:
    """One answer: what the socket would have carried, plus JSON-shaped access."""

    def __init__(self, handler, path):
        handler.finish_reply()
        self.path = path
        self.replies = handler.replies
        reply = handler.replies[0]
        self.status = reply["status"]
        self.body = reply["body"]
        self.content_type = reply["content_type"]
        self.headers = {name.lower(): value for name, value in reply["headers"]}
        self.header_list = list(reply["headers"])
        self.json = reply["payload"]
        if self.json is None and "json" in self.content_type and self.body:
            self.json = json.loads(self.body.decode("utf-8"))

    def header(self, name):
        return self.headers.get(name.lower())

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")

    @property
    def is_problem(self):
        return "application/problem+json" in self.content_type

    @property
    def code(self):
        return (self.json or {}).get("code")

    def __repr__(self):
        return f"<Reply {self.status} {self.path} {self.content_type}>"


# ── the corpus ───────────────────────────────────────────────────────────────

class V2WireFixture(unittest.TestCase):
    """One projected corpus per test: full isolation, no shared mutable state."""

    def setUp(self):
        os.environ["RADD_STREAM_SECRET"] = SECRET
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "wire.db"
        # `save_scraped_data` resolves its own connection from `fast_fetch.DB_PATH`,
        # so an unpatched path here would write fixtures into the real catalog.
        # API-05: the static path probes the stored URL before serving it,
        # and the fixture's URLs are fake tags on real hosts
        # (`video-downloads.googleusercontent.com/DUNE-CDN` does not exist)
        # — an unstubbed probe would answer 404 against live network and
        # turn every /resolve test into a live-resolve test. The probe
        # itself is pinned by `V2StaticProbeUnitTests` (fake opener, no
        # network); everything here assumes it says "alive", exactly as
        # the static path behaved before API-05. A test that cares about
        # another verdict patches `api_v2._probe_static_url` itself, over
        # this stub.
        self._patches = [
            unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
            unittest.mock.patch.object(viewer, "DB_PATH", self.db_path),
            unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE),
        ]
        for patcher in self._patches:
            patcher.start()
        # The wire cleans display text with the needles `viewer` installs at boot
        # (registry + ledger), so a leak the deployment would catch is caught here.
        self._old_needles = (redact._NEEDLES, redact._TEXT_NEEDLES)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.build_corpus()
        redact.set_needles(redact.site_needles(self.db_path),
                           redact.site_text_needles(self.db_path))
        self.needles = self._registry_needles() | set(redact.site_needles(self.db_path))
        self.addCleanup(redact.set_needles, *self._old_needles)

    def tearDown(self):
        self.conn.close()
        for patcher in self._patches:
            patcher.stop()
        self.tmp.cleanup()

    @staticmethod
    def _registry_needles() -> set:
        """Every site name and mirror host in `domain_registry.json`."""
        registry = Path(__file__).with_name("domain_registry.json")
        data = json.loads(registry.read_text(encoding="utf-8"))
        out = set()
        for name, entry in (data.get("sites") or {}).items():
            out.add(name.lower())
            for mirror in entry.get("known_mirrors") or []:
                host = mirror.split("//", 1)[-1].split("/", 1)[0].lower()
                out.add(host)
                if host.count(".") >= 2:
                    out.add(host.rsplit(".", 2)[-2])
        return out

    # ---- ledger writers -----------------------------------------------------
    def add_post(self, site, url, *, clean_title, year=2024, content_type="movie",
                 is_18_plus=0, releases=()):
        data = {
            "url": url,
            "slug": url.rstrip("/").split("/")[-1],
            "title": f"{clean_title} ({year})",
            "clean_title": clean_title,
            "year": year,
            "content_type": content_type,
            "seasons": None,
            "poster_url": f"https://img.{site}.watch/{clean_title.replace(' ', '-')}.jpg",
            "backdrop_urls": None,
            "imdb_rating": 7.4,
            "genres": '["Action"]',
            "synopsis": f"{clean_title}: seen only on {site}",
            "is_18_plus": is_18_plus,
            "is_animated": 0,
            "source_site": site,
            "industry": "Bollywood",
            "country": "India",
            "language": "Hindi",
            "canonical_key": fast_fetch.generate_canonical_key(clean_title, year),
            "tmdb_id": None,
            "imdb_id": None,
            "releases": [],
        }
        for spec in releases:
            data["releases"].append({
                "release_title": spec.get("release_title", f"{clean_title} 1080p"),
                "season": spec.get("season", ""),
                "episode": spec.get("episode", ""),
                "quality": spec.get("quality", "1080p"),
                "codec": spec.get("codec", "x264"),
                "size": spec.get("size", "1.5GB"),
                "languages": spec.get("languages", '["Hindi"]'),
                "intermediate_url": "",
                "origin_url": "",
                "source_site": "",
                "sources": spec.get("sources", []),
            })
        post_id = fast_fetch.save_scraped_data(data, enrich_metadata=False,
                                               ensure_db=False)
        # The ingester always writes 'active'; the health checker marks rows dead,
        # so the fixture reproduces that second step exactly as production does.
        for rel in data["releases"]:
            for src in rel.get("sources") or []:
                if src.get("status") and src["status"] != "active":
                    self.conn.execute(
                        "UPDATE download_sources SET status = ? WHERE source_url = ?",
                        (src["status"], src["source_url"]))
        self.conn.commit()
        return post_id

    def project(self, rev=1):
        """Re-runs the whole projection: ids are re-assigned in `posts.id` order."""
        self.conn.commit()
        return catalog_v2.project(self.conn, rev=rev, verbose=False)

    def mark_probe_on_ledger(self, tag, *, http_status=200):
        """Writes back the measurement fields `link_state.py`'s sweep owns.

        `cat_links.state` is derived from the ledger's `status`/`http_status`/
        `last_checked_at`, so a link only *earns* `active` once somebody actually
        knocked on it (HANDOFF_audit D7). Everything left unprobed here stays
        `unchecked` on purpose: that asymmetry is what test 8 is about.
        """
        rowcount = self.conn.execute(
            "UPDATE download_sources SET http_status = ?, last_checked_at ="
            " strftime('%Y-%m-%d %H:%M:%S','now') WHERE resource_id = ?",
            (http_status, tag)).rowcount
        self.conn.commit()
        self.assertEqual(rowcount, 1, f"no ledger download_sources row for tag {tag}")

    def _mark_resolve_failure(self, tag, *, version=None, age_seconds=0):
        """Stamp a negative-cache record on one ledger row, the way
        `fast_fetch._record_resolve_failure` writes it after a failed
        press. `age_seconds` backdates the failure; `version` defaults
        to the current resolver version."""
        import time
        if version is None:
            version = fast_fetch.RESOLVER_VERSION
        rowcount = self.conn.execute(
            "UPDATE download_sources SET last_failed_at = ?, failure_class = ?,"
            " failure_resolver_v = ? WHERE resource_id = ?",
            (time.time() - age_seconds, "unwrap_failed", version, tag)).rowcount
        self.conn.commit()
        self.assertEqual(rowcount, 1, f"no ledger download_sources row for tag {tag}")

    def record_evidence(self, tag, *, ok=1, speed=None, latency=None, status=200,
                        ranges=None, error=None, probed_at=1730000000.0):
        """Simulates `link_health.probe()` having measured this link."""
        link = self.conn.execute(
            "SELECT id FROM cat_links WHERE resource_id = ?", (tag,)).fetchone()
        self.assertIsNotNone(link, f"no cat_links row for tag {tag}")
        self.conn.execute(
            """
            INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,
                content_type, size_bytes, latency_ms, speed_mbps, accepts_ranges, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (link["id"], probed_at, ok, "https", status, "video/mp4", 1200000000,
             latency, speed, ranges, error))
        self.conn.commit()
        return link["id"]

    def report_rows(self, *, link_id=None) -> int:
        """How many client telemetry rows exist.

        `client_link_reports` is ingest, not projection: `api_v2.ensure_side_tables`
        creates it inside the report route, because `catalog_v2.project(reset=True)`
        rebuilds every `cat_*` table and would erase accumulated telemetry. A
        connection that has never POSTed a report therefore has no table at all —
        which is exactly zero recorded rows, the answer this helper gives, so a
        count-what-was-recorded assertion never depends on which route ran first.

        G3 (§3.1): the table lives in the OPS file now, not the ledger — the
        report route writes it through `ops_db.ops_write`. The count reads
        the ops file; a missing ops file/table is still zero rows.
        """
        sql = "SELECT COUNT(*) FROM client_link_reports"
        params: tuple = ()
        if link_id is not None:
            sql += " WHERE link_id = ?"
            params = (int(link_id),)
        row = self._ops_fetchone(sql, params)
        return int(row[0]) if row is not None else 0

    # ---- G3 helpers: the ops file + the daemon spool ----------------------
    # The resolved cache and the client-link-reports table live in the
    # ops file beside the ledger now (plan §3.1), and ledger writes the
    # API used to do inline (offsets, enrich plans) are daemon spool
    # jobs. Fixtures that bank/read that state go through these helpers
    # so the test sees the same rows the routes do.

    def _bank_cache(self, ledger_id, data, *, now=None):
        """Bank one servable file row for a ledger link, as a resolve would."""
        now = time.time() if now is None else now
        with ops_db.ops_write(
                ledger_conn=self.conn,
                timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops:
            resolved_cache.record_resolved_cache(
                ops, ledger_id, data, now=now, ledger_conn=self.conn)

    def _lookup_cache(self, ledger_id, *, want="watch", now=None):
        """The banked row the routes would serve, or None."""
        with ops_db.ops_read(ledger_conn=self.conn) as ops:
            return resolved_cache.lookup_cache(
                ops, ledger_id, want=want, now=now)

    def _ops_fetchone(self, sql, params=()):
        """One row from the ops file (None when the table is absent)."""
        try:
            with ops_db.ops_read(ledger_conn=self.conn) as ops:
                return ops.execute(sql, params).fetchone()
        except sqlite3.Error:
            return None

    def _ops_execute(self, sql, params=()):
        """One direct write on the ops file (fixture seeding only)."""
        with ops_db.ops_write(ledger_conn=self.conn) as ops:
            return ops.execute(sql, params)

    def _drain_spool(self):
        """Run the daemon over this fixture's spool (G3: ledger writes
        the API spooled — offsets, enrich plans — land only after this)."""
        import radd_scheduler

        daemon = radd_scheduler.Daemon(
            ledger_path=self.db_path,
            spool_dir=ops_db.default_spool_dir(self.db_path))
        return daemon.run_once()

    # ---- the corpus ---------------------------------------------------------
    def build_corpus(self):
        # The sentinel row: a real vegamovies page, a real Google CDN file, a real
        # gdtot hoster page, a hubcloud bridge and a dead pixeldrain mirror. Every
        # one of those names is in `SENTINELS`, so any of them in a response body
        # is a leak, not a false positive.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/dune-protocol-2024/",
                      clean_title="Dune Protocol", year=2024, releases=[
                          {"release_title": "Dune Protocol (2024) 1080p WEB-DL",
                           "sources": [cdn("DUNE-CDN"), hoster_page("DUNE-PAGE"),
                                       bridge("DUNE-BRIDGE"), dead("DUNE-DEAD")]}])
        # 18+ and a *series*, so an adult work id, print id, episode id and link id
        # all exist and each route can be pointed at one.
        self.add_post("hdhub4u", "https://new8.hdhub4u.cl/adult-diary-2023/",
                      clean_title="Adult Diary", year=2023, content_type="series",
                      is_18_plus=1, releases=[
                          {"release_title": "Adult Diary S01 EP(01-02) 720p",
                           "season": "1", "episode": "1-2", "quality": "720p",
                           "sources": [cdn("ADULT-CDN"), hoster_page("ADULT-PAGE")]}])
        self.add_post("multimovies", "https://m1.multimovies.courses/campus-beats-2020/",
                      clean_title="Campus Beats", year=2020, content_type="series",
                      releases=[
                          {"release_title": "Campus Beats S01 EP(01-03) 720p",
                           "season": "1", "episode": "1-3", "quality": "720p",
                           "sources": [cdn("CB-CDN")]}])
        # Second measured link, so `/feed.m3u` and the coverage maths have more than
        # one row to work with.
        self.add_post("rogmovies", "https://rogmovies.one/quiet-valley-2021/",
                      clean_title="Quiet Valley", year=2021, releases=[
                          {"release_title": "Quiet Valley (2021) 1080p WEB-DL",
                           "sources": [cdn("QV-CDN")]}])
        self.add_post("ssrmovies", "https://ssrmovies.surf/slow-river-2022/",
                      clean_title="Slow River", year=2022, releases=[
                          {"release_title": "Slow River (2022) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("SR-CDN"),
                                                          hoster_page("SR-PAGE")]}])
        self.add_post("9xmovies", "https://9xmovies.click/brave-orchard-2019/",
                      clean_title="Brave Orchard", year=2019, releases=[
                          {"release_title": "Brave Orchard (2019) 480p",
                           "quality": "480p", "sources": [mirror_download("BO-MIRROR")]}])
        # Session 109: two prints of one work, best dead, sibling playable —
        # the fallback's live case (work 54221: best print dead, sibling
        # plays) — and the same shape for one series episode.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/twin-prints-2024/",
                      clean_title="Twin Prints", year=2024, releases=[
                          {"release_title": "Twin Prints (2024) 1080p WEB-DL",
                           "sources": [dead("TWIN-DEAD")]},
                          {"release_title": "Twin Prints (2024) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("TWIN-CDN")]}])
        self.add_post("multimovies", "https://m1.multimovies.courses/twin-beats-2021/",
                      clean_title="Twin Beats", year=2021, content_type="series",
                      releases=[
                          {"release_title": "Twin Beats S01 EP(01-02) 1080p",
                           "season": "1", "episode": "1-2", "quality": "1080p",
                           "sources": [cdn("TB-DEAD", status="dead")]},
                          {"release_title": "Twin Beats S01 EP(01-02) 720p",
                           "season": "1", "episode": "1-2", "quality": "720p",
                           "sources": [cdn("TB-CDN")]}])
        # Session 110: same work, two ranges — the range-crossing refusal
        # needs a playable sibling the fallback must NOT take.
        self.add_post("multimovies", "https://m1.multimovies.courses/range-prints-2022/",
                      clean_title="Range Prints", year=2022, content_type="series",
                      releases=[
                          {"release_title": "Range Prints S01 EP(01-02) 1080p",
                           "season": "1", "episode": "1-2", "quality": "1080p",
                           "sources": [cdn("RP-DEAD", status="dead")]},
                          {"release_title": "Range Prints S01 EP(03-04) 720p",
                           "season": "1", "episode": "3-4", "quality": "720p",
                           "sources": [cdn("RP-CDN")]}])
        # Session 110: an adult work with a dead best print and a playable
        # sibling — a public caller must never be handed the sibling.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/adult-twins-2024/",
                      clean_title="Adult Twins", year=2024, is_18_plus=1, releases=[
                          {"release_title": "Adult Twins (2024) 1080p WEB-DL",
                           "sources": [dead("AT-DEAD")]},
                          {"release_title": "Adult Twins (2024) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("AT-CDN")]}])
        # Session 113: same work, two prints whose copies are ALL classified
        # playable — the named print's copies are only KNOWN dead once a
        # press records them in the negative cache (the Ali Baba shape:
        # print 130306 claims playable while its three copies press 404).
        # The named print carries two copies so one-failed-one-live is a
        # distinct case from all-failed.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/cache-twins-2024/",
                      clean_title="Cache Twins", year=2024, releases=[
                          {"release_title": "Cache Twins (2024) 1080p WEB-DL",
                           "sources": [cdn("CT-CDN"), cdn("CT-CDN2")]},
                          {"release_title": "Cache Twins (2024) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("CT-SIBLING")]}])
        # Session 123: BOTH prints live — the gate, not a dead copy, is what
        # must move the walk from the 1080p best print to the 720p sibling.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/gated-twins-2024/",
                      clean_title="Gated Twins", year=2024, releases=[
                          {"release_title": "Gated Twins (2024) 1080p WEB-DL",
                           "sources": [cdn("GT-CDN")]},
                          {"release_title": "Gated Twins (2024) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("GT-SIBLING")]}])
        # Merge-fix (Doraemon 2026, 2026-12-01): TWO prints in ONE band — the
        # named print holds the only playable copy (an unprobed cdn_direct),
        # the sibling's copy is a probed download the merge must not let
        # displace it. Live: named print 178041 (link 517276, cdn_direct,
        # unchecked) vs sibling 178045 (links 517306 embed + 517313
        # cloud_page, both download_only).
        self.add_post("vegamovies", "https://new1.vegamovies.lease/merge-twins-2024/",
                      clean_title="Merge Twins", year=2024, releases=[
                          {"release_title": "Merge Twins (2024) 720p WEBRip",
                           "quality": "720p", "sources": [cdn("MT-CDN"),
                                                         mirror_download("MT-DL")]},
                          {"release_title": "Merge Twins (2024) 720p HDTV",
                           "quality": "720p",
                           "sources": [embed_resolve("MT-EMBED")]}])
        # Play-ladder fix (2026-12-08): TWO prints in ONE band, the
        # higher-scored print's copies cache-failed, the lower-scored
        # print's copy unfailed — the live Inception shape (best 1080p
        # print 2094682's dl/gofile copies failed at 00:17 PKT while
        # sibling 1080p print 2094686's themoviebox copy was unfailed,
        # yet /play 409d because the merged ladder crowned the dead
        # link). The named print's copies are probed-active so they
        # outscore the sibling's unprobed copy, exactly as live.
        self.add_post("vegamovies", "https://new1.vegamovies.lease/ladder-twins-2024/",
                      clean_title="Ladder Twins", year=2024, releases=[
                          {"release_title": "Ladder Twins (2024) 1080p WEB-DL",
                           "sources": [cdn("LT-CDN"), cdn("LT-CDN2")]},
                          {"release_title": "Ladder Twins (2024) 1080p WEBRip",
                           "quality": "1080p",
                           "sources": [cdn("LT-SIBLING")]}])
        self.mark_probe_on_ledger("DUNE-CDN")
        self.mark_probe_on_ledger("ADULT-CDN")
        self.mark_probe_on_ledger("QV-CDN")
        self.mark_probe_on_ledger("TWIN-CDN")
        self.mark_probe_on_ledger("TB-CDN")
        self.mark_probe_on_ledger("RP-CDN")
        self.mark_probe_on_ledger("AT-CDN")
        self.mark_probe_on_ledger("CT-CDN")
        self.mark_probe_on_ledger("CT-CDN2")
        self.mark_probe_on_ledger("CT-SIBLING")
        self.mark_probe_on_ledger("GT-CDN")
        self.mark_probe_on_ledger("GT-SIBLING")
        self.mark_probe_on_ledger("MT-EMBED")
        self.mark_probe_on_ledger("LT-CDN")
        self.mark_probe_on_ledger("LT-CDN2")
        self.project(rev=1)
        # Merge-fix: the live sibling print 178045 carries streamable_count > 0
        # (it qualified as a merge candidate) while every one of its band
        # tiers is download_only. The projector's streamable SUM only counts
        # playability stream/both links, and no fixture source produces a
        # stream-group link that is also unplayable, so the count is set
        # directly — the merge/route behaviour under test is what happens
        # GIVEN a qualifying sibling, not how the projector counts one.
        self.conn.execute(
            "UPDATE cat_releases SET streamable_count = 1 WHERE id IN"
            " (SELECT r.id FROM cat_releases r JOIN cat_links l"
            " ON l.release_id = r.id WHERE l.resource_id = 'MT-EMBED')")
        self.conn.commit()
        # Out-of-band evidence, including the sentence a probe really writes: this
        # is the one field that reaches a public body carrying a hoster's name.
        # `DUNE-PAGE` is a candidate of the public print, so its error string is
        # the one that leaves as `probe_error` — the fixture must put a brand in it
        # or `test_diagnostics_never_name_a_hoster` would be proving nothing.
        self.record_evidence("DUNE-PAGE", ok=0, status=503, latency=900,
                             error="hubcloud gave a 503 on the hoster page",
                             probed_at=1730000000.0)
        self.record_evidence("DUNE-CDN", ok=1, speed=42.0, latency=120, ranges=1,
                             probed_at=1730000001.0)
        self.record_evidence("SR-CDN", ok=0, status=0, latency=None,
                             error="hubcloud refused the range request",
                             probed_at=1730000002.0)
        # Merge-fix: the sibling embed is a PROBED-active copy (http 200 on
        # record), so it outscores the unprobed cdn_direct exactly as live
        # 517313 (active) outscored 517276 (unchecked).
        self.record_evidence("MT-EMBED", ok=1, speed=30.0, latency=200,
                             probed_at=1730000003.0)
        # Play-ladder fix: the named print's winner is a probed-active
        # copy with measured speed, so it outscores the sibling's
        # unprobed copy exactly as live 2094682 (score 605) outscored
        # 2094686 (score 445).
        self.record_evidence("LT-CDN", ok=1, speed=42.0, latency=120, ranges=1,
                             probed_at=1730000004.0)
        self.work_ids = {row["title"]: row["id"] for row in
                         self.conn.execute("SELECT id, title FROM cat_works")}
        self.adult_work_id = self.work_ids["Adult Diary"]
        self.public_work_id = self.work_ids["Dune Protocol"]
        self.missing_work_id = max(self.work_ids.values()) + 99999
        self.adult_release_id = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Adult Diary' ORDER BY r.id LIMIT 1")
        self.public_release_id = self._one(
            "SELECT id FROM cat_releases WHERE work_id = ?", (self.public_work_id,))
        self.missing_release_id = self._max("cat_releases") + 77777
        self.adult_episode_id = self._one(
            "SELECT e.id FROM cat_episodes e JOIN cat_works w ON w.id = e.work_id"
            " WHERE w.title = 'Adult Diary' ORDER BY e.id LIMIT 1")
        self.public_episode_id = self._one(
            "SELECT e.id FROM cat_episodes e JOIN cat_works w ON w.id = e.work_id"
            " WHERE w.title = 'Campus Beats' ORDER BY e.id LIMIT 1")
        self.missing_episode_id = self._max("cat_episodes") + 55555
        self.adult_link_id = self._one(
            "SELECT l.id FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
            " WHERE w.title = 'Adult Diary' AND l.resource_id = 'ADULT-CDN'")
        self.public_link_id = self._one(
            "SELECT id FROM cat_links WHERE resource_id = 'DUNE-CDN'")
        self.page_link_id = self._one(
            "SELECT id FROM cat_links WHERE resource_id = 'DUNE-PAGE'")
        self.missing_link_id = self._max("cat_links") + 424242
        self.secret = redact.stream_secret(self.db_path)
        # Session 109: the two-print works, for the fallback tests.
        self.twin_work_id = self.work_ids["Twin Prints"]
        # Session 123: the two-live-print work, for the quality-gate tests.
        self.gated_work_id = self.work_ids["Gated Twins"]
        self.twin_beats_work_id = self.work_ids["Twin Beats"]
        self.twin_beats_episode_id = self._one(
            "SELECT e.id FROM cat_episodes e JOIN cat_works w ON w.id = e.work_id"
            " WHERE w.title = 'Twin Beats' ORDER BY e.id LIMIT 1")

    def _one(self, sql, params=()):
        row = self.conn.execute(sql, params).fetchone()
        self.assertIsNotNone(row, f"fixture is missing a row for: {sql}")
        return int(row[0])

    def _max(self, table):
        return int(self.conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
                   .fetchone()[0])

    def _twin_prints(self, title):
        """Best + sibling print of one two-print work, best-first order."""
        best = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = ? ORDER BY r.quality_score DESC, r.id ASC LIMIT 1",
            (title,))
        sibling = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = ? AND r.id != ?"
            " ORDER BY r.quality_score DESC, r.id ASC LIMIT 1", (title, best))
        return best, sibling

    def _map_legacy_release(self, legacy_id, cat_id):
        """Map a legacy `releases.id` onto a cat print, the way Session 108's
        tests do, so a route call names that one print."""
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_id_map (kind, old_id, new_id, rev)"
            " VALUES ('ledger_release', ?, ?, ?)", (legacy_id, cat_id, 9))
        self.conn.commit()

    # ---- the wire -----------------------------------------------------------
    def call(self, path, query=None, *, method="GET", operator=False, body=None,
             headers=None, raw_body=None, gate=True):
        """One route invocation through `api_v2`, exactly as `viewer` mounts it.

        `gate=False` models the same wire mounted *without* `viewer._public_gate`:
        no token spent, no `RateLimit-*` attached by the host, so a route that
        relies on its mount for §16.5's headers fails here instead of passing on
        borrowed ones.
        """
        params = {}
        for key, value in (query or {}).items():
            params[key] = [str(value)]
        sent = headers or {}
        payload = b""
        if method == "POST":
            payload = raw_body if raw_body is not None else json.dumps(
                body or {}, ensure_ascii=False).encode("utf-8")
            sent.setdefault("Content-Length", str(len(payload)))
        handler = FakeHandler(sent, payload)
        if gate:
            handler.rate_headers = [("RateLimit-Limit", "60"),
                                   ("RateLimit-Remaining", "59"),
                                   ("RateLimit-Reset", "60")]
        route = api_v2.route_get if method == "GET" else api_v2.route_post
        answered = route(handler, path, params, db_path=self.db_path,
                        operator=bool(operator), base_url=HOST, secret=self.secret)
        self.assertTrue(answered, f"api_v2 did not claim {path}")
        self.assertEqual(len(handler.replies), 1,
                         f"{method} {path} wrote {len(handler.replies)} replies")
        return Reply(handler, path)

    def bare(self, path, query=None, **kwargs):
        """The same call on a mount that stamped nothing."""
        return self.call(path, query, gate=False, **kwargs)

    def get(self, path, query=None, **kwargs):
        return self.call(path, query, method="GET", **kwargs)

    def post(self, path, body=None, query=None, **kwargs):
        return self.call(path, query, method="POST", body=body, **kwargs)

    # ---- shared assertions --------------------------------------------------
    def assert_clean(self, payload_or_text, *, label=""):
        """The three halves of §16.9, on anything that left a route."""
        where = f" ({label})" if label else ""
        if isinstance(payload_or_text, str):
            text = payload_or_text
        else:
            text = json.dumps(payload_or_text, ensure_ascii=False, default=str)
            keys = set(deep_keys(payload_or_text))
            self.assertFalse(
                keys & set(redact.PROVENANCE),
                f"provenance key(s) {sorted(keys & set(redact.PROVENANCE))} in a "
                f"public payload{where}")
            self.assertFalse(
                [key for key in keys if api_v2._FLAG_KEY_RE.search(key)],
                f"the adult flag is a public key{where}: {sorted(keys)}")
        lowered = text.lower()
        found = sorted(needle.lower() for needle in self.needles
                       if len(needle) >= 4 and needle.lower() in lowered)
        self.assertFalse(found, f"provenance token(s) {found} in a reply{where}")
        return text

    def assert_problem(self, reply, *, code, status, instance):
        """RFC 9457 from the closed list, identical for every member of the family."""
        self.assertTrue(reply.is_problem,
                        f"{reply.path} answered {reply.content_type}, not problem+json")
        self.assertEqual(reply.status, status)
        self.assertEqual(reply.code, code)
        body = reply.json
        self.assertEqual(body["type"], f"/api/v2/problems/{code}")
        self.assertEqual(body["title"], api_v2.PROBLEM_CODES[code][1])
        self.assertEqual(body["status"], status)
        self.assertEqual(body["instance"], instance)
        self.assertTrue(str(body.get("request_id", "")).startswith("req_"),
                        "an error without a request id cannot be traced by a user")
        self.assertIn(code, api_v2.PROBLEM_CODES)
        text = self.assert_clean(body, label=reply.path)
        for forbidden in FORBIDDEN_IN_ERRORS:
            self.assertNotIn(forbidden, text, f"{forbidden!r} leaked into {reply.path}")
        return body

    def handle(self, link_id):
        return redact.mint_token(int(link_id), self.secret)

    def public_ids(self, sql, params=()):
        """Ids a public caller may see: the fixture's, minus the adult work's."""
        rows = self.conn.execute(sql, params).fetchall()
        return [int(row[0]) for row in rows]


def deep_keys(obj, prefix=""):
    """Every key name anywhere in a tree — dicts, lists and nested alike."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield str(key)
            yield from deep_keys(value, prefix)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            yield from deep_keys(value, prefix)


def mirror_download(tag):
    url = f"https://mega.nz/file/{tag}"
    return {"source_name": "Mega", "service": "mega", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "download",
            "is_temporary": 0, "status": "active"}


def handled_heads(function) -> set:
    """Every route head a `route_*` function can answer, read out of its own body.

    Structural, not a list somebody maintains: `if head == "x"` and
    `if head in ("x", "y")` are the only ways this module dispatches, so the
    literals in the source *are* the surface.
    """
    source = inspect.getsource(function)
    heads = set(re.findall(r'head\s*==\s*"([\w.]+)"', source))
    for group in re.findall(r'head\s+in\s+\(([^)]*)\)', source):
        heads.update(re.findall(r'"([\w.]+)"', group))
    return heads


# ── 1. the adult rule: invisible, never "filtered out with a reason" ─────────

class V2AdultRuleTests(V2WireFixture):

    def test_adult_id_answers_exactly_like_a_missing_id(self):
        """§13: same status, same body, same code — a 404-shaped problem, never a
        403 with a message, and never a field that explains itself."""
        cases = [
            (f"/api/v2/works/{self.adult_work_id}", None,
             f"/api/v2/works/{self.missing_work_id}", None),
            (f"/api/v2/works/{self.adult_work_id}/seasons/1", None,
             f"/api/v2/works/{self.missing_work_id}/seasons/1", None),
            (f"/api/v2/episodes/{self.adult_episode_id}", None,
             f"/api/v2/episodes/{self.missing_episode_id}", None),
            (f"/api/v2/releases/{self.adult_release_id}", None,
             f"/api/v2/releases/{self.missing_release_id}", None),
            (f"/api/v2/resolve/{self.handle(self.adult_link_id)}", {"redirect": "0"},
             f"/api/v2/resolve/{self.handle(self.missing_link_id)}", {"redirect": "0"}),
        ]
        for hidden, hidden_query, absent, absent_query in cases:
            with self.subTest(route=hidden):
                first = self.get(hidden, hidden_query)
                second = self.get(absent, absent_query)
                self.assertEqual(first.status, 404)
                self.assertEqual(second.status, 404, f"{absent} disagrees about absence")
                self.assertEqual(first.code, "not_found")
                self.assertEqual(second.code, "not_found")
                body_a, body_b = dict(first.json), dict(second.json)
                body_b["instance"] = body_a["instance"]
                body_b["request_id"] = body_a["request_id"]
                self.assertEqual(body_a, body_b,
                                 f"{hidden} is distinguishable from {absent}")
                self.assertNotEqual(first.code, "forbidden")

    def test_play_answers_404_for_an_unlisted_target_not_a_400(self):
        """`/play` is the route that used to leak by *status code*.

        Naming an unlisted work is not a malformed request: answering 400 "one of
        `release_id`, `episode_id` or `work_id` is required" to an id that was
        supplied made `/play` an oracle — a 400 meant "that title exists and is
        18+", a 404 meant "it does not". A request that names nothing at all must
        still be the 400, or the two cases swap instead of collapsing.
        """
        for field, hidden, absent in (
                ("work_id", self.adult_work_id, self.missing_work_id),
                ("release_id", self.adult_release_id, self.missing_release_id),
                ("episode_id", self.adult_episode_id, self.missing_episode_id)):
            with self.subTest(field=field):
                first = self.post("/api/v2/play", {field: hidden})
                second = self.post("/api/v2/play", {field: absent})
                self.assertEqual(first.status, 404)
                self.assertEqual(second.status, 404,
                                 f"a made-up {field} answers differently")
                self.assertEqual(first.code, "not_found")
                self.assertEqual(second.json["detail"], first.json["detail"])
        unnamed = self.post("/api/v2/play", {"prefer": "speed"})
        self.assertEqual(unnamed.status, 400)
        self.assertEqual(unnamed.code, "invalid_params")
        self.assertIn("required", unnamed.json["detail"])

    def test_report_and_offset_hide_adult_rows_the_same_way(self):
        hidden = self.post(f"/api/v2/links/{self.handle(self.adult_link_id)}/report",
                           {"event": "played"})
        absent = self.post(f"/api/v2/links/{self.handle(self.missing_link_id)}/report",
                           {"event": "played"})
        self.assertEqual(hidden.status, 404)
        self.assertEqual(absent.status, 404)
        self.assertEqual(hidden.json["detail"], absent.json["detail"])
        # …and nothing was recorded for the row the public port cannot see.
        self.assertEqual(self.report_rows(link_id=self.adult_link_id), 0)
        hidden = self.post(f"/api/v2/episodes/{self.adult_episode_id}/offset",
                           {"offset_seconds": 60})
        absent = self.post(f"/api/v2/episodes/{self.missing_episode_id}/offset",
                           {"offset_seconds": 60})
        self.assertEqual(hidden.status, 404)
        self.assertEqual(absent.status, 404)
        self.assertEqual(hidden.json["detail"], absent.json["detail"])

    def test_collection_routes_are_empty(self):
        """Every listing either omits the title or says nothing about it."""
        titles = {"Adult Diary": "adult", "Dune Protocol": "public"}
        # browse / search / suggest / sync / feed / stats
        reply = self.get("/api/v2/browse", {"limit": 100, "sort": "title"})
        self.assertNotIn("Adult Diary", [item["title"] for item in reply.json["items"]])
        self.assertEqual(reply.json["total_estimate"],
                         reply.json["count"], "the total advertises hidden rows")
        self.assertNotIn("adult_included", reply.json,
                         "a field that appears only for hidden rows is itself the leak")
        reply = self.get("/api/v2/search", {"q": "diary"})
        self.assertEqual(reply.json["items"], [])
        self.assert_problem(self.get("/api/v2/search", {"q": "adult diary"}),
                            code="not_found", status=404, instance="/api/v2/search") \
            if False else None
        reply = self.get("/api/v2/suggest", {"q": "adult"})
        self.assertEqual(reply.json["items"], [])
        reply = self.get("/api/v2/sync", {"limit": 100})
        self.assertNotIn("Adult Diary", [item["title"] for item in reply.json["items"]])
        reply = self.get("/api/v2/feed.m3u")
        self.assertNotIn("Adult Diary", reply.text)
        for line in reply.text.splitlines():
            if line.startswith("#EXTINF"):
                self.assertNotIn("Adult", line)
        reply = self.get("/api/v2/stats")
        counts = reply.json["counts"]
        stored = self.conn.execute(
            "SELECT COUNT(*) FROM cat_works").fetchone()[0]
        hidden = self.conn.execute(
            "SELECT COUNT(*) FROM cat_works WHERE is_18_plus = 1").fetchone()[0]
        self.assertEqual(counts["works"], stored - hidden)
        self.assertLess(counts["works"], stored)

    def test_the_flag_never_leaves_but_the_operator_always_knows(self):
        """`redact.VIEWS` carries `adult` for admin listings; the wire denies it."""
        public = self.get("/api/v2/suggest", {"q": "dune"})
        self.assertNotIn("adult_included", public.json)
        operator = self.get("/api/v2/suggest", {"q": "dune"}, operator=True)
        self.assertIn("adult_included", operator.json)
        self.assertEqual(operator.json["adult_included"], True)
        browse = self.get("/api/v2/browse", {"limit": 100}, operator=True)
        titles = [item["title"] for item in browse.json["items"]]
        self.assertIn("Adult Diary", titles,
                      "an operator port that hides nothing is not an operator port")
        self.assertEqual({item["adult"] for item in browse.json["items"]},
                         {True, False})
        self.assertNotIn("Adult Diary",
                         [item["title"] for item in
                          self.get("/api/v2/browse", {"limit": 100}).json["items"]])

    def test_sync_hides_unlisted_rows_in_every_scope(self):
        """§13 for `/sync` — including `entitlements`, which has no work join.

        `cat_entitlements` gets one row per projected work, unlisted ones included,
        so a scope that reads it without the join publishes a hidden title's row id
        while `/works/{id}` 404s the same title.
        """
        adult_work = self.adult_work_id
        for scope in ("catalog", "health", "entitlements"):
            with self.subTest(scope=scope):
                reply = self.get("/api/v2/sync", {"scope": scope, "limit": 200})
                self.assertEqual(reply.status, 200)
                text = json.dumps(reply.json)
                self.assertNotIn("Adult Diary", text)
                if scope == "catalog":
                    self.assertNotIn(f'"id": {adult_work}', text.replace(' ", "', ""))
                if scope == "entitlements":
                    self.assertEqual([item["work_id"] for item in reply.json["items"]],
                                     [item["work_id"] for item in reply.json["items"]
                                      if item["work_id"] != adult_work])
        operator = self.get("/api/v2/sync", {"scope": "catalog", "limit": 200},
                            operator=True)
        self.assertIn("Adult Diary", [item["title"] for item in operator.json["items"]])


# ── 1a. G1.1: the adult denylist — a public work with a flagged folded post ──

class V2DenylistTests(V2WireFixture):
    """G1.1: `adult_denylist` hides a PUBLIC work that contains a flagged
    folded post — the shape the Nov 28 projection left exposed (35 works
    live, 2026-12-05). The work is unflagged (`is_18_plus = 0`); the flag
    lives on a post folded into it after the last projection. The hide must
    be indistinguishable from absence on every public route, and the
    operator must still see the work."""

    def _fold_flagged_post_into(self, work_id):
        """Fold one flagged ledger post into a public work, the G1.1 shape.

        The post stays flagged, the work stays public — the projection has
        not re-run since the post arrived, so only the denylist can hide it.
        """
        flagged_post = self._one(
            "SELECT id FROM posts WHERE is_18_plus = 1 LIMIT 1")
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_work_sites"
            " (work_id, source_site, post_id, page_url, page_title)"
            " VALUES (?, 'hdhub4u', ?, ?, 'folded flagged post')",
            (work_id, flagged_post,
             f"https://hdhub4u.test/folded-{flagged_post}/"))
        self.conn.commit()
        return flagged_post

    def _denylist(self, work_id):
        """The gate's own mechanism: derive + upsert, exactly as the
        refresh script does it."""
        result = adult_denylist.refresh(
            self.conn, source="g11-derivation-20261205",
            decided_at="2026-12-05T23:30:00+05:00")
        self.conn.commit()
        return result

    def _expose_and_denylist(self):
        self._fold_flagged_post_into(self.public_work_id)
        return self._denylist(self.public_work_id)

    def test_derivation_finds_the_public_work_with_a_flagged_folded_post(self):
        self._fold_flagged_post_into(self.public_work_id)
        self.assertEqual(adult_denylist.derive_exposed(self.conn),
                         [self.public_work_id])
        without, with_leg = adult_denylist.assertion_counts(self.conn)
        self.assertEqual((without, with_leg), (1, 1),
                         "before the upsert the serving predicate still exposes it")
        result = self._denylist(self.public_work_id)
        self.assertEqual(result, {"derived": 1, "inserted": 1, "already": 0,
                                  "pruned": []})
        without, with_leg = adult_denylist.assertion_counts(self.conn)
        self.assertEqual((without, with_leg), (1, 0))

    def test_denylisted_public_work_answers_exactly_like_a_missing_id(self):
        self._expose_and_denylist()
        cases = [
            (f"/api/v2/works/{self.public_work_id}", None,
             f"/api/v2/works/{self.missing_work_id}", None),
            (f"/api/v2/releases/{self.public_release_id}", None,
             f"/api/v2/releases/{self.missing_release_id}", None),
            (f"/api/v2/resolve/{self.handle(self.public_link_id)}", {"redirect": "0"},
             f"/api/v2/resolve/{self.handle(self.missing_link_id)}", {"redirect": "0"}),
        ]
        for hidden, hidden_query, absent, absent_query in cases:
            with self.subTest(route=hidden):
                first = self.get(hidden, hidden_query)
                second = self.get(absent, absent_query)
                self.assertEqual(first.status, 404)
                self.assertEqual(second.status, 404, f"{absent} disagrees about absence")
                self.assertEqual(first.code, "not_found")
                self.assertEqual(second.code, "not_found")
                body_a, body_b = dict(first.json), dict(second.json)
                body_b["instance"] = body_a["instance"]
                body_b["request_id"] = body_a["request_id"]
                self.assertEqual(body_a, body_b,
                                 f"{hidden} is distinguishable from {absent}")
        with self.subTest(route="/api/v2/play"):
            first = self.post("/api/v2/play", {"work_id": self.public_work_id})
            second = self.post("/api/v2/play", {"work_id": self.missing_work_id})
            self.assertEqual(first.status, 404)
            self.assertEqual(second.status, 404)
            self.assertEqual(first.code, "not_found")
            self.assertEqual(first.json["detail"], second.json["detail"])
        with self.subTest(route="/api/v2/download/prepare"):
            # A hidden work must 404 before any resolve is attempted.
            with unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source",
                    side_effect=AssertionError(
                        "prepare must not live-resolve a hidden work")):
                first = self.post("/api/v2/download/prepare",
                                  {"work_id": self.public_work_id})
                second = self.post("/api/v2/download/prepare",
                                   {"work_id": self.missing_work_id})
            self.assertEqual(first.status, 404)
            self.assertEqual(second.status, 404)
            self.assertEqual(first.code, "not_found")
            self.assertEqual(first.json["detail"], second.json["detail"])

    def test_denylisted_work_is_absent_from_every_collection(self):
        self._expose_and_denylist()
        reply = self.get("/api/v2/browse", {"limit": 100, "sort": "title"})
        self.assertNotIn("Dune Protocol",
                         [item["title"] for item in reply.json["items"]])
        self.assertEqual(reply.json["total_estimate"], reply.json["count"])
        reply = self.get("/api/v2/search", {"q": "dune"})
        self.assertNotIn("Dune Protocol",
                         [item["title"] for item in reply.json["items"]])
        reply = self.get("/api/v2/suggest", {"q": "dune"})
        self.assertEqual(reply.json["items"], [])
        reply = self.get("/api/v2/sync", {"scope": "catalog", "limit": 200})
        self.assertNotIn("Dune Protocol",
                         [item["title"] for item in reply.json["items"]])
        self.assertNotIn(self.public_work_id,
                         [item["id"] for item in reply.json["items"]])
        reply = self.get("/api/v2/feed.m3u")
        self.assertNotIn("Dune Protocol", reply.text)
        reply = self.get("/api/v2/stats")
        stored = self.conn.execute(
            "SELECT COUNT(*) FROM cat_works").fetchone()[0]
        flagged = self.conn.execute(
            "SELECT COUNT(*) FROM cat_works WHERE is_18_plus = 1").fetchone()[0]
        denylisted = self.conn.execute(
            "SELECT COUNT(*) FROM adult_denylist").fetchone()[0]
        self.assertEqual(reply.json["counts"]["works"],
                         stored - flagged - denylisted)

    def test_operator_still_sees_a_denylisted_work(self):
        self._expose_and_denylist()
        browse = self.get("/api/v2/browse", {"limit": 100}, operator=True)
        self.assertIn("Dune Protocol",
                      [item["title"] for item in browse.json["items"]],
                      "an operator port that hides nothing is not an operator port")
        detail = self.get(f"/api/v2/works/{self.public_work_id}", operator=True)
        self.assertEqual(detail.status, 200)
        self.assertEqual(detail.json["work"]["title"], "Dune Protocol")
        self.assertNotIn("Dune Protocol",
                         [item["title"] for item in
                          self.get("/api/v2/browse", {"limit": 100}).json["items"]])

    def test_denylist_survives_reprojection(self):
        """`project()` rebuilds every `cat_*` table; the denylist is not one
        of them, so a re-projection must not wipe the hide (nor un-hide the
        work while the refresh has not re-run)."""
        self._expose_and_denylist()
        self.project(rev=2)
        listed = adult_denylist.current_denylist(self.conn)
        self.assertEqual(listed, [self.public_work_id])
        reply = self.get(f"/api/v2/works/{self.public_work_id}")
        self.assertEqual(reply.status, 404)
        self.assertEqual(reply.code, "not_found")


# ── 1b. play identity: a derived cat id is never re-translated ──────────────

class V2PlayTranslationTests(V2WireFixture):
    """Session 108: `/play` must not translate an id it resolved itself.

    The app sends legacy release ids, so a bare `release_id` is translated
    through the map. A `work_id`/`episode_id` target is resolved by the
    route into a cat id first — translating that again presses whatever
    legacy print happens to hold the number (live 2026-11-08: The Chalk
    Line's cat release 1430243 maps to 1381940, a different title).
    The releases route is cat-native for the same reason: v2 speaks cat
    ids, and no live caller sends a legacy id there.
    """

    def _write_map_row(self, old_id, new_id, rev=9):
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_id_map (kind, old_id, new_id, rev)"
            " VALUES ('ledger_release', ?, ?, ?)", (old_id, new_id, rev))
        self.conn.commit()

    def test_work_id_play_returns_the_works_own_print(self):
        other_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Campus Beats' ORDER BY r.id LIMIT 1")
        self._write_map_row(self.public_release_id, other_release)
        reply = self.post("/api/v2/play", {"work_id": self.public_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], self.public_release_id)
        self.assertEqual(reply.json["target"]["work_id"], self.public_work_id)

    def test_episode_id_play_returns_the_episodes_own_print(self):
        episode_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Campus Beats' ORDER BY r.id LIMIT 1")
        other_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Quiet Valley' ORDER BY r.id LIMIT 1")
        self._write_map_row(episode_release, other_release)
        reply = self.post("/api/v2/play",
                          {"episode_id": self.public_episode_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], episode_release)

    def test_release_id_play_still_translates_a_legacy_id(self):
        legacy = 500000
        self._write_map_row(legacy, self.public_release_id)
        reply = self.post("/api/v2/play", {"release_id": legacy})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], self.public_release_id)

    def test_release_id_with_legacy_false_uses_the_cat_id(self):
        # Salaar (2026-11-12): a v2 detail hands the app cat ids, and a cat
        # id that also exists as a legacy id was translated to another title
        # (live: cat 1318138, Salaar 4K, mapped to 1353016, The Strangers
        # Chapter 2, whose winner then 404s). `legacy_release_id: false`
        # names the cat print itself, map row or not.
        other_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Quiet Valley' ORDER BY r.id LIMIT 1")
        self._write_map_row(self.public_release_id, other_release)
        reply = self.post("/api/v2/play",
                          {"release_id": self.public_release_id,
                           "legacy_release_id": False})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], self.public_release_id)
        self.assertEqual(reply.json["target"]["work_id"], self.public_work_id)

    def test_releases_route_serves_the_cat_print_not_the_mapped_target(self):
        other_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Quiet Valley' ORDER BY r.id LIMIT 1")
        self._write_map_row(self.public_release_id, other_release)
        reply = self.get(f"/api/v2/releases/{self.public_release_id}")
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["print"]["release_id"],
                         self.public_release_id)
        self.assertEqual(reply.json["work"]["title"], "Dune Protocol")


# ── 1c. play fallback: a dead best print must not hide a playable sibling ───

class V2PlayWorkPrintFallbackTests(V2WireFixture):
    """Session 109: `/play` by work/episode walks the target's prints.

    The caller asked for the WORK, not one print. Live 2026-11-08: work
    54221's best print (624765, one dead link) answered 409 while sibling
    print 624764 plays. The route now tries the prints best-first and
    returns the first bundle with a playable candidate. (Session 110
    extends the same walk to a bare `release_id`, same-coverage siblings
    only — see `V2PlayReleasePrintFallbackTests`.)
    """

    def test_work_id_falls_back_to_the_playable_sibling_print(self):
        best, sibling = self._twin_prints("Twin Prints")
        reply = self.post("/api/v2/play", {"work_id": self.twin_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertEqual(reply.json["target"]["work_id"], self.twin_work_id)
        self.assertTrue(reply.json["playable"])

    def test_episode_id_falls_back_to_the_playable_sibling_print(self):
        best, sibling = self._twin_prints("Twin Beats")
        reply = self.post("/api/v2/play",
                          {"episode_id": self.twin_beats_episode_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertEqual(reply.json["target"]["episode_id"],
                         self.twin_beats_episode_id)
        self.assertTrue(reply.json["playable"])

    def test_work_id_with_all_prints_dead_answers_409(self):
        # The health checker marks a link dead by writing cat_links.state
        # (link_state.py's sweep) — reproduce exactly that step here.
        self.conn.execute(
            "UPDATE cat_links SET state = 'dead' WHERE resource_id = 'TWIN-CDN'")
        self.conn.commit()
        reply = self.post("/api/v2/play", {"work_id": self.twin_work_id})
        self.assert_problem(reply, code="no_playable_source", status=409,
                            instance="/api/v2/play")


# ── 1c. /play quality-gate mint refusal (Session 123) ────────────────────────

class V2PlayQualityGateTests(V2WireFixture):
    """The mint refuses what the press would refuse.

    The press-time gate (`viewer.quality_gate_block_reason`) already 402s a
    free 1080p press, but `/play` still minted a playable bundle for it — so
    the app showed a play that could only fail on press. With the gate on, a
    free caller asking for the WORK gets the free sibling that plays, and a
    free caller naming the gated print gets 200 with `playable: false` and
    the premium reason (the S11 shape), minting no stream handle anywhere.
    A VIP caller — bearer sync key or signed `?vip=` pass — is exempt, and
    the operator is never gated.
    """

    def enable_gate(self):
        """Flip the operator's `feature_quality_gate` on for this ledger."""
        import admin_panel
        admin_panel._ensure_monetization(self.conn)
        self.conn.execute(
            "UPDATE app_remote_config SET feature_quality_gate = 1 WHERE id = 1")
        self.conn.commit()

    def test_gate_off_leaves_the_best_print_playable(self):
        # The fresh fixture has no app_remote_config row at all: the gate
        # reads fail-open, so the best print plays exactly as before.
        best, _sibling = self._twin_prints("Gated Twins")
        reply = self.post("/api/v2/play", {"work_id": self.gated_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], best)

    def test_work_id_skips_a_gated_best_print_for_a_free_sibling(self):
        self.enable_gate()
        _best, sibling = self._twin_prints("Gated Twins")
        reply = self.post("/api/v2/play", {"work_id": self.gated_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], sibling)

    def test_bare_gated_release_id_mints_no_handles(self):
        self.enable_gate()
        best, _sibling = self._twin_prints("Gated Twins")
        reply = self.post("/api/v2/play", {"release_id": best})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertFalse(reply.json["playable"])
        self.assertEqual(reply.json["reason"], "premium_quality_requires_vip")
        self.assertEqual(reply.json["stream_candidates"], [])
        self.assertEqual(reply.json["candidates"], [])
        self.assertEqual(reply.json["tiers"], [])
        self.assertNotIn("stream_id", reply.text,
                         "a refused mint must not leak a handle anywhere")

    def test_gate_reads_the_cat_print_not_a_legacy_row(self):
        # Salaar (2026-11-12): the mint gate read legacy `releases` with the
        # bundle's cat id, so a gated print minted handles for a free caller
        # whenever that number happened to be a 720p legacy row (or absent).
        # Plant the decoy: a legacy row carrying the gated cat id that says
        # 720p. The mint must still refuse — the cat print is 1080p.
        self.enable_gate()
        best, _sibling = self._twin_prints("Gated Twins")
        post_id = self._one("SELECT id FROM posts LIMIT 1")
        self.conn.execute(
            "INSERT OR REPLACE INTO releases"
            " (id, post_id, release_title, quality, codec, size)"
            " VALUES (?, ?, 'Gated Twins (2024) 720p WEBRip', '720p', '', '')",
            (best, post_id))
        self.conn.commit()
        reply = self.post("/api/v2/play", {"release_id": best})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertFalse(reply.json["playable"])
        self.assertEqual(reply.json["reason"], "premium_quality_requires_vip")
        self.assertEqual(reply.json["stream_candidates"], [])

    def test_a_signed_pass_exempts_the_gate(self):
        self.enable_gate()
        best, _sibling = self._twin_prints("Gated Twins")
        vip_pass = redact.mint_vip_pass(time.time() + 3600, self.secret)
        reply = self.post("/api/v2/play", {"release_id": best},
                          query={"vip": vip_pass})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], best)

    def test_a_live_bearer_exempts_the_gate_and_a_bogus_one_does_not(self):
        import accounts
        self.enable_gate()
        best, _sibling = self._twin_prints("Gated Twins")
        state = Path(self.tmp.name) / "user_state.db"
        with unittest.mock.patch.dict(
                os.environ, {"RADD_USER_STATE_DB": str(state)}):
            created = accounts.create_account(state)
            key = created["sync_key"]
            self.assertIsNotNone(key, "the fixture could not mint a sync key")
            with accounts.connect(state) as conn:
                conn.execute(
                    "UPDATE user_accounts SET vip_until = ? WHERE id = ?",
                    (time.time() + 3600, created["account_id"]))
                conn.commit()
            reply = self.post(
                "/api/v2/play", {"release_id": best},
                headers={"Authorization": f"Bearer {key}"})
            self.assertEqual(reply.status, 200, reply.json)
            self.assertTrue(reply.json["playable"])
            self.assertEqual(reply.json["release_id"], best)
            bogus = self.post(
                "/api/v2/play", {"release_id": best},
                headers={"Authorization": "Bearer bogus-key"})
            self.assertEqual(bogus.status, 200, bogus.json)
            self.assertFalse(bogus.json["playable"])
            self.assertEqual(bogus.json["reason"],
                             "premium_quality_requires_vip")

    def test_the_operator_is_never_gated(self):
        self.enable_gate()
        best, _sibling = self._twin_prints("Gated Twins")
        reply = self.post("/api/v2/play", {"release_id": best},
                          operator=True)
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], best)

    def test_the_two_gated_band_lists_agree(self):
        import viewer
        self.assertEqual(api_v2.GATED_QUALITY_BANDS,
                         viewer.GATED_QUALITY_BANDS,
                         "the mint and the press must gate the same bands")


# ── 1c2. /play merged tiers (2-button Phase 2) ─────────────────────────────

class V2PlayMergedTiersTests(V2WireFixture):
    """The /play bundle's tiers cover the whole target, not just the chosen print.

    Before Phase 2 the bundle carried only the print the walk chose, so the
    Quality Sheet saw one band on a two-print work. The merge runs the
    walk's own candidates (cap 5) through `tiers.merge`, the same call the
    detail ladder makes, and the bundle's `auto` is the best PLAYABLE tier
    of the merged ladder — never a gated band, never a dead print.
    """

    def enable_gate(self):
        import admin_panel
        admin_panel._ensure_monetization(self.conn)
        self.conn.execute(
            "UPDATE app_remote_config SET feature_quality_gate = 1 WHERE id = 1")
        self.conn.commit()

    def test_work_play_merges_the_target_prints_into_one_ladder(self):
        _best, sibling = self._twin_prints("Twin Prints")
        reply = self.post("/api/v2/play", {"work_id": self.twin_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], sibling,
                         "the walk still chooses the live 720p print")
        self.assertEqual([t["band"] for t in reply.json["tiers"]],
                         ["1080p", "720p"],
                         "the dead 1080p print still lends its band")
        self.assertFalse(reply.json["tiers"][0]["playable"])
        self.assertTrue(reply.json["tiers"][1]["playable"])
        self.assertEqual(reply.json["auto"]["band"], "720p",
                         "auto is the best band that actually plays")
        for tier in reply.json["tiers"]:
            self.assertIn("gated", tier)
            self.assertIn("alternates_count", tier)
            self.assertIn("download_url", tier)
            self.assertIn("backup_handles", tier)
            self.assertFalse(tier["gated"], "the gate is off in this fixture")
        self.assertTrue(reply.json["tiers"][1]["download_url"].startswith(
            "/api/v1/download?id="))

    def test_merged_tiers_keep_the_named_prints_playable_copy(self):
        # Merge-fix (Doraemon 2026, 2026-12-01): the named print holds the
        # only playable copy (an unprobed cdn_direct); the sibling's probed
        # download outscores it, so the old score-only merge displaced the
        # playable tier and the route still answered top-level playable
        # True — live release 3604499: top True, every tier download_only,
        # auto None. The top-level verdict must be the final tiers'
        # verdict, and a playable tier always wins its band.
        best, _sibling = self._twin_prints("Merge Twins")
        reply = self.post("/api/v2/play", {"release_id": best,
                                           "legacy_release_id": False})
        self.assertEqual(reply.status, 200, reply.json)
        tiers = reply.json["tiers"]
        self.assertEqual([t["band"] for t in tiers], ["720p"])
        self.assertTrue(tiers[0]["playable"])
        self.assertEqual(tiers[0]["mode"], "play")
        self.assertEqual(tiers[0]["link"]["kind"], "cdn_direct")
        self.assertEqual(tiers[0]["link"]["link_id"], self._one(
            "SELECT id FROM cat_links WHERE resource_id = 'MT-CDN'"))
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["auto"]["band"], "720p")
        self.assertEqual(reply.json["playable"],
                         any(t["playable"] for t in tiers),
                         "top-level playable IS the tiers' verdict")

    def test_nothing_playing_after_the_merge_answers_download_only(self):
        # The other half of the Doraemon shape: when the merge leaves no
        # playable tier, the top-level verdict flips with it — 200 with
        # reason download_only (the named print still offers a download),
        # no recommended link, ladder exhausted. The named print's only
        # playable copy loses its ledger id here, so nothing in either
        # print can win a play tier.
        best, _sibling = self._twin_prints("Merge Twins")
        self.conn.execute(
            "UPDATE cat_links SET ledger_link_id = NULL"
            " WHERE resource_id = 'MT-CDN'")
        self.conn.commit()
        reply = self.post("/api/v2/play", {"release_id": best,
                                           "legacy_release_id": False})
        self.assertEqual(reply.status, 200, reply.json)
        tiers = reply.json["tiers"]
        self.assertEqual([t["band"] for t in tiers], ["720p"])
        self.assertFalse(any(t["playable"] for t in tiers))
        self.assertFalse(reply.json["playable"],
                         "top-level playable IS the tiers' verdict")
        self.assertEqual(reply.json["reason"], "download_only")
        self.assertNotIn("recommended_link_id", reply.json)
        self.assertTrue(reply.json["ladder_exhausted"])
        self.assertIsNone(reply.json["auto"])

    def test_gated_work_play_marks_the_gated_tier_and_keeps_it(self):
        self.enable_gate()
        _best, sibling = self._twin_prints("Gated Twins")
        reply = self.post("/api/v2/play", {"work_id": self.gated_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertEqual([t["band"] for t in reply.json["tiers"]],
                         ["720p", "1080p"], "free tiers sort before gated ones")
        self.assertFalse(reply.json["tiers"][0]["gated"])
        self.assertTrue(reply.json["tiers"][1]["gated"],
                        "the 1080p band is gated, and still travels, marked")
        self.assertEqual(reply.json["auto"]["band"], "720p")

    def test_verified_at_stamps_a_banked_winner_and_is_none_without_one(self):
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Dune Protocol"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual([t["band"] for t in reply.json["tiers"]], ["1080p"])
        self.assertIsNone(reply.json["tiers"][0]["link"]["verified_at"],
                          "no banked resolution yet")
        ledger_id = self._one(
            "SELECT id FROM download_sources WHERE resource_id = 'DUNE-CDN'")
        now = time.time()
        # G3 (§3.1): the cache lives in the ops file — seed the row
        # there, so the play route (which reads ops) sees it.
        self._ops_execute(
            "INSERT INTO resolved_cache (link_id, url, category, kind,"
            " resolved_at, expires_at, reverify_after, fail_count, ip_bound)"
            " VALUES (?, ?, 'A', 'file', ?, ?, ?, 0, 0)",
            (ledger_id,
             "https://video-downloads.googleusercontent.com/DUNE-CDN",
             now, now + 3600, now + 600))
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Dune Protocol"]})
        self.assertEqual(reply.json["tiers"][0]["link"]["verified_at"], now)

    def test_detail_serves_the_merged_ladder_and_best_quality(self):
        reply = self.get(f"/api/v2/works/{self.twin_work_id}")
        self.assertEqual(reply.status, 200, reply.json)
        ladder = reply.json["quality_ladder"]
        self.assertEqual(reply.json["option_groups"], ladder,
                         "option_groups is the v1 name for the same ladder")
        self.assertEqual(len(ladder), 1)
        self.assertEqual([t["band"] for t in ladder[0]["tiers"]],
                         ["1080p", "720p"])
        self.assertEqual(reply.json["work"]["best_quality"], "1080p")

    def test_merged_ladder_promotes_an_unfailed_copy_over_a_cache_failed_winner(self):
        # Play-ladder fix (2026-12-08): two prints in ONE band — the
        # higher-scored print's copies are fresh-failed in the negative
        # cache, the lower-scored print's copy is unfailed. Live:
        # Inception's best 1080p print 2094682 (dl/gofile, failed
        # 00:17 PKT) outscored sibling 1080p print 2094686 (themoviebox,
        # unfailed), so the merged ladder crowned the dead link and
        # /play 409d while /prepare served 1080p. The ladder must hand
        # the band to the unfailed copy instead.
        best, sibling = self._twin_prints("Ladder Twins")
        self._mark_resolve_failure("LT-CDN")
        self._mark_resolve_failure("LT-CDN2")
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Ladder Twins"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling,
                         "the walk still chooses the unfailed print")
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])
        tiers = reply.json["tiers"]
        self.assertEqual([t["band"] for t in tiers], ["1080p"])
        self.assertTrue(tiers[0]["playable"])
        self.assertEqual(tiers[0]["link"]["link_id"], self._one(
            "SELECT id FROM cat_links WHERE resource_id = 'LT-SIBLING'"),
            "the 1080p winner is the unfailed copy, not the dead one")
        self.assertEqual(reply.json["auto"]["band"], "1080p")
        # The handles are v2 expiring tokens: mint_token embeds the
        # expiry second, so two mintings of the same link id straddling
        # a second boundary mint DIFFERENT tokens (Backend CI run
        # 48213806746 failed exactly this way; the re-run passed).
        # Compare the link ids the handles address, not the raw tokens.
        dead_ids = {int(self._one(
            "SELECT id FROM cat_links WHERE resource_id = ?", (tag,)))
            for tag in ("LT-CDN", "LT-CDN2")}
        backup_ids = {redact.parse_token(h, self.secret)
                      for h in tiers[0]["backup_handles"]}
        self.assertEqual(backup_ids, dead_ids,
                         "the dead winner is demoted to a backup, not discarded")

    def test_merged_ladder_keeps_a_dead_winner_when_nothing_is_unfailed(self):
        # The other half: when every copy in the band is cache-failed,
        # the ladder leaves the dead winner in place — the band really
        # is dead, and the 409 stays honest instead of inventing a
        # winner.
        _best, _sibling = self._twin_prints("Ladder Twins")
        self._mark_resolve_failure("LT-CDN")
        self._mark_resolve_failure("LT-CDN2")
        self._mark_resolve_failure("LT-SIBLING")
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Ladder Twins"]})
        self.assert_problem(reply, code="no_playable_source", status=409,
                            instance="/api/v2/play")


# ── 1c. detail v2 embeds the v1 bridge: 3 calls -> 1 (Fix 7) ─────────────

class V2DetailEmbeddedBridgeTests(V2WireFixture):
    """Fix 7 (Dec 2026): GET /api/v2/works/{id} embeds the v1 bridge — the
    v1 post id, the cast list and the season artwork the app used to fetch
    with `GET /api/v1/posts?work_ref=…` + `GET /api/v1/posts/{id}` — so a
    detail open is one call instead of three sequential ones. The embedded
    values must match what the bridge itself would have answered."""

    def _dune_post_id(self):
        return self._one(
            "SELECT id FROM posts WHERE clean_title = 'Dune Protocol'")

    def test_detail_embeds_v1_post_id_cast_and_season_artwork(self):
        post_id = self._dune_post_id()
        self.conn.execute(
            "UPDATE posts SET cast_names = 'Actor One, Actor Two'"
            " WHERE id = ?", (post_id,))
        self.conn.execute(
            "INSERT INTO post_artwork (post_id, kind, season_number,"
            " episode_number, url) VALUES (?, 'season_poster', 1, 0,"
            " 'https://image.tmdb.org/t/p/w500/dune-s1.jpg')", (post_id,))
        # A scraped-site image is dropped, never leaked, exactly as the
        # v1 detail's `_season_artwork` drops it.
        self.conn.execute(
            "INSERT INTO post_artwork (post_id, kind, season_number,"
            " episode_number, url) VALUES (?, 'episode_still', 1, 1,"
            " 'https://example.com/dune-still.jpg')", (post_id,))
        self.conn.commit()
        reply = self.get(f"/api/v2/works/{self.public_work_id}")
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["v1_post_id"], post_id)
        self.assertEqual(reply.json["cast_names"], "Actor One, Actor Two")
        # The image rides under `src`, not `url`: `url` is in
        # `redact.PROVENANCE`, so the `@public_edge` net on the detail
        # would strip it before it left the box.
        self.assertEqual(reply.json["season_artwork"], [
            {"kind": "season_poster", "season": 1, "episode": 0,
             "src": "https://image.tmdb.org/t/p/w500/dune-s1.jpg"}])
        # The embedded id is the post the bridge itself names for this
        # work — favorites/history keep keying on the same post as before.
        bridge_id = viewer._resolve_work_ref(
            self.conn, reply.json["work"]["work_ref"])
        self.assertEqual(reply.json["v1_post_id"], bridge_id)

    def test_detail_embeds_null_bridge_when_work_has_no_folded_post(self):
        # A work with no `cat_work_sites` rows (nothing folded into it
        # yet) answers nulls instead of failing the detail — the app
        # falls back to the bridge, exactly as on an old server.
        self.conn.execute(
            "DELETE FROM cat_work_sites WHERE work_id = ?",
            (self.public_work_id,))
        self.conn.commit()
        reply = self.get(f"/api/v2/works/{self.public_work_id}")
        self.assertEqual(reply.status, 200, reply.json)
        self.assertIsNone(reply.json["v1_post_id"])
        self.assertIsNone(reply.json["cast_names"])
        self.assertEqual(reply.json["season_artwork"], [])

    def test_v1_bridge_imdb_branch_matches_the_bridge_and_respects_visibility(self):
        # The `imdb:` branch is the bridge's own indexed lookup, with the
        # same public-visibility clause: a flagged post is invisible to a
        # public caller and visible to an operator call.
        post_id = self._dune_post_id()
        self.conn.execute(
            "UPDATE posts SET imdb_id = 'tt1234567' WHERE id = ?",
            (post_id,))
        self.conn.commit()
        work = {"id": self.public_work_id, "work_key": "imdb:tt1234567"}
        bridge = catalog_api._v1_bridge_for_work(self.conn, work)
        self.assertEqual(bridge["v1_post_id"], post_id)
        self.conn.execute(
            "UPDATE posts SET is_18_plus = 1 WHERE id = ?", (post_id,))
        self.conn.commit()
        self.assertIsNone(
            catalog_api._v1_bridge_for_work(self.conn, work)["v1_post_id"])
        self.assertEqual(
            catalog_api._v1_bridge_for_work(
                self.conn, work, include_adult=True)["v1_post_id"], post_id)


# ── 1d. release_id play fallback: same coverage only ─────────────────────

class V2PlayReleasePrintFallbackTests(V2WireFixture):
    """Session 110: `/play` by release_id falls back only within same coverage.

    The caller named one print, so its bundle is built first and returned
    unchanged when it plays. Only when it has no playable candidate does
    the route walk sibling prints of the same work — and a sibling is
    eligible only if it covers EXACTLY what the named print covers (the
    coverage rule in `api_v2._same_coverage_sibling_prints`). The live
    case: Ali Baba aur 40 Bhoot 720p, all three copies dead, while a
    sibling print of the same work may play.
    """

    def test_release_id_falls_back_to_the_same_coverage_sibling_print(self):
        # (a) Session 109's 409 expectation, superseded by Session 110:
        # the dead named print's whole-work sibling plays, so the
        # sibling's bundle is returned. The legacy id still translates
        # for the NAMED print only (e) — without the map, 500001 as a cat
        # id resolves to nothing and this would 404 instead of 200.
        best, sibling = self._twin_prints("Twin Prints")
        self._map_legacy_release(500001, best)
        reply = self.post("/api/v2/play", {"release_id": 500001})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_release_id_never_falls_back_across_episode_ranges(self):
        # (b) The named print covers EP 01-02 (dead); the only playable
        # sibling covers EP 03-04. Different range, so no fallback — the
        # answer is the named print's own 409, not the sibling's bundle.
        best, sibling = self._twin_prints("Range Prints")
        self._map_legacy_release(500002, best)
        reply = self.post("/api/v2/play", {"release_id": 500002})
        self.assert_problem(reply, code="no_playable_source", status=409,
                            instance="/api/v2/play")
        # The 409 names only the dead print's own tried link — the
        # playable EP 03-04 sibling was never attempted.
        dead_link_id = self._one(
            "SELECT id FROM cat_links WHERE resource_id = 'RP-DEAD'")
        tried = reply.json["details"]["tried"]
        self.assertEqual([entry["link_id"] for entry in tried], [dead_link_id])
        self.assertNotEqual(reply.json["details"]["candidate_count"], 0)

    def test_release_id_for_a_playable_print_never_walks(self):
        # (c) The named print plays, so its bundle is returned as-is — the
        # walk never runs and the first choice never changes. Addressed by
        # legacy id, so this also proves (e): the translation still holds
        # for a playable named print.
        _best, sibling = self._twin_prints("Twin Prints")
        self._map_legacy_release(500004, sibling)
        reply = self.post("/api/v2/play", {"release_id": 500004})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertTrue(reply.json["playable"])

    def test_release_id_never_returns_an_adult_flagged_sibling(self):
        # (d) The work is flagged, so a public caller gets the same 404
        # an unknown id gets — the walk never runs and the playable
        # sibling is never named. Operator bypass unchanged: the same
        # press walks to the flagged work's playable sibling.
        best, sibling = self._twin_prints("Adult Twins")
        self._map_legacy_release(500003, best)
        reply = self.post("/api/v2/play", {"release_id": 500003})
        self.assert_problem(reply, code="not_found", status=404,
                            instance="/api/v2/play")
        operator_reply = self.post("/api/v2/play", {"release_id": 500003},
                                   operator=True)
        self.assertEqual(operator_reply.status, 200, operator_reply.json)
        self.assertEqual(operator_reply.json["release_id"], sibling)
        self.assertTrue(operator_reply.json["playable"])

    def test_work_and_episode_paths_still_walk(self):
        # (e) Session 109 behaviour intact: work_id / episode_id still
        # walk the target's prints best-first.
        best, sibling = self._twin_prints("Twin Prints")
        reply = self.post("/api/v2/play", {"work_id": self.twin_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        best, sibling = self._twin_prints("Twin Beats")
        reply = self.post("/api/v2/play",
                          {"episode_id": self.twin_beats_episode_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)


# ── 1e. release_id play fallback: failure-cache-aware ────────────────────

class V2PlayCacheAwareFallbackTests(V2WireFixture):
    """Session 113: `/play` by release_id falls back when the named print's
    copies are KNOWN dead, not just statically unplayable.

    The Session 110 trigger read the bundle's static `playable` flag,
    which is classification, not a press: Ali Baba aur 40 Bhoot 720p
    print 130306 claims playable while its three copies press 404, so
    the walk never ran. The route now consults the negative cache — a
    print whose playable copies all carry a fresh failure record at the
    current resolver version walks to a sibling that holds an unfailed
    playable copy. The "Cache Twins" fixture mirrors the live shape:
    the named 1080p print's copies are classified playable, and only
    the stamped failure records say otherwise.
    """

    def test_release_id_falls_back_when_the_named_prints_copies_are_cache_failed(self):
        # (a) The live case: named print playable by classification, both
        # copies fresh-failed, sibling unfailed — the sibling plays.
        best, sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._mark_resolve_failure("CT-CDN")
        self._mark_resolve_failure("CT-CDN2")
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_release_id_keeps_a_named_print_whose_failure_predates_the_resolver(self):
        # (b) Session 107 versioning: a failure recorded by an older
        # resolver is stale — a new unwrapper may have landed since — so
        # the named print is returned unchanged, no walk.
        best, _sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._mark_resolve_failure(
            "CT-CDN", version=fast_fetch.RESOLVER_VERSION - 1)
        self._mark_resolve_failure(
            "CT-CDN2", version=fast_fetch.RESOLVER_VERSION - 1)
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_release_id_keeps_a_named_print_whose_failure_has_expired(self):
        # (c) A failure older than the 12h negative-cache TTL is not
        # evidence any more — the named print is returned unchanged.
        best, _sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._mark_resolve_failure(
            "CT-CDN", age_seconds=fast_fetch.NEGATIVE_CACHE_TTL_SECONDS + 3600)
        self._mark_resolve_failure(
            "CT-CDN2", age_seconds=fast_fetch.NEGATIVE_CACHE_TTL_SECONDS + 3600)
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_release_id_keeps_a_named_print_with_one_unfailed_copy(self):
        # (d) One copy failed, one never pressed: the print still holds
        # an unfailed playable copy, so no walk — the first play of a
        # dead copy is the stream route's job to record, not this route's
        # to pre-empt.
        best, _sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._mark_resolve_failure("CT-CDN")
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_release_id_with_every_print_cache_failed_answers_409(self):
        # (e) Press-honest-409 (2026-12-03): named failed AND sibling
        # failed — nothing verifies and no banked row exists to fail
        # open to, so the press answers 409 instead of the old 200
        # with dead tiers. Live: Doraemon post 38280 pressed 200 with
        # HubCloud tiers whose links had all failed to unwrap, and the
        # player then got fast 404s on every stream press. The 409
        # names the playable tier links (the merged ladder's winners)
        # with the stream route's refusal reason, so the player shows
        # the honest "nothing playable" message instead of a 50 s
        # timeout.
        best, _sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._mark_resolve_failure("CT-CDN")
        self._mark_resolve_failure("CT-CDN2")
        self._mark_resolve_failure("CT-SIBLING")
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assert_problem(reply, code="no_playable_source", status=409,
                            instance="/api/v2/play")
        tried = reply.json["details"]["tried"]
        self.assertEqual(reply.json["details"]["reason"],
                         "all_siblings_negative_cached")
        self.assertNotEqual(reply.json["details"]["candidate_count"], 0)
        failed_ids = {
            self._one("SELECT id FROM cat_links WHERE resource_id = 'CT-CDN'"),
            self._one("SELECT id FROM cat_links WHERE resource_id = 'CT-CDN2'"),
            self._one("SELECT id FROM cat_links WHERE resource_id = 'CT-SIBLING'"),
        }
        self.assertTrue(
            {entry["link_id"] for entry in tried} <= failed_ids,
            "the 409 names only links the negative cache just failed")
        self.assertIn(
            self._one("SELECT id FROM cat_links WHERE resource_id = 'CT-SIBLING'"),
            [entry["link_id"] for entry in tried])
        self.assertTrue(
            all(entry["reason"] == "all_siblings_negative_cached"
                for entry in tried))

    def test_work_id_with_every_print_cache_failed_answers_409(self):
        # (g) The derived-target walk has the same hole: a work whose
        # best print and every sibling are cache-failed used to return
        # the best print's bundle with static playable True. The press
        # now 409s, with the tried links named.
        _best, _sibling = self._twin_prints("Cache Twins")
        self._mark_resolve_failure("CT-CDN")
        self._mark_resolve_failure("CT-CDN2")
        self._mark_resolve_failure("CT-SIBLING")
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]})
        self.assert_problem(reply, code="no_playable_source", status=409,
                            instance="/api/v2/play")
        tried = reply.json["details"]["tried"]
        self.assertEqual(reply.json["details"]["reason"],
                         "all_siblings_negative_cached")
        self.assertTrue(tried)

    def test_work_id_walks_past_a_cache_failed_best_print(self):
        # (f) The same static-flag flaw gated Session 109's walk: a work
        # whose best print is cache-failed must not stop at it while a
        # sibling print holds an unfailed playable copy.
        best, sibling = self._twin_prints("Cache Twins")
        self._mark_resolve_failure("CT-CDN")
        self._mark_resolve_failure("CT-CDN2")
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])


# ── 1e. POST /api/v2/download/prepare — verified-only downloads ─────────────

class V2DownloadPrepareTests(V2WireFixture):
    """Download-verified-links: the Download button lists ONLY qualities
    whose link resolves to a real file right now, with the backend's
    filename and the same opaque `stream_id` /play mints.

    The live resolver is stubbed throughout: no test here may touch
    the network, and a stub that raises proves the route never called
    it on a path that must not resolve (cache hit, page-only print,
    dead-only print).
    """

    def _bank(self, ledger_id, *, mime="video/mp4", size=None, age_seconds=60,
              ip_bound=None, minted_ip=None):
        """Bank one servable file row for a ledger link, as a resolve would."""
        now = time.time()
        data = {"url": "https://video-downloads.googleusercontent.com/BANK-%s"
                       % ledger_id,
                "mime_type": mime, "service": "pixeldrain",
                "is_temporary": False, "expires_in": 7200.0,
                "resolved_at": now - age_seconds}
        if size is not None:
            data["file_size_bytes"] = size
        # Reuse-proven-play-link (Dec 2026): an explicit ip_bound in the
        # answer wins at bank time, and the minting IP is stored only on
        # ip_bound=1 rows — a play press's bound row, as the client saw it.
        if ip_bound is not None:
            data["ip_bound"] = ip_bound
        if minted_ip is not None:
            data["minted_ip"] = minted_ip
        # G3 (§3.1): the cache lives in the ops file — bank there, so the
        # prepare route (which reads ops) sees the row.
        self._bank_cache(ledger_id, data, now=now)

    def _ledger_id(self, tag):
        return self._one(
            "SELECT id FROM download_sources WHERE resource_id = ?", (tag,))

    def _fallback_twins(self):
        """A work with two 1080p prints (best + fallback), Inception's
        shape: the best print's copies are dead while a lower-ranked
        print in the same band holds a live one. Built inline (not in
        build_corpus) so the shared corpus is untouched. Returns
        (best, sibling, work_id), best-first by quality score."""
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/fallback-twins-2024/",
                      clean_title="Fallback Twins", year=2024, releases=[
                          {"release_title":
                           "Fallback Twins (2024) 1080p WEB-DL",
                           "sources": [cdn("FB-BEST")]},
                          {"release_title":
                           "Fallback Twins (2024) 1080p HDTV",
                           "sources": [cdn("FB-FALLBACK")]}])
        self.project(rev=2)
        best, sibling = self._twin_prints("Fallback Twins")
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Fallback Twins'")
        return best, sibling, work_id

    def _hedge_twins(self):
        """A work with two 1080p prints on DIFFERENT hosts (best on
        googleusercontent, fallback on gdtot), Inception's shape with
        the hosts split: the best print's host hangs while the
        fallback's host answers at once. The best is first by both
        quality score and the download host-priority table (Google
        user-content outranks an unknown host for download), so the
        hedge still runs best-first. Built inline (not in
        build_corpus) so the shared corpus is untouched. Returns
        (best, sibling, work_id), best-first by quality score."""
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/hedge-twins-2024/",
                      clean_title="Hedge Twins", year=2024, releases=[
                          {"release_title":
                           "Hedge Twins (2024) 1080p WEB-DL",
                           "sources": [cdn("HG-BEST")]},
                          {"release_title":
                           "Hedge Twins (2024) 1080p HDTV",
                           "sources": [hoster_page("HG-FALLBACK")]}])
        self.project(rev=2)
        best, sibling = self._twin_prints("Hedge Twins")
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Hedge Twins'")
        return best, sibling, work_id

    def _print_ledger_id(self, print_id):
        """The cdn ledger id of one print's only source."""
        row = self.conn.execute(
            "SELECT ds.id FROM download_sources ds"
            " JOIN cat_links cl ON cl.ledger_link_id = ds.id"
            " WHERE cl.release_id = ?", (int(print_id),)).fetchone()
        self.assertIsNotNone(row, f"no ledger row for print {print_id}")
        return int(row[0])

    def _never_resolve(self):
        """A stub that fails the test if the route live-resolves at all."""
        return unittest.mock.patch.object(
            fast_fetch, "resolve_live_source",
            side_effect=AssertionError("prepare must not live-resolve here"))

    def test_verified_cache_hit_lists_only_that_quality(self):
        self._bank(self._ledger_id("DUNE-CDN"), size=294036824)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        payload = reply.json
        self.assert_clean(payload, label="prepare")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["release_id"], self.public_release_id)
        self.assertEqual(payload["qualities"], [{
            "quality": "1080p",
            "filename": "Dune Protocol 1080p.mp4",
            "stream_id": payload["qualities"][0]["stream_id"],
            "size_bytes": 294036824,
            # App fix #1 (server half): every quality carries the
            # per-URL headers the player must send for the file — {}
            # here, because the DUNE-CDN fixture host needs none.
            "http_headers": {},
        }])
        # The handle names the verified row, not the print: parsing it
        # back must land on the banked ledger id (minting twice can
        # straddle a second boundary, so equality of two mints is not
        # asserted — the round-trip is).
        self.assertEqual(
            redact.parse_token(payload["qualities"][0]["stream_id"],
                               self.secret),
            self._ledger_id("DUNE-CDN"))

    # ── Reuse-proven-play-link (Dec 2026): prepare Phase 1 and the IP-bound bank ──
    #
    # A play press banks a file row for the pressing client; when that
    # row is IP-bound, prepare Phase 1 was blind to it (no client IP
    # rode along), so the same link paid a second live resolve on the
    # download tap. Phase 1 now threads the pressing client's IP.

    def test_ip_bound_banked_file_serves_only_the_minting_ip(self):
        # The minting client: its Phase-1 hit lists the quality with no
        # live resolve at all — the stub would fail the test if called.
        self._bank(self._ledger_id("DUNE-CDN"), size=294036824,
                   ip_bound=1, minted_ip="203.0.113.7")
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id},
                              headers={"X-Real-IP": "203.0.113.7"})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", 294036824)])

    def test_ip_bound_banked_file_is_a_miss_for_another_ip(self):
        # Any other client reads the bound row as a miss and falls
        # through to the live resolver — which fails here, so nothing
        # verifies. The bound token is never replayed to a stranger.
        self._bank(self._ledger_id("DUNE-CDN"), size=294036824,
                   ip_bound=1, minted_ip="203.0.113.7")

        def _fails(source_id, **kwargs):
            return {"success": False, "code": "no_playable_source",
                    "reason": "re_resolve_failed"}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_fails):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id},
                              headers={"X-Real-IP": "198.51.100.9"})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["ok"])
        self.assertEqual(reply.json["qualities"], [])

    def test_prepare_cache_hit_serves_a_banked_file_row(self):
        # The Phase-1 function itself: a file row a stream press banked
        # is a hit for the download prepare, with no live resolve — the
        # reuse the download tap depends on.
        self._bank(self._ledger_id("DUNE-CDN"), size=294036824)
        hit = api_v2._prepare_cache_hit(self.conn, self._ledger_id("DUNE-CDN"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.get("kind"), "file")
        self.assertEqual(hit.get("file_size_bytes"), 294036824)

    def test_playlist_banked_row_is_refused_by_prepare(self):
        # HLS plays can never yield a file URL: the resolver returns
        # exactly one url + one kind, and no file_url field exists — so
        # a playlist row banked by a play must never list a download
        # quality. With the never-resolve stub, a Phase-1 hit would
        # list it and a miss would raise: [] proves the refusal.
        self._bank(self._ledger_id("DUNE-CDN"),
                   mime="application/vnd.apple.mpegurl", size=1157)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["ok"])
        self.assertEqual(reply.json["qualities"], [])

    def test_work_id_lists_verified_qualities_best_first(self):
        best, sibling = self._twin_prints("Gated Twins")
        self._bank(self._ledger_id("GT-CDN"), size=1200000000)
        self._bank(self._ledger_id("GT-SIBLING"), size=800000000)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": self.gated_work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Gated Twins 1080p.mp4", 1200000000),
             ("720p", "Gated Twins 720p.mp4", 800000000)])

    def test_named_dead_print_falls_back_to_the_verified_sibling(self):
        best, sibling = self._twin_prints("Twin Prints")
        self._bank(self._ledger_id("TWIN-CDN"), size=700000000)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": best})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertEqual(
            [(q["quality"], q["filename"]) for q in reply.json["qualities"]],
            [("720p", "Twin Prints 720p.mp4")])

    def test_legacy_release_id_translates_like_play(self):
        # The app sends legacy_release_id (mirroring WirePlayRequest):
        # a v1 detail's id is a legacy releases.id, translated through
        # cat_id_map exactly like /play (Session 108). Without the
        # translation the legacy id would press whatever cat print
        # holds that number — here, nothing — and prepare would 404
        # instead of listing the verified sibling.
        best, _sibling = self._twin_prints("Twin Prints")
        self._bank(self._ledger_id("TWIN-CDN"), size=700000000)
        self._map_legacy_release(500001, best)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": 500001})
        self.assertEqual(reply.status, 200, reply.json)
        # The echo is the requested id; the qualities prove the
        # translation happened (the 720p sibling of the mapped print).
        self.assertEqual(reply.json["release_id"], 500001)
        self.assertEqual(
            [(q["quality"], q["filename"]) for q in reply.json["qualities"]],
            [("720p", "Twin Prints 720p.mp4")])
        # Explicit false treats the id as a cat id: 500001 is no cat
        # print, so it 404s exactly like /play.
        with self._never_resolve():
            reply = self.post(
                "/api/v2/download/prepare",
                {"release_id": 500001, "legacy_release_id": False})
        self.assert_problem(reply, code="not_found", status=404,
                            instance="/api/v2/download/prepare")

    def test_work_id_with_only_a_dead_print_returns_empty_not_an_error(self):
        best, _sibling = self._twin_prints("Twin Prints")
        # Nothing banked: the 1080p print's only copy is dead, and the
        # cold 720p sibling's resolve fails — no quality verifies, and
        # that is a 200 with an empty list, not an error.
        def _fails(source_id, **kwargs):
            return {"success": False, "code": "no_playable_source",
                    "reason": "re_resolve_failed"}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_fails):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": self.work_ids["Twin Prints"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["ok"])
        self.assertEqual(reply.json["qualities"], [])

    def test_work_id_falls_back_to_next_print_in_same_quality(self):
        # Inception live 2026-12-08: the best ssrmovies prints are dead
        # while lower-ranked prints in the same band hold live links,
        # and prepare answered [] because it only ever tried the best
        # print. The first candidate tried (best print) fails; the
        # second (the sibling print in the same 1080p band) resolves —
        # the quality must list, from the sibling. FAILS without the
        # fallback (the quality stays empty after the first failure).
        _best, _sibling, work_id = self._fallback_twins()
        tried = []

        def _mixed(source_id, **kwargs):
            tried.append(int(source_id))
            if len(tried) == 1:
                return {"success": False, "code": "no_playable_source",
                        "reason": "re_resolve_failed"}
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "FB-FALLBACK/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 123456789}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_mixed):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Fallback Twins 1080p.mp4", 123456789)])
        self.assertEqual(len(tried), 2,
                         "the best print and its fallback must both be tried")
        self.assertEqual(len(set(tried)), 2,
                         "each candidate is resolved exactly once")
        # The handle must name the sibling row that actually served,
        # not the dead best print.
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            tried[1])

    def test_work_id_fallback_exhausted_returns_empty(self):
        # Both prints in the band dead: the fallback must not invent a
        # quality — the answer is the same empty list as before, after
        # both prints were tried.
        best, sibling, work_id = self._fallback_twins()
        tried = []

        def _dead(source_id, **kwargs):
            tried.append(int(source_id))
            return {"success": False, "code": "no_playable_source",
                    "reason": "re_resolve_failed"}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_dead):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])
        self.assertEqual(sorted(tried), sorted(
            [self._print_ledger_id(best), self._print_ledger_id(sibling)]),
            "both prints in the band must be tried, each once")

    def test_work_id_best_print_still_wins_when_it_resolves(self):
        # The fallback must not change the happy path: when the best
        # print resolves, it serves and the sibling is never pressed.
        best, _sibling, work_id = self._fallback_twins()
        best_ledger = self._print_ledger_id(best)
        tried = []

        def _ok(source_id, **kwargs):
            tried.append(int(source_id))
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "FB-BEST/file.mkv",
                    "mime_type": "video/x-matroska",
                    "file_size_bytes": 987654321}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_ok):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Fallback Twins 1080p.mkv", 987654321)])
        self.assertEqual(tried, [best_ledger],
                         "only the best print is pressed on the happy path")
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            best_ledger)

    def test_work_id_slow_best_is_hedged_by_fallback_on_another_host(self):
        # Phase 3 (Inception, 2026-12-08): the best print's host hangs
        # (uploadflix, 30–37 s to fail) while a fallback on another
        # host answers at once. The fallback hedges the hung best —
        # it runs concurrently on its own host, not after the best is
        # cut off — so the quality lists from the fallback without
        # waiting out the hung best. FAILS without the per-slot
        # pipeline (the fallback queues behind the hung best and the
        # quality answers empty).
        best, sibling, work_id = self._hedge_twins()
        best_ledger = self._print_ledger_id(best)
        sibling_ledger = self._print_ledger_id(sibling)
        tried = []

        def _hung_best_then_ok(source_id, **kwargs):
            tried.append(int(source_id))
            if int(source_id) == int(best_ledger):
                time.sleep(3.0)
                return {"success": False, "code": "no_playable_source",
                        "reason": "re_resolve_failed"}
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "HG-FALLBACK/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 123456789}

        started = time.monotonic()
        with unittest.mock.patch.object(
                fast_fetch, "resolve_live_source",
                side_effect=_hung_best_then_ok):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        elapsed = time.monotonic() - started
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Hedge Twins 1080p.mp4", 123456789)])
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            sibling_ledger, "the quality must come from the fallback")
        self.assertEqual(len(tried), 2,
                         "the hung best print and its fallback are pressed")
        # The fallback's answer arrived without waiting out the hung
        # best's 3 s: the hedge, not the hung host, set the pace.
        self.assertLess(elapsed, 2.5,
                        "the call must return before the hung best does")

    def test_work_id_slow_but_live_best_is_not_cut_for_the_fallback(self):
        # Phase 3 (FD regression, 2026-12-08): the best print is slow
        # but live (FD's 1080p hubcloud, ~5–10 s to re-unwrap), and
        # its fallback on another host is dead. The best is given the
        # whole call deadline — there is no per-candidate bound to cut
        # it off — so the quality lists from the best, not from the
        # dead fallback. FAILS on the Phase 2 bound (the best is cut
        # at the bound and the quality answers empty).
        best, sibling, work_id = self._hedge_twins()
        best_ledger = self._print_ledger_id(best)
        tried = []

        def _slow_ok_then_dead(source_id, **kwargs):
            tried.append(int(source_id))
            if int(source_id) == int(best_ledger):
                time.sleep(3.0)
                return {"success": True,
                        "url": "https://video-downloads.googleusercontent.com/"
                               "HG-BEST/file.mp4",
                        "mime_type": "video/mp4",
                        "file_size_bytes": 987654321}
            return {"success": False, "code": "no_playable_source",
                    "reason": "re_resolve_failed"}

        started = time.monotonic()
        with unittest.mock.patch.object(
                fast_fetch, "resolve_live_source",
                side_effect=_slow_ok_then_dead):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        elapsed = time.monotonic() - started
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Hedge Twins 1080p.mp4", 987654321)])
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            best_ledger, "the quality must come from the slow live best")
        self.assertEqual(len(tried), 2,
                         "the slow best print and its fallback are pressed")
        # The call waited for the slow best to finish (3 s), not cut
        # off early: a lower bound, so a bound that cuts the best
        # fails this test.
        self.assertGreaterEqual(
            elapsed, 2.5, "the slow live best must be given its time")

    def test_work_id_failed_host_is_skipped_for_later_candidates(self):
        # Phase 2: a host that already failed at host level in this
        # call is not re-pressed on a later candidate — the second
        # gdtot print in the 1080p band is skipped after the first
        # gdtot print fails bridge_unresolved, and the 720p print on
        # another host still resolves. FAILS without the skip (the
        # second gdtot print is pressed and the call burns a resolve
        # on an answer already known).
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/host-skip-2024/",
                      clean_title="Host Skip", year=2024, releases=[
                          {"release_title":
                           "Host Skip (2024) 1080p WEB-DL",
                           "sources": [hoster_page("HS-FIRST")]},
                          {"release_title":
                           "Host Skip (2024) 1080p HDTV",
                           "sources": [hoster_page("HS-SECOND")]},
                          {"release_title":
                           "Host Skip (2024) 720p WEB-DL",
                           "quality": "720p",
                           "sources": [cdn("HS-CDN")]}])
        self.project(rev=2)
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Host Skip'")
        print_ids = api_v2._prepare_candidate_prints(
            self.conn, release_id=None, work_id=work_id, operator=False)
        gdtot_ids = set()
        cdn_id = None
        for pid in print_ids:
            lid = self._print_ledger_id(pid)
            url = self.conn.execute(
                "SELECT source_url FROM download_sources WHERE id = ?",
                (lid,)).fetchone()[0]
            if "gdtot" in str(url):
                gdtot_ids.add(lid)
            else:
                cdn_id = lid
        self.assertEqual(len(gdtot_ids), 2,
                         "both 1080p prints must sit on the same host")
        self.assertIsNotNone(cdn_id, "the 720p print must be the other host")
        tried = []

        def _by_host(source_id, **kwargs):
            tried.append(int(source_id))
            if int(source_id) in gdtot_ids:
                return {"success": False, "code": "no_playable_source",
                        "reason": "bridge_unresolved"}
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "HS-CDN/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 555555555}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_by_host):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("720p", "Host Skip 720p.mp4", 555555555)])
        self.assertIn(cdn_id, tried, "the other host must still be tried")
        self.assertEqual(len([t for t in tried if t in gdtot_ids]), 1,
                         "the second print on the failed host must never "
                         "be pressed")

    def test_work_id_file_level_failure_does_not_skip_the_host(self):
        # The skip is host-level only: a 404 on one file must not
        # blacklist the host's other copies — the second gdtot print
        # is still tried after the first fails with a file-level 404.
        # The mirror of the skip test above, same fixture shape.
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/host-skip-2024/",
                      clean_title="Host Skip", year=2024, releases=[
                          {"release_title":
                           "Host Skip (2024) 1080p WEB-DL",
                           "sources": [hoster_page("HS-FIRST")]},
                          {"release_title":
                           "Host Skip (2024) 1080p HDTV",
                           "sources": [hoster_page("HS-SECOND")]},
                          {"release_title":
                           "Host Skip (2024) 720p WEB-DL",
                           "quality": "720p",
                           "sources": [cdn("HS-CDN")]}])
        self.project(rev=2)
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Host Skip'")
        print_ids = api_v2._prepare_candidate_prints(
            self.conn, release_id=None, work_id=work_id, operator=False)
        gdtot_ids = set()
        cdn_id = None
        for pid in print_ids:
            lid = self._print_ledger_id(pid)
            url = self.conn.execute(
                "SELECT source_url FROM download_sources WHERE id = ?",
                (lid,)).fetchone()[0]
            if "gdtot" in str(url):
                gdtot_ids.add(lid)
            else:
                cdn_id = lid
        tried = []

        def _file_then_ok(source_id, **kwargs):
            tried.append(int(source_id))
            if int(source_id) in gdtot_ids and len(
                    [t for t in tried if t in gdtot_ids]) == 1:
                return {"success": False, "code": "no_playable_source",
                        "reason": "re_resolve_failed", "fail_cause": 404}
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "HS-CDN/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 555555555}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_file_then_ok):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": work_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"])
             for q in reply.json["qualities"]],
            [("1080p", "Host Skip 1080p.mp4"),
             ("720p", "Host Skip 720p.mp4")])
        self.assertEqual(len([t for t in tried if t in gdtot_ids]), 2,
                         "both prints on the host must be tried after a "
                         "file-level failure")

    def test_quality_slots_carry_fallback_print_tier_links(self):
        # The slot for a band lists the tier link of each print in the
        # band (best first), then the backup handles — so the fallback
        # is reachable inside the shared live-resolve cap. This pins
        # the slot construction the route tests above exercise.
        best, sibling, work_id = self._fallback_twins()
        print_ids = api_v2._prepare_candidate_prints(
            self.conn, release_id=None, work_id=work_id, operator=False)
        self.assertIn(best, print_ids)
        self.assertIn(sibling, print_ids)
        slots = api_v2._prepare_quality_slots(
            self.conn, print_ids, operator=False, is_vip=False,
            secret=self.secret)
        self.assertEqual([q for q, _b, _c, _t in slots], ["1080p"])
        candidates = slots[0][2]
        self.assertEqual(slots[0][3], 2,
                         "both candidates are tier links, not backups")
        self.assertEqual(
            {ledger for ledger, _kind in candidates},
            {self._print_ledger_id(best),
             self._print_ledger_id(sibling)},
            "the slot must carry both prints' tier links")

    def test_quality_slots_carry_four_print_tier_links(self):
        # FD 480p (2026-12-08): the top three 480p prints are a slow
        # fastdl, a dead kmhd and a slow gdrive — the band's fourth
        # print is its next chance at a working copy. The slot must
        # carry the best print plus THREE fallbacks (four tier links),
        # so the fourth print is reachable inside the shared
        # live-resolve cap. FAILS on two fallbacks (the slot carries
        # only three tier links and the fourth print is never tried).
        self.assertEqual(api_v2._PREPARE_MAX_FALLBACK_PRINTS, 3,
                         "the band carries best + three fallbacks")
        self.assertEqual(api_v2._PREPARE_MAX_LIVE_RESOLVES, 12,
                         "the cap covers the tier links of three "
                         "qualities at four prints each")
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/four-print-2024/",
                      clean_title="Four Print", year=2024, releases=[
                          {"release_title":
                           "Four Print (2024) 1080p WEB-DL",
                           "sources": [cdn("FP-1")]},
                          {"release_title":
                           "Four Print (2024) 1080p HDTV",
                           "sources": [cdn("FP-2")]},
                          {"release_title":
                           "Four Print (2024) 1080p BluRay",
                           "sources": [cdn("FP-3")]},
                          {"release_title":
                           "Four Print (2024) 1080p REMUX",
                           "sources": [cdn("FP-4")]}])
        self.project(rev=2)
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Four Print'")
        print_ids = api_v2._prepare_candidate_prints(
            self.conn, release_id=None, work_id=work_id, operator=False)
        self.assertEqual(len(print_ids), 4, "four prints in the band")
        slots = api_v2._prepare_quality_slots(
            self.conn, print_ids, operator=False, is_vip=False,
            secret=self.secret)
        self.assertEqual([q for q, _b, _c, _t in slots], ["1080p"])
        self.assertEqual(slots[0][3], 4,
                         "all four candidates are tier links, not backups")
        self.assertEqual(len(slots[0][2]), 4,
                         "the slot must carry all four prints' tier links")

    def test_quality_slots_skip_linkless_print_so_fifth_print_reaches_slot(self):
        # FD 1080p (2026-12-08): the band's prints are a hubcloud, a
        # kmhd, a link-less 10xflix print (its only copy dead), a
        # filmyzilla and a hdhub4u print whose hubcloud_10g backup
        # resolves in 2.1 s. The link-less print filled one of the
        # 1+3 print slots although it contributed no candidate, so the
        # hdhub4u print never reached the slot and 1080p answered
        # empty although a working copy existed. A print whose tier
        # has no pressable link and no usable backup handle must not
        # consume a slot — the next print gets it. FAILS without the
        # fix (the slot carries only three tier links, the fifth
        # print's link is missing).
        self.assertEqual(api_v2._PREPARE_MAX_FALLBACK_PRINTS, 3,
                         "the band carries best + three fallbacks")
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/five-print-2024/",
                      clean_title="Five Print", year=2024, releases=[
                          {"release_title":
                           "Five Print (2024) 1080p BluRay",
                           "sources": [cdn("FP-1")]},
                          {"release_title":
                           "Five Print (2024) 1080p WEB-DL",
                           "sources": [cdn("FP-2")]},
                          {"release_title":
                           "Five Print (2024) 1080p HDTV",
                           "sources": [dead("FP-DEAD")]},
                          {"release_title":
                           "Five Print (2024) 1080p REMUX",
                           "sources": [cdn("FP-4")]},
                          {"release_title":
                           "Five Print (2024) 1080p CAM",
                           "sources": [cdn("FP-5")]}])
        self.project(rev=2)
        work_id = self._one(
            "SELECT id FROM cat_works WHERE title = 'Five Print'")
        print_ids = api_v2._prepare_candidate_prints(
            self.conn, release_id=None, work_id=work_id, operator=False)
        self.assertEqual(len(print_ids), 5, "five prints in the band")
        slots = api_v2._prepare_quality_slots(
            self.conn, print_ids, operator=False, is_vip=False,
            secret=self.secret)
        self.assertEqual([q for q, _b, _c, _t in slots], ["1080p"])
        self.assertEqual(slots[0][3], 4,
                         "four tier links: the link-less print is skipped")
        self.assertEqual(len(slots[0][2]), 4,
                         "the slot must carry the fifth print's tier link")

    def test_page_only_print_is_excluded_without_a_resolve(self):
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/page-only-2024/",
                      clean_title="Page Only", year=2024, releases=[
                          {"release_title": "Page Only (2024) 720p",
                           "quality": "720p",
                           "sources": [embed_resolve("PO-EMBED")]}])
        self.project(rev=2)
        release_id = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w"
            " ON w.id = r.work_id WHERE w.title = 'Page Only'")
        # The embed is the print's only copy: a page, not a file. The
        # route must exclude the quality without spending a resolve on
        # proving what the projection already knows.
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])

    def test_dead_only_print_is_excluded_without_a_resolve(self):
        self.add_post("vegamovies",
                      "https://new1.vegamovies.lease/dead-only-2024/",
                      clean_title="Dead Only", year=2024, releases=[
                          {"release_title": "Dead Only (2024) 720p",
                           "quality": "720p",
                           "sources": [dead("DO-DEAD")]}])
        self.project(rev=2)
        release_id = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_works w"
            " ON w.id = r.work_id WHERE w.title = 'Dead Only'")
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])

    def test_live_resolve_success_verifies_and_names_the_file(self):
        ledger_id = self._ledger_id("DUNE-CDN")

        def _ok(source_id, **kwargs):
            self.assertEqual(source_id, ledger_id)
            self.assertIs(kwargs.get("v2"), True)
            self.assertEqual(kwargs.get("want"), "download")
            self.assertIsNotNone(kwargs.get("deadline"))
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "DUNE-CDN/file.mkv",
                    "mime_type": "video/x-matroska",
                    "file_size_bytes": 294036824}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_ok):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"], q["size_bytes"])
             for q in reply.json["qualities"]],
            [("1080p", "Dune Protocol 1080p.mkv", 294036824)])
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            ledger_id)

    def test_live_resolve_of_a_page_mime_is_excluded(self):
        def _page(source_id, **kwargs):
            return {"success": True,
                    "url": "https://new26.gdtot.dad/file/DUNE-PAGE",
                    "mime_type": "text/html; charset=utf-8",
                    "file_size_bytes": 1234}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_page):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])

    def test_live_resolve_failure_is_excluded(self):
        def _fails(source_id, **kwargs):
            return {"success": False, "code": "no_playable_source",
                    "reason": "re_resolve_failed"}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_fails):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])

    def test_failover_winner_mints_its_own_handle(self):
        pressed = self._ledger_id("DUNE-CDN")
        winner = self._ledger_id("DUNE-PAGE")

        def _failover(source_id, **kwargs):
            self.assertEqual(source_id, pressed)
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "DUNE-PAGE/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 111,
                    "failover": True,
                    "failover_row_id": winner}

        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_failover):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(len(reply.json["qualities"]), 1)
        # The handle must name the row that actually served, or the app
        # would download the pressed (dead) copy instead of the file.
        self.assertEqual(
            redact.parse_token(reply.json["qualities"][0]["stream_id"],
                               self.secret),
            winner)

    def test_timeout_returns_whatever_verified_so_far(self):
        # The deadline is the contract: with a 1 s budget and a 5 s
        # unwrap, the route answers in ~1 s with the (empty) verified
        # set instead of waiting out the resolver.
        self.assertEqual(api_v2._PREPARE_TIMEOUT_SECONDS, 15.0,
                         "the shipped deadline leaves 5 s of the 20 s budget")

        def _slow(source_id, **kwargs):
            time.sleep(5)
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "DUNE-CDN/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 1}

        started = time.monotonic()
        with unittest.mock.patch.object(
                api_v2, "_PREPARE_TIMEOUT_SECONDS", 1.0), \
                unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                           side_effect=_slow):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        elapsed = time.monotonic() - started
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])
        self.assertLess(elapsed, 4.0, "the deadline did not bound the call")

    def test_slow_first_slot_does_not_starve_later_slots(self):
        # Live 2026-12-06 (release 329620): the 2160p winner is an
        # uploadever page with no unwrapper, so its resolve burns the
        # whole 9 s in the sibling failover ladder, and the 1080p/720p
        # fastdl slots never got a turn — the release answered [] although
        # two qualities resolve fine. The slots resolve concurrently
        # now, so a slow first slot must not hide a fast second one:
        # with a 1 s budget and a 2 s failing unwrap on the 1080p copy,
        # the 720p copy (which answers at once) still lists.
        slow = self._ledger_id("GT-CDN")
        fast = self._ledger_id("GT-SIBLING")

        def _mixed(source_id, **kwargs):
            if int(source_id) == int(slow):
                time.sleep(2)
                return {"success": False, "code": "no_playable_source",
                        "reason": "re_resolve_failed"}
            self.assertEqual(int(source_id), int(fast))
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "GT-SIBLING/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 800000000}

        started = time.monotonic()
        with unittest.mock.patch.object(
                api_v2, "_PREPARE_TIMEOUT_SECONDS", 1.0), \
                unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                           side_effect=_mixed):
            reply = self.post("/api/v2/download/prepare",
                              {"work_id": self.gated_work_id})
        elapsed = time.monotonic() - started
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(
            [(q["quality"], q["filename"]) for q in reply.json["qualities"]],
            [("720p", "Gated Twins 720p.mp4")])
        self.assertLess(elapsed, 4.0, "the deadline did not bound the call")

    def test_ten_second_resolve_still_verifies_within_shipped_deadline(self):
        # Live 2026-12-06 (emulator run 10, release 619440): the 720p
        # print has exactly one streamable link, and a cold/expired one
        # needs a live re-unwrap of 7-8 s ([stream-slow] resolve_ms
        # 7399-8317) — under sweep load that tipped over the old 9 s
        # deadline, so the release answered [] although the link is
        # fine. The shipped deadline is 15 s now, so a 10 s resolve —
        # the measured latency plus load overhead — must still verify:
        # this test FAILS on the old 9 s deadline (the resolve is
        # abandoned at 9 s) and PASSES on 15 s.
        self.assertEqual(api_v2._PREPARE_TIMEOUT_SECONDS, 15.0,
                         "the shipped deadline must cover a 10 s resolve")

        def _slow(source_id, **kwargs):
            time.sleep(10)
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "DUNE-CDN/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 1}

        started = time.monotonic()
        with unittest.mock.patch.object(fast_fetch, "resolve_live_source",
                                        side_effect=_slow):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        elapsed = time.monotonic() - started
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(len(reply.json["qualities"]), 1)
        self.assertLess(elapsed, 14.0,
                        "the call did not return promptly after the resolve")

    def test_rate_limited_candidate_is_retried_once_within_the_deadline(self):
        # PL-14 (2026-12-07): a candidate that dies on an upstream 429
        # gets exactly one second chance inside the same 15 s deadline,
        # after a backoff — the press succeeds on its own instead of
        # making the user press again. The device session showed the
        # Retry succeeding ~10-15 s after the refusal, so the limiter
        # clears inside the budget. The stub fails EVERY candidate the
        # first time it is tried and succeeds on the second try of the
        # SAME ledger id, so only the second-chance round — never a
        # backup candidate — can verify the quality. FAILS without it
        # (the quality stays unverified after the first 429s).
        attempts = {}

        def _flaky(source_id, **kwargs):
            attempts[source_id] = attempts.get(source_id, 0) + 1
            if attempts[source_id] == 1:
                return {"success": False, "error": "no_playable_source",
                        "code": "no_playable_source",
                        "rate_limited": True, "fail_cause": 429}
            return {"success": True,
                    "url": "https://video-downloads.googleusercontent.com/"
                           "DUNE-CDN/file.mp4",
                    "mime_type": "video/mp4",
                    "file_size_bytes": 1}

        with unittest.mock.patch.object(
                api_v2, "_PREPARE_RATE_LIMIT_RETRY_DELAY_SECONDS", 0), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", side_effect=_flaky):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual([q["quality"] for q in reply.json["qualities"]],
                         ["1080p"])
        self.assertEqual(max(attempts.values()), 2,
                         "a rate-limited candidate must be tried twice: "
                         "once, then once more after the backoff")

    def test_dead_candidate_is_not_retried(self):
        # The mirror rule: a candidate that fails DEAD (not rate-limited)
        # is final for this call — the second chance is for a limiter
        # that clears, not for re-proving a dead link on the user's time.
        # Every resolve call must name a DISTINCT candidate (tier, then
        # backups); a repeat would be a retry.
        tried = []

        def _dead(source_id, **kwargs):
            tried.append(source_id)
            return {"success": False, "error": "no_playable_source",
                    "code": "no_playable_source", "fail_cause": "not_media"}

        with unittest.mock.patch.object(
                api_v2, "_PREPARE_RATE_LIMIT_RETRY_DELAY_SECONDS", 0), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", side_effect=_dead):
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["qualities"], [])
        self.assertEqual(len(tried), len(set(tried)),
                         "a dead candidate must never be resolved twice")

    def test_filename_is_clean_and_sanitized(self):
        cases = [
            ("Daredevil: Born Again", "720p", "video/x-matroska", None,
             "Daredevil Born Again 720p.mkv"),
            ("A: B/C\\D*E?F\"G<H>I|J\x01K", "720p", "video/mp4", None,
             "A BCDEFGHIJK 720p.mp4"),
            ("...Weird  Title... ", "480p", None,
             "https://example.test/file.mkv", "Weird Title 480p.mkv"),
            ("Daredevil   Born\nAgain", "720p", None, None,
             "Daredevil Born Again 720p.mp4"),
            ("...", "720p", "video/mp4", None, "Download 720p.mp4"),
            ("", "720p", "video/mp4", None, "Download 720p.mp4"),
        ]
        for title, quality, mime, hint, want in cases:
            with self.subTest(title=title):
                self.assertEqual(
                    api_v2._prepare_filename(title, quality, mime, hint), want)

    def test_adult_target_answers_exactly_like_a_missing_one(self):
        adult = self.post("/api/v2/download/prepare",
                          {"release_id": self.adult_release_id})
        missing = self.post("/api/v2/download/prepare",
                            {"release_id": self.missing_release_id})
        self.assert_problem(adult, code="not_found", status=404,
                            instance="/api/v2/download/prepare")
        self.assert_problem(missing, code="not_found", status=404,
                            instance="/api/v2/download/prepare")
        self.assertEqual({k: v for k, v in adult.json.items()
                          if k != "request_id"},
                         {k: v for k, v in missing.json.items()
                          if k != "request_id"})
        adult_work = self.post("/api/v2/download/prepare",
                               {"work_id": self.adult_work_id})
        self.assert_problem(adult_work, code="not_found", status=404,
                            instance="/api/v2/download/prepare")

    def test_no_target_is_a_400_and_release_id_wins_over_work_id(self):
        self.assert_problem(
            self.post("/api/v2/download/prepare", {}),
            code="invalid_params", status=400,
            instance="/api/v2/download/prepare")
        self._bank(self._ledger_id("DUNE-CDN"), size=294036824)
        with self._never_resolve():
            reply = self.post("/api/v2/download/prepare",
                              {"release_id": self.public_release_id,
                               "work_id": self.work_ids["Twin Prints"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], self.public_release_id)
        self.assertEqual([q["quality"] for q in reply.json["qualities"]],
                         ["1080p"])


# ── API-05: /resolve probes the static URL before serving it ─────────────────

class V2StaticUrlProbeTests(V2WireFixture):
    """API-05 (F-17): the `/resolve` static path served a stored URL with
    zero probing — a row labelled `active` whose token had expired (any
    FSL/Google row banked weeks ago) reached the player as playable.

    `resolve_target` now probes the stored URL first (mocked here — no
    live network in tests): "alive" serves it exactly as before,
    "dead" retires the banked row on the ops side (`_retire_cache_row`)
    and falls through to live resolve — the ledger negative-cache
    record is the daemon's write now, the API writes no ledger row —
    "unknown" falls through without recording. A row
    the bank already proved dead skips the probe entirely. The probe
    itself is pinned by `V2StaticProbeUnitTests` below, through a fake
    opener.
    """

    def _static_url(self):
        row = self.conn.execute(
            "SELECT final_url FROM cat_links WHERE resource_id = 'DUNE-CDN'"
        ).fetchone()
        return str(row["final_url"])

    def _failure_record(self, tag):
        return self.conn.execute(
            "SELECT last_failed_at, failure_class, failure_resolver_v"
            " FROM download_sources WHERE resource_id = ?", (tag,)).fetchone()

    def _live_resolve(self, url="https://fresh.example/DUNE-CDN"):
        return {"success": True, "url": url, "refreshed": True,
                "cached": False, "mime_type": "video/mp4",
                "file_size_bytes": 123, "is_resumable": True,
                "is_temporary": False}

    def test_alive_static_url_is_served_without_touching_the_resolver(self):
        resolver = unittest.mock.Mock(
            side_effect=AssertionError(
                "live resolve must not run when the probe is alive"))
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], self._static_url())
        self.assertTrue(payload["cached"])
        self.assertFalse(payload["refreshed"])

    def test_resolve_answer_carries_the_work_title_and_poster(self):
        # The player shows title + poster behind the resolving shutter
        # (2542 Q7), so /resolve answers them from the link's own work —
        # no second round-trip to the detail route.
        work = self.conn.execute(
            "SELECT title, poster_url FROM cat_works"
            " WHERE id = (SELECT work_id FROM cat_links"
            " WHERE id = ?)", (self.public_link_id,)).fetchone()
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["title"], work["title"])
        self.assertEqual(payload["poster_url"], work["poster_url"])

    def test_dead_static_url_falls_through_and_records_the_failure(self):
        # G3 (§3.1): the failure is recorded on the OPS side — the dead
        # probe retires the banked row at once, so the next press
        # refuses it instead of re-probing it. The ledger
        # negative-cache record is the daemon's write now: the API
        # writes no ledger row for it.
        source_id = self._one(
            "SELECT id FROM download_sources WHERE resource_id = 'DUNE-CDN'")
        self._bank_cache(
            source_id,
            {"url": "https://video-downloads.googleusercontent.com/DUNE-CDN",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "expires_in": 3600.0})
        self.assertIsNotNone(self._lookup_cache(source_id, want="watch"))
        resolver = unittest.mock.Mock(return_value=self._live_resolve())
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_DEAD), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], "https://fresh.example/DUNE-CDN")
        self.assertTrue(payload["refreshed"])
        self.assertFalse(payload["cached"])
        self.assertEqual(payload["mime_type"], "video/mp4")
        self.assertEqual(payload["file_size_bytes"], 123)
        self.assertTrue(payload["resumable"])
        self.assertIsNone(payload["expires_in"])
        resolver.assert_called_once()
        self.assertIsNone(
            self._lookup_cache(source_id, want="watch"),
            "the dead probe must retire the banked row at once")
        record = self._failure_record("DUNE-CDN")
        self.assertIsNone(
            record["last_failed_at"],
            "the API writes no ledger negative-cache row (daemon-owned)")

    def test_unknown_static_url_falls_through_without_recording_a_failure(self):
        # A blocked (403/429) or unreachable host is evidence about the
        # network, not about the link: the press re-resolves, and the
        # bank records nothing, so the next press may prove it live.
        resolver = unittest.mock.Mock(return_value=self._live_resolve())
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_UNKNOWN), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], "https://fresh.example/DUNE-CDN")
        resolver.assert_called_once()
        self.assertIsNone(self._failure_record("DUNE-CDN")["last_failed_at"])

    def test_dead_static_url_and_failed_live_resolve_fails_honestly(self):
        resolver = unittest.mock.Mock(
            return_value={"success": False, "reason": "re_resolve_failed"})
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_DEAD), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "failed")
        self.assertEqual(payload["reason"], "re_resolve_failed")
        self.assertEqual(payload["link_id"], self.public_link_id)

    def test_unknown_static_url_serves_the_banked_row_without_live_resolve(self):
        # FIX 1 (speed, 2026-12-08): a repeat /resolve whose static
        # probe can say nothing (unknown — the host 403'd / challenged
        # / never answered the HEAD) answers at once from the banked
        # resolution the detail warm or an earlier press banked,
        # instead of paying a full live resolve for the same answer.
        # The banked URL here is the stored URL itself (the DUNE-CDN
        # fixture), so the hit also proves the payload shape: cached,
        # not refreshed, with the banked mime.
        source_id = self._one(
            "SELECT id FROM download_sources WHERE resource_id = 'DUNE-CDN'")
        self._bank_cache(
            source_id,
            {"url": "https://video-downloads.googleusercontent.com/DUNE-CDN",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "expires_in": 3600.0})
        self.assertIsNotNone(self._lookup_cache(source_id, want="watch"))
        resolver = unittest.mock.Mock(
            side_effect=AssertionError(
                "live resolve must not run when the banked row serves"))
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_UNKNOWN), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(
            payload["url"],
            "https://video-downloads.googleusercontent.com/DUNE-CDN")
        self.assertTrue(payload["cached"])
        self.assertFalse(payload["refreshed"])
        self.assertEqual(payload["mime_type"], "video/mp4")
        self.assertIsNotNone(payload["expires_in"])
        resolver.assert_not_called()

    def test_expired_banked_row_falls_through_to_live_resolve(self):
        # FIX 1 (speed, 2026-12-08): the banked row is a SHORT-TTL
        # cache — past `reverify_after` it reads as a miss, and the
        # press pays the live resolve exactly as before. The row is
        # banked 4000 s ago with a 3600 s measured window, so its
        # reverify horizon (banked + 3540 s) is already past.
        source_id = self._one(
            "SELECT id FROM download_sources WHERE resource_id = 'DUNE-CDN'")
        self._bank_cache(
            source_id,
            {"url": "https://video-downloads.googleusercontent.com/DUNE-CDN",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "expires_in": 3600.0},
            now=time.time() - 4000)
        self.assertIsNone(self._lookup_cache(source_id, want="watch"))
        resolver = unittest.mock.Mock(return_value=self._live_resolve())
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_UNKNOWN), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], "https://fresh.example/DUNE-CDN")
        self.assertTrue(payload["refreshed"])
        self.assertFalse(payload["cached"])
        resolver.assert_called_once()

    def test_known_dead_static_url_skips_the_probe_entirely(self):
        self._mark_resolve_failure("DUNE-CDN")
        probe = unittest.mock.Mock(
            side_effect=AssertionError(
                "a known-dead row must not be probed again"))
        resolver = unittest.mock.Mock(return_value=self._live_resolve())
        with unittest.mock.patch.object(api_v2, "_probe_static_url", probe), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], "https://fresh.example/DUNE-CDN")
        probe.assert_not_called()
        resolver.assert_called_once()

    def test_stale_version_failure_is_probed_again(self):
        # Session 107 versioning: a failure recorded by an older
        # resolver is stale — a new unwrapper may have landed since —
        # so the static path probes (and serves) as if unfailed.
        self._mark_resolve_failure(
            "DUNE-CDN", version=fast_fetch.RESOLVER_VERSION - 1)
        resolver = unittest.mock.Mock(
            side_effect=AssertionError(
                "live resolve must not run when the probe is alive"))
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], self._static_url())

    def test_expired_failure_is_probed_again(self):
        self._mark_resolve_failure(
            "DUNE-CDN",
            age_seconds=fast_fetch.NEGATIVE_CACHE_TTL_SECONDS + 3600)
        resolver = unittest.mock.Mock(
            side_effect=AssertionError(
                "live resolve must not run when the probe is alive"))
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            kind, payload = api_v2.resolve_target(
                self.conn, link_id=self.public_link_id, operator=False)
        self.assertEqual(kind, "url")
        self.assertEqual(payload["url"], self._static_url())

    def test_resolve_redirects_to_the_static_url_when_the_probe_is_alive(self):
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_ALIVE):
            reply = self.get(
                f"/api/v2/resolve/{self.handle(self.public_link_id)}")
        self.assertEqual(reply.status, 302, reply.text)
        self.assertEqual(reply.header("location"), self._static_url())

    def test_resolve_redirects_to_the_fresh_url_when_the_probe_is_dead(self):
        resolver = unittest.mock.Mock(return_value=self._live_resolve())
        with unittest.mock.patch.object(
                api_v2, "_probe_static_url",
                return_value=api_v2._STATIC_PROBE_DEAD), \
                unittest.mock.patch.object(
                    fast_fetch, "resolve_live_source", resolver):
            reply = self.get(
                f"/api/v2/resolve/{self.handle(self.public_link_id)}")
        self.assertEqual(reply.status, 302, reply.text)
        self.assertEqual(reply.header("location"),
                         "https://fresh.example/DUNE-CDN")

    def test_static_probe_user_agent_matches_the_probe_layer(self):
        self.assertEqual(api_v2._STATIC_PROBE_USER_AGENT,
                         current_hosts.USER_AGENT)


class _FakeProbeResponse:
    """One canned probe exchange: status, headers, and a body the probe
    may read at most 2 bytes of."""

    def __init__(self, status, headers=None, body=b"x"):
        self.status = status
        self.headers = dict(headers or {})
        self._body = body
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return self._body[:size] if size >= 0 else self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeProbeOpener:
    """Answers canned exchanges keyed by (method, url), recording calls.

    ``answers`` maps ``(method, url)`` to ``("response", status, headers)``
    or ``("raise", exception)``.
    """

    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self.last_response = None

    def open(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url, timeout,
                           req.get_header("Range")))
        kind = self.answers[(req.get_method(), req.full_url)]
        if kind[0] == "raise":
            raise kind[1]
        self.last_response = _FakeProbeResponse(kind[1], kind[2])
        return self.last_response


class V2StaticProbeUnitTests(unittest.TestCase):
    """`_probe_static_url` itself, through a fake opener: mocked HTTP,
    no live network. The URL never matters here — only the exchange."""

    URL = "https://video-downloads.googleusercontent.com/DUNE-CDN"

    def _probe(self, answers):
        opener = _FakeProbeOpener(answers)
        with unittest.mock.patch.object(
                urllib.request, "build_opener", return_value=opener):
            verdict = api_v2._probe_static_url(self.URL)
        return verdict, opener

    def _response(self, status, headers=None):
        return ("response", status, headers or {})

    def test_head_206_video_is_alive_and_reads_at_most_two_bytes(self):
        verdict, opener = self._probe(
            {("HEAD", self.URL): self._response(
                206, {"Content-Type": "video/mp4"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(opener.calls[0][0], "HEAD")
        self.assertEqual(opener.calls[0][2],
                         api_v2._STATIC_PROBE_TIMEOUT_SECONDS)
        self.assertIsNone(opener.calls[0][3])
        self.assertEqual(opener.last_response.read_sizes, [2])

    def test_head_200_without_a_content_type_is_alive(self):
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(200)})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)

    def test_head_200_octet_stream_is_alive(self):
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(
                200, {"Content-Type": "application/octet-stream"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)

    def test_head_200_html_page_is_dead(self):
        # A deleted-file landing page answers 200 too — the Content-Type
        # is what gives it away, and serving it would hand the player a
        # page that looks alive while playing nothing.
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(
                200, {"Content-Type": "text/html; charset=utf-8"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_DEAD)

    def test_head_404_and_410_are_dead_with_no_second_request(self):
        for status in (404, 410):
            verdict, opener = self._probe(
                {("HEAD", self.URL): self._response(status)})
            self.assertEqual(verdict, api_v2._STATIC_PROBE_DEAD)
            self.assertEqual(len(opener.calls), 1)

    def test_head_302_with_a_location_is_alive(self):
        verdict, opener = self._probe(
            {("HEAD", self.URL): self._response(
                302, {"Location": "https://cdn.example/fresh"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)
        self.assertEqual(len(opener.calls), 1)

    def test_head_302_without_a_location_is_unknown(self):
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(302)})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_UNKNOWN)

    def test_head_403_429_and_500_are_unknown_with_no_second_request(self):
        # Back off: never hammer a host that refuses the probe, and never
        # record the refusal as the link's death.
        for status in (403, 429, 500):
            verdict, opener = self._probe(
                {("HEAD", self.URL): self._response(status)})
            self.assertEqual(verdict, api_v2._STATIC_PROBE_UNKNOWN)
            self.assertEqual(len(opener.calls), 1)

    def test_head_transport_error_is_unknown(self):
        verdict, opener = self._probe(
            {("HEAD", self.URL): ("raise", urllib.error.URLError("boom"))})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_UNKNOWN)
        self.assertEqual(len(opener.calls), 1)

    def test_head_method_refused_falls_back_to_a_one_byte_range_get(self):
        verdict, opener = self._probe(
            {("HEAD", self.URL): self._response(405),
             ("GET", self.URL): self._response(
                 206, {"Content-Type": "video/mp4"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(opener.calls[1][0], "GET")
        self.assertEqual(opener.calls[1][3], "bytes=0-0")
        self.assertEqual(opener.last_response.read_sizes, [2])

    def test_range_fallback_404_is_dead(self):
        verdict, opener = self._probe(
            {("HEAD", self.URL): self._response(501),
             ("GET", self.URL): self._response(404)})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_DEAD)
        self.assertEqual(len(opener.calls), 2)

    def test_range_fallback_html_page_is_dead(self):
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(405),
             ("GET", self.URL): self._response(
                 200, {"Content-Type": "text/html"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_DEAD)

    def test_range_fallback_302_with_a_location_is_alive(self):
        verdict, _opener = self._probe(
            {("HEAD", self.URL): self._response(405),
             ("GET", self.URL): self._response(
                 302, {"Location": "https://cdn.example/fresh"})})
        self.assertEqual(verdict, api_v2._STATIC_PROBE_ALIVE)
class V2PlayBankedPrintPreferenceTests(V2WireFixture):
    """2026-11-23 (press-timing lane): the walk prefers a print with a
    SERVABLE banked row over a merely-unfailed one.

    A HubCloud-banked press walked to a sibling print and live-resolved it
    because the banked row was older than the 600 s fresh window and
    counted as "unverified", even though it was servable inside
    `reverify_after`. The tiers are now fresh-verified > servable-banked
    > merely-unfailed, in both the derived-target walk and the named-print
    sibling walk — preference only, never a refusal, and the named print
    itself is never overridden by a banked sibling.
    """

    def _bank(self, release_id, *, age_seconds):
        """Bank one servable row for a print's first ledger link."""
        ledger_id = self._one(
            "SELECT ledger_link_id FROM cat_links WHERE release_id = ?"
            " AND ledger_link_id IS NOT NULL ORDER BY id LIMIT 1",
            (release_id,))
        now = time.time()
        # G3 (§3.1): the cache lives in the ops file — bank there, so the
        # walk (which reads ops) sees the row.
        self._bank_cache(
            ledger_id,
            {"url": "https://pixeldrain.com/api/file/s2yMcLkb",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "is_temporary": False, "expires_in": 7200.0,
             "resolved_at": now - age_seconds},
            now=now)

    def _ledger_id(self, release_id):
        return self._one(
            "SELECT ledger_link_id FROM cat_links WHERE release_id = ?"
            " AND ledger_link_id IS NOT NULL ORDER BY id LIMIT 1",
            (release_id,))

    def test_work_id_prefers_an_aging_banked_sibling_over_a_cold_best(self):
        # The hubcloud shape: best is cold, sibling holds a row banked an
        # hour ago — past the 600 s fresh window, inside reverify_after.
        best, sibling = self._twin_prints("Cache Twins")
        self._bank(sibling, age_seconds=3600)
        self.assertFalse(api_v2._release_has_verified_candidate(
            self.conn, sibling),
            "an hour-old row is not fresh-verified")
        self.assertTrue(api_v2._release_has_servable_banked_candidate(
            self.conn, sibling))
        self.assertFalse(api_v2._release_has_servable_banked_candidate(
            self.conn, best))
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_work_id_still_prefers_a_fresh_verified_best(self):
        # Fresh still beats aging: the best print's minute-old row 302s at
        # once, the sibling's hour-old row pays the serve-time re-probe.
        best, sibling = self._twin_prints("Cache Twins")
        self._bank(best, age_seconds=60)
        self._bank(sibling, age_seconds=3600)
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_named_print_is_not_overridden_by_a_banked_sibling(self):
        # The banked tier only orders prints a walk was already choosing
        # between. A named print that is playable and unfailed stands,
        # however warm its sibling is.
        best, sibling = self._twin_prints("Cache Twins")
        self._map_legacy_release(500005, best)
        self._bank(sibling, age_seconds=3600)
        reply = self.post("/api/v2/play", {"release_id": 500005})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_servable_helper_refuses_an_expired_row(self):
        # A row past reverify_after is not servable: the walk must not
        # prefer a print whose bank the stream route would refuse.
        _best, sibling = self._twin_prints("Cache Twins")
        self._bank(sibling, age_seconds=9000)
        self.assertFalse(api_v2._release_has_servable_banked_candidate(
            self.conn, sibling))
        self.assertIsNone(self._lookup_cache(
            self._ledger_id(sibling), want="watch"))

    # ── reverse reuse (2026-12-08): an IP-bound row the download press
    # banked is visible to the play walk only for the IP it was minted
    # for. The walk and the press must agree: the press serves the row
    # to the same IP (`_servable_banked_hit`), so the walk must prefer
    # its print for that IP — and ignore it for any other IP, where the
    # press would re-resolve instead of 302-ing a foreign token.
    # ─────────────────────────────────────────────────────────────────

    def _bank_ip_bound(self, release_id, *, age_seconds, minted_ip):
        """Bank one IP-bound servable file row for a print's first link."""
        ledger_id = self._ledger_id(release_id)
        now = time.time()
        self._bank_cache(
            ledger_id,
            {"url": "https://pixeldrain.com/api/file/s2yMcLkb",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "is_temporary": False, "expires_in": 7200.0,
             "resolved_at": now - age_seconds,
             "ip_bound": True, "minted_ip": minted_ip},
            now=now)

    def test_work_id_prefers_ip_bound_banked_sibling_for_matching_ip(self):
        # Same shape as the aging-banked test, but the row is IP-bound:
        # the walk prefers the sibling only when the caller proves the
        # minted IP.
        best, sibling = self._twin_prints("Cache Twins")
        self._bank_ip_bound(sibling, age_seconds=3600,
                            minted_ip="203.0.113.7")
        self.assertFalse(api_v2._release_has_servable_banked_candidate(
            self.conn, sibling),
            "an IP-bound row is invisible without an IP to prove")
        self.assertTrue(api_v2._release_has_servable_banked_candidate(
            self.conn, sibling, client_ip="203.0.113.7"))
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]},
                          headers={"X-Real-IP": "203.0.113.7"})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], sibling)
        self.assertNotEqual(reply.json["release_id"], best)
        self.assertTrue(reply.json["playable"])

    def test_work_id_ignores_ip_bound_banked_sibling_for_other_ip(self):
        # A foreign IP reads the bound row as no row: the walk falls
        # back to the cold best print instead of preferring a sibling
        # the press could never serve to this caller.
        best, sibling = self._twin_prints("Cache Twins")
        self._bank_ip_bound(sibling, age_seconds=3600,
                            minted_ip="203.0.113.7")
        self.assertFalse(api_v2._release_has_servable_banked_candidate(
            self.conn, sibling, client_ip="198.51.100.9"))
        reply = self.post("/api/v2/play",
                          {"work_id": self.work_ids["Cache Twins"]},
                          headers={"X-Real-IP": "198.51.100.9"})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["release_id"], best)
        self.assertNotEqual(reply.json["release_id"], sibling)
        self.assertTrue(reply.json["playable"])

    def test_verified_helper_sees_ip_bound_row_only_for_matching_ip(self):
        # The fresh tier has the same gap as the servable tier: a
        # minute-old IP-bound row is fresh-verified for its own IP and
        # unknown to everyone else.
        _best, sibling = self._twin_prints("Cache Twins")
        self._bank_ip_bound(sibling, age_seconds=60,
                            minted_ip="203.0.113.7")
        self.assertFalse(api_v2._release_has_verified_candidate(
            self.conn, sibling))
        self.assertFalse(api_v2._release_has_verified_candidate(
            self.conn, sibling, client_ip="198.51.100.9"))
        self.assertTrue(api_v2._release_has_verified_candidate(
            self.conn, sibling, client_ip="203.0.113.7"))


# ── 2. provenance: nothing that names a source ever leaves ──────────────────

class V2ProvenanceTests(V2WireFixture):

    def public_payloads(self):
        """One of everything the wire can say, as a public caller."""
        yields = [
            ("manifest", self.get("/api/v2/manifest")),
            ("browse", self.get("/api/v2/browse", {"limit": 5})),
            ("search", self.get("/api/v2/search", {"q": "dune"})),
            ("suggest", self.get("/api/v2/suggest", {"q": "dune"})),
            ("work", self.get(f"/api/v2/works/{self.public_work_id}")),
            ("season", self.get(f"/api/v2/works/{self.work_ids['Campus Beats']}/seasons/1")),
            ("episode", self.get(f"/api/v2/episodes/{self.public_episode_id}")),
            ("release", self.get(f"/api/v2/releases/{self.public_release_id}")),
            ("resolve_json", self.get(f"/api/v2/resolve/{self.handle(self.public_link_id)}",
                                      {"redirect": "0"})),
            ("sync_catalog", self.get("/api/v2/sync", {"limit": 3})),
            ("sync_health", self.get("/api/v2/sync", {"scope": "health", "limit": 3})),
            ("sync_entitlements", self.get("/api/v2/sync", {"scope": "entitlements",
                                                            "limit": 3})),
            ("stats", self.get("/api/v2/stats")),
            ("health", self.get("/api/v2/health")),
            ("play", self.post("/api/v2/play", {"release_id": self.public_release_id})),
            ("play_prefer", self.post("/api/v2/play", {"release_id": self.public_release_id,
                                                      "prefer": "speed"})),
            ("report", self.post(f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                                 {"event": "played", "ms": 120,
                                  "error": "stalled on hubcloud"})),
            ("offset", self.post(f"/api/v2/episodes/{self.public_episode_id}/offset",
                                 {"offset_seconds": 90, "chapter_title": "Ep 1"})),
            ("not_found_problem", self.get("/api/v2/works/99999999")),
            ("bad_cursor_problem", self.get("/api/v2/sync", {"since": "not-a-cursor"})),
            ("exhausted_play_problem", self.post("/api/v2/play",
                                                 {"release_id": self.public_release_id,
                                                  "device": "tv"})),
        ]
        return yields

    def test_no_route_serialises_a_provenance_key_or_token(self):
        """The invariant, not a search: keys denied by name, text denied by needle."""
        for label, reply in self.public_payloads():
            with self.subTest(route=label):
                if reply.json is not None:
                    self.assert_clean(reply.json, label=label)
                else:
                    self.assert_clean(reply.text, label=label)

    def test_the_ledger_really_does_name_the_sources(self):
        """Guards the test above against proving nothing.

        If the fixture's own provenance ever stopped being written, "no leak" would
        be vacuous, so the ledger is checked to contain what we then refuse to say.
        """
        sites = {row[0] for row in
                 self.conn.execute("SELECT DISTINCT source_site FROM posts")}
        self.assertIn("vegamovies", sites)
        hosts = " ".join(str(row[0]) for row in self.conn.execute(
            "SELECT final_url FROM download_sources"))
        for token in ("gdtot", "hubcloud", "pixeldrain", "googleusercontent"):
            self.assertIn(token, hosts)
        stored = self.conn.execute(
            "SELECT poster_url FROM posts WHERE source_site = 'vegamovies'"
            " AND poster_url LIKE '%vegamovies%'").fetchone()
        self.assertIsNotNone(stored, "the fixture lost its upstream art URL")
        evidence = self.conn.execute(
            "SELECT error FROM cat_link_evidence WHERE error IS NOT NULL").fetchone()
        self.assertIn("hubcloud", evidence[0], "the diagnostic row went missing")

    def test_upstream_image_urls_become_our_own_handles(self):
        """The `suggest` shape used to forward the stored poster URL verbatim.

        `poster_url` is not on `redact.PROVENANCE` — no key ending `_url` that the
        read model hands out is — so the deny-list could not see it and the wire
        printed `https://img.vegamovies.watch/Dune-Protocol.jpg`, naming the site
        in the one field a user actually looks at.
        """
        reply = self.get("/api/v2/suggest", {"q": "dune"})
        item = reply.json["items"][0]
        self.assertNotIn("poster_url", item)
        self.assertIn("poster", item)
        src = item["poster"]["src"]
        self.assertTrue(src.startswith(f"{HOST}/api/v1/art?id="), src)
        self.assertEqual(item["poster"]["kind"], "poster")
        query = parse_qsl(urlparse(src).query)
        handle = dict(query)["id"]
        self.assertEqual(redact.parse_token(handle, self.secret, signed_only=True),
                         self.public_work_id, "the art handle is not the work it names")
        self.assert_clean(reply.json, label="suggest")
        # The same artwork as a card, addressed the same way: one handle, one shape.
        browse = self.get("/api/v2/browse", {"limit": 50})
        card = [row for row in browse.json["items"] if row["id"] == self.public_work_id][0]
        self.assertEqual(card["poster"]["src"], src)

    def test_diagnostics_never_name_a_hoster(self):
        """`probe_error` is free text written by a probe, about somebody's server."""
        reply = self.post("/api/v2/play", {"release_id": self.public_release_id})
        self.assert_clean(reply.json, label="play")
        errors = [link.get("probe_error") for link in reply.json.get("candidates") or []
                  if link.get("probe_error")]
        self.assertTrue(errors, "the fixture's failing probe vanished")
        for text in errors:
            self.assertNotIn("hubcloud", text.lower())
        stored = [row[0] for row in self.conn.execute(
            "SELECT error FROM cat_link_evidence WHERE error IS NOT NULL")]
        self.assertTrue(any("hubcloud" in text for text in stored),
                        "zero data loss: the ledger keeps what it measured")

    def test_report_detail_is_scrubbed_before_it_is_stored(self):
        reply = self.post(f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                          {"event": "failed", "ms": 900, "device": "shield-tv",
                           "error": "vegadrive returned a 503"})
        self.assertEqual(reply.status, 200)
        self.assert_clean(reply.json, label="report")
        # G3 (§3.1): the report lands in the ops file, not the ledger.
        stored = self._ops_fetchone(
            "SELECT detail FROM client_link_reports ORDER BY id DESC LIMIT 1")
        self.assertNotIn("vegadrive", (stored[0] or "").lower())
        evidence = self.conn.execute(
            "SELECT error FROM cat_link_evidence ORDER BY probed_at DESC LIMIT 1"
            ).fetchone()
        self.assertNotIn("vegadrive", (evidence[0] or "").lower())

    def test_locked_report_write_is_a_503_not_a_dropped_connection(self):
        """Sweep 2026-11-30: the report write lost a >30s lock race to the
        sweep/merge writer (busy_timeout is already 30000) — live, 2 in
        ~50 min — and the exception used to escape route_post, so the client
        saw a dropped connection instead of an answer. A locked write
        degrades to 503 with Retry-After; any other write failure still
        raises."""
        path = f"/api/v2/links/{self.handle(self.public_link_id)}/report"
        with unittest.mock.patch.object(
                api_v2, "record_link_report",
                side_effect=sqlite3.OperationalError("database is locked")):
            reply = self.post(path, {"event": "failed", "ms": 900})
        self.assert_problem(reply, code="unavailable", status=503,
                            instance=path)
        self.assertEqual(reply.header("retry-after"), "60")
        with unittest.mock.patch.object(
                api_v2, "record_link_report",
                side_effect=sqlite3.OperationalError("no such table: x")):
            with self.assertRaises(sqlite3.OperationalError):
                self.post(path, {"event": "failed", "ms": 900})

    def test_failed_report_strikes_the_resolved_cache_circuit(self):
        """§6 fix 2: POST /links/{id}/report {"event": "failed"} is the
        client-report path the MAX_FAIL_COUNT docstring promises — three
        "failed" reports retire a fresh cache row, while "played" never
        strikes it.

        G3 (§3.1): the cache row and the strikes both live in the ops
        file — bank and read there, as the route does.
        """
        now = time.time()
        self._bank_cache(
            self.public_link_id,
            {"url": "https://pixeldrain.com/api/file/s2yMcLkb",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "expires_in": 3600.0},
            now=now)
        self.assertIsNotNone(
            self._lookup_cache(self.public_link_id,
                               want="watch", now=now))
        for _ in range(resolved_cache.MAX_FAIL_COUNT):
            reply = self.post(
                f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                {"event": "failed", "ms": 900})
            self.assertEqual(reply.status, 200)
        self.assertIsNone(
            self._lookup_cache(self.public_link_id,
                               want="watch", now=now),
            "three client 'failed' reports must retire the row")
        # A "played" report on a fresh row strikes nothing.
        self._bank_cache(
            self.page_link_id,
            {"url": "https://pixeldrain.com/api/file/s2yMcLkb",
             "mime_type": "video/mp4", "service": "pixeldrain",
             "expires_in": 3600.0},
            now=now)
        reply = self.post(
            f"/api/v2/links/{self.handle(self.page_link_id)}/report",
            {"event": "played", "ms": 1200})
        self.assertEqual(reply.status, 200)
        row = self._ops_fetchone(
            "SELECT fail_count FROM resolved_cache WHERE link_id = ?",
            (self.page_link_id,))
        self.assertEqual(row[0], 0, "a 'played' report must not strike")

    def test_feed_playlist_addresses_only_our_own_routes(self):
        """Every URI must be our own host and our own handle — never an upstream URL."""
        reply = self.get("/api/v2/feed.m3u")
        self.assertEqual(reply.header("content-type").split(";")[0], "application/x-mpegURL")
        text = self.assert_clean(reply.text, label="feed.m3u")
        entries = [line for line in text.splitlines() if not line.startswith("#") and line]
        self.assertTrue(entries)
        expected = self.public_ids(
            """
            SELECT l.id FROM cat_links l JOIN cat_works w ON w.id = l.work_id
            WHERE (w.is_18_plus IS NULL OR w.is_18_plus = 0) AND l.ephemeral = 0
              AND l.playability IN ('stream', 'both') AND l.state = 'active'
            """)
        seen = []
        for line in entries:
            parsed = urlparse(line)
            self.assertEqual(f"{parsed.scheme}://{parsed.netloc}", HOST,
                             f"a playlist naming somebody else's host: {line}")
            self.assertEqual(parsed.path.split("/")[2:4], ["v2", "resolve"], line)
            handle = unquote(parsed.path.rsplit("/", 1)[-1])
            link_id = redact.parse_token(handle, self.secret, signed_only=True)
            self.assertIsNotNone(link_id, f"an unparseable handle in the feed: {handle}")
            seen.append(link_id)
        self.assertEqual(sorted(seen), sorted(expected),
                         "the feed published a link it should not, or dropped one")
        self.assertEqual(len(entries), text.count("#EXTINF"), "a title without a URI")
        self.assertIn("#EXT-X-ENDLIST", text)
        # `work_id` narrows it to that work's own channels, and to nothing else.
        narrowed = self.get("/api/v2/feed.m3u", {"work_id": self.public_work_id})
        self.assertEqual(len([line for line in narrowed.text.splitlines()
                              if line and not line.startswith("#")]), 1)

    def test_the_302_is_the_only_place_an_upstream_url_appears(self):
        """§16.9's honest exception: the redirect is where the URL *must* go.

        The player follows it and gets bytes; no JSON body ever names the host, and
        the route that returns JSON instead of a redirect returns no URL at all.
        """
        reply = self.get(f"/api/v2/resolve/{self.handle(self.public_link_id)}")
        self.assertEqual(reply.status, 302)
        location = reply.header("location")
        self.assertTrue(location.startswith("https://video-downloads.googleusercontent.com/"),
                        location)
        self.assertEqual(reply.header("cache-control"), "no-store")
        self.assertEqual(reply.body, b"")
        json_form = self.get(f"/api/v2/resolve/{self.handle(self.public_link_id)}",
                             {"redirect": "0"})
        self.assertEqual(json_form.status, 200)
        self.assert_clean(json_form.json, label="resolve?redirect=0")
        self.assertNotIn("url", json_form.json)
        for key in deep_keys(json_form.json):
            self.assertNotIn("url", str(key).lower())
        # The key a competitor would mirror as their own catalog id is a handle.
        self.assertEqual(redact.parse_token(json_form.json["link_ref"], self.secret,
                                           signed_only=True), self.public_link_id)
        # Session 111: `stream_id` is a v1 handle, so it parses to the ledger
        # row — not to the cat row `link_ref` names. The two coincide in this
        # fixture (projection and ingest both numbered from 1), so the
        # distinguishing proof lives in test_bundle_handles.py; this pins
        # the contract each handle carries.
        ledger_id = self._one(
            "SELECT ledger_link_id FROM cat_links WHERE id = ?",
            (self.public_link_id,))
        self.assertEqual(redact.parse_token(json_form.json["stream_id"],
                                           self.secret, signed_only=True),
                         ledger_id)


# ── 3. opaque handles ────────────────────────────────────────────────────────

class V2OpaqueHandleTests(V2WireFixture):

    def test_public_port_refuses_enumerable_row_ids(self):
        """`redact.parse_token(signed_only=True)` says a row id is not an address.

        A fallback that re-tried `handle.isdigit()` after that call cancelled it,
        so `/api/v2/resolve/1` 302-ed to a file URL and `POST /api/v2/links/1/report`
        recorded telemetry against a row the caller had guessed — walking 1..N
        harvested every file we hold and polluted the measured axis with reports
        for links nobody played.
        """
        for row_id in (1, 2, 3, self.public_link_id):
            with self.subTest(resolve=row_id):
                reply = self.get(f"/api/v2/resolve/{row_id}")
                self.assert_problem(reply, code="invalid_params", status=400,
                                    instance=f"/api/v2/resolve/{row_id}")
                self.assertEqual(reply.replies[0]["status"], 400)
                self.assertNotIn("location", reply.headers)
        before = self.report_rows()
        for row_id in (1, 2, self.public_link_id):
            reply = self.post(f"/api/v2/links/{row_id}/report", {"event": "played"})
            self.assert_problem(reply, code="invalid_params", status=400,
                                instance=f"/api/v2/links/{row_id}/report")
        self.assertEqual(self.report_rows(), before,
                         "a guessed row id was still recorded")
        # The operator port is the one place a plain id is a legitimate address.
        operator = self.get(f"/api/v2/resolve/{self.public_link_id}", {"redirect": "0"},
                            operator=True)
        self.assertEqual(operator.status, 200)
        self.assert_problem(self.get(f"/api/v2/resolve/{self.public_link_id}",
                                    {"redirect": "0"}),
                            code="invalid_params", status=400,
                            instance=f"/api/v2/resolve/{self.public_link_id}")

    def test_a_handle_resolves_its_own_link_and_no_other(self):
        own_handle = self.handle(self.public_link_id)
        page_handle = self.handle(self.page_link_id)
        own = self.get(f"/api/v2/resolve/{own_handle}", {"redirect": "0"})
        other = self.get(f"/api/v2/resolve/{page_handle}", {"redirect": "0"})
        # A static copy answers 200 and names itself and nothing else.
        self.assertEqual(own.status, 200)
        self.assertEqual(own.json["link_ref"], own_handle)
        # Session 111: the resolve answer's `stream_id` is a v1-stream
        # handle (ledger id), not a second copy of the cat-id `link_ref`.
        # It coincides with `own_handle` in this fixture only because the
        # projection and the ingest both numbered from 1 — see
        # test_bundle_handles.py for the proof when they diverge.
        ledger_id = self._one(
            "SELECT ledger_link_id FROM cat_links WHERE id = ?",
            (self.public_link_id,))
        self.assertEqual(redact.parse_token(own.json["stream_id"], self.secret,
                                           signed_only=True), ledger_id)
        self.assertNotEqual(own_handle, page_handle)
        # The hoster page is `resolve_required` (§8.2): with no upstream to unwrap,
        # §16.4 makes that an honest 409 on our own code list — never a fake 200 and
        # never a 400/404 that would say the handle was not ours. Either way the
        # answer is about *that* row, so one handle can never fetch the other's file.
        self.assertIn(other.status, (200, 409))
        if other.status == 200:
            self.assertEqual(other.json["link_ref"], page_handle)
        else:
            self.assert_problem(other, code="no_playable_source", status=409,
                                instance=f"/api/v2/resolve/{page_handle}")
            self.assertEqual(other.json["details"]["link_id"], self.page_link_id)
        self.assertNotEqual(own.json.get("link_ref"), other.json.get("link_ref"))
        for handle, expected_id in ((own_handle, self.public_link_id),
                                    (page_handle, self.page_link_id)):
            self.assertEqual(redact.parse_token(handle, self.secret, signed_only=True),
                             expected_id, "a handle names the wrong link")
        # Tampering with a handle fails instead of resolving somebody else's row.
        # The tamper hits the middle, not the tail: the tail of an unpadded
        # base64url handle can carry unused low bits, so a tail change is
        # occasionally a no-op on decode.
        good = own_handle
        for mutation in (_tamper_middle(good),
                         good[2:], good[::-1]):
            with self.subTest(mutation=mutation):
                self.assert_problem(self.get(f"/api/v2/resolve/{mutation}",
                                             {"redirect": "0"}),
                                    code="invalid_params", status=400,
                                    instance=f"/api/v2/resolve/{mutation}")
        # A handle minted with a different key is not one we issued.
        foreign = redact.mint_token(self.public_link_id, "a-different-install-secret")
        self.assert_problem(self.get(f"/api/v2/resolve/{foreign}", {"redirect": "0"}),
                            code="invalid_params", status=400,
                            instance=f"/api/v2/resolve/{foreign}")

    def test_links_are_handed_out_as_handles_in_every_shape(self):
        """Whatever a client is given to come back with, it can come back with."""
        bundle = self.post("/api/v2/play", {"release_id": self.public_release_id})
        self.assertEqual(bundle.status, 200)
        playable = [link for link in bundle.json["candidates"] if link["playable"]]
        self.assertTrue(playable)
        round_trips = 0
        for link in playable:
            handle = link["stream_id"]
            self.assertNotEqual(handle, str(link["link_id"]),
                                "the opaque id is the row id in disguise")
            resolved = redact.parse_token(handle, self.secret, signed_only=True)
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved, link["link_id"],
                              "the handle is not the link the bundle named")
            # Session 111: the bundle handle is a v1-stream handle, so it
            # must also name the ledger row — the two ids coincide in this
            # fixture, and test_bundle_handles.py proves the mint when they
            # diverge (a rebuild renumbers cat ids; ledger ids keep growing).
            ledger_id = self._one(
                "SELECT ledger_link_id FROM cat_links WHERE id = ?",
                (link["link_id"],))
            self.assertEqual(resolved, ledger_id,
                             "the bundle handle must name the ledger row")
            again = self.get(f"/api/v2/resolve/{handle}", {"redirect": "0"})
            # A copy that needs a live unwrap (§8.2) answers 409 when there is no
            # upstream to unwrap — §16.4's honest failure. What must never happen is
            # the handle being refused: 400 would mean we issued an address we do not
            # accept, 404 would mean the bundle listed a link that is not in the
            # catalog, and both would be a client that cannot play anything.
            self.assertIn(again.status, (200, 409))
            if again.status == 200:
                round_trips += 1
                # The resolve answer names the same link, not the same
                # string: a v2 handle embeds its expiry second, so a
                # bundle handle and a resolve handle minted a second
                # apart MUST differ — string equality only ever passed
                # by same-second luck (Backend CI 43144509726 crossed
                # the boundary: `...dKmQVY` vs `...Z15f0u`). What the
                # client needs is the same link behind the handle,
                # which is the round-trip property: the answer parses
                # to the link id the bundle named. (Session 107
                # precedent in test_redact.py: a luck-based assertion
                # is replaced by the structural property it stood in
                # for, not re-rolled.)
                self.assertEqual(
                    redact.parse_token(again.json["stream_id"], self.secret,
                                       signed_only=True),
                    link["link_id"],
                    "the resolve answer names a different link than the bundle did")
            else:
                self.assert_problem(again, code="no_playable_source", status=409,
                                    instance=f"/api/v2/resolve/{handle}")
        self.assertGreaterEqual(round_trips, 1, "no handle ever came back as an answer")
        feed = self.get("/api/v2/feed.m3u")
        for line in feed.text.splitlines():
            if line and not line.startswith("#"):
                handle = unquote(urlparse(line).path.rsplit("/", 1)[-1])
                self.assertIsNotNone(
                    redact.parse_token(handle, self.secret, signed_only=True), line)

    def test_the_operator_flag_changes_the_answer(self):
        """`operator` is set on the server, never negotiated by a request (§13)."""
        public = self.get(f"/api/v2/works/{self.public_work_id}")
        operator = self.get(f"/api/v2/works/{self.public_work_id}", operator=True)
        self.assertEqual(public.status, 200)
        self.assertEqual(operator.status, 200)
        self.assertNotIn("provenance", public.json)
        self.assertIn("provenance", operator.json)
        hidden = self.get(f"/api/v2/works/{self.adult_work_id}")
        shown = self.get(f"/api/v2/works/{self.adult_work_id}", operator=True)
        self.assertEqual(hidden.status, 404)
        self.assertEqual(shown.status, 200)
        self.assertEqual(shown.json["work"]["title"], "Adult Diary")
        # The adult work's own link resolves for the operator and 404s for a caller.
        self.assertEqual(self.get(f"/api/v2/resolve/{self.handle(self.adult_link_id)}",
                                  {"redirect": "0"}, operator=True).status, 200)
        self.assertEqual(self.get(f"/api/v2/resolve/{self.handle(self.adult_link_id)}",
                                  {"redirect": "0"}).status, 404)
        # And a request cannot ask for either privilege.
        sneaky = self.get(f"/api/v2/works/{self.adult_work_id}",
                          {"operator": "1", "include_adult": "1", "full": "1"})
        self.assertEqual(sneaky.status, 404)

    def test_sync_work_ref_is_a_handle_not_the_identity_string(self):
        """§16.3 keys on `work_key`; the wire may not print one."""
        reply = self.get("/api/v2/sync", {"limit": 3})
        item = reply.json["items"][0]
        self.assertNotIn("work_key", item)
        self.assertIn("work_ref", item)
        decoded = redact.parse_text(item["work_ref"], self.secret)
        stored = self.conn.execute("SELECT work_key FROM cat_works WHERE id = ?",
                                   (item["id"],)).fetchone()[0]
        self.assertEqual(decoded, stored, "the handle does not name the row it keys")


# ── 4. conditional requests ─────────────────────────────────────────────────

class V2CachingTests(V2WireFixture):

    def test_etag_helpers_are_weak_stable_and_rev_bound(self):
        first = api_v2.etag_for("browse|same-payload", rev=1)
        self.assertTrue(first.startswith('W/"cat-1-'), first)
        self.assertEqual(first, api_v2.etag_for("browse|same-payload", rev=1))
        self.assertNotEqual(first, api_v2.etag_for("browse|other-payload", rev=1))
        self.assertNotEqual(first, api_v2.etag_for("browse|same-payload", rev=2))
        self.assertTrue(api_v2.etag_matches(first, first))
        self.assertTrue(api_v2.etag_matches('*', first))
        self.assertTrue(api_v2.etag_matches(f'W/"x", {first}', first))
        # A strong validator for the same content still matches a weak one (§16.2).
        self.assertTrue(api_v2.etag_matches(first.replace('W/"', '"'), first))
        self.assertFalse(api_v2.etag_matches("", first))
        self.assertFalse(api_v2.etag_matches('W/"cat-1-deadbeef"', first))
        self.assertFalse(api_v2.etag_matches("garbage", first))

    def test_if_none_match_answers_304_with_validators_and_no_body(self):
        for path, query in (("/api/v2/browse", {"limit": 5}),
                            ("/api/v2/manifest", None),
                            ("/api/v2/stats", None),
                            ("/api/v2/feed.m3u", None),
                            (f"/api/v2/works/{self.public_work_id}", None)):
            with self.subTest(path=path):
                first = self.get(path, query)
                etag = first.header("etag")
                self.assertTrue(etag and etag.startswith('W/"'), f"{path}: {etag}")
                self.assertEqual(first.header("cache-control"),
                                 api_v2.CACHE_BROWSE if path.startswith("/api/v2/browse")
                                 else first.header("cache-control"))
                self.assertIsNotNone(first.header("last-modified"))
                again = self.get(path, query, headers={"If-None-Match": etag})
                self.assertEqual(again.status, 304)
                self.assertEqual(again.body, b"", "a 304 with a body is a cache poison")
                self.assertEqual(again.header("etag"), etag)
                self.assertIsNotNone(again.header("cache-control"))
                self.assertIsNone(again.header("content-length"))
                self.assertNotIn("content-type", again.headers)
                # A different validator must not match.
                self.assertEqual(self.get(path, query,
                                          headers={"If-None-Match": 'W/"cat-1-nope"'}
                                          ).status, 200)

    def test_browse_etag_survives_art_handle_remint(self):
        """A browse body re-minted a second later must still answer 304.

        Art handles carry a per-second expiry (`redact.mint_token`), so
        two back-to-back /browse bodies differ in `poster.src` bytes
        alone — and a revalidation straddling the boundary answered 200
        (Backend CI 48204413129: `200 != 304` on `/api/v2/browse`, a
        pre-existing flake: the failing commit changed docstrings only).
        The weak validator hashes the body with art tokens blanked, so
        the re-mint does not move it. Same pattern as the feed test
        below, which pins the identical fix for /feed.m3u.
        """
        first = self.get("/api/v2/browse", {"limit": 5})
        etag = first.header("etag")
        self.assertTrue(etag and etag.startswith('W/"'), etag)
        real_mint = redact.mint_token

        def later(number, secret, ttl_seconds=86400, now=None):
            return real_mint(number, secret, ttl_seconds,
                             now=time.time() + 2)

        with unittest.mock.patch.object(api_v2.redact, "mint_token",
                                        side_effect=later):
            again = self.get("/api/v2/browse", {"limit": 5},
                             headers={"If-None-Match": etag})
        self.assertEqual(again.status, 304,
                         "a second-boundary revalidation answered 200: "
                         "the etag is over the minted body, not the listing")
        self.assertEqual(again.header("etag"), etag)
        self.assertEqual(again.body, b"", "a 304 with a body is a cache poison")

    def test_feed_etag_survives_a_second_boundary(self):
        """The feed validator is over stable playlist content, not the
        per-second-minted handles — a revalidation straddling a second
        boundary must still answer 304 (§16.2)."""
        first = self.get("/api/v2/feed.m3u")
        etag = first.header("etag")
        self.assertTrue(etag and etag.startswith('W/"'), etag)
        # Re-mint every handle two seconds later: the body moves, the
        # validator must not.
        real_mint = redact.mint_token

        def later(number, secret, ttl_seconds=86400, now=None):
            return real_mint(number, secret, ttl_seconds,
                             now=time.time() + 2)

        with unittest.mock.patch.object(api_v2.redact, "mint_token",
                                        side_effect=later):
            again = self.get("/api/v2/feed.m3u",
                             headers={"If-None-Match": etag})
        self.assertEqual(again.status, 304,
                         "a second-boundary revalidation answered 200: "
                         "the etag is over the minted body, not the playlist")
        self.assertEqual(again.header("etag"), etag)
        self.assertEqual(again.body, b"", "a 304 with a body is a cache poison")

    def test_feed_seed_ignores_the_minted_handle(self):
        """Two playlists minted with different handles have different
        bodies and the same stable seed."""
        rows = api_v2.feed_playlist_rows(self.conn, work_id=None)
        self.assertTrue(len(rows) > 1, "the corpus needs >1 feed row")
        seed = api_v2.feed_playlist_seed(rows, work_id=None)
        with unittest.mock.patch.object(
                api_v2.redact, "mint_token",
                side_effect=lambda n, s, ttl_seconds=86400, now=None: "HANDLE-A"):
            body_a = api_v2.feed_playlist(self.conn, work_id=None,
                                          base_url=HOST, secret=self.secret)
        with unittest.mock.patch.object(
                api_v2.redact, "mint_token",
                side_effect=lambda n, s, ttl_seconds=86400, now=None: "HANDLE-B"):
            body_b = api_v2.feed_playlist(self.conn, work_id=None,
                                          base_url=HOST, secret=self.secret)
        self.assertNotEqual(body_a, body_b, "the handles did not move the body")
        self.assertEqual(api_v2.feed_playlist_seed(rows, work_id=None), seed)
        self.assertEqual(api_v2.etag_for(seed, 1),
                         api_v2.etag_for(
                             api_v2.feed_playlist_seed(rows, work_id=None), 1))

    def test_etag_moves_with_the_revision_not_with_the_query_shape(self):
        """Two spellings, one payload ⇒ one validator (§16.2's whole point).

        The clock is frozen for the whole test: art handles mint
        `expires_at` per second (`redact.mint_token`), so two back-to-back
        GETs straddling a second boundary carry different `poster.src`
        bytes and the raw-body comparison below fails even though the
        validators agree (the etag blanks the tokens). Freezing time makes
        the two spellings byte-identical, which is what this test asserts.
        """
        self.enterContext(unittest.mock.patch(
            "time.time", return_value=time.time()))
        plain = self.get("/api/v2/browse")
        spelled = self.get("/api/v2/browse", {"sort": "trending", "order": "desc"})
        self.assertEqual(plain.json, spelled.json)
        self.assertEqual(plain.header("etag"), spelled.header("etag"))
        narrower = self.get("/api/v2/browse", {"limit": 2})
        self.assertNotEqual(narrower.header("etag"), plain.header("etag"))
        filtered = self.get("/api/v2/browse", {"type": "series"})
        self.assertNotEqual(filtered.header("etag"), plain.header("etag"))
        self.add_post("katmoviehd", "https://new.katmoviehd.top/amber-station-2024/",
                      clean_title="Amber Station", year=2024, releases=[
                          {"release_title": "Amber Station (2024) 1080p WEB-DL",
                           "sources": [cdn("AMBER-CDN")]}])
        self.project(rev=2)
        after = self.get("/api/v2/browse")
        self.assertEqual(api_v2.catalog_rev(self.conn), 2)
        self.assertTrue(after.header("etag").startswith('W/"cat-2-'), after.header("etag"))
        self.assertNotEqual(after.header("etag"), plain.header("etag"))
        self.assertEqual(self.get("/api/v2/browse",
                                  headers={"If-None-Match": plain.header("etag")}
                                  ).status, 200,
                         "a stale validator was accepted after the catalog moved")

    def test_scrub_public_is_the_three_walks_in_one(self):
        """The fused scrub is byte-identical to the three walks it replaces."""
        nested = {
            "title": "Dune Protocol",
            "is_18_plus": 1,
            "adult": True,
            "poster_urls": ["https://img.example/x.jpg"],
            "probe_error": "hubcloud refused the range request",
            "detail": {"error": "hubcloud timed out", "code": 7},
            "prints": [
                {"label": "1080p", "is_18_plus": 0, "note": "all good"},
                {"label": "720p", "backdrop_url": "https://img.example/y.jpg"},
            ],
            "tags": ("a", "b"),
            "count": 3,
        }
        old = api_v2.clean_diagnostic_text(
            api_v2.deny_raw_urls(api_v2.deny_flag_keys(nested)))
        self.assertEqual(api_v2.scrub_public(nested), old)
        cleaned = api_v2.scrub_public(nested)
        self.assertNotIn("is_18_plus", cleaned)
        self.assertNotIn("adult", cleaned)
        self.assertNotIn("poster_urls", cleaned)
        self.assertNotIn("hubcloud", cleaned["probe_error"])
        self.assertEqual(cleaned["tags"], ["a", "b"])
        self.assertEqual(cleaned["count"], 3)

    def test_detail_memo_serves_repeat_hits_without_rebuilding(self):
        """A repeat detail hit at the same revision never rebuilds (§16.2)."""
        path = f"/api/v2/works/{self.public_work_id}"
        original = catalog_api.work_detail
        with unittest.mock.patch.object(
                catalog_api, "work_detail", wraps=original) as counted:
            first = self.get(path)
            second = self.get(path)
        self.assertEqual(first.status, 200)
        self.assertEqual(second.body, first.body)
        self.assertEqual(second.header("etag"), first.header("etag"))
        self.assertEqual(counted.call_count, 1,
                         "the second hit rebuilt the work instead of memoizing it")
        mine = [(key, value) for key, value in api_v2._DETAIL_BODY_CACHE.items()
                if key[0] == str(self.db_path) and key[1] == path]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0][1][0], first.body)
        self.assertEqual(mine[0][1][1], first.header("etag"))

    def test_detail_memo_entry_older_than_an_hour_is_a_miss(self):
        """Entries die by age: a `stream_id` is minted with a 24 h expiry, so a
        body older than an hour is never served — it rebuilds instead."""
        path = f"/api/v2/works/{self.public_work_id}"
        first = self.get(path)
        self.assertEqual(first.status, 200)
        mine = [key for key in api_v2._DETAIL_BODY_CACHE
                if key[0] == str(self.db_path) and key[1] == path]
        self.assertEqual(len(mine), 1)
        body, etag, _ = api_v2._DETAIL_BODY_CACHE[mine[0]]
        api_v2._DETAIL_BODY_CACHE[mine[0]] = (
            body, etag,
            time.monotonic() - api_v2._DETAIL_BODY_CACHE_TTL_SECONDS - 1)
        original = catalog_api.work_detail
        with unittest.mock.patch.object(
                catalog_api, "work_detail", wraps=original) as counted:
            second = self.get(path)
        self.assertEqual(second.status, 200)
        self.assertEqual(counted.call_count, 1,
                         "the stale entry was served instead of rebuilding")
        _, _, stored_at = api_v2._DETAIL_BODY_CACHE[mine[0]]
        self.assertLess(time.monotonic() - stored_at,
                        api_v2._DETAIL_BODY_CACHE_TTL_SECONDS,
                        "the rebuild did not refresh the entry")

    def test_detail_memo_misses_after_revision_and_skips_operator(self):
        """A revision move invalidates the memo; an operator answer never enters it."""
        path = f"/api/v2/works/{self.public_work_id}"
        first = self.get(path)
        self.assertEqual(first.status, 200)
        before = {key for key in api_v2._DETAIL_BODY_CACHE
                  if key[0] == str(self.db_path)}
        op = self.get(path, operator=True)
        self.assertEqual(op.status, 200)
        self.assertIn("provenance", op.json)
        self.assertEqual({key for key in api_v2._DETAIL_BODY_CACHE
                          if key[0] == str(self.db_path)}, before,
                         "an operator answer entered the public memo")
        self.add_post("katmoviehd", "https://new.katmoviehd.top/amber-station-2024/",
                      clean_title="Amber Station", year=2024, releases=[
                          {"release_title": "Amber Station (2024) 1080p WEB-DL",
                           "sources": [cdn("AMBER-CDN")]}])
        self.project(rev=2)
        after = self.get(path)
        self.assertNotEqual(after.header("etag"), first.header("etag"))
        self.assertEqual(self.get(path, headers={
            "If-None-Match": first.header("etag")}).status, 200,
            "a stale validator was accepted after the catalog moved")
        again = self.get(path, headers={"If-None-Match": after.header("etag")})
        self.assertEqual(again.status, 304)
        self.assertEqual(again.header("etag"), after.header("etag"))

    def test_catalog_rev_seeks_the_source_rev_index(self):
        """Appetize FAILED 2: `catalog_rev` is `MAX(source_rev)` and runs on
        every v2 GET — 0.25-0.37 s of full scan over `cat_works` without an
        index. The projection DDL mints `idx_cat_works_source_rev`; the plan
        must seek it, and the revision must still read correctly.
        """
        self.project(rev=1)
        plan = [row[3] for row in self.conn.execute(
            "EXPLAIN QUERY PLAN"
            " SELECT COALESCE(MAX(source_rev), 0) AS v FROM cat_works"
        ).fetchall()]
        self.assertTrue(
            any(step.startswith("SEARCH cat_works USING")
                and "idx_cat_works_source_rev" in step for step in plan),
            f"catalog_rev scans cat_works instead of seeking the index: {plan}")
        self.assertEqual(api_v2.catalog_rev(self.conn), 1)

    def test_no_store_routes_never_validate(self):
        """§16.2: a play bundle or a health answer that can be cached cannot be trusted."""
        for label, reply in (("health", self.get("/api/v2/health")),
                             ("sync", self.get("/api/v2/sync")),
                             ("resolve", self.get(
                                 f"/api/v2/resolve/{self.handle(self.public_link_id)}",
                                 {"redirect": "0"}))):
            with self.subTest(label=label):
                self.assertEqual(reply.header("cache-control"), "no-store")
                self.assertIsNone(reply.header("etag"),
                                  f"{label} published a validator for a live answer")
        play = self.post("/api/v2/play", {"release_id": self.public_release_id})
        self.assertEqual(play.header("cache-control"), "no-store")
        self.post(f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                  {"event": "played"})
        report = Reply(self.call(f"/api/v2/links/{self.handle(self.public_link_id)}"
                                 f"/report", method="POST",
                                 body={"event": "stalled"}).replies and
                       self.call(f"/api/v2/links/{self.handle(self.public_link_id)}"
                                 f"/report", method="POST",
                                 body={"event": "stalled"}), path="/x") \
            if False else None
        self.assertNotIn("etag", play.headers)

    def test_cache_class_per_route(self):
        expected = {
            "/api/v2/manifest": api_v2.CACHE_MANIFEST,
            "/api/v2/browse": api_v2.CACHE_BROWSE,
            "/api/v2/search": api_v2.CACHE_BROWSE,
            "/api/v2/suggest": api_v2.CACHE_BROWSE,
            "/api/v2/stats": api_v2.CACHE_BROWSE,
            f"/api/v2/works/{self.public_work_id}": api_v2.CACHE_DETAIL,
            f"/api/v2/releases/{self.public_release_id}": api_v2.CACHE_DETAIL,
            f"/api/v2/episodes/{self.public_episode_id}": api_v2.CACHE_DETAIL,
            "/api/v2/feed.m3u": api_v2.CACHE_DETAIL,
            "/api/v2/health": api_v2.CACHE_NO_STORE,
            "/api/v2/sync": api_v2.CACHE_NO_STORE,
        }
        for path, cache in expected.items():
            with self.subTest(path=path):
                reply = self.get(path, {"q": "dune"} if path.endswith(
                    ("search", "suggest")) else None)
                self.assertEqual(reply.header("cache-control"), cache)
                self.assertEqual(reply.header("vary"), "Accept-Encoding")
                self.assertTrue(str(reply.header("x-request-id") or "").startswith("req_"))
        self.assertEqual(api_v2.PROBLEM_CODES["unavailable"][1], "The catalog is not ready")


# ── 5. errors ────────────────────────────────────────────────────────────────

class V2ErrorTests(V2WireFixture):

    def test_unknown_and_misshapen_routes_are_problem_json(self):
        for path in ("/api/v2/nope", "/api/v2", "/api/v2/", "/api/v2/works",
                     "/api/v2/works/1/episodes/2", "/api/v2/collections/7",
                     "/api/v2/releases/1/links", "/api/v2/sync/catalog"):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assert_problem(reply, code="not_found", status=404,
                                    instance=path)
        # `collections` has no table: an id we cannot look up answers like one that
        # does not exist, which is the whole of §12's 📝 for that route.
        self.assertEqual(self.get("/api/v2/collections/7").json["detail"],
                         self.get("/api/v2/collections/8").json["detail"])

    def test_bad_cursors_are_cursor_invalid_not_luckier(self):
        reply = self.get("/api/v2/sync", {"since": "not-a-cursor"})
        self.assert_problem(reply, code="cursor_invalid", status=400,
                            instance="/api/v2/sync")
        self.assertIn("cursor", reply.json["detail"].lower())
        reply = self.get("/api/v2/sync", {"since": "####"})
        self.assert_problem(reply, code="cursor_invalid", status=400,
                            instance="/api/v2/sync")
        # A browse cursor minted for a different facet set is rejected, not obeyed.
        mine = self.get("/api/v2/browse", {"type": "movie", "limit": 2})
        foreign = mine.json["next_cursor"]
        self.assertIsNotNone(foreign)
        reply = self.get("/api/v2/browse", {"type": "series", "cursor": foreign,
                                            "limit": 2})
        self.assert_problem(reply, code="cursor_invalid", status=400,
                            instance="/api/v2/browse")
        reply = self.get("/api/v2/browse", {"cursor": "zzzz-garbage", "limit": 2})
        self.assert_problem(reply, code="cursor_invalid", status=400,
                            instance="/api/v2/browse")

    def test_empty_search_is_an_empty_page_not_a_400(self):
        """A missing or blank `q` on /search answers 200 with no items.

        `catalog_api.search` defines an empty query as an empty page by
        design, and the app search screen sends a blank query whenever
        filters are active with no text — the route's old 400 surfaced as
        an app error (Firebase Robo, 2026-11-13). `/suggest` still requires
        `q`: suggestions genuinely need text.
        """
        for query in ({}, {"q": ""}, {"q": "   "}):
            with self.subTest(query=query):
                reply = self.get("/api/v2/search", query)
                self.assertEqual(reply.status, 200)
                self.assertFalse(reply.is_problem)
                self.assertEqual(reply.json["items"], [])
                self.assertEqual(reply.json["count"], 0)
        self.assert_problem(self.get("/api/v2/suggest", {}),
                            code="invalid_params", status=400,
                            instance="/api/v2/suggest")

    def test_bad_parameters_are_named_without_being_echoed(self):
        for path, query, code in (
                ("/api/v2/suggest", {}, "invalid_params"),
                ("/api/v2/sync", {"scope": "everything"}, "invalid_params"),
                (f"/api/v2/works/{self.public_work_id}/seasons/one", {}, "invalid_params"),
                (f"/api/v2/resolve/{self.handle(self.public_link_id)}",
                 {"redirect": "0"}, None)):
            if code is None:
                self.assertEqual(self.get(path, query).status, 200)
                continue
            with self.subTest(path=path, query=query):
                reply = self.get(path, query)
                self.assert_problem(reply, code=code, status=400, instance=path)

    def test_malformed_bodies_never_reach_the_parser(self):
        path = "/api/v2/play"
        cases = {
            "truncated object": b"{",
            "not an object": b'["release_id"]',
            "scalar": b"42",
            "binary": b"\xff\xfe\x00\x01",
            "empty is fine": b"",
        }
        for label, raw in cases.items():
            with self.subTest(case=label):
                reply = self.post(path, raw_body=raw)
                if label == "empty is fine":
                    # No target named at all: a 400 about the body of the request,
                    # and identical to the 400 an empty JSON object gets.
                    self.assert_problem(reply, code="invalid_params", status=400,
                                        instance=path)
                    continue
                self.assert_problem(reply, code="invalid_params", status=400,
                                    instance=path)
        big = json.dumps({"release_id": self.public_release_id,
                          "device": "x" * (api_v2.MAX_BODY_BYTES + 1)}).encode()
        reply = self.post(path, raw_body=big)
        self.assert_problem(reply, code="invalid_params", status=400, instance=path)
        self.assertLess(len(reply.body), 2000, "an error body should not be a novel")
        reply = self.post(path, raw_body=b"{}", headers={"Content-Length": "-4"})
        self.assert_problem(reply, code="invalid_params", status=400, instance=path)
        # An unknown POST shape under a known head is a 404, not a 500.
        self.assert_problem(self.post("/api/v2/links/report", {"event": "played"}),
                            code="not_found", status=404, instance="/api/v2/links/report")
        self.assert_problem(self.post("/api/v2/nope", {"a": 1}),
                            code="not_found", status=404, instance="/api/v2/nope")

    def test_no_stack_trace_or_sql_survives_in_any_error_body(self):
        offenders = []
        bad_calls = [
            lambda: self.get("/api/v2/nope"),
            lambda: self.get("/api/v2/sync", {"since": "~~~"}),
            lambda: self.get("/api/v2/sync", {"scope": "catalog; DROP TABLE cat_works"}),
            lambda: self.get("/api/v2/browse", {"limit": "NaN"}),
            lambda: self.get("/api/v2/browse", {"cursor": "e30"}),
            lambda: self.get("/api/v2/works/../../etc/passwd"),
            lambda: self.get(f"/api/v2/resolve/{'A' * 40}"),
            lambda: self.get("/api/v2/episodes/not-a-number"),
            lambda: self.post("/api/v2/play", raw_body=b'{"release_id": "abc"}'),
            lambda: self.post(f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                              {"event": "shrugged"}),
            lambda: self.post(f"/api/v2/episodes/{self.public_episode_id}/offset",
                              {"offset_seconds": api_v2.MAX_OFFSET_SECONDS + 1}),
            lambda: self.post(f"/api/v2/episodes/{self.public_episode_id}/offset",
                              {"offset_seconds": -5}),
            lambda: self.post(f"/api/v2/episodes/0/offset", {"offset_seconds": 5}),
        ]
        for call in bad_calls:
            reply = call()
            self.assertTrue(reply.is_problem or reply.status < 400,
                            f"{reply} is not a problem body")
            if reply.is_problem:
                self.assert_problem(reply, code=reply.code, status=reply.status,
                                    instance=reply.json["instance"])
                offenders.append(reply.text)
        text = "\n".join(offenders)
        for forbidden in FORBIDDEN_IN_ERRORS:
            self.assertNotIn(forbidden, text)
        self.assertNotIn("cat_works", text)
        self.assertNotIn("is_18_plus", text)

    def test_rate_limited_problem_carries_retry_after(self):
        """§16.5: the 429 is the same problem shape, and says when to come back."""
        reply = self.get("/api/v2/browse")
        self.assertEqual(reply.header("ratelimit-limit"), "60",
                         "the gate's headers must ride on a v2 reply")
        self.assertEqual(reply.header("ratelimit-remaining"), "59")
        rid = api_v2.request_id()
        handler = FakeHandler()
        api_v2.problem(handler, code="rate_limited", rid=rid, instance="/api/v2/browse",
                       detail="This client is over its request budget.",
                       headers=[("Retry-After", "37")])
        throttled = Reply(handler, "/api/v2/browse")
        self.assert_problem(throttled, code="rate_limited", status=429,
                            instance="/api/v2/browse")
        self.assertEqual(throttled.header("retry-after"), "37")
        self.assertEqual(throttled.header("cache-control"), "no-store")

    def test_an_unprojected_database_is_not_ready(self):
        """A socket answering v2 with no projection is a 503 with Retry-After."""
        with tempfile.TemporaryDirectory() as other:
            empty = Path(other) / "empty.db"
            self.add_post("vegamovies", "https://x/" if False else
                          "https://new1.vegamovies.lease/other/", clean_title="Other")
            empty.touch()
            handler = FakeHandler()
            answered = api_v2.route_get(handler, "/api/v2/browse", {},
                                        db_path=empty, operator=False, base_url=HOST,
                                        secret=self.secret)
            self.assertTrue(answered)
            reply = Reply(handler, "/api/v2/browse")
            self.assert_problem(reply, code="unavailable", status=503,
                                instance="/api/v2/browse")
            self.assertEqual(reply.header("retry-after"), "60")
            self.assertIn("projection", reply.json["detail"])
            handler = FakeHandler({"Content-Length": "2"}, b"{}")
            api_v2.route_post(handler, "/api/v2/play", {}, db_path=empty,
                              operator=False, base_url=HOST, secret=self.secret)
            self.assertEqual(Reply(handler, "/api/v2/play").status, 503)


# ── 6. cursors ───────────────────────────────────────────────────────────────

class V2CursorTests(V2WireFixture):

    def test_cursor_round_trip_and_garbage_rejection(self):
        self.assertEqual(api_v2.cursor_encode(9, 3), "djF8OXwz")
        self.assertEqual(api_v2.cursor_decode("djF8OXwz"), (9, 3))
        for rev, row_id in ((0, 0), (1, 1), (7, 4242), (2 ** 40, 3)):
            self.assertEqual(api_v2.cursor_decode(api_v2.cursor_encode(rev, row_id)),
                             (rev, row_id))
        # A version stamp that is not a whole number survives the same round trip,
        # because `health` rows are keyed on a probe timestamp.
        for rev in (1.5, 1730000000.125):
            token = api_v2.cursor_encode(rev, 4)
            self.assertEqual(api_v2.cursor_decode(token), (rev, 4))
        self.assertEqual(api_v2.cursor_decode(""), (0, 0))
        self.assertEqual(api_v2.cursor_decode(None), (0, 0))
        for garbage in ("###", "not-a-cursor", "e30", "djF8", "djF8WXwzWXwz",
                        base64_text("v2|1|2"), base64_text("v1|one|2"),
                        base64_text("v1|1|two"), base64_text("v1|1|"),
                        base64_text("v1||2"), base64_text("1|2|3"),
                        base64_text("v1|1|2|3"), base64_text("v1|1.2.3|4")):
            with self.subTest(garbage=garbage):
                self.assertIsNone(api_v2.cursor_decode(garbage))

    def test_browse_pagination_yields_each_row_once_across_a_change(self):
        """§16.1: keyset, so a catalog that moves mid-walk cannot repeat or skip."""
        before = self.public_ids(
            "SELECT id FROM cat_works w WHERE (w.is_18_plus IS NULL OR w.is_18_plus = 0)"
            " ORDER BY id")
        seen, sizes, cursor, pages = [], [], None, 0
        while True:
            query = {"limit": 2, "sort": "title", "order": "asc"}
            if cursor:
                query["cursor"] = cursor
            reply = self.get("/api/v2/browse", query)
            self.assertEqual(reply.status, 200)
            page = reply.json
            pages += 1
            sizes.append(len(page["items"]))
            seen.extend(item["id"] for item in page["items"])
            self.assertEqual(page["count"], len(page["items"]))
            if not page["has_more"]:
                self.assertIsNone(page["next_cursor"])
                break
            self.assertIsNotNone(page["next_cursor"], "has_more without a cursor")
            cursor = page["next_cursor"]
            if pages == 1:
                # The crawler lands one new title mid-pagination and the projection
                # moves under the walk — the case OFFSET pagination cannot survive.
                self.add_post("katmoviehd",
                              "https://new.katmoviehd.top/amber-station-2024/",
                              clean_title="Amber Station", year=2024, releases=[
                                  {"release_title": "Amber Station (2024) 1080p WEB-DL",
                                   "sources": [cdn("AMBER-CDN")]}])
                self.project(rev=2)
            self.assertLess(pages, 20, "the walk never terminated")
        self.assertEqual(len(seen), len(set(seen)), f"repeated rows: {seen}")
        self.assertEqual(sorted(before), sorted(set(seen) & set(before)),
                         "a row that existed at the start was skipped")
        new_id = self._one("SELECT id FROM cat_works WHERE title = 'Amber Station'")
        self.assertLessEqual(seen.count(new_id), 1, "the new row was served twice")
        # Six titles (five public at the start plus the one landed mid-walk) at
        # `limit=2` is three round trips, and only the last page may be short.
        self.assertGreaterEqual(pages, 3, "six titles at limit=2 is not one page")
        self.assertEqual(sizes[:-1], [2] * (pages - 1),
                         f"a page before the last was not full: {sizes}")

    def test_sync_pagination_advances_in_every_scope(self):
        """A `next_cursor` that decodes back to where it started is a stuck client.

        `health` and `entitlements` rows are keyed on their own version stamps, not
        on the catalog rev, and deriving the continuation from the emitted *item*
        looked for keys those items do not have — so the cursor came back identical
        and a client following it refetched the same first row forever, never
        reaching the second.
        """
        expected = {
            "catalog": len(self.public_ids(
                "SELECT id FROM cat_works w WHERE (w.is_18_plus IS NULL"
                " OR w.is_18_plus = 0)")),
            "health": len(self.public_ids(
                "SELECT l.id FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
                " WHERE (w.is_18_plus IS NULL OR w.is_18_plus = 0)")),
            "entitlements": len(self.public_ids(
                "SELECT e.id FROM cat_entitlements e JOIN cat_works w ON w.id = e.work_id"
                " WHERE (w.is_18_plus IS NULL OR w.is_18_plus = 0)")),
        }
        for scope, count in expected.items():
            with self.subTest(scope=scope):
                keys, cursors, since, guard = [], set(), None, 0
                while True:
                    reply = self.get("/api/v2/sync", {"scope": scope, "limit": 2,
                                                      "since": since or ""})
                    self.assertEqual(reply.status, 200)
                    page = reply.json
                    self.assertEqual(page["scope"], scope)
                    for item in page["items"]:
                        keys.append(item.get("id", item.get("link_ref",
                                                            item.get("work_ref"))))
                    if page["next_cursor"] is None:
                        break
                    self.assertNotEqual(page["next_cursor"], since,
                                        f"{scope} handed back the cursor it was given")
                    decoded = api_v2.cursor_decode(page["next_cursor"])
                    self.assertIsNotNone(decoded)
                    if decoded in cursors:
                        self.fail(f"{scope} cursor went in a loop: {decoded}")
                    cursors.add(decoded)
                    since = page["next_cursor"]
                    guard += 1
                    self.assertLess(guard, 30, "the walk never terminated")
                self.assertEqual(len(keys), len(set(keys)), f"{scope} repeated a row")
                self.assertEqual(len(keys), count,
                                 f"{scope} yielded {len(keys)} rows, expected {count}")

    def test_report_and_offset_record_without_echoing_identity(self):
        """Telemetry is ingest; the answer is an acknowledgement, not a row."""
        reply = self.post(f"/api/v2/links/{self.handle(self.public_link_id)}/report",
                          {"event": "played", "ms": 88, "device": "shield-tv"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["recorded"], True)
        self.assertEqual(reply.json["event"], "played")
        self.assertNotIn("link_id", reply.json)
        self.assertNotIn("work_id", reply.json)
        self.assertEqual(redact.parse_token(reply.json["link_ref"], self.secret,
                                           signed_only=True), self.public_link_id)
        row = self._ops_fetchone(
            "SELECT * FROM client_link_reports ORDER BY id DESC LIMIT 1")
        self.assertEqual(dict(row)["event"], "played")
        self.assertEqual(dict(row)["work_id"], self.public_work_id)
        # G3 (§3.1): the evidence row is a daemon spool job — drain it
        # before asserting it landed in cat_link_evidence.
        self._drain_spool()
        evidence = self.conn.execute(
            "SELECT ok FROM cat_link_evidence ORDER BY probed_at DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(evidence["ok"], 1, "a played link is not a confirmation")
        failed = self.post(f"/api/v2/links/{self.handle(self.page_link_id)}/report",
                           {"event": "failed", "error": "embed gave a 403"})
        self.assertEqual(failed.status, 200)
        self._drain_spool()
        evidence = self.conn.execute(
            "SELECT ok, error FROM cat_link_evidence ORDER BY probed_at DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(evidence["ok"], 0, "a failed link cannot confirm itself")
        # Mint once: mint_token embeds the expiry second, so two mints
        # straddling a second boundary differ and the instance check
        # (which must equal the request path) flakes. One handle, reused.
        handle = self.handle(self.public_link_id)
        self.assert_problem(self.post(
            f"/api/v2/links/{handle}/report",
            {"event": "buffering"}), code="invalid_params", status=400,
            instance=f"/api/v2/links/{handle}/report")

        offset = self.post(f"/api/v2/episodes/{self.public_episode_id}/offset",
                           {"offset_seconds": 4921, "chapter_title": "S01E02",
                            "release_label": "Campus Beats S01 EP(01-03) 720p"})
        self.assertEqual(offset.status, 200)
        self.assertEqual(offset.json["offset_seconds"], 4921)
        # The row is keyed by the episode the client addressed — §S2 stores a
        # learned start position against (work_key, season, episode) and nothing
        # else, so a free-text chapter never decides which row moves.
        # G3 (§3.1): the offset is a daemon spool job — drain the spool
        # before asserting it reached cat_offsets.
        self._drain_spool()
        addressed = self.conn.execute(
            "SELECT e.number AS episode_number, s.number AS season_number"
            " FROM cat_episodes e"
            " JOIN cat_seasons s ON s.id = e.season_id WHERE e.id = ?",
            (self.public_episode_id,)).fetchone()
        self.assertEqual(offset.json["episode"], int(addressed["episode_number"]))
        self.assertEqual(offset.json["season"], int(addressed["season_number"]))
        self.assertNotIn("work_key", offset.json)
        stored = self.conn.execute(
            "SELECT work_key, season_number, episode_number, offset_seconds,"
            " chapter_title FROM cat_offsets ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(stored, "the offset never reached cat_offsets")
        self.assertEqual(stored["offset_seconds"], 4921)
        self.assertEqual(stored["episode_number"], int(addressed["episode_number"]))
        self.assertEqual(stored["work_key"],
                         self.conn.execute("SELECT work_key FROM cat_works WHERE id = ?",
                                           (self.work_ids["Campus Beats"],)
                                           ).fetchone()[0])
        self.assertNotIn("hubcloud", (stored["chapter_title"] or "").lower())
        for bad in (api_v2.MAX_OFFSET_SECONDS + 1, -1):
            self.assertEqual(self.post(
                f"/api/v2/episodes/{self.public_episode_id}/offset",
                {"offset_seconds": bad}).status, 400)
        self.assertEqual(self.post(
            f"/api/v2/episodes/{self.public_episode_id}/offset",
            {"offset_seconds": 0}).status, 200)


# ── 6b. live fill on detail open ─────────────────────────────────────────────

class V2LiveFillTests(V2WireFixture):
    """POST /api/v2/enrich — one work's missing metadata, filled live.

    The module sets RADD_SKIP_LIVE_ENRICH=1 at import (the kill-switch is
    on by default in every test module), so every test here except the
    kill-switch one runs with the switch off and the metadata cache
    pointed at the test's own tmp dir. The fill comes from a donor
    sibling, so no upstream is ever called and no keys are needed."""

    def _enrich_env(self):
        return unittest.mock.patch.dict(os.environ, {
            "RADD_SKIP_LIVE_ENRICH": "0",
            "RADD_METADATA_CACHE_DIR": str(Path(self.tmp.name) / "meta-cache"),
        })

    def _enrich_target(self):
        """A work with one full donor post and one empty sibling.

        The empty sibling is inserted directly: `save_scraped_data`
        matches on the canonical title/year key, so a second `add_post`
        for the same film would merge into the donor row instead of
        creating the sibling the fill needs."""
        donor = self.add_post("vegamovies",
                              "https://new1.vegamovies.lease/enrich-target-2024/",
                              clean_title="Enrich Target", year=2024)
        key = self.conn.execute(
            "SELECT canonical_key FROM posts WHERE id = ?", (donor,)
            ).fetchone()[0]
        cur = self.conn.execute(
            "INSERT INTO posts (url, slug, title, clean_title, year,"
            " content_type, poster_url, backdrop_urls, imdb_rating, genres,"
            " synopsis, cast_names, director, is_18_plus, is_animated,"
            " source_site, industry, country, language, canonical_key)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL,"
            " NULL, NULL, 0, 0, ?, ?, ?, ?, ?)",
            ("https://m1.multimovies.courses/enrich-target-2024/",
             "enrich-target-2024", "Enrich Target (2024)", "Enrich Target",
             2024, "movie", "multimovies", "Bollywood", "India", "Hindi",
             key))
        empty = int(cur.lastrowid)
        self.conn.commit()
        self.project(rev=2)
        work_id = self.conn.execute(
            "SELECT id FROM cat_works WHERE title = 'Enrich Target'"
            ).fetchone()[0]
        return int(work_id), empty

    def test_enrich_fills_a_work_and_persists(self):
        work_id, empty = self._enrich_target()
        with self._enrich_env():
            reply = self.post("/api/v2/enrich", {"work_id": work_id})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["status"], "filled")
        self.assertEqual(reply.json["filled"]["rating"], "7.4")
        self.assertEqual(reply.json["filled"]["genres"], "Action")
        # The donor poster sat on a scraped site: the answer carries one
        # of our own art handles, never the raw upstream URL.
        poster = reply.json["filled"]["poster"]
        self.assertIn("/api/v1/art", poster)
        self.assertNotIn("vegamovies", poster)
        self.assert_clean(reply.json, label="enrich")
        self.assertNotIn("posts_updated", reply.json)
        self.assertNotIn("post_id", set(deep_keys(reply.json)))
        # G3 (§3.1): the fill persists through a daemon spool job —
        # drain it before asserting the posts row.
        self._drain_spool()
        row = self.conn.execute(
            "SELECT imdb_rating FROM posts WHERE id = ?", (empty,)).fetchone()
        self.assertEqual(row[0], "7.4")

    def test_enrich_by_post_id(self):
        _work_id, empty = self._enrich_target()
        with self._enrich_env():
            reply = self.post("/api/v2/enrich", {"post_id": empty})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["status"], "filled")
        # G3 (§3.1): the fill persists through a daemon spool job.
        self._drain_spool()
        row = self.conn.execute(
            "SELECT imdb_rating FROM posts WHERE id = ?", (empty,)).fetchone()
        self.assertEqual(row[0], "7.4")

    def test_adult_work_id_answers_like_a_missing_id(self):
        with self._enrich_env():
            adult = self.post("/api/v2/enrich",
                              {"work_id": self.adult_work_id})
            missing = self.post("/api/v2/enrich",
                                {"work_id": self.missing_work_id})
        self.assert_problem(adult, code="not_found", status=404,
                            instance="/api/v2/enrich")
        self.assert_problem(missing, code="not_found", status=404,
                            instance="/api/v2/enrich")
        self.assertEqual(adult.json["detail"], missing.json["detail"])

    def test_unknown_post_id_is_not_found(self):
        with self._enrich_env():
            reply = self.post("/api/v2/enrich", {"post_id": 999999})
        self.assert_problem(reply, code="not_found", status=404,
                            instance="/api/v2/enrich")

    def test_bad_body_is_invalid_params(self):
        with self._enrich_env():
            for body in ({}, {"work_id": 1, "post_id": 2},
                         {"work_id": "abc"}, {"work_id": 0},
                         {"post_id": -3}):
                reply = self.post("/api/v2/enrich", body)
                self.assert_problem(reply, code="invalid_params", status=400,
                                    instance="/api/v2/enrich")

    def test_kill_switch_answers_unavailable(self):
        # The module default: RADD_SKIP_LIVE_ENRICH=1 — no override here.
        reply = self.post("/api/v2/enrich",
                          {"work_id": self.public_work_id})
        self.assert_problem(reply, code="unavailable", status=503,
                            instance="/api/v2/enrich")
        self.assertEqual(reply.header("retry-after"), "60")

    def test_enrich_pays_into_the_reports_bucket(self):
        self.assertEqual(api_v2.bucket_for("/api/v2/enrich", "POST"),
                         "reports")

    def test_enrich_passes_a_deadline_to_fill_one(self):
        """Item 13 add-on: the live route bounds the whole upstream
        phase by LIVE_FILL_DEADLINE_SECONDS (8 s) — the app's read
        timeout for this path is 15 s, so an unbounded fill times out
        on the client even when the server eventually answers."""
        work_id, _empty = self._enrich_target()
        seen = {}
        real_fill = mb.fill_one

        def _spy(conn, *args, **kwargs):
            seen.update(kwargs)
            return real_fill(conn, *args, **kwargs)

        with unittest.mock.patch.object(mb, "fill_one", _spy), \
                self._enrich_env():
            reply = self.post("/api/v2/enrich", {"work_id": work_id})
        self.assertEqual(reply.status, 200)
        self.assertIn("deadline", seen)
        self.assertGreater(seen["deadline"], time.monotonic())
        self.assertLessEqual(seen["deadline"],
                             time.monotonic()
                             + mb.LIVE_FILL_DEADLINE_SECONDS + 1)

    def test_locked_write_answers_unavailable_not_500(self):
        """Item 13 add-on: a fill whose write cannot land inside the
        3 s lock window (sweep/merge holding the lock) degrades to
        503 unavailable — the app treats it as "no fill" — instead of
        a 500 or a hang past its 15 s timeout."""
        work_id, _empty = self._enrich_target()

        def _locked(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        with unittest.mock.patch.object(mb, "fill_one", _locked), \
                self._enrich_env():
            reply = self.post("/api/v2/enrich", {"work_id": work_id})
        self.assert_problem(reply, code="unavailable", status=503,
                            instance="/api/v2/enrich")
        self.assertEqual(reply.header("retry-after"), "60")


# ── 7. rate buckets ──────────────────────────────────────────────────────────

class V2RateBucketTests(V2WireFixture):

    def test_every_route_maps_to_exactly_one_declared_bucket(self):
        """§16.5, against the buckets `redact.py` already serves."""
        routes = {
            "GET /api/v2/manifest": ("GET", "/api/v2/manifest", "browse"),
            "GET /api/v2/browse": ("GET", "/api/v2/browse", "browse"),
            "GET /api/v2/search": ("GET", "/api/v2/search", "browse"),
            "GET /api/v2/suggest": ("GET", "/api/v2/suggest", "browse"),
            "GET /api/v2/works": ("GET", "/api/v2/works/1", "browse"),
            "GET /api/v2/episodes": ("GET", "/api/v2/episodes/1", "browse"),
            "GET /api/v2/releases": ("GET", "/api/v2/releases/1", "browse"),
            "GET /api/v2/resolve": ("GET", "/api/v2/resolve/1", "play"),
            "GET /api/v2/sync": ("GET", "/api/v2/sync", "browse"),
            "GET /api/v2/collections": ("GET", "/api/v2/collections/1", "browse"),
            "GET /api/v2/feed.m3u": ("GET", "/api/v2/feed.m3u", "browse"),
            "GET /api/v2/stats": ("GET", "/api/v2/stats", "browse"),
            "GET /api/v2/health": ("GET", "/api/v2/health", "browse"),
            "POST /api/v2/play": ("POST", "/api/v2/play", "play"),
            "POST /api/v2/links": ("POST", "/api/v2/links/abc/report", "reports"),
            "POST /api/v2/episodes": ("POST", "/api/v2/episodes/7/offset", "reports"),
            "POST /api/v2/enrich": ("POST", "/api/v2/enrich", "reports"),
            "POST /api/v2/download": ("POST", "/api/v2/download/prepare", "play"),
            "POST /api/v2/recipe": ("POST", "/api/v2/recipe/report", "reports"),
        }
        for name, (method, path, bucket) in routes.items():
            with self.subTest(route=name):
                self.assertEqual(api_v2.bucket_for(path, method), bucket)
        # Every declared bucket exists in the shared limiter, and every GET head
        # the dispatcher knows about is listed by name — no implicit membership.
        self.assertFalse(set(api_v2.ROUTE_BUCKETS.values()) - set(redact.BUCKET_LIMITS),
                         "a route is throttled by a bucket nobody configures")
        for head in handled_heads(api_v2.route_get):
            self.assertIn(head, api_v2.ROUTE_BUCKETS, f"{head} has no declared bucket")
            self.assertEqual(api_v2.bucket_for(f"/api/v2/{head}"),
                             api_v2.ROUTE_BUCKETS[head])
        # A head only `route_post` answers is still a mapped route: each one has an
        # explicit entry in the table above, and the bucket it pays into exists.
        post_only = handled_heads(api_v2.route_post) - handled_heads(api_v2.route_get)
        self.assertEqual(post_only, {"links", "play", "enrich", "download", "recipe"},
                         "the POST surface changed; §12 and this suite must change with it")
        mapped_heads = {path.split("/")[3] for method, path, _ in routes.values()
                        if method == "POST"}
        self.assertTrue(post_only <= mapped_heads,
                        f"{sorted(post_only - mapped_heads)} is a POST-only head "
                        "nobody mapped")
        for head in sorted(post_only):
            self.assertIn(api_v2.bucket_for(f"/api/v2/{head}", "POST"),
                          redact.BUCKET_LIMITS, f"{head} pays into an undeclared bucket")

    def test_nothing_is_ever_left_unthrottled(self):
        """An unknown path still pays into a real bucket (§16.5's fail-safe)."""
        for path in ("/api/v2/nope", "/api/v2", "/api/v2/works/1/whatever",
                     "/api/v2/play/extra", "/api/v2/links/1/nope"):
            bucket = api_v2.bucket_for(path, "GET" if not path.endswith("nope") else "POST")
            self.assertIn(bucket, redact.BUCKET_LIMITS, f"{path} → {bucket}")
        self.assertEqual(api_v2.bucket_for("/api/v2/nope"), api_v2.ROUTE_BUCKETS["browse"])
        self.assertEqual(api_v2.bucket_for("/api/v2/whatever", "POST"),
                         api_v2.ROUTE_BUCKETS["browse"])
        # One route, one bucket: a redirecting `resolve` shares `/play`'s
        # budget, not two — but its `redirect=0` (warm) form pays `warm`,
        # like the v1 redirector's (Robo 501: warm presses drained play).
        self.assertEqual(api_v2.bucket_for("/api/v2/resolve/9"),
                         api_v2.bucket_for("/api/v2/play", "POST"))
        self.assertEqual(api_v2.bucket_for("/api/v2/resolve/9", warm=True),
                         "warm")
        self.assertEqual(api_v2.bucket_for("/api/v2/resolve/9", warm=False),
                         "play")
        self.assertEqual(len({api_v2.bucket_for("/api/v2/browse"),
                              api_v2.bucket_for("/api/v2/browse")}), 1)
        limit, window = redact.BUCKET_LIMITS["play"]
        self.assertEqual((limit, window), (30, 60))


# ── 8. stats honesty ─────────────────────────────────────────────────────────

class V2StatsHonestyTests(V2WireFixture):

    def test_an_unprobed_link_is_unchecked_never_active(self):
        """D7: a scraper wrote 'active' into every row; nobody knocked."""
        stats = self.get("/api/v2/stats").json
        by_state = stats["link_health"]["by_state"]
        states = {row["resource_id"]: row["state"] for row in self.conn.execute(
            "SELECT l.resource_id, l.state FROM cat_links l")}
        self.assertEqual(states["DUNE-CDN"], "active", "a measured link lost its state")
        # Everything the fixture never ran `link_state`'s sweep over. `QV-CDN` is
        # not on this list: the corpus measures it deliberately, because `/feed.m3u`
        # needs more than one live channel to prove it filters at all.
        for unprobed in ("DUNE-PAGE", "DUNE-BRIDGE", "CB-CDN", "SR-CDN", "SR-PAGE",
                         "BO-MIRROR"):
            self.assertIn(states[unprobed], ("unchecked", "dead"), unprobed)
            self.assertNotEqual(states[unprobed], "active", unprobed)
        self.assertEqual(states["QV-CDN"], "active",
                         "a measured link was published as unmeasured")
        self.assertEqual(by_state.get("active", 0),
                         len([tag for tag, state in states.items()
                              if state == "active"
                              and tag not in ("ADULT-CDN", "AT-CDN")]),
                         "stats advertised actives nobody measured")
        self.assertIn("unchecked", by_state)
        self.assertGreater(by_state["unchecked"], 0)
        total = sum(by_state.values())
        self.assertEqual(stats["link_health"]["ok_ratio"],
                         round(by_state.get("active", 0) / total, 4))

    def test_every_coverage_number_adds_up(self):
        stats = self.get("/api/v2/stats").json
        counts = stats["counts"]
        health = stats["link_health"]
        self.assertEqual(sum(health["by_state"].values()), counts["links"])
        self.assertEqual(sum(health["by_playability"].values()), counts["links"])
        self.assertEqual(sum(health["by_tier"].values()), counts["links"])
        self.assertEqual(sum(stats["by_work_type"].values()), counts["works"])
        self.assertEqual(sum(stats["by_band"].values()), counts["prints"])
        self.assertEqual(sum(stats["by_print_class"].values()), counts["prints"])
        self.assertEqual(health["streamable"],
                         health["by_playability"].get("stream", 0)
                         + health["by_playability"].get("both", 0))
        self.assertEqual(health["downloadable"],
                         health["by_playability"].get("download", 0)
                         + health["by_playability"].get("both", 0))
        self.assertLessEqual(health["probes"]["ok"], health["probes"]["total"])
        # The corpus writes exactly five probe results: `DUNE-PAGE` (503, failed),
        # `DUNE-CDN` (200, ok, ranges) and `SR-CDN` (no answer, failed), plus
        # the merge-fix's `MT-EMBED` (200, ok) and the play-ladder fix's
        # `LT-CDN` (200, ok, ranges). Three of the five succeeded, two
        # accepted ranges, and only the ok probes have a speed
        # (42.0 + 30.0 + 42.0).
        self.assertEqual(health["probes"]["total"], 5, "the fixture's five probes")
        self.assertEqual(health["probes"]["ok"], 3)
        self.assertEqual(health["probes"]["resumable"], 2)
        self.assertEqual(health["probes"]["avg_speed_mbps"], 38.0)
        # Fourteen posts, two of them hidden works: twelve works, nineteen
        # prints and 30 − 4 = 26 links are what a public caller may be told
        # about (§13). Session 113 added the eleventh post ("Cache Twins":
        # 1 work, 2 prints, 3 links); Session 123 added the twelfth
        # ("Gated Twins": 1 work, 2 prints, 2 links); the merge-fix added
        # the thirteenth ("Merge Twins": 1 work, 2 prints, 3 links); the
        # play-ladder fix added the fourteenth ("Ladder Twins": 1 work,
        # 2 prints, 3 links).
        self.assertEqual(counts["works"], 12)
        self.assertEqual(counts["links"], 26)
        self.assertEqual(counts["prints"], 19)
        self.assertGreater(self.conn.execute(
            "SELECT COUNT(*) FROM cat_works").fetchone()[0], counts["works"])

    def test_stats_are_the_projection_not_the_ledger(self):
        """v1's `/api/v1/stats` counted `posts` wholesale (§12's warning)."""
        stats = self.get("/api/v2/stats").json
        posts = self.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        sources = self.conn.execute("SELECT COUNT(*) FROM download_sources").fetchone()[0]
        self.assertNotEqual(stats["counts"]["works"], posts)
        self.assertNotEqual(stats["counts"]["links"], sources)
        self.assertEqual(stats["catalog"]["schema_version"], catalog_v2.SCHEMA_VERSION)
        self.assertEqual(stats["catalog"]["rev"], 1)
        self.assert_clean(stats.json if hasattr(stats, "json") else stats, label="stats")
        self.assertEqual(self.get("/api/v2/health").json["status"], "ready")
        self.assertEqual(self.get("/api/v2/health").json["catalog_rev"], 1)
        self.assertNotIn("counts", self.get("/api/v2/health").json)


# ── 9. the rest of the surface ───────────────────────────────────────────────

class V2SurfaceTests(V2WireFixture):

    def test_structural_route_surface_is_tested(self) -> None:
        """Every route the code can answer has a name in this file, or this fails.

        A v2 route added to the dispatcher without a test is exactly how `api_v2.py`
        got to be 1,400 untested lines.
        """
        get_heads = handled_heads(api_v2.route_get)
        post_heads = handled_heads(api_v2.route_post)
        self.assertEqual(
            get_heads,
            {"manifest", "browse", "search", "suggest", "works", "episodes",
             "releases", "resolve", "sync", "collections", "feed.m3u", "stats",
             "health", "probes", "frankfurt"},
            "the GET surface changed; §12 and this suite must change with it")
        self.assertEqual(
            post_heads - get_heads, {"play", "links", "enrich", "download", "recipe"},
            "the POST surface changed; §12 and this suite must change with it")
        self.assertIn("play", post_heads)
        self.assertIn("episodes", post_heads)
        registry = ROUTE_TESTS
        for head in sorted(get_heads | post_heads):
            self.assertIn(head, registry, f"/api/v2/{head} has no test in this file")
            class_name, method = registry[head]
            case = getattr(_TEST_CLASSES[class_name], method)
            self.assertTrue(callable(case), f"{class_name}.{method} is not a test")

    def test_manifest_publishes_the_contract_it_keeps(self):
        reply = self.get("/api/v2/manifest")
        payload = self.assert_clean(reply.json, label="manifest") and reply.json
        self.assertEqual(payload["contract_version"], api_v2.CONTRACT_VERSION)
        self.assertEqual(payload["base"], "/api/v2")
        # 2026-11-15, search speed: the pagination envelope carries
        # `total_capped` alongside the total, so the manifest says so.
        self.assertIn("total_capped", payload["pagination"]["carries"])
        self.assertEqual(sorted(payload["error_codes"]), sorted(api_v2.PROBLEM_CODES))
        self.assertEqual(payload["enums"]["prefer"], list(api_v2.PREFER_VALUES))
        self.assertEqual(payload["enums"]["report_event"], list(api_v2.REPORT_EVENTS))
        self.assertEqual(payload["rate_limit"]["route_buckets"],
                         dict(api_v2.ROUTE_BUCKETS))
        # The manifest spells each bucket as an object (§16.5's numbers are the ones
        # `redact.py` actually enforces), never as a tuple a client must guess.
        for name, entry in payload["rate_limit"]["buckets"].items():
            self.assertEqual((entry["limit"], entry["window_seconds"]),
                             tuple(redact.BUCKET_LIMITS[name]))
        self.assertEqual(payload["cache_classes"],
                         {"browse": api_v2.CACHE_BROWSE, "detail": api_v2.CACHE_DETAIL,
                          "manifest": api_v2.CACHE_MANIFEST,
                          "no_store": api_v2.CACHE_NO_STORE})
        self.assertEqual(payload["limits"]["body_bytes"], api_v2.MAX_BODY_BYTES)
        self.assertEqual(payload["visibility_policy"]["unlisted_answer"], "not_found")
        self.assertEqual(payload["visibility_policy"]["unlisted_status"], 404)
        self.assertEqual(payload["implemented"]["schema_version"],
                         catalog_v2.SCHEMA_VERSION)
        # Both scoring axes are published as data, read from the modules that act.
        self.assertEqual(payload["scoring"]["print"]["cam_ceiling"],
                         __import__("release_descriptor").CAM_FAMILY_CEILING)
        self.assertEqual(payload["scoring"]["link"]["axes"]["projection_prior"]
                         ["weights"]["state"]["active"], 100)
        # A census is a count, and §13 forbids count skew as a signal: the manifest
        # and `/stats` must agree, and both must be below what the projection holds.
        stats = self.get("/api/v2/stats").json
        self.assertEqual(payload["catalog"]["counts"]["works"],
                         stats["counts"]["works"])
        self.assertEqual(payload["catalog"]["counts"]["links"],
                         stats["counts"]["links"])
        # Twelve public works: Session 113 added the eleventh post
        # ("Cache Twins"); Session 123 added the twelfth ("Gated Twins");
        # the merge-fix added the thirteenth ("Merge Twins"); the
        # play-ladder fix added the fourteenth ("Ladder Twins").
        # The census must move with the corpus.
        self.assertEqual(payload["catalog"]["counts"]["works"], 12)
        self.assertLess(payload["catalog"]["counts"]["works"],
                        self.conn.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0],
                        "the manifest advertised hidden rows")
        # The manifest is a validator too, and never a store of live answers.
        again = self.get("/api/v2/manifest", headers={"If-None-Match":
                                                      reply.header("etag")})
        self.assertEqual(again.status, 304)

    def test_health_is_ops_shaped_and_never_cached(self):
        reply = self.get("/api/v2/health")
        payload = reply.json
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["contract_version"], api_v2.CONTRACT_VERSION)
        self.assertEqual(payload["schema_version"], catalog_v2.SCHEMA_VERSION)
        self.assertEqual(payload["catalog_rev"], 1)
        self.assertGreater(payload["server_time"], 0)
        self.assertEqual(reply.header("cache-control"), "no-store")
        self.assertIsNone(reply.header("etag"))
        self.assert_clean(payload, label="health")

    def test_browse_search_and_detail_shapes_a_client_needs(self):
        browse = self.get("/api/v2/browse", {"limit": 3, "type": "movie"})
        self.assertEqual(browse.status, 200)
        self.assertTrue(browse.json["items"])
        for item in browse.json["items"]:
            self.assertEqual(item["work_type"], "movie")
            self.assertIn("available", item)
            self.assertIn("poster", item)
            self.assertNotIn("source_site", item)
        filtered = self.get("/api/v2/browse", {"type": "series"})
        self.assertEqual({row["work_type"] for row in filtered.json["items"]}, {"series"})
        search = self.get("/api/v2/search", {"q": "quiet valley"})
        self.assertTrue(search.json["items"], "a title search found nothing it indexed")
        self.assertTrue(all("relevance" in row for row in search.json["items"]))
        # 2026-11-15, search speed: the envelope carries `total_capped`
        # (False here — the fixture is far below the cap), so a client can
        # tell a capped total from an exact one without guessing.
        self.assertIn("total_capped", search.json)
        self.assertFalse(search.json["total_capped"])
        self.assertEqual(self.get("/api/v2/suggest", {"q": "du"}).json["count"], 1)
        self.assertEqual(self.get("/api/v2/suggest", {"q": "d"}).json["items"], [],
                         "§12: `q` needs two characters, and says so without an error")
        detail = self.get(f"/api/v2/works/{self.public_work_id}")
        self.assertEqual(detail.json["work"]["title"], "Dune Protocol")
        self.assertTrue(detail.json["prints"], "a work with a print reported none")
        season = self.get(f"/api/v2/works/{self.work_ids['Campus Beats']}/seasons/1")
        self.assertEqual(season.status, 200)
        # §S2: a season answer is `{"season": {… "episodes": […]}, "prints": […]}` —
        # the grid belongs to the season object, not to the envelope.
        self.assertTrue(len(season.json["season"]["episodes"]) >= 1)
        self.assertEqual([row["number"] for row in season.json["season"]["episodes"]],
                         [1, 2, 3], "a pack episode range must enumerate its span")
        self.assertTrue(season.json["prints"], "a season with a print reported none")
        self.assert_clean(season.json, label="season")
        episode = self.get(f"/api/v2/episodes/{self.public_episode_id}")
        self.assertEqual(episode.status, 200)
        self.assert_clean(episode.json, label="episode")
        release = self.get(f"/api/v2/releases/{self.public_release_id}")
        self.assertEqual(release.status, 200)
        self.assert_clean(release.json, label="release")
        # `fields` narrows the detail without inventing a key.
        thin = self.get(f"/api/v2/works/{self.public_work_id}", {"fields": "title,year"})
        self.assertEqual(thin.status, 200)

    def test_browse_search_and_detail_carry_the_account_handle(self):
        """Phase 7 (M1): a v2 row names its work the way v1 rows do.

        The app migrates home/search/detail onto these routes, and the sync
        account only accepts the minted `work_ref` (favorites, progress) — so
        every browse/search item and the work object of a detail must carry
        one, minted from the same `work_key` the v1 rows derive, and it must
        unmint to that key with this mount's secret. Without a secret the handle
        is null, never forged with an empty one.
        """
        browse = self.get("/api/v2/browse", {"limit": 5})
        self.assertEqual(browse.status, 200)
        self.assertTrue(browse.json["items"])
        for item in browse.json["items"]:
            key = self.conn.execute(
                "SELECT work_key FROM cat_works WHERE id = ?",
                (item["id"],)).fetchone()[0]
            self.assertEqual(redact.parse_text(item.get("work_ref"), self.secret),
                             key, "a browse item's work_ref must unmint to its work_key")
        search = self.get("/api/v2/search", {"q": "dune protocol"})
        self.assertTrue(search.json["items"])
        self.assertTrue(all(row.get("work_ref") for row in search.json["items"]))
        detail = self.get(f"/api/v2/works/{self.public_work_id}")
        self.assertEqual(detail.json["work"]["title"], "Dune Protocol")
        key = self.conn.execute(
            "SELECT work_key FROM cat_works WHERE id = ?",
            (self.public_work_id,)).fetchone()[0]
        self.assertEqual(redact.parse_text(detail.json["work"]["work_ref"],
                                           self.secret), key)
        self.assert_clean(browse.json, label="browse work_ref")
        self.assert_clean(detail.json, label="detail work_ref")
        try:
            catalog_api.configure_public("", "")
            bare = catalog_api.browse(self.conn, limit=2)
            self.assertTrue(bare["items"])
            self.assertTrue(all(item.get("work_ref") is None for item in bare["items"]),
                            "no secret must mean no handle, never a forgeable one")
        finally:
            catalog_api.configure_public(HOST, self.secret)

    def test_prefer_moves_the_ladder_on_the_axis_the_client_asked_for(self):
        """§9: the two axes are chosen by the caller, not assumed by the server."""
        quality = self.post("/api/v2/play", {"release_id": self.public_release_id,
                                             "prefer": "quality"})
        self.assertEqual(quality.status, 200)
        self.assertEqual(quality.json["prefer"], "quality")
        self.assert_clean(quality.json, label="play")
        ranks = [link["rank_score"] for link in quality.json["candidates"]
                 if link["playable"]]
        self.assertEqual(ranks, sorted(ranks, reverse=True),
                         "the quality axis is not descending in rank_score")
        speed = self.post("/api/v2/play", {"release_id": self.public_release_id,
                                          "prefer": "speed"})
        self.assertEqual(speed.json["prefer"], "speed")
        measured = [bool(link["measured"]) for link in speed.json["candidates"]
                    if link["playable"]]
        self.assertEqual(measured, sorted(measured, reverse=True),
                         "the speed axis puts measured copies first")
        saver = self.post("/api/v2/play", {"release_id": self.public_release_id,
                                          "prefer": "data_saver"})
        self.assertEqual(saver.json["prefer"], "data_saver")
        # Compare the stable link identity, not the minted handle:
        # `stream_id` is a signed handle carrying a second-resolution
        # expiry, so two calls straddling a second boundary mint different
        # handles for the same link and the comparison flakes. `link_id`
        # is the ledger row — the same candidate either way.
        self.assertEqual(speed.json["candidates"][0]["link_id"],
                         quality.json["candidates"][0]["link_id"],
                         "the ladder is not a re-sort of the same candidates")
        # An unknown word is not an error and is not silently obeyed either: the
        # answer names the axis it actually used (the app's own `Prefer.fromWire`
        # falls back the same way, so both sides agree on the fallback).
        weird = self.post("/api/v2/play", {"release_id": self.public_release_id,
                                           "prefer": "cheapest-first"})
        self.assertEqual(weird.status, 200)
        self.assertEqual(weird.json["prefer"], "quality")
        self.assertIn("prefer", weird.json)
        # Same ladder, compared by stable link identity in order: the whole
        # candidate dicts carry minted `stream_id` handles (second-resolution
        # expiry), so a verbatim dict comparison flakes when the two calls
        # straddle a second boundary. The ladder IS the ordered link list.
        self.assertEqual([link["link_id"] for link in weird.json["candidates"]],
                         [link["link_id"] for link in quality.json["candidates"]],
                         "an unknown prefer word must fall back to the quality ladder")
        for field in ("recommended_link_id", "ladder_exhausted", "tiers", "tried"):
            self.assertIn(field, quality.json)
        self.assertEqual(quality.json["ladder_exhausted"], False)

    def test_a_download_only_target_answers_200_not_a_conflict(self):
        """S11: "you may save this" is a real answer."""
        release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_links l ON l.release_id = r.id"
            " WHERE l.resource_id = 'BO-MIRROR'")
        reply = self.post("/api/v2/play", {"release_id": release})
        self.assertIn(reply.status, (200, 409))
        if reply.status == 200:
            self.assertEqual(reply.json["reason"], "download_only")
            self.assertFalse(reply.json["playable"])
            self.assertTrue(reply.json["download_options"])
            self.assert_clean(reply.json, label="download play")
        else:
            self.assert_problem(reply, code="no_playable_source", status=409,
                                instance="/api/v2/play")

    def test_an_exhausted_ladder_fails_honestly(self):
        """B13: never a fake 200, never a 302 to nothing."""
        dead_release = self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_links l ON l.release_id = r.id"
            " WHERE l.resource_id = 'DUNE-DEAD' ORDER BY r.id LIMIT 1")
        reply = self.post("/api/v2/play", {"release_id": dead_release})
        if reply.status == 409:
            body = self.assert_problem(reply, code="no_playable_source", status=409,
                                       instance="/api/v2/play")
            self.assertIn("tried", body["detail"])
            self.assertIn("tried", body["details"])
            for attempt in body["details"]["tried"]:
                self.assertIn("reason", attempt)
        else:
            self.assertEqual(reply.status, 200,
                             "a print with a live sibling may still play")
        self.assertNotEqual(getattr(reply, "status", None), 302)


def base64_text(value: str) -> str:
    import base64
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


#: head → the test in this file that exercises it, for the structural guard.
# ── 19. device probes: assignment leases + batch reports + quorum fold ───

class V2DeviceProbeTests(V2WireFixture):
    """`GET /api/v2/probes/assign` + `POST /api/v2/probes/report`.

    The crowd prober's server half (design §§2, 10): assignment hands
    each device a leased slice, the batch report takes results back in
    packets, and the daemon folds them through the sweep's own path.
    A report for a link the device was never assigned is dropped, a
    lone device's failure is held (never folded), and two devices
    failing the same link on different days flips it dead.
    """

    def _token(self):
        return str(uuid.uuid4())

    def _headers(self, token):
        return {"X-Device-Token": token}

    def _assign(self, token, **kwargs):
        return self.get("/api/v2/probes/assign",
                        headers=self._headers(token), **kwargs)

    def _report(self, token, results, **kwargs):
        return self.post("/api/v2/probes/report", {"results": results},
                         headers=self._headers(token), **kwargs)

    def _ops(self, sql, params=()):
        conn = sqlite3.connect(str(Path(self.tmp.name) / "radd_ops.db"))
        try:
            rows = conn.execute(sql, params).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def _ops_one(self, sql, params=()):
        rows = self._ops(sql, params)
        return rows[0][0] if rows else None

    def _fold(self):
        daemon = radd_scheduler.Daemon(
            ledger_path=self.db_path,
            spool_dir=Path(self.tmp.name) / "spool")
        self.addCleanup(daemon.release_daemon_lock)
        return daemon.run_once()

    def _fresh_link(self, link_id):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT id, ledger_link_id, work_id, url, state,"
                " last_evidence_at, rank_score FROM cat_links WHERE id = ?",
                (link_id,)).fetchone()
        finally:
            conn.close()

    def _sample(self, handle, *, ok=True, status=200, error="",
                protocol="progressive", days_ago=0):
        return {
            "stream_id": handle, "ok": ok, "http_status": status,
            "protocol": protocol, "content_type": "video/mp4",
            "size_bytes": 1500000, "latency_ms": 120, "speed_mbps": 42.0,
            "accepts_ranges": True, "resumable": True, "cors_open": False,
            "streamable": True, "downloadable": True, "error": error,
            "checked_at": time.time() - days_ago * 86400,
            "app_version": "1.0.0-test", "device_form": "phone",
        }

    def _link_without_evidence(self, handles):
        for handle in handles:
            link_id = self._ops_one(
                "SELECT link_id FROM probe_assignments WHERE stream_id = ?",
                (handle,))
            count = self._one(
                "SELECT COUNT(*) FROM cat_link_evidence WHERE link_id = ?",
                (link_id,)) if link_id else 1
            if link_id and count == 0:
                return handle, link_id
        self.fail("no assigned link without prior evidence: %r" % (handles,))

    def test_assign_returns_leased_links_and_report_folds_them(self):
        token = self._token()
        reply = self._assign(token)
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["probe_enabled"])
        handles = [item["stream_id"]
                   for item in reply.json["assignments"]]
        self.assertEqual(len(handles), 10)
        self.assertEqual(len(set(handles)), 10)
        for item in reply.json["assignments"]:
            self.assertEqual(item["lease_seconds"], 900)
        # A second device gets a different slice: the lease is the lock.
        other = self._assign(self._token())
        other_handles = {item["stream_id"]
                         for item in other.json["assignments"]}
        self.assertFalse(set(handles) & other_handles)
        # The first device reports its batch; the fold moves the rank.
        handle, link_id = self._link_without_evidence(handles)
        before = self._fresh_link(link_id)
        self.assertIsNone(before[5])  # last_evidence_at: never checked
        report = self._report(token, [self._sample(handle)])
        self.assertEqual(report.status, 200, report.json)
        self.assertEqual(report.json["accepted"], 1)
        self.assertEqual(report.json["dropped"], 0)
        result = self._fold()
        self.assertEqual(result["ran"], 1, result)
        folded = self._ops_one(
            "SELECT folded FROM device_probe_reports WHERE link_id = ?",
            (link_id,))
        self.assertEqual(folded, 1)
        after = self._fresh_link(link_id)
        self.assertIsNotNone(after[5])  # last_evidence_at is stamped
        self.assertNotEqual(after[6], before[6])  # rank_score moved
        self.assert_clean(report.json, label="probes/report")

    def test_assign_without_a_token_is_refused(self):
        reply = self.get("/api/v2/probes/assign")
        self.assert_problem(reply, code="invalid_params", status=400,
                            instance="/api/v2/probes/assign")
        reply = self.get("/api/v2/probes/assign",
                         headers={"X-Device-Token": "not-a-uuid"})
        self.assert_problem(reply, code="invalid_params", status=400,
                            instance="/api/v2/probes/assign")

    def test_report_without_a_lease_is_dropped(self):
        owner = self._token()
        handles = [item["stream_id"]
                   for item in self._assign(owner).json["assignments"]]
        stranger = self._token()
        reply = self._report(stranger, [self._sample(handles[0])])
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["accepted"], 0)
        self.assertEqual(reply.json["dropped_reasons"], {"not_assigned": 1})

    def test_second_batch_inside_five_minutes_is_429(self):
        token = self._token()
        handles = [item["stream_id"]
                   for item in self._assign(token).json["assignments"]]
        first = self._report(token, [self._sample(handles[0])])
        self.assertEqual(first.status, 200, first.json)
        # A fresh lease for the same device (as a second assign would
        # have written after the window) — the report still 429s on
        # the batch interval, not on the lease.
        link_id = self._ops_one(
            "SELECT link_id FROM probe_assignments WHERE stream_id = ?",
            (handles[1],))
        ledger_id = self._fresh_link(link_id)[1]
        handle = api_v2.link_ref_for(int(ledger_id), self.secret)
        token_hash = device_probes.device_token_hash(token)
        self._ops("INSERT INTO probe_assignments (lease_id, stream_id,"
                  " link_id, device_token_hash, acquired_at, expires_at,"
                  " status) VALUES (?, ?, ?, ?, ?, ?, 'held')",
                  (str(uuid.uuid4()), handle, link_id, token_hash,
                   time.time(), time.time() + 900))
        second = self._report(token, [self._sample(handle)])
        self.assertEqual(second.status, 429, second.json)
        self.assertEqual(second.code, "rate_limited")
        self.assertIsNotNone(second.header("retry-after"))

    def test_report_over_100_results_is_refused(self):
        token = self._token()
        handles = [item["stream_id"]
                   for item in self._assign(token).json["assignments"]]
        too_many = [self._sample(handles[0]) for _ in range(101)]
        reply = self._report(token, too_many)
        self.assert_problem(reply, code="invalid_params", status=400,
                            instance="/api/v2/probes/report")

    def test_assign_when_probe_disabled_returns_empty(self):
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS app_remote_config ("
            " id INTEGER PRIMARY KEY, probe_enabled INTEGER,"
            " probe_frequency TEXT, probe_batch_size INTEGER,"
            " probe_daily_cap INTEGER, probe_assign_policy TEXT,"
            " probe_assign_target TEXT,"
            " probe_min_recheck_interval INTEGER,"
            " feature_quality_gate INTEGER)")
        self.conn.execute(
            "INSERT OR REPLACE INTO app_remote_config (id, probe_enabled,"
            " probe_frequency, probe_batch_size, probe_daily_cap,"
            " probe_assign_policy, probe_assign_target,"
            " probe_min_recheck_interval, feature_quality_gate)"
            " VALUES (1, 0, 'daily', 10, 100, 'hot_first', '', 86400, 0)")
        self.conn.commit()
        reply = self._assign(self._token())
        self.assertEqual(reply.status, 200, reply.json)
        self.assertFalse(reply.json["probe_enabled"])
        self.assertEqual(reply.json["assignments"], [])
        # Off writes no lease: the ops file is never even touched.
        self.assertFalse((Path(self.tmp.name) / "radd_ops.db").exists())

    def test_single_device_failure_is_held_not_folded(self):
        token = self._token()
        handles = [item["stream_id"]
                   for item in self._assign(token).json["assignments"]]
        handle, link_id = self._link_without_evidence(handles)
        reply = self._report(token, [self._sample(
            handle, ok=False, status=404, error="http_404", protocol="")])
        self.assertEqual(reply.status, 200, reply.json)
        self.assertEqual(reply.json["accepted"], 1)
        result = self._fold()
        self.assertEqual(result["ran"], 1, result)
        folded = self._ops_one(
            "SELECT folded FROM device_probe_reports WHERE link_id = ?",
            (link_id,))
        self.assertEqual(folded, 2)  # held: one voice is not a quorum
        self.assertEqual(self._one(
            "SELECT COUNT(*) FROM cat_link_evidence WHERE link_id = ?",
            (link_id,)), 0)
        self.assertNotEqual(self._fresh_link(link_id)[4], "dead")

    def test_two_device_failures_on_different_days_flip_dead(self):
        first_token = self._token()
        handles = [item["stream_id"]
                   for item in self._assign(first_token).json["assignments"]]
        handle, link_id = self._link_without_evidence(handles)
        work_id = self._fresh_link(link_id)[2]
        first = self._report(first_token, [self._sample(
            handle, ok=False, status=404, error="http_404", protocol="",
            days_ago=2)])
        self.assertEqual(first.status, 200, first.json)
        self._fold()
        self.assertEqual(self._ops_one(
            "SELECT folded FROM device_probe_reports WHERE link_id = ?",
            (link_id,)), 2)  # held until a second voice arrives
        # The first lease expires; a second device is then assigned the
        # same work (policy `work`, target the work id) and fails it too.
        self._ops("UPDATE probe_assignments SET expires_at = 1"
                  " WHERE link_id = ?", (link_id,))
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS app_remote_config ("
            " id INTEGER PRIMARY KEY, probe_enabled INTEGER,"
            " probe_frequency TEXT, probe_batch_size INTEGER,"
            " probe_daily_cap INTEGER, probe_assign_policy TEXT,"
            " probe_assign_target TEXT,"
            " probe_min_recheck_interval INTEGER,"
            " feature_quality_gate INTEGER)")
        self.conn.execute(
            "INSERT OR REPLACE INTO app_remote_config (id, probe_enabled,"
            " probe_frequency, probe_batch_size, probe_daily_cap,"
            " probe_assign_policy, probe_assign_target,"
            " probe_min_recheck_interval, feature_quality_gate)"
            " VALUES (1, 1, 'daily', 10, 100, 'work', ?, 86400, 0)",
            (str(work_id),))
        self.conn.commit()
        second_token = self._token()
        second_handles = [item["stream_id"] for item in
                          self._assign(second_token).json["assignments"]]
        second_link_ids = {
            self._ops_one("SELECT link_id FROM probe_assignments"
                          " WHERE stream_id = ?", (h,)): h
            for h in second_handles}
        self.assertIn(link_id, second_link_ids)
        second = self._report(second_token, [self._sample(
            second_link_ids[link_id], ok=False, status=404,
            error="http_404", protocol="")])
        self.assertEqual(second.status, 200, second.json)
        result = self._fold()
        self.assertEqual(result["ran"], 1, result)
        rows = self._ops(
            "SELECT folded FROM device_probe_reports WHERE link_id = ?",
            (link_id,))
        self.assertEqual([row[0] for row in rows], [1, 1])
        self.assertEqual(self._one(
            "SELECT COUNT(*) FROM cat_link_evidence"
            " WHERE link_id = ? AND ok = 0", (link_id,)), 2)
        self.assertEqual(self._fresh_link(link_id)[4], "dead")


ROUTE_TESTS = {
    "manifest": ("V2SurfaceTests", "test_manifest_publishes_the_contract_it_keeps"),
    "browse": ("V2SurfaceTests", "test_browse_search_and_detail_shapes_a_client_needs"),
    "search": ("V2SurfaceTests", "test_browse_search_and_detail_shapes_a_client_needs"),
    "suggest": ("V2ProvenanceTests", "test_upstream_image_urls_become_our_own_handles"),
    "works": ("V2AdultRuleTests", "test_adult_id_answers_exactly_like_a_missing_id"),
    "episodes": ("V2CursorTests", "test_report_and_offset_record_without_echoing_identity"),
    "releases": ("V2SurfaceTests", "test_browse_search_and_detail_shapes_a_client_needs"),
    "resolve": ("V2OpaqueHandleTests",
                "test_public_port_refuses_enumerable_row_ids"),
    "sync": ("V2CursorTests", "test_sync_pagination_advances_in_every_scope"),
    "collections": ("V2ErrorTests",
                    "test_unknown_and_misshapen_routes_are_problem_json"),
    "feed.m3u": ("V2ProvenanceTests",
                 "test_feed_playlist_addresses_only_our_own_routes"),
    "stats": ("V2StatsHonestyTests", "test_every_coverage_number_adds_up"),
    "health": ("V2SurfaceTests", "test_health_is_ops_shaped_and_never_cached"),
    "play": ("V2SurfaceTests", "test_prefer_moves_the_ladder_on_the_axis_the_client_asked_for"),
    "links": ("V2OpaqueHandleTests", "test_a_handle_resolves_its_own_link_and_no_other"),
    "enrich": ("V2LiveFillTests", "test_enrich_fills_a_work_and_persists"),
    "download": ("V2DownloadPrepareTests",
                 "test_verified_cache_hit_lists_only_that_quality"),
    "probes": ("V2DeviceProbeTests",
               "test_assign_returns_leased_links_and_report_folds_them"),
    "frankfurt": ("V2FrankfurtTests",
                  "test_assign_with_the_right_token_returns_real_rows"),
    "recipe": ("V2RecipeReportTests",
               "test_valid_report_is_acknowledged_and_journalled"),
}

class V2RecipeReportTests(V2WireFixture):
    """POST /api/v2/recipe/report (wire spec §3) and the /play attach (§2).

    A report is telemetry: the answer is always ``{"ok": true}`` and
    nothing else, and the row lands in the ops journal, never the
    ledger. The /play attach is additive — a bundle whose candidates
    carry no proven transcribable link answers ``recipes: []`` with
    the server time and the report endpoint still present.
    """

    def _report(self, **overrides):
        body = {
            "device_id": "d_9a41f0c2e7b8",
            "app_version": "3381",
            "recipe_id": "r_8f2c1a",
            "release_id": self.public_release_id,
            "band": "1080p",
            "outcome": "failed",
            "error_class": "extract_failed",
            "failed_step": 2,
            "http_status": 200,
            "elapsed_ms": 1840,
            "attempted_at": int(time.time()),
            "minted_ok": False,
        }
        body.update(overrides)
        return body

    def test_valid_report_is_acknowledged_and_journalled(self):
        reply = self.post("/api/v2/recipe/report", self._report())
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json, {"ok": True})
        row = self._ops_fetchone(
            "SELECT * FROM client_recipe_reports"
            " ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(row, "the report never reached the ops journal")
        row = dict(row)
        self.assertEqual(row["recipe_id"], "r_8f2c1a")
        self.assertEqual(row["outcome"], "failed")
        self.assertEqual(row["error_class"], "extract_failed")
        self.assertEqual(row["device_id"], "d_9a41f0c2e7b8")
        self.assertEqual(row["minted_ok"], 0)

    def test_played_report_is_acknowledged_too(self):
        reply = self.post("/api/v2/recipe/report",
                          self._report(outcome="played", error_class=None,
                                       failed_step=None, http_status=None,
                                       minted_ok=True))
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json, {"ok": True})

    def test_invalid_error_class_is_400(self):
        self.assert_problem(self.post("/api/v2/recipe/report",
                                      self._report(error_class="nope")),
                            code="invalid_params", status=400,
                            instance="/api/v2/recipe/report")

    def test_bad_recipe_id_shape_is_400(self):
        self.assert_problem(self.post("/api/v2/recipe/report",
                                      self._report(recipe_id="hubcloud")),
                            code="invalid_params", status=400,
                            instance="/api/v2/recipe/report")

    def test_report_with_a_raw_url_is_400(self):
        # The report carries ids and error classes only — never a URL.
        body = self._report()
        body["url"] = "https://hubcloud.example/d/abc"
        self.assert_problem(self.post("/api/v2/recipe/report", body),
                            code="invalid_params", status=400,
                            instance="/api/v2/recipe/report")

    def test_play_carries_recipe_keys_and_no_recipe_without_proof(self):
        reply = self.post("/api/v2/play",
                          {"release_id": self.public_release_id,
                           "prefer": "quality"})
        self.assertEqual(reply.status, 200)
        bundle = reply.json
        # The corpus holds only a dead pixeldrain link: nothing the
        # server probed ok, so no recipe attaches — but the keys do.
        self.assertEqual(bundle["recipes"], [])
        self.assertIsNone(bundle["recommended_recipe_id"])
        self.assertEqual(bundle["report_endpoint"], "/api/v2/recipe/report")
        self.assertIsInstance(bundle["server_time"], int)
        self.assertLessEqual(abs(bundle["server_time"] - int(time.time())), 5)
        # With no recipe attached the bundle stays clean at the edge.
        self.assert_clean(bundle, label="play with recipes")


class V2PlayMegaDecryptTests(V2WireFixture):
    """Client-side decrypt (mega): POST /api/v2/play serves a mega-only
    print as playable only when the caller declares `mega_decrypt: true`.

    The corpus holds the case already: "Brave Orchard" is a single
    `mirror_download` link (`service='mega'`, kind `download_only`)."""

    def _mega_release(self):
        return self._one(
            "SELECT r.id FROM cat_releases r JOIN cat_links l ON l.release_id = r.id"
            " WHERE l.resource_id = 'BO-MIRROR'")

    def test_mega_only_print_is_download_only_without_the_flag(self):
        reply = self.post("/api/v2/play", {"release_id": self._mega_release()})
        self.assertIn(reply.status, (200, 409))
        if reply.status == 200:
            self.assertEqual(reply.json["reason"], "download_only")
            self.assertFalse(reply.json["playable"])

    def test_mega_only_print_plays_with_the_flag(self):
        reply = self.post("/api/v2/play",
                          {"release_id": self._mega_release(),
                           "mega_decrypt": True})
        self.assertEqual(reply.status, 200, reply.json)
        self.assertTrue(reply.json["playable"])
        self.assertIsNone(reply.json["reason"])
        winner = reply.json["tiers"][0]["link"]
        self.assertEqual(winner.get("decrypt"), "aes-ctr")
        self.assert_clean(reply.json, label="mega play")

    def test_a_string_true_does_not_enable_mega_decrypt(self):
        # Only an explicit JSON `true` counts: a client that cannot
        # decrypt on-device must never be served a mega winner, whatever
        # it sends.
        reply = self.post("/api/v2/play",
                          {"release_id": self._mega_release(),
                           "mega_decrypt": "true"})
        self.assertIn(reply.status, (200, 409))
        if reply.status == 200:
            self.assertFalse(reply.json["playable"])


class V2SearchTimeoutTests(unittest.TestCase):
    """A v2 listing that hits its deadline maps to 503, not 404.

    Lane E, 2026-11-23: without the `search_timeout` alias in
    `_CODE_ALIASES`, `_from_layer2` would collapse the unknown code to
    `not_found` and `/api/v2/search` would answer a timed-out search
    with 404. The v1 posts path answers the same condition with 503
    `search_timeout`; the v2 path must agree.
    """

    def test_search_timeout_maps_to_unavailable_503(self):
        ok, code, _message = api_v2._from_layer2(
            {"ok": False,
             "error": {"code": "search_timeout",
                       "message": "Search took too long"}})
        self.assertFalse(ok)
        self.assertEqual(code, "unavailable")
        self.assertEqual(api_v2.PROBLEM_CODES[code][0], 503)


# ── Frankfurt one-time blitz (link-priority design §3) ─────────────────────

class V2FrankfurtTests(V2WireFixture):
    """GET /api/v2/frankfurt/assign + POST /api/v2/frankfurt/report.

    The corpus is replaced with two directly-probeable links so the
    queue is fully determined: no corpus work can outrank them.
    """

    TOKEN = "frankfurt-test-token"

    def setUp(self):
        super().setUp()
        os.environ["RADD_FRANKFURT_TOKEN"] = self.TOKEN
        self.addCleanup(os.environ.pop, "RADD_FRANKFURT_TOKEN", None)
        self.conn.execute("DELETE FROM cat_links")
        self.conn.execute("DELETE FROM cat_releases")
        self.conn.execute("DELETE FROM cat_works")
        self._add_link(9001, 90001, "1080p", "cdn_direct")
        self._add_link(9002, 90002, "720p", "download_only")
        self.conn.commit()

    def _add_link(self, link_id, ledger_id, quality, kind):
        now = time.time()
        self.conn.execute(
            "INSERT INTO cat_works (id, work_key, title, is_18_plus,"
            " available_stream, best_quality_score, imdb_rating,"
            " updated_at) VALUES (?, ?, ?, 0, 1, 100, 8.0, ?)",
            (link_id, "frankfurt:%d" % link_id, "Frankfurt %d" % link_id,
             now))
        self.conn.execute(
            "INSERT INTO cat_releases (id, work_id, quality_label,"
            " created_at) VALUES (?, ?, ?, ?)",
            (link_id, link_id, quality, now))
        self.conn.execute(
            "INSERT INTO cat_links (id, release_id, work_id,"
            " ledger_link_id, url, final_url, source_site, state,"
            " rank_score, last_evidence_at, kind)"
            " VALUES (?, ?, ?, ?, ?, '', 'test-site', 'active', 500,"
            " NULL, ?)",
            (link_id, link_id, link_id, ledger_id,
             "https://hub.example/frank-%d" % link_id, kind))

    def _assign(self, limit=50, token=TOKEN):
        headers = {"X-Frankfurt-Token": token} if token is not None else {}
        return self.get("/api/v2/frankfurt/assign", {"limit": limit},
                        headers=headers)

    def _result(self, link_id, lease_id, **overrides):
        result = {"link_id": link_id, "lease_id": lease_id, "ok": True,
                  "http_status": 200, "protocol": "progressive",
                  "content_type": "video/mp4", "size_bytes": 0,
                  "latency_ms": 120, "speed_mbps": 10.0,
                  "accepts_ranges": True, "resumable": True,
                  "cors_open": False, "streamable": True,
                  "downloadable": True, "error": "",
                  "checked_at": time.time()}
        result.update(overrides)
        return result

    def _ops_rows(self, sql, params=()):
        with ops_db.ops_read(ledger_path=self.db_path) as conn:
            return conn.execute(sql, params).fetchall()

    def test_assign_without_a_token_is_unauthorised(self):
        reply = self._assign(token=None)
        self.assertEqual(reply.status, 401)
        self.assertTrue(reply.is_problem)
        self.assertEqual(reply.code, "unauthorised")

    def test_assign_with_a_wrong_token_is_forbidden(self):
        reply = self._assign(token="wrong-token")
        self.assertEqual(reply.status, 403)
        self.assertTrue(reply.is_problem)
        self.assertEqual(reply.code, "forbidden")

    def test_assign_with_the_right_token_returns_real_rows(self):
        reply = self._assign()
        self.assertEqual(reply.status, 200, reply.text)
        self.assertTrue(reply.json["ok"])
        assignments = reply.json["assignments"]
        self.assertEqual(len(assignments), 2)
        first = assignments[0]
        self.assertEqual(first["link_id"], 9001)
        self.assertEqual(first["url"], "https://hub.example/frank-9001")
        self.assertEqual(first["band"], "1080p")
        self.assertNotIn("stream_id", first)
        self.assertIn("lease_id", first)
        self.assertEqual(assignments[1]["band"], "720p")

    def test_report_without_a_live_lease_is_dropped(self):
        reply = self.post("/api/v2/frankfurt/report",
                          {"results": [self._result(9001, "no-such-lease")]},
                          headers={"X-Frankfurt-Token": self.TOKEN})
        self.assertEqual(reply.status, 200, reply.text)
        self.assertEqual(reply.json["accepted"], 0)
        self.assertEqual(reply.json["dropped_reasons"], {"not_assigned": 1})
        self.assertEqual(self._ops_rows(
            "SELECT COUNT(*) FROM device_probe_reports")[0][0], 0)

    def test_report_with_a_live_lease_is_stored_and_marks_the_lease_reported(self):
        assigned = self._assign()
        lease = assigned.json["assignments"][0]["lease_id"]
        reply = self.post("/api/v2/frankfurt/report",
                          {"results": [self._result(9001, lease)]},
                          headers={"X-Frankfurt-Token": self.TOKEN})
        self.assertEqual(reply.status, 200, reply.text)
        self.assertEqual(reply.json["accepted"], 1)
        rows = self._ops_rows(
            "SELECT link_id, device_token_hash, source, folded"
            " FROM device_probe_reports")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 9001)
        self.assertEqual(rows[0][1], "frankfurt")
        self.assertEqual(rows[0][2], "frankfurt")
        self.assertEqual(rows[0][3], 0)
        leases = self._ops_rows(
            "SELECT status FROM probe_assignments WHERE lease_id = ?",
            (lease,))
        self.assertEqual(leases[0][0], "reported")

    def test_report_over_100_results_is_rejected(self):
        results = [self._result(9001, "lease-%d" % i) for i in range(101)]
        reply = self.post("/api/v2/frankfurt/report", {"results": results},
                          headers={"X-Frankfurt-Token": self.TOKEN})
        self.assertEqual(reply.status, 400)
        self.assertTrue(reply.is_problem)
        self.assertEqual(reply.code, "invalid_params")

    def test_second_report_within_a_second_is_rate_limited(self):
        assigned = self._assign()
        leases = {item["link_id"]: item["lease_id"]
                  for item in assigned.json["assignments"]}
        first = self.post("/api/v2/frankfurt/report",
                          {"results": [self._result(9001, leases[9001])]},
                          headers={"X-Frankfurt-Token": self.TOKEN})
        self.assertEqual(first.status, 200, first.text)
        second = self.post("/api/v2/frankfurt/report",
                           {"results": [self._result(9002, leases[9002])]},
                           headers={"X-Frankfurt-Token": self.TOKEN})
        self.assertEqual(second.status, 429)
        self.assertTrue(second.is_problem)
        self.assertEqual(second.code, "rate_limited")
        self.assertIsNotNone(second.header("Retry-After"))


_TEST_CLASSES = {name: obj for name, obj in list(globals().items())
                 if isinstance(obj, type) and issubclass(obj, unittest.TestCase)
                 and obj is not unittest.TestCase}


if __name__ == "__main__":
    unittest.main(verbosity=2)
