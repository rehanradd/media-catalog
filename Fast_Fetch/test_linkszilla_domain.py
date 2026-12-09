#!/usr/bin/env python3
"""
test_linkszilla_domain.py — Offline tests pinning the live linkszilla domain.

Live 2026-12-09 (re-verify §5 item 14, fresh VM probe): the bridge serves
on https://secure.linkszilla.top — a fresh ssrmovies post carries 4 view
links on that host, a view page answers 200 and lists a 16-host mirror
set. The bare domain linkszilla.top is DNS-dead (no address associated
with hostname). Every stored reference already points at the secure host
(registry, unwrap_linkszilla, the ssrmovies button regex, the fast_fetch
extraction regex); these tests pin that so a future edit cannot silently
revert to the dead host, and prove the dead host yields nothing usable.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["RADD_DB_PATH"] = str(Path(_TMP.name) / "linkszilla.db")
sys.path.insert(0, str(Path(__file__).parent))
import fast_fetch

SECURE_VIEW = "https://secure.linkszilla.top/view/79-GqRg1A6"
BARE_VIEW = "https://linkszilla.top/view/79-GqRg1A6"

# Canned secure view page: the live shape (self-link + mirror anchors).
# No hubcloud/direct-cloud anchors: those trigger live unwraps.
VIEW_HTML = """
<html><head><title>LinksZilla - Download Links</title></head><body>
<a href="https://secure.linkszilla.top/view/79-GqRg1A6">This Link</a>
<a href="https://gofile.io/?c=xw67KF">Gofile</a>
<a href="https://1fichier.com/?n7eeg0p1j3is17m81ekb">1fichier</a>
<a href="https://megaup.net/2Zkiy/">MegaUp</a>
<a href="https://multiup.org/download/ecebb790193bc89f75bf09dbe486c9eb/">MultiUp</a>
</body></html>
"""


class LinkszillaDomainTests(unittest.TestCase):
    def test_registry_pins_secure_host(self):
        self.assertEqual(
            fast_fetch.DEFAULT_DOMAINS["linkszilla"],
            "https://secure.linkszilla.top",
        )

    def test_unwrap_secure_view_returns_mirrors(self):
        seen = {}

        def fake_http_get(url, timeout=10, **kwargs):
            seen["url"] = url
            return 200, url, VIEW_HTML

        orig = fast_fetch.http_get
        fast_fetch.http_get = fake_http_get
        try:
            results = fast_fetch.unwrap_linkszilla(SECURE_VIEW)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(seen["url"], SECURE_VIEW)
        services = [r["service"] for r in results]
        self.assertIn("gofile", services)
        self.assertIn("1fichier", services)
        self.assertIn("megaup", services)
        # The self-link is skipped, never returned as a mirror.
        self.assertNotIn(SECURE_VIEW, [r["final_url"] for r in results])

    def test_unwrap_dead_bare_domain_yields_bridge_fallback_only(self):
        # DNS-dead host: the fetch fails, the unwrapper banks the bridge
        # row unverified (its own failure shape) and yields no mirrors.
        def fake_http_get(url, timeout=10, **kwargs):
            return 0, url, ""

        orig = fast_fetch.http_get
        fast_fetch.http_get = fake_http_get
        try:
            results = fast_fetch.unwrap_linkszilla(BARE_VIEW)
        finally:
            fast_fetch.http_get = orig
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["service"], "linkszilla")
        self.assertEqual(results[0]["final_url"], BARE_VIEW)

    def test_ssrmovies_button_requires_secure_host(self):
        # The unwrapper is stubbed to echo its input: what is tested
        # here is the BUTTON regex (secure host required), not the live
        # bridge — an unmocked unwrap would hit the network and resolve
        # the view into its mirrors (that is exactly how this test
        # failed on CI run 48206364408: the secure URL resolved live
        # and no longer appeared verbatim in the sources).
        def fake_unwrap(url):
            return [{
                "source_name": "LinksZilla Bridge",
                "service": "linkszilla",
                "resource_id": url.rstrip("/").split("/")[-1],
                "source_url": url,
                "final_url": url,
                "is_temporary": 0,
            }]

        orig = fast_fetch.unwrap_linkszilla
        fast_fetch.unwrap_linkszilla = fake_unwrap
        try:
            secure_html = (
                '<html><head><title>How to Rob a Bank (2026)</title></head><body>'
                '<a href="https://secure.linkszilla.top/view/79-GqRg1A6">'
                "Watch &amp; Download in 1080p - 2.8GB</a></body></html>"
            )
            data = fast_fetch.extract_post_data_ssrmovies(
                "https://site6.ssrmovies.page/how-to-rob-a-bank-2026/",
                secure_html, verbose=False,
            )
            secure_urls = [
                s["final_url"]
                for r in data["releases"]
                for s in r["sources"]
            ]
            self.assertIn(SECURE_VIEW, secure_urls)
            self.assertTrue(any(
                s["service"] == "linkszilla"
                for r in data["releases"]
                for s in r["sources"]
            ))

            bare_html = secure_html.replace(
                "secure.linkszilla.top", "linkszilla.top"
            )
            data = fast_fetch.extract_post_data_ssrmovies(
                "https://site6.ssrmovies.page/how-to-rob-a-bank-2026/",
                bare_html, verbose=False,
            )
            bare_urls = [
                s["final_url"]
                for r in data["releases"]
                for s in r["sources"]
            ]
            self.assertNotIn(BARE_VIEW, bare_urls)
            self.assertFalse(any(
                "linkszilla" in s["final_url"]
                for r in data["releases"]
                for s in r["sources"]
            ))
        finally:
            fast_fetch.unwrap_linkszilla = orig


if __name__ == "__main__":
    unittest.main()
