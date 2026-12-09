#!/usr/bin/env python3
"""Offline tests for the transfer.it resolver (repo-learnings item 5,
2026-12-09).

Stdlib only, zero network: every request goes through an injected
``fetch`` with the same ``(url, headers, timeout, method, follow,
data)`` shape ``host_resolvers.http_request`` has, so no test can knock
on MEGA or slow a CI box. ``socket.socket`` is replaced with a raiser
so an accidental live request fails the run instead of passing it.

The chain under test is the one the host-recrack audit documented:
POST ``[{"a":"f","c":1,"r":1}]`` to
``https://g.api.mega.co.nz/cs?x=<transferId>&bc=1``, take the first
file node (``t == 0``), POST
``[{"a":"g","n":<handle>,"pt":1,"g":1,"ssl":1}]`` for its download
address, append ``/video.mp4``. The byte probe carries
``Referer: https://transfer.it/`` — the minted address 403s a bare
probe — and the same header is what ``per_url_headers`` serves to the
app for the play. Fixtures are synthetic; no live transfer was
recorded.

    python3 -S Fast_Fetch/test_transferit_unwrap.py
"""
from __future__ import annotations

import json
import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "importers"))
# Fast_Fetch/ too: host_resolvers imports warp_proxy from there.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import host_resolvers as hr  # noqa: E402
import host_classifier as hc  # noqa: E402
import per_url_headers as puh  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *a, **k):
        raise AssertionError("test attempted a live socket")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]

TRANSFER_ID = "AbC123xYz"
PAGE_URL = f"https://transfer.it/t/{TRANSFER_ID}"
API_URL = f"https://g.api.mega.co.nz/cs?x={TRANSFER_ID}&bc=1"
HANDLE = "aBcDeFgH"
FILE_URL = "https://g.api.mega.co.nz/dl/TOKEN123"
FINAL_URL = FILE_URL + "/video.mp4"

# A listing whose first node is a folder (t == 1) and whose second file
# node must NOT win: the resolver takes the FIRST file node.
LISTING = {"f": [
    {"h": "folder01", "t": 1, "a": "folder"},
    {"h": HANDLE, "t": 0, "a": "movie"},
    {"h": "second99", "t": 0, "a": "extra"},
]}
GRANT = {"g": FILE_URL, "s": 123456789}
PROBE_HEADERS = {"content-type": "video/mp4",
                 "content-range": "bytes 0-511/123456789"}


def scripted_fetch(script):
    """A `fetch(url, headers, timeout, method, follow, data)` stand-in.

    `script` maps a URL substring to a (status, body, headers) triple.
    Every call is recorded on `fetch.calls` as (url, headers, method,
    data) so tests can assert on the exact JSON bodies posted.
    """
    calls = []

    def fetch(url, headers=None, timeout=None, method="GET", follow=True,
              data=None, transport_retries=None):
        calls.append((url, dict(headers or {}), method, data))
        for key, value in script.items():
            if key in url:
                status, body, extra = value
                merged = {"content-type": "application/json"}
                merged.update(extra or {})
                return status, body, merged, url
        return 404, b"", {"content-type": "text/html"}, url

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def _json_body(data):
    return json.loads((data or b"").decode("utf-8"))


class ShapeTests(unittest.TestCase):
    def test_share_page_and_id(self):
        self.assertTrue(hr.is_transferit_url(PAGE_URL))
        self.assertEqual(hr.transferit_extract_id(PAGE_URL), TRANSFER_ID)

    def test_www_trailing_slash_query(self):
        self.assertEqual(
            hr.transferit_extract_id(
                f"https://www.transfer.it/t/{TRANSFER_ID}/?x=1"),
            TRANSFER_ID)

    def test_non_transferit_is_empty(self):
        for url in ("https://mega.nz/file/AbC123#key",
                    "https://transfer.it/",
                    "https://transfer.it/t/",
                    "https://transfer.it/t/abc/def",
                    "https://evil-transfer.it/t/abc",
                    ""):
            with self.subTest(url=url):
                self.assertFalse(hr.is_transferit_url(url))
                self.assertEqual(hr.transferit_extract_id(url), "")


