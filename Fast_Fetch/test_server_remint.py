#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_server_remint.py — server half of the mid-play / mid-download
re-mint (2026-12-09, app branch fix/mid-play-mid-download-remint).

The app re-presses the SAME handle when its signed mint expires
mid-play (player: the 302 redirector) or mid-download (downloader:
`resolveStream(handle, "0")`, then a fresh re-GET of the redirector).
The server must cooperate:

(a) A redirector press (``/api/v1/stream`` / ``/api/v1/download``
    with ``redirect=1``) mints FRESH: it must never 302 to a banked
    URL whose mint is not provably live. The bank's own horizon
    (``reverify_after``) cannot be trusted here — its 120 s floor
    keeps a row lookup-servable past a short mint's death, and its
    6 h / 24 h heuristic horizons outlive an opaque token by hours.
    A press serves the banked mint only while the mint is provably
    live (banked within the fresh-verdict window AND inside its
    known expiry, or a permanent direct file with no mint to
    refresh); otherwise the press falls through to the live resolver,
    which mints fresh, banks it, and 302s to the new URL.
(b) ``resolveStream`` (``redirect=0``) on an expired-but-alive handle
    succeeds and refreshes the bank entry, not 404 — the resolver
    re-mints from the bridge when the failure record names an expired
    token (see test_bank_defects.py for the resolver half; the
    handler half here proves the descriptor + bank refresh end to
    end through the real socket server).
(b2) A genuinely-gone source still 404s: the re-mint cures an expired
    token, it does not resurrect a dead bridge.

No network, no production DB: a temp SQLite DB, a real loopback
``/api/v1/stream`` / ``/api/v1/download`` socket server, a stubbed
live resolver that mints a distinct URL per call, and (for the (b)
half) the sbbrisk packer harness from test_bank_defects.py. The
expiry boundary is built by editing the banked row in place (the
mint's death is an external event; the edit puts the row in the
state production's reverify floor creates — dead mint, still
lookup-servable), never by sleeping.

    python3 -S Fast_Fetch/test_server_remint.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "importers"))

import current_hosts  # noqa: E402
import fast_fetch  # noqa: E402
import host_resolvers as hr  # noqa: E402
import ops_db  # noqa: E402
import redact  # noqa: E402
import resolved_cache  # noqa: E402
import serve_verify  # noqa: E402
import viewer  # noqa: E402

SECRET = "server-remint-test-secret"


def setUpModule():
    """Branch 2: ``record_resolved_cache`` probes the URL at bank time.
    This suite banks fixture URLs offline, so the probe is faked as
    passing — the refusal itself is proven by
    ``test_resolved_cache.TestBankRefusesNonMedia``."""
    global _probe_patcher
    _probe_patcher = unittest.mock.patch.object(
        resolved_cache, "_media_probe", return_value=(True, None))
    _probe_patcher.start()


def tearDownModule():
    _probe_patcher.stop()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# ---------------------------------------------------------------------------
# The fresh-mint rule, as a pure function
# ---------------------------------------------------------------------------

