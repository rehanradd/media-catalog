#!/usr/bin/env python3
"""Offline tests for the filmyzilla /verified/ -> Workers unwrap
(repo-learnings item 3, 2026-12-09).

Stdlib only, zero network: every request goes through an injected
``fetch``, and ``socket.socket`` is replaced with a raiser so an
accidental live request fails the run instead of passing it.

The chain under test is the one proven live in the host-recrack
investigation §3.6 ("How to Rob a Bank" 2026, 480p, from the Mumbai
VM): a filmyzilla server page offers "Start Download Now" buttons,
each a /verified/<token>/server_<n>/ hop; following the hop redirects
straight to the file on a rotating Cloudflare Workers subdomain
(<random-words>.<random-words>.workers.dev/<n>/<token>/<filename>),
Range 206, 485,969,328 B. The subdomain and the first path number
rotate per request, so the hop is followed live every time and the
Workers URL is never stored or hardcoded. Fixtures below are small
synthetic pages with the same structure as the traced pages — never
recorded pages (a real /verified/ hop would carry a live token).

This is a DIFFERENT path from unwrap_fzsdl (mfilmyzilla template ->
fzsdl cloud -> R2 / Google Drive): that resolver never sees /verified/,
and this one never sees fzsdl cloud URLs.

    python3 -S Fast_Fetch/test_filmyzilla_workers_unwrap.py
"""
from __future__ import annotations

import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

_TMPDIR = tempfile.mkdtemp(prefix="filmyzilla-workers-unwrap-")
_DB_PATH = os.path.join(_TMPDIR, "filmyzilla-workers.db")
os.environ["RADD_DB_PATH"] = _DB_PATH