class UnwrapTests(unittest.TestCase):
    def _fetch(self, listing=None, grant=None, probe_status=206,
               listing_status=200, grant_status=200):
        script = {
            "g.api.mega.co.nz/cs": (
                listing_status,
                json.dumps(listing if listing is not None
                           else LISTING).encode(),
                {}),
            FILE_URL: (probe_status, b"\x00\x00\x00\x18ftypisom",
                       PROBE_HEADERS),
        }
        # The f-list and the g-grant share one endpoint, so the script
        # cannot tell them apart by URL: serve the listing first, then
        # the grant, in call order.
        calls = {"n": 0}
        base = scripted_fetch(script)
        grant_body = json.dumps(
            grant if grant is not None else GRANT).encode()

        def fetch(url, headers=None, timeout=None, method="GET",
                  follow=True, data=None, transport_retries=None):
            if "g.api.mega.co.nz/cs" in url and method == "POST":
                calls["n"] += 1
                base.calls.append((url, dict(headers or {}), method, data))
                if calls["n"] == 1:
                    status = listing_status
                    body = script["g.api.mega.co.nz/cs"][1]
                else:
                    status = grant_status
                    body = grant_body
                return status, body, {"content-type": "application/json"}, url
            return base(url, headers=headers, timeout=timeout, method=method,
                        follow=follow, data=data,
                        transport_retries=transport_retries)

        fetch.calls = base.calls  # type: ignore[attr-defined]
        return fetch

    def test_full_chain_active(self):
        fetch = self._fetch()
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "transferit")
        self.assertEqual(verdict["final_url"], FINAL_URL)
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["content_type"], "video/mp4")
        self.assertEqual(verdict["size_bytes"], 123456789)
        self.assertEqual(verdict["sources"],
                         [{"url": FINAL_URL, "mime": "",
                           "label": "video.mp4"}])
        # Exactly three requests: list, grant, probe — in that order.
        self.assertEqual([c[0] for c in fetch.calls],
                         [API_URL, API_URL, FINAL_URL])
        self.assertEqual([c[2] for c in fetch.calls],
                         ["POST", "POST", "GET"])

    def test_the_two_posts_carry_the_audit_bodies(self):
        fetch = self._fetch()
        hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        list_call, grant_call, _probe = fetch.calls
        self.assertEqual(list_call[1].get("Content-Type"),
                         "application/json")
        self.assertEqual(_json_body(list_call[3]),
                         [{"a": "f", "c": 1, "r": 1}])
        self.assertEqual(_json_body(grant_call[3]),
                         [{"a": "g", "n": HANDLE, "pt": 1, "g": 1,
                           "ssl": 1}])
        # The folder node is skipped and the second file node never
        # wins: the grant names the FIRST file node.
        self.assertEqual(_json_body(grant_call[3])[0]["n"], HANDLE)

    def test_probe_carries_the_transferit_referer(self):
        fetch = self._fetch()
        hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        probe_call = fetch.calls[2]
        self.assertEqual(probe_call[1].get("Referer"),
                         "https://transfer.it/")
        self.assertTrue(probe_call[1].get("Range", "").startswith("bytes=0-"))

    def test_array_wrapped_api_answers(self):
        # MEGA answers a one-command array with a one-element array.
        fetch = self._fetch(listing=[LISTING], grant=[GRANT])
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], FINAL_URL)

    def test_no_file_node_is_unknown(self):
        fetch = self._fetch(listing={"f": [{"h": "folder01", "t": 1}]})
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no file node", " ".join(verdict["notes"]))
        # The grant is never asked for.
        self.assertEqual(len(fetch.calls), 1)

    def test_empty_listing_is_unknown(self):
        fetch = self._fetch(listing={"f": []})
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_garbage_listing_is_unknown(self):
        fetch = self._fetch(listing="not json at all")
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_list_404_is_dead_list_403_is_blocked(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            with self.subTest(status=status):
                fetch = self._fetch(listing_status=status)
                verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
                self.assertEqual(verdict["status"], expected)

    def test_grant_404_is_dead(self):
        fetch = self._fetch(grant_status=404)
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["final_url"], "")

    def test_grant_without_address_is_unknown(self):
        fetch = self._fetch(grant={"s": 1})
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_probe_404_is_not_active(self):
        fetch = self._fetch(probe_status=404)
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch)
        self.assertNotEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], FINAL_URL)

    def test_verify_false_skips_the_probe(self):
        fetch = self._fetch()
        verdict = hr.unwrap_transferit(PAGE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], FINAL_URL)
        self.assertEqual(len(fetch.calls), 2)

    def test_non_transferit_url_never_fetches(self):
        fetch = self._fetch()
        verdict = hr.unwrap_transferit("https://mega.nz/file/AbC#key",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])


class WiringTests(unittest.TestCase):
    def test_resolver_tables_route_transferit(self):
        self.assertIs(hr.RESOLVER_BY_SERVICE["transferit"],
                      hr.unwrap_transferit)
        self.assertIs(hr.resolver_for_service("transferit"),
                      hr.unwrap_transferit)
        routed = [fn for _s, pred, fn in hr.SERVICE_RESOLVERS
                  if pred(PAGE_URL)]
        self.assertIn(hr.unwrap_transferit, routed)

    def test_classifier_calls_it_a_bridge(self):
        classification = hc.classify(url=PAGE_URL)
        self.assertEqual(classification.category, hc.CATEGORY_BRIDGE)
        self.assertEqual(classification.backend, "transferit")
        self.assertEqual(hc.classify(url="", service="transferit").backend,
                         "transferit")
        self.assertFalse(hc.is_direct_file(PAGE_URL))

    def test_play_headers_carry_the_transferit_referer(self):
        self.assertEqual(
            puh.headers_for_link(service="transferit", embed_url=PAGE_URL,
                                 final_url=FINAL_URL),
            {"Referer": "https://transfer.it/"})
        self.assertEqual(
            puh.headers_for_link(service="", embed_url=PAGE_URL,
                                 final_url=FINAL_URL),
            {"Referer": "https://transfer.it/"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