class RedirectorMintFreshnessTests(unittest.TestCase):
    def test_expired_mint_is_not_fresh(self):
        """A mint past its known expiry is never served, however young
        the row is — the reverify floor is exactly what kept it
        lookup-servable past its death."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 30, "expires_at": now - 10,
               "category": "B", "kind": "file"}
        self.assertFalse(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_fresh_mint_inside_its_window_is_fresh(self):
        """The instant 302 survives: a mint banked seconds ago, inside
        its window, is served as-is — no re-resolve on a first press."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 30, "expires_at": now + 3600,
               "category": "B", "kind": "file"}
        self.assertTrue(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_future_expiry_but_aging_row_is_not_fresh(self):
        """A mint nominally alive but banked long ago is not provably
        live: the token may have died at an unknown instant, so the
        press re-mints instead of replaying it."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 700, "expires_at": now + 3600,
               "category": "B", "kind": "file"}
        self.assertFalse(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_permanent_direct_file_has_no_mint_to_refresh(self):
        """Category A with no expiry is a permanent direct file: the
        stored URL IS the file, and a live re-resolve would return the
        same address — serve it, whatever its age."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 7200, "expires_at": None,
               "category": "A", "kind": "file"}
        self.assertTrue(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_unknown_expiry_non_direct_aging_row_is_not_fresh(self):
        """No known expiry on a non-direct host, banked long ago: the
        token's death is unknown, so the press re-mints."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 700, "expires_at": None,
               "category": "B", "kind": "file"}
        self.assertFalse(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_unknown_expiry_non_direct_fresh_row_is_fresh(self):
        """Same row, banked seconds ago: the bank-time probe just proved
        it alive, so the press serves it."""
        now = 1_800_000_000.0
        hit = {"resolved_at": now - 30, "expires_at": None,
               "category": "B", "kind": "file"}
        self.assertTrue(viewer._redirector_mint_is_fresh(hit, now=now))

    def test_row_with_no_timestamp_fails_open(self):
        """A row that cannot prove its age fails open (serve), matching
        ``recheck_banked``'s unaged rule: a cache anomaly must never
        break playback. An expired mint is still refused — the expiry
        is evidence, the missing timestamp is not."""
        now = 1_800_000_000.0
        self.assertTrue(viewer._redirector_mint_is_fresh(
            {"resolved_at": None, "expires_at": now + 3600,
             "category": "B", "kind": "file"}, now=now))
        self.assertFalse(viewer._redirector_mint_is_fresh(
            {"resolved_at": None, "expires_at": now - 10,
             "category": "B", "kind": "file"}, now=now))


# ---------------------------------------------------------------------------
# The redirector, through the real socket server
# ---------------------------------------------------------------------------

class RemintServerBase(unittest.TestCase):
    """One 720p ledger row; the press goes through the real handler.

    The (a) tests and the (b) tests share the server harness but NOT
    a fixture: the (b) rows carry a fresh negative record by design,
    which would poison the (a) control (the bank refuses a row the
    ledger just proved dead). Each subclass builds its own corpus
    and carries only its own tests."""

    def setUp(self):
        os.environ["RADD_STREAM_SECRET"] = SECRET
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "wire.db"
        self._patches = [
            unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
            unittest.mock.patch.object(viewer, "DB_PATH", self.db_path),
            # The sibling warm is a background optimisation: it must never
            # consume a stubbed resolve or decide this press's answer.
            unittest.mock.patch.object(
                viewer, "_start_sibling_warm", return_value=None),
        ]
        for patcher in self._patches:
            patcher.start()
        self.addCleanup(self._stop_patches)
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self._build_corpus()
        self.public = viewer.make_server("127.0.0.1", 0, operator=False)
        threading.Thread(target=self.public.serve_forever, daemon=True).start()
        self.addCleanup(self.public.shutdown)
        self.addCleanup(self.public.server_close)
        self.public_url = f"http://127.0.0.1:{self.public.server_address[1]}"

    def _stop_patches(self):
        for patcher in reversed(self._patches):
            patcher.stop()

    def _build_corpus(self):
        data = {
            "url": "https://site-a.example/example-film/",
            "slug": "example-film",
            "title": "Example Film (2024)",
            "clean_title": "Example Film",
            "year": 2024,
            "content_type": "movie",
            "seasons": None,
            "poster_url": None,
            "backdrop_urls": None,
            "imdb_rating": None,
            "genres": None,
            "synopsis": None,
            "is_18_plus": 0,
            "is_animated": 0,
            "source_site": "site_a",
            "industry": "Hollywood",
            "country": "USA",
            "language": "English",
            "canonical_key": fast_fetch.generate_canonical_key(
                "Example Film", 2024),
            "tmdb_id": None,
            "imdb_id": None,
            "releases": [{
                "release_title": "Example Film 720p",
                "quality": "720p",
                "codec": "x264",
                "size": "1GB",
                "languages": "English",
                "season": None,
                "episode": None,
                "intermediate_url": "https://site-a.example/release",
                "sources": [{
                    "source_name": "Example CDN",
                    "service": "google_cdn",
                    "resource_id": "site_a-id",
                    "source_url": "https://cdn.example/film.mp4",
                    "final_url": "https://cdn.example/film.mp4",
                    "is_temporary": 1,
                }],
            }],
        }
        fast_fetch.save_scraped_data(data, enrich_metadata=False,
                                     ensure_db=False)
        self.source_id = int(self.conn.execute(
            "SELECT id FROM download_sources LIMIT 1").fetchone()[0])

    # ---- the wire ---------------------------------------------------------
    def token(self):
        return redact.mint_token(self.source_id, SECRET)

    def fetch(self, path, *, follow=False, headers=None):
        opener = (urllib.request.build_opener() if follow else
                  urllib.request.build_opener(_NoRedirect))
        request = urllib.request.Request(
            self.public_url + path, headers=headers or {})
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read()

    # ---- the stubbed live resolver ----------------------------------------
    def _mint_stub(self, *, expires_in=3600):
        """A live resolver that mints a distinct URL per call: mint #N
        is the Nth resolve, so a re-press that re-resolves is visible
        as a different Location, and one that replays the bank is
        visible as the same Location with no new call."""
        calls = []

        def fake(source_id, *args, **kwargs):
            calls.append(int(source_id))
            n = len(calls)
            return {
                "success": True,
                "id": int(source_id),
                "url": "https://cdn.example/film.mp4?mint=%d" % n,
                "mime_type": "video/mp4",
                "file_size_bytes": 12345,
                "is_resumable": True,
                "is_temporary": True,
                "service": "google_cdn",
                "expires_in": expires_in,
            }

        fake.calls = calls
        return fake

    # ---- the bank, read and edited directly -------------------------------
    def _ops_conn(self):
        conn = sqlite3.connect(str(ops_db.ops_path(self.db_path)),
                                timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _banked_url(self):
        with self._ops_conn() as conn:
            row = conn.execute(
                "SELECT url FROM resolved_cache WHERE link_id = ?",
                (self.source_id,)).fetchone()
        return row["url"] if row is not None else None

    def _expire_banked_mint(self):
        """The mint dies: its banked expiry moves into the past while
        the row stays lookup-servable (the reverify floor's state)."""
        with self._ops_conn() as conn:
            conn.execute(
                "UPDATE resolved_cache SET expires_at = ? WHERE link_id = ?",
                (time.time() - 10, self.source_id))
            conn.commit()

    def _age_banked_row(self, seconds):
        """The banked row grows old (its mint's death unknown)."""
        with self._ops_conn() as conn:
            conn.execute(
                "UPDATE resolved_cache SET resolved_at = ? WHERE link_id = ?",
                (time.time() - seconds, self.source_id))
            conn.commit()

    # ---- (a) the redirector mints fresh -----------------------------------


class RemintHandlerTests(RemintServerBase):
    """The (a) half: the redirector mints fresh per press."""

    def test_stream_repress_across_expiry_mints_fresh(self):
        """(a): press 1 mints #1; the mint dies; press 2 of the SAME
        handle 302s to a FRESH mint #2, not the dead banked #1."""
        stub = self._mint_stub(expires_in=20)
        handle = self.token()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        first = headers.get("Location")
        self.assertIn("mint=1", first)
        self.assertEqual(self._banked_url(), first)
        self._expire_banked_mint()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        second = headers.get("Location")
        self.assertIn("mint=2", second, second)
        self.assertNotEqual(second, first)
        self.assertEqual(len(stub.calls), 2, stub.calls)
        self.assertEqual(self._banked_url(), second)

    def test_stream_press_within_fresh_window_serves_banked(self):
        """Control for (a): the instant 302 survives — a press seconds
        after the bank, inside the mint's window, serves the banked
        URL with NO new resolve."""
        stub = self._mint_stub(expires_in=3600)
        handle = self.token()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        first = headers.get("Location")
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        self.assertEqual(headers.get("Location"), first)
        self.assertEqual(len(stub.calls), 1, stub.calls)

    def test_stream_repress_on_aging_row_mints_fresh(self):
        """(a), unknown death: press 1 mints #1 with a long window; the
        row ages past the fresh-verdict window; press 2 re-mints #2
        instead of replaying a mint that may have died unnoticed."""
        stub = self._mint_stub(expires_in=3600)
        handle = self.token()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        first = headers.get("Location")
        self.assertIn("mint=1", first)
        self._age_banked_row(700)
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        second = headers.get("Location")
        self.assertIn("mint=2", second, second)
        self.assertNotEqual(second, first)
        self.assertEqual(len(stub.calls), 2, stub.calls)

    def test_download_repress_across_expiry_mints_fresh(self):
        """(a) on the download twin: the same re-press rule — a dead
        banked mint is never 302'd to a downloader either."""
        stub = self._mint_stub(expires_in=20)
        handle = self.token()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/download?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        first = headers.get("Location")
        self.assertIn("mint=1", first)
        self.assertIn("Content-Disposition", headers)
        self._expire_banked_mint()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, headers, _body = self.fetch(
                f"/api/v1/download?id={urllib.parse.quote(handle)}")
        self.assertEqual(status, 302, _body)
        second = headers.get("Location")
        self.assertIn("mint=2", second, second)
        self.assertNotEqual(second, first)
        self.assertEqual(len(stub.calls), 2, stub.calls)
        self.assertEqual(self._banked_url(), second)

    def test_descriptor_press_keeps_serving_banked(self):
        """Scope guard for (a): the rule is the REDIRECTOR's only.
        A ``redirect=0`` descriptor press on a fresh banked row keeps
        serving the bank — the re-mint rule must not slow the
        metadata path."""
        stub = self._mint_stub(expires_in=3600)
        handle = self.token()
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, _headers, body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}"
                "&redirect=0")
        self.assertEqual(status, 200, body)
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(payload["success"], payload)
        self.assertEqual(len(stub.calls), 1, stub.calls)
        with unittest.mock.patch.object(viewer, "_resolve_coalesced", stub):
            status, _headers, body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}"
                "&redirect=0")
        self.assertEqual(status, 200, body)
        self.assertEqual(len(stub.calls), 1, stub.calls)