sys.path.insert(0, str(Path(__file__).resolve().parent / "importers"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fast_fetch  # noqa: E402
import host_resolvers as hr  # noqa: E402


def _raise_socket(*_args, **_kwargs):
    raise AssertionError("live socket use in an offline test")


socket.socket = _raise_socket

SERVER_URL = ("https://www.filmyzilla74.com/server/40808/"
              "How-To-Rob-A-Bank-2026-Hindi-Dubbed-Movie-480p-Web-DL.html")
VERIFIED_1 = "https://www.filmyzilla74.com/verified/5ru/server_1/"
VERIFIED_2 = "https://www.filmyzilla74.com/verified/5ru/server_2/"
VERIFIED_3 = "https://www.filmyzilla74.com/verified/5ru/server_3/"
VERIFIED_4 = "https://www.filmyzilla74.com/verified/5ru/server_4/"
TOKEN = ("AhUOChdfSl8aFBhXAVJQEV5RS0wBBFVCXlAbT10AA0BZWUoYXAFdSQgFGU"
         "1KF1deDgQMVVBVXUBSTxcREg")
FILE_NAME = "How_To_Rob_A_Bank_%282026%29_Hindi_Dubbed_Movie_480p_Web-DL.mkv"
WORKER_1 = ("https://super-wave-c64e.prune-scary-visor.workers.dev/"
            "1796850577/" + TOKEN + "/" + FILE_NAME)
WORKER_2 = ("https://raspy-bush-e6ad.viral-neuron-yelp.workers.dev/"
            "1796850578/" + TOKEN + "/" + FILE_NAME)
FILE_SIZE = 485969328


def server_page(buttons=(VERIFIED_1, VERIFIED_2, VERIFIED_3, VERIFIED_4)):
    anchors = "".join(
        '<a href="%s">Start Download Now</a>' % href for href in buttons)
    return ("<html><head><title>How to Rob a Bank (2026)</title></head>"
            "<body><div class=\"downloads\">" + anchors + "</div></body></html>")


def probe_headers(content_type="video/x-matroska", total=FILE_SIZE):
    return {"content-type": content_type,
            "content-range": "bytes 0-511/%d" % total,
            "content-length": str(total)}


class FakeFetch:
    """The ``fetch`` seam: canned (status, body, headers, final_url) per URL.

    A hop answer carries its redirect in a lowercase ``location`` header,
    exactly like the keep-alive transport returns it; a probe answer
    carries a 206 + video content type + Content-Range.
    """

    def __init__(self, pages: dict):
        self.pages = pages
        self.calls: list = []

    def __call__(self, url, headers=None, method="GET", follow=True,
                 data=None, timeout=None):
        self.calls.append((url, dict(headers or {}), method, follow))
        return self.pages.get(url, (404, "", {}, url))


def hop_to(location: str):
    return (302, "", {"location": location}, "")


def probe_ok(url: str):
    return (206, b"\x1a\x45\xdf\xa3" + b"\x00" * 508,
            probe_headers(), url)


class ShapeTests(unittest.TestCase):
    def test_verified_url_positive(self):
        self.assertTrue(hr.is_filmyzilla_verified_url(VERIFIED_1))
        self.assertTrue(hr.is_filmyzilla_verified_url(
            "https://www.filmyzilla95.com/verified/5ru/server_4/"))

    def test_verified_url_negatives(self):
        # fzsdl cloud URLs are a different path and never match here.
        self.assertFalse(hr.is_filmyzilla_verified_url(
            "https://fzsdl.xyz/cloud/7OMzuVp1qE"))
        # The Workers file itself is not a hop.
        self.assertFalse(hr.is_filmyzilla_verified_url(WORKER_1))
        # A /verified/ path on a non-filmyzilla host is not ours.
        self.assertFalse(hr.is_filmyzilla_verified_url(
            "https://example.com/verified/5ru/server_1/"))
        self.assertFalse(hr.is_filmyzilla_verified_url(""))
        self.assertFalse(hr.is_filmyzilla_verified_url(None))

    def test_server_page_positive(self):
        self.assertTrue(hr.is_filmyzilla_server_page(SERVER_URL))
        self.assertTrue(hr.is_filmyzilla_server_page(
            "https://www.filmyzilla95.com/server/40808/x.html"))

    def test_server_page_negatives(self):
        self.assertFalse(hr.is_filmyzilla_server_page(
            "https://www.filmyzilla95.com/movie/22620/"
            "How-to-rob-a-bank-(2026)-hindi-dubbed-movie.html"))
        self.assertFalse(hr.is_filmyzilla_server_page(VERIFIED_1))
        self.assertFalse(hr.is_filmyzilla_server_page(""))


class ExtractLinksTests(unittest.TestCase):
    def test_four_buttons_in_page_order(self):
        links = hr.filmyzilla_verified_links(server_page(), SERVER_URL)
        self.assertEqual(links,
                         [VERIFIED_1, VERIFIED_2, VERIFIED_3, VERIFIED_4])

    def test_relative_hrefs_resolved(self):
        page = ('<a href="/verified/5ru/server_1/">Start Download Now</a>'
                '<a href="/verified/5ru/server_2/">Start Download Now</a>')
        self.assertEqual(hr.filmyzilla_verified_links(page, SERVER_URL),
                         [VERIFIED_1, VERIFIED_2])

    def test_ampersand_unescaped_and_duplicates_dropped(self):
        page = ('<a href="/verified/5ru/server_1/?a=1&amp;b=2">x</a>'
                '<a href="/verified/5ru/server_1/?a=1&amp;b=2">x</a>')
        links = hr.filmyzilla_verified_links(page, SERVER_URL)
        self.assertEqual(len(links), 1)
        self.assertIn("a=1&b=2", links[0])

    def test_non_verified_anchors_ignored(self):
        page = ('<a href="https://www.filmyzilla74.com/">home</a>'
                '<a href="/verified/5ru/server_1/">Start Download Now</a>'
                '<a href="https://ads.example.com/click">ad</a>')
        self.assertEqual(hr.filmyzilla_verified_links(page, SERVER_URL),
                         [VERIFIED_1])

    def test_empty_and_garbage(self):
        self.assertEqual(hr.filmyzilla_verified_links("", SERVER_URL), [])
        self.assertEqual(
            hr.filmyzilla_verified_links("<html></html>", SERVER_URL), [])


class FollowHopTests(unittest.TestCase):
    def test_single_redirect_is_the_file(self):
        fetch = FakeFetch({VERIFIED_1: hop_to(WORKER_1)})
        file_url, status, note = hr._filmyzilla_follow_verified(fetch,
                                                                VERIFIED_1)
        self.assertEqual(file_url, WORKER_1)
        self.assertEqual(status, 302)
        self.assertEqual(note, "")
        # The hop is a no-follow GET, and the Workers file itself is never
        # fetched here: the chain stops at the redirect target.
        self.assertEqual(fetch.calls, [(VERIFIED_1, {}, "GET", False)])

    def test_200_direct_is_the_file_itself(self):
        fetch = FakeFetch({VERIFIED_1: (200, b"", {}, VERIFIED_1)})
        file_url, status, note = hr._filmyzilla_follow_verified(fetch,
                                                                VERIFIED_1)
        self.assertEqual(file_url, VERIFIED_1)
        self.assertEqual(status, 200)
        self.assertEqual(note, "")

    def test_two_hops_followed(self):
        mid = "https://www.filmyzilla74.com/verified/5ru/server_1/?hop=2"
        fetch = FakeFetch({VERIFIED_1: hop_to(mid), mid: hop_to(WORKER_1)})
        file_url, status, _note = hr._filmyzilla_follow_verified(fetch,
                                                                 VERIFIED_1)
        self.assertEqual(file_url, WORKER_1)
        self.assertEqual(status, 302)
        self.assertEqual([c[0] for c in fetch.calls], [VERIFIED_1, mid])

    def test_redirect_without_location_is_empty(self):
        fetch = FakeFetch({VERIFIED_1: (302, "", {}, VERIFIED_1)})
        file_url, _status, note = hr._filmyzilla_follow_verified(fetch,
                                                                 VERIFIED_1)
        self.assertEqual(file_url, "")
        self.assertIn("no Location", note)

    def test_404_and_403_return_the_address_with_its_status(self):
        # The hop's job is only to resolve the chain; the probe decides
        # whether the address serves media, so a 404/403 still returns it.
        fetch = FakeFetch({VERIFIED_1: (404, "", {}, VERIFIED_1)})
        file_url, status, note = hr._filmyzilla_follow_verified(fetch,
                                                                VERIFIED_1)
        self.assertEqual((file_url, status, note), (VERIFIED_1, 404, ""))
        fetch = FakeFetch({VERIFIED_1: (403, "", {}, VERIFIED_1)})
        file_url, status, note = hr._filmyzilla_follow_verified(fetch,
                                                                VERIFIED_1)
        self.assertEqual((file_url, status, note), (VERIFIED_1, 403, ""))

    def test_redirect_loop_is_capped(self):
        fetch = FakeFetch({VERIFIED_1: hop_to(VERIFIED_1)})
        file_url, _status, note = hr._filmyzilla_follow_verified(fetch,
                                                                 VERIFIED_1)
        self.assertEqual(file_url, "")
        self.assertIn("redirect budget", note)
        self.assertEqual(len(fetch.calls), hr._FILMYZILLA_MAX_HOPS)


class UnwrapTests(unittest.TestCase):
    def _fetch_for(self, server_body=None, hops=None, probes=None):
        pages = {}
        if server_body is not None:
            pages[SERVER_URL] = (200, server_body, {}, SERVER_URL)
        for hop_url, target in (hops or {}).items():
            pages[hop_url] = hop_to(target)
        for probe_url, answer in (probes or {}).items():
            pages[probe_url] = answer
        return FakeFetch(pages)

    def test_server_page_first_button_wins(self):
        fetch = self._fetch_for(
            server_body=server_page(),
            hops={VERIFIED_1: WORKER_1, VERIFIED_2: WORKER_2},
            probes={WORKER_1: probe_ok(WORKER_1)})
        verdict = hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], WORKER_1)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["service"], "filmyzilla")
        self.assertEqual(verdict["size_bytes"], FILE_SIZE)
        self.assertEqual(verdict["content_type"], "video/x-matroska")
        # The hop was never followed with a body-reading GET.
        hop_calls = [c for c in fetch.calls if c[0] == VERIFIED_1]
        self.assertTrue(hop_calls and all(c[3] is False for c in hop_calls))
        # The second button was never tried: the first probe already won.
        self.assertNotIn(VERIFIED_2, [c[0] for c in fetch.calls])

    def test_direct_verified_url_input(self):
        fetch = self._fetch_for(
            hops={VERIFIED_1: WORKER_1},
            probes={WORKER_1: probe_ok(WORKER_1)})
        verdict = hr.unwrap_filmyzilla_workers(VERIFIED_1, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], WORKER_1)

    def test_dead_first_button_falls_through_to_second(self):
        fetch = self._fetch_for(
            server_body=server_page(),
            hops={VERIFIED_1: WORKER_1, VERIFIED_2: WORKER_2},
            probes={WORKER_1: (404, b"", {}, WORKER_1),
                    WORKER_2: probe_ok(WORKER_2)})
        verdict = hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], WORKER_2)

    def test_hop_off_workers_is_refused(self):
        ad_url = "https://ads.example.com/click?x=1"
        fetch = self._fetch_for(
            server_body=server_page((VERIFIED_1,)),
            hops={VERIFIED_1: ad_url},
            probes={ad_url: probe_ok(ad_url)})
        verdict = hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")
        self.assertTrue(any("off Workers" in n for n in verdict["notes"]))

    def test_all_buttons_dead_is_dead(self):
        fetch = self._fetch_for(
            server_body=server_page((VERIFIED_1, VERIFIED_2)),
            hops={VERIFIED_1: WORKER_1, VERIFIED_2: WORKER_2},
            probes={WORKER_1: (404, b"", {}, WORKER_1),
                    WORKER_2: (410, b"", {}, WORKER_2)})
        verdict = hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["final_url"], "")

    def test_server_page_404_is_dead_403_is_blocked(self):
        fetch = FakeFetch({SERVER_URL: (404, "", {}, SERVER_URL)})
        self.assertEqual(
            hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)["status"],
            "dead")
        fetch = FakeFetch({SERVER_URL: (403, "", {}, SERVER_URL)})
        self.assertEqual(
            hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)["status"],
            "blocked")

    def test_server_page_without_buttons_is_unknown(self):
        fetch = self._fetch_for(server_body="<html><body>no links</body></html>")
        verdict = hr.unwrap_filmyzilla_workers(SERVER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertTrue(any("/verified/" in n for n in verdict["notes"]))

    def test_verified_hop_403_is_unknown_not_dead(self):
        fetch = FakeFetch({VERIFIED_1: (403, "", {}, VERIFIED_1)})
        verdict = hr.unwrap_filmyzilla_workers(VERIFIED_1, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")

    def test_verify_false_returns_file_unprobed(self):
        fetch = self._fetch_for(hops={VERIFIED_1: WORKER_1})
        verdict = hr.unwrap_filmyzilla_workers(VERIFIED_1, fetch=fetch,
                                               verify=False)
        self.assertEqual(verdict["final_url"], WORKER_1)
        self.assertEqual(verdict["status"], "unverified")
        self.assertNotIn(WORKER_1, [c[0] for c in fetch.calls])

    def test_non_filmyzilla_url_never_fetches(self):
        fetch = FakeFetch({})
        verdict = hr.unwrap_filmyzilla_workers(
            "https://fzsdl.xyz/cloud/7OMzuVp1qE", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_no_workers_subdomain_is_hardcoded(self):
        # The rotating subdomain comes from the live hop, never a literal:
        # the fixture subdomains must not appear in the module source.
        source = Path(hr.__file__).read_text()
        self.assertNotIn("prune-scary-visor", source)
        self.assertNotIn("viral-neuron-yelp", source)
        self.assertNotIn("super-wave-c64e", source)
        self.assertNotIn("raspy-bush-e6ad", source)


class DispatcherTests(unittest.TestCase):
    def test_service_label_routes_to_unwrapper(self):
        self.assertIs(hr.resolver_for_service("filmyzilla"),
                      hr.unwrap_filmyzilla_workers)
        # The fzsdl path is a different resolver and stays unrouted here.
        self.assertIsNone(hr.resolver_for_service("fzsdl"))

    def test_shape_routing_claims_verified_before_mxdrop_catchall(self):
        routed = [fn for (_svc, pred, fn) in hr.SERVICE_RESOLVERS
                  if pred(VERIFIED_1)]
        self.assertEqual(routed[0], hr.unwrap_filmyzilla_workers)
        routed = [fn for (_svc, pred, fn) in hr.SERVICE_RESOLVERS
                  if pred(SERVER_URL)]
        self.assertEqual(routed[0], hr.unwrap_filmyzilla_workers)

    def test_resolve_service_routes_verified_url(self):
        # resolve_service has no fetch seam, so the wiring is proven by
        # routing the URL through the table's own predicate + function
        # with the canned fetch instead of a live call.
        entry = next((fn for (_svc, pred, fn) in hr.SERVICE_RESOLVERS
                      if pred(VERIFIED_1)), None)
        self.assertIs(entry, hr.unwrap_filmyzilla_workers)
        fetch = FakeFetch({VERIFIED_1: hop_to(WORKER_1),
                           WORKER_1: probe_ok(WORKER_1)})
        verdict = entry(VERIFIED_1, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], WORKER_1)


def _no_directive_ttl(url):
    return None, {"observed": False, "reason": "no_directive"}


class FilmyzillaDispatchTests(unittest.TestCase):
    """The serve-path branch: a press on a stored filmyzilla /server/
    row runs the unwrapper and banks the Workers file it proves."""

    def setUp(self):
        if os.path.exists(_DB_PATH):
            os.remove(_DB_PATH)
        fast_fetch.init_db()
        with sqlite3.connect(_DB_PATH) as conn:
            conn.execute(
                "INSERT INTO posts (id, url, title, is_18_plus) "
                "VALUES (1, 'https://example.test/post-1', 'Example', 0)")
            conn.execute(
                "INSERT INTO releases (id, post_id, release_title, quality) "
                "VALUES (1, 1, 'Example 480p', '480p')")
            conn.commit()
        self._next_source = 0

    def _add_source(self, service, source_url, final_url,
                    is_temporary=1, status="active"):
        self._next_source += 1
        sid = self._next_source
        with sqlite3.connect(_DB_PATH) as conn:
            conn.execute(
                "INSERT INTO download_sources "
                "(id, release_id, service, source_name, source_url, "
                " final_url, is_temporary, status) "
                "VALUES (?, 1, ?, ?, ?, ?, ?, ?)",
                (sid, service, service, source_url, final_url,
                 is_temporary, status))
            conn.commit()
        return sid

    def _row(self, sid):
        with sqlite3.connect(_DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            return dict(conn.execute(
                "SELECT * FROM download_sources WHERE id = ?",
                (sid,)).fetchone())

    def test_filmyzilla_dispatch_routes_server_page_to_workers(self):
        sid = self._add_source("filmyzilla", SERVER_URL, SERVER_URL)
        fetch = FakeFetch({
            SERVER_URL: (200, server_page(), {}, SERVER_URL),
            VERIFIED_1: hop_to(WORKER_1),
            WORKER_1: probe_ok(WORKER_1),
        })
        with patch.object(hr, "http_request", fetch), \
                patch.object(fast_fetch, "probe_url_ttl",
                             side_effect=_no_directive_ttl):
            res = fast_fetch.resolve_live_source(sid, v2=True)
        self.assertTrue(res["success"], res)
        self.assertEqual(res["url"], WORKER_1)
        self.assertTrue(res["refreshed"])
        self.assertFalse(res["cached"])
        self.assertEqual(self._row(sid)["final_url"], WORKER_1)

    def test_filmyzilla_dispatch_without_buttons_is_honest_failure(self):
        sid = self._add_source("filmyzilla", SERVER_URL, SERVER_URL)
        fetch = FakeFetch({
            SERVER_URL: (200, "<html><body>no links</body></html>", {},
                         SERVER_URL),
        })
        with patch.object(hr, "http_request", fetch), \
                patch.object(fast_fetch, "probe_url_ttl",
                             side_effect=_no_directive_ttl):
            res = fast_fetch.resolve_live_source(sid, v2=True)
        self.assertFalse(res["success"])
        self.assertEqual(res.get("code"), "no_playable_source")
        self.assertFalse(res.get("unprobed"),
                         "a branch ran, so the failure is measured, "
                         "not unprobed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