# ---------------------------------------------------------------------------
# (b) resolveStream on an expired handle, end to end (real resolver)
# ---------------------------------------------------------------------------

_PACKER_FN = (
    "eval(function(p,a,c,k,e,d){e=function(c){return c};"
    "if(!''.replace(/^/,String)){while(c--)if(k[c])p=p.replace("
    "new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}"
    "('0',36,1,'%s'.split('|')))"
)


def _packer_page(snippet):
    return ("<html><head><title>embed</title></head><body>"
            "<script type='text/javascript'>"
            + (_PACKER_FN % snippet) +
            "</script></body></html>").encode("utf-8")


MASTER_BODY = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nv.m3u8\n"
MASTER_HEADERS = {"content-type": "application/vnd.apple.mpegurl",
                  "content-range": "bytes 0-511/12345"}
MASTER_URL = "https://cdn.example/hls2/01/1/master.m3u8"
OLD_URL = "https://cdn.example/hls2/01/1/old.mp4"


def _scripted_http(script):
    calls = []

    def fake(url, headers=None, timeout=None, method="GET", follow=True,
             data=None, **_kw):
        calls.append((url, dict(headers or {}), method))
        if url in script:
            status, body, extra = script[url]
            return status, body, extra, url
        raise AssertionError("unexpected HTTP fetch: %s" % url)

    fake.calls = calls
    return fake


class ResolveExpiredHandleTests(RemintServerBase):
    """The (b) half through the real server with the real resolver:
    a permanent copy with a fresh negative record and a past ledger
    expiry — an expired mint on a live bridge."""

    def _build_corpus(self):
        data = {
            "url": "https://site-a.example/example-film/",
            "slug": "example-film",
            "title": "Example Film (2024)",
            "clean_title": "Example Film",
            "year": 2024,
            "content_type": "movie",
            "seasons": None,
            "poster_url": None,
            "backdrop_urls": None,
            "imdb_rating": None,
            "genres": None,
            "synopsis": None,
            "is_18_plus": 0,
            "is_animated": 0,
            "source_site": "site_a",
            "industry": "Hollywood",
            "country": "USA",
            "language": "English",
            "canonical_key": fast_fetch.generate_canonical_key(
                "Example Film", 2024),
            "tmdb_id": None,
            "imdb_id": None,
            "releases": [{
                "release_title": "Example Film 720p",
                "quality": "720p",
                "codec": "x264",
                "size": "1GB",
                "languages": "English",
                "season": None,
                "episode": None,
                "intermediate_url": "https://site-a.example/release",
                "sources": [{
                    "source_name": "Example CDN",
                    "service": "sbbrisk",
                    "resource_id": "site_a-id",
                    "source_url": "https://sbbrisk.com/e/testid123",
                    "final_url": OLD_URL,
                    "is_temporary": 0,
                }],
            }],
        }
        fast_fetch.save_scraped_data(data, enrich_metadata=False,
                                     ensure_db=False)
        self.source_id = int(self.conn.execute(
            "SELECT id FROM download_sources LIMIT 1").fetchone()[0])
        # A fresh negative record at the current resolver version, and a
        # measured ledger expiry already in the past: the record names
        # the expired token, not a dead source.
        self.conn.execute(
            "UPDATE download_sources SET last_failed_at = ?,"
            " failure_class = 'unwrap_failed', failure_resolver_v = ?,"
            " expires_at = ? WHERE id = ?",
            (time.time() - 60, fast_fetch.RESOLVER_VERSION,
             time.time() - 3600, self.source_id))
        self.conn.commit()

    def setUp(self):
        super().setUp()
        self._patches.extend([
            unittest.mock.patch.object(
                fast_fetch, "fetch_cinemeta_metadata", return_value=None),
            unittest.mock.patch.object(
                fast_fetch, "_stage2_probe", side_effect=self._probe),
            unittest.mock.patch.object(
                current_hosts, "classify_backend", return_value="unknown"),
            unittest.mock.patch.object(
                fast_fetch, "probe_url_ttl",
                return_value=(None, {"observed": False,
                                     "reason": "no_directive"})),
        ])
        for patcher in self._patches[3:]:
            patcher.start()

    @staticmethod
    def _probe(url, *args, **kwargs):
        if url.split("?")[0].endswith(".m3u8"):
            return {"ok": True, "kind": "playlist",
                    "mime": "application/vnd.apple.mpegurl", "size": None,
                    "resumable": False, "renditions": [], "failure": None}
        return {"ok": False, "kind": None, "mime": None, "size": None,
                "resumable": False, "renditions": [], "failure": "probe_error"}

    def _packer_script(self, embed):
        snippet = '"hls2":"%s"' % MASTER_URL
        return _scripted_http({
            embed: (200, _packer_page(snippet), {}),
            MASTER_URL: (206, MASTER_BODY, MASTER_HEADERS),
        })

    def _bank_expired_row(self):
        """The dead mint the handle banked: expired long ago, so the
        descriptor press must miss the bank and re-resolve live."""
        with self._ops_conn() as conn:
            resolved_cache.init_resolved_cache(conn)
            resolved_cache.record_resolved_cache(
                conn, self.source_id,
                {"url": OLD_URL, "mime_type": "video/mp4",
                 "service": "sbbrisk", "is_temporary": 0,
                 "expires_in": 60},
                now=time.time() - 3600)
            conn.commit()

    def test_resolve_expired_handle_succeeds_and_refreshes_bank(self):
        """(b): ``redirect=0`` on the expired handle answers 200 and
        the bank now holds the freshly minted master — the downloader's
        next re-GET of the redirector serves it at once."""
        embed = "https://sbbrisk.com/e/testid123"
        fake = self._packer_script(embed)
        self._bank_expired_row()
        self.assertEqual(self._banked_url(), OLD_URL)
        handle = self.token()
        with unittest.mock.patch.object(hr, "http_request", fake), \
             unittest.mock.patch.object(hr, "unwrap_streamwish",
                                        side_effect=AssertionError(
                                            "sbbrisk must not reach "
                                            "unwrap_streamwish")):
            status, _headers, body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}"
                "&redirect=0")
        self.assertEqual(status, 200, body)
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(payload["success"], payload)
        self.assertEqual(self._banked_url(), MASTER_URL)
        row = self.conn.execute(
            "SELECT final_url, last_failed_at FROM download_sources"
            " WHERE id = ?", (self.source_id,)).fetchone()
        self.assertEqual(row["final_url"], MASTER_URL)
        self.assertIsNone(row["last_failed_at"])

    def test_resolve_genuinely_gone_source_still_404s(self):
        """(b2): the same press with a dead bridge (the embed 404s)
        still answers 404 — and the bank keeps the old row, never a
        stale URL dressed as fresh."""
        embed = "https://sbbrisk.com/e/testid123"
        fake = _scripted_http({embed: (404, b"", {})})
        self._bank_expired_row()
        handle = self.token()
        with unittest.mock.patch.object(hr, "http_request", fake), \
             unittest.mock.patch.object(hr, "unwrap_streamwish",
                                        side_effect=AssertionError(
                                            "sbbrisk must not reach "
                                            "unwrap_streamwish")):
            status, _headers, body = self.fetch(
                f"/api/v1/stream?id={urllib.parse.quote(handle)}"
                "&redirect=0")
        self.assertEqual(status, 404, body)
        self.assertIn(b"no_playable_source", body)
        self.assertEqual(self._banked_url(), OLD_URL)


if __name__ == "__main__":
    print("fixture: %s (offline — loopback server only, no catalog read)"
          % Path(__file__).name)
    unittest.main(verbosity=2)
