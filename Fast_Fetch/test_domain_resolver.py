#!/usr/bin/env python3
"""
test_domain_resolver.py — Unit tests for the Session 106 domain tracker.

Covers domain_resolver.py (resolve_site chain, content verification,
registry v2) and the importer wiring (every importer reads the registry).

100% Python Standard Library. Zero external dependencies. Offline — the
network is a stub fetcher in every test; no live request is ever made.
The one live proof (the chain resolving all 19 real sites) runs from the
Oracle VM, not here; its results are in the Session 106 checkpoint.

Tests:
  1. verify_candidate: wp-json pass / IPTV-spam reject / no-quality-marker
     reject / empty / not-JSON / link-elsewhere; sitemap pass / thin-doorway
     reject / sitemapindex with 2 locs / no-same-host / sitemap on an
     unrelated host (live hdtvb->geekextreme catch); homepage pass /
     too-small / no-slug / parked markers / hijack redirect / CF challenge.
  2. resolve_site (stub fetcher + temp registry): cached hit, mirror
     fallback, GitHub hit, TLD probe incl. www variant (chain gap a),
     numeric probe, sister harvest, DDG hit, DDG slug-only filter +
     unrelated-host-never-verifies (live hdtvb->geekextreme catch),
     Telegram hit, all-fail -> "" with the old base kept (never a guessed
     domain), CF-only -> status unverifiable.
  3. Registry v2: load/save round-trip, get_active_base_url fallback,
     probe_site shift updates the registry, probe_all_sites only_stale
     skips a freshly verified site.
  4. Importer wiring: every import_*.py reads the registry
     (get_active_base_url), and three real clients resolve their base
     from the shipped registry.
  5. Phase-1 registry hardening (ported from feat/phase1-resolved-cache):
     atomic save_registry, lock-protected update_site_registry,
     blocked-vs-down (WAF refusal never demotes a domain). Main's
     discovery chain already subsumes the branch's TLD-rotation sweep,
     so the rotation tests were not ported.
"""

import fcntl
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import domain_resolver as dr
import recheck_queue as rq
import remap_hdtvb as rm

WP_GOOD = json.dumps([
    {"link": "https://new1.ssrmovies.page/post/one/",
     "title": {"rendered": "The Great Indian Kapil Show S05 1080p 720p WEB-DL"}},
    {"link": "https://new1.ssrmovies.page/post/two/",
     "title": {"rendered": "Pushpa 2 The Rule 2024 Hindi 720p HDRip"}},
])
WP_IPTV_SPAM = json.dumps([
    {"link": "https://ssrmovies.vip/post/one/",
     "title": {"rendered": "MagentaTV kostenlos testen - 8K IPTV USA"}},
    {"link": "https://ssrmovies.vip/post/two/",
     "title": {"rendered": "Best IPTV Subscription 2026 - 8K IPTV USA"}},
])
WP_NO_MARKER = json.dumps([
    {"link": "https://new1.ssrmovies.page/post/one/",
     "title": {"rendered": "A Quiet Drama Without Any Quality Tag"}},
])
SITEMAP_GOOD = "<urlset>" + "".join(
    f"<url><loc>https://vegamovies.lease/post-{i}/</loc></url>" for i in range(12)
) + "</urlset>"
SITEMAP_THIN = "<urlset><url><loc>https://vegamovies.xyz/lander</loc></url></urlset>"
SITEMAP_INDEX = ("<sitemapindex>"
                 "<sitemap><loc>https://vegamovies.lease/s1.xml</loc></sitemap>"
                 "<sitemap><loc>https://vegamovies.lease/s2.xml</loc></sitemap>"
                 "</sitemapindex>")
SITEMAP_FOREIGN = "<urlset>" + "".join(
    f"<url><loc>https://other-site.test/post-{i}/</loc></url>" for i in range(12)
) + "</urlset>"
HOMEPAGE_GOOD = (
    "<html><head><title>Hindilinks4u - Watch Hindi Movies Online</title></head><body>"
    + "<p>" + ("Hindi movie news, reviews and download updates. " * 80) + "</p>"
    + "".join(f'<a href="https://www.hindilinks4u.zip/movie-{i}/">Movie {i}</a>'
              for i in range(5))
    + "</body></html>"
)
HOMEPAGE_PARKED = "<html><head><title>hindilinks4u.zip</title></head><body>" + ("x" * 3000) + \
    "<p>This domain is for sale — buy this domain now on Sedo.</p></body></html>"


def wp_entry(site="ssrmovies", slugs=None, base="https://new1.ssrmovies.page"):
    return {"site_name": site, "slug_variants": slugs or [site],
            "api_type": "wp_rest_api", "active_base_url": base}


def sitemap_entry(site="vegamovies"):
    return {"site_name": site, "slug_variants": [site],
            "api_type": "xml_sitemap",
            "active_base_url": f"https://{site}.lease"}


def home_entry(site="hindilinks4u"):
    return {"site_name": site, "slug_variants": [site],
            "api_type": "homepage",
            "active_base_url": f"https://www.{site}.zip"}


class StubFetch:
    """A stub fetcher: routes are exact-URL -> (status, final_url, text, error).

    Unrouted URLs fail closed (status 0, 'unrouted') so a test that forgets
    a route fails loudly instead of silently passing on an empty body.
    """

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=8, max_bytes=200_000):
        self.calls.append(url)
        for prefix, value in self.routes.items():
            if url == prefix or url.startswith(prefix + "?"):
                return value
        return (0, url, "", "unrouted-stub-url")


class VerifyCandidateTests(unittest.TestCase):
    def test_wp_good_passes(self):
        ok, reason, by = dr.verify_candidate(
            wp_entry(), "https://new1.ssrmovies.page", 200,
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", WP_GOOD)
        self.assertTrue(ok, reason)
        self.assertEqual(by, "wp-json")

    def test_wp_iptv_spam_rejected(self):
        # Chain gap (b): ssrmovies.vip passed the old host-only check with
        # all-IPTV posts. The content-kind check must reject it.
        ok, reason, _ = dr.verify_candidate(
            wp_entry(), "https://ssrmovies.vip", 200,
            "https://ssrmovies.vip/wp-json/wp/v2/posts?per_page=3", WP_IPTV_SPAM)
        self.assertFalse(ok)
        self.assertEqual(reason, "wp-json-iptv-spam")

    def test_wp_no_quality_marker_rejected(self):
        ok, reason, _ = dr.verify_candidate(
            wp_entry(), "https://new1.ssrmovies.page", 200,
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", WP_NO_MARKER)
        self.assertFalse(ok)
        self.assertEqual(reason, "wp-json-no-quality-marker")

    def test_wp_empty_and_not_json_rejected(self):
        for body, want in (("[]", "wp-json-empty"),
                           ("not json at all", "wp-json-not-json")):
            ok, reason, _ = dr.verify_candidate(
                wp_entry(), "https://new1.ssrmovies.page", 200,
                "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", body)
            self.assertFalse(ok)
            self.assertEqual(reason, want)

    def test_wp_link_elsewhere_rejected(self):
        body = json.dumps([{"link": "https://other-host.test/post/",
                            "title": {"rendered": "Movie 2024 720p WEB-DL"}}])
        ok, reason, _ = dr.verify_candidate(
            wp_entry(), "https://new1.ssrmovies.page", 200,
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", body)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("wp-json-link-elsewhere"))

    def test_sitemap_good_passes(self):
        ok, reason, by = dr.verify_candidate(
            sitemap_entry(), "https://vegamovies.lease", 200,
            "https://vegamovies.lease/sitemap.xml", SITEMAP_GOOD)
        self.assertTrue(ok, reason)
        self.assertEqual(by, "sitemap")

    def test_sitemap_thin_doorway_rejected(self):
        # vegamovies.xyz served a valid sitemap with exactly 1 loc (…/lander).
        ok, reason, _ = dr.verify_candidate(
            sitemap_entry(), "https://vegamovies.xyz", 200,
            "https://vegamovies.xyz/sitemap.xml", SITEMAP_THIN)
        self.assertFalse(ok)
        self.assertEqual(reason, "sitemap-too-thin:1-locs")

    def test_sitemap_index_with_two_locs_passes(self):
        ok, reason, _ = dr.verify_candidate(
            sitemap_entry(), "https://vegamovies.lease", 200,
            "https://vegamovies.lease/sitemap.xml", SITEMAP_INDEX)
        self.assertTrue(ok, reason)

    def test_sitemap_no_same_host_rejected(self):
        ok, reason, _ = dr.verify_candidate(
            sitemap_entry(), "https://vegamovies.lease", 200,
            "https://vegamovies.lease/sitemap.xml", SITEMAP_FOREIGN)
        self.assertFalse(ok)
        self.assertEqual(reason, "sitemap-no-same-host-loc")

    def test_homepage_good_passes(self):
        ok, reason, by = dr.verify_candidate(
            home_entry(), "https://www.hindilinks4u.zip", 200,
            "https://www.hindilinks4u.zip/", HOMEPAGE_GOOD)
        self.assertTrue(ok, reason)
        self.assertEqual(by, "homepage")

    def test_homepage_parked_rejected(self):
        ok, reason, _ = dr.verify_candidate(
            home_entry(), "https://www.hindilinks4u.zip", 200,
            "https://www.hindilinks4u.zip/", HOMEPAGE_PARKED)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("parked-marker:"))

    def test_homepage_too_small_rejected(self):
        ok, reason, _ = dr.verify_candidate(
            home_entry(), "https://www.hindilinks4u.zip", 200,
            "https://www.hindilinks4u.zip/", "<html><title>hi</title></html>")
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("homepage-too-small:"))

    def test_hijack_redirect_rejected(self):
        # desicinemas.tv -> koi5000sultan.com: the final host lacks the slug.
        ok, reason, _ = dr.verify_candidate(
            {"site_name": "desicinemas", "slug_variants": ["desicinemas"],
             "api_type": "xml_sitemap"},
            "https://desicinemas.tv", 200,
            "https://koi5000sultan.com/", SITEMAP_GOOD)
        self.assertFalse(ok)
        self.assertEqual(reason, "host-no-site-slug:koi5000sultan.com")

    def test_sitemap_on_unrelated_host_rejected(self):
        # Live catch 2026-11-08: hdtvb -> www.geekextreme.com, a tech blog
        # whose sitemapindex (19 sub-sitemaps) passed the sitemap branch.
        # The final host never carried the site slug, so it must fail here
        # no matter how structurally perfect the sitemap is.
        index = ("<sitemapindex>" + "".join(
            f"<sitemap><loc>https://www.geekextreme.com/s{i}.xml</loc></sitemap>"
            for i in range(19)) + "</sitemapindex>")
        ok, reason, _ = dr.verify_candidate(
            {"site_name": "hdtvb", "slug_variants": ["hdtvb", "hdutv"],
             "api_type": "xml_sitemap"},
            "https://www.geekextreme.com", 200,
            "https://www.geekextreme.com/sitemap.xml", index)
        self.assertFalse(ok)
        self.assertEqual(reason, "host-no-site-slug:www.geekextreme.com")

    def test_cloudflare_challenge_is_a_fail_with_its_own_reason(self):
        ok, reason, _ = dr.verify_candidate(
            wp_entry(), "https://new1.ssrmovies.page", 403,
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
            "<html><title>Just a moment...</title></html>")
        self.assertFalse(ok)
        self.assertEqual(reason, "cloudflare-challenge http403")

    def test_no_response_is_a_fail(self):
        ok, reason, _ = dr.verify_candidate(wp_entry(), "https://new1.ssrmovies.page",
                                            0, "https://new1.ssrmovies.page", "")
        self.assertFalse(ok)
        self.assertEqual(reason, "no-response")


def temp_registry(sites):
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "domain_registry.json"
    path.write_text(json.dumps({"version": "2.0", "sites": sites}), encoding="utf-8")
    return tmp, path


def site_entry(**over):
    entry = {"active_base_url": "https://new1.ssrmovies.page",
             "known_mirrors": ["https://new1.ssrmovies.page"],
             "slug_variants": ["ssrmovies"], "tld_history": ["page", "surf"],
             "api_type": "wp_rest_api", "status": "active"}
    entry.update(over)
    return entry


class ResolveSiteTests(unittest.TestCase):
    def test_cached_hit_returns_base_and_refreshes_registry(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", WP_GOOD, None),
        })
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://new1.ssrmovies.page")
        self.assertEqual(len(stub.calls), 1)  # one probe, no chain steps
        reg = dr.load_registry(path)
        self.assertEqual(reg["sites"]["ssrmovies"]["verified_by"], "wp-json")
        self.assertTrue(reg["sites"]["ssrmovies"]["last_verified"])
        tmp.cleanup()

    def test_mirror_fallback_records_rotation(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page", "https://ssrmovies.surf"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                0, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", "", "timeout"),
            "https://ssrmovies.surf/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.surf/wp-json/wp/v2/posts?per_page=3", WP_GOOD.replace(
                    "new1.ssrmovies.page", "ssrmovies.surf"), None),
        })
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://ssrmovies.surf")
        reg = dr.load_registry(path)
        hist = reg["sites"]["ssrmovies"]["rotation_history"]
        self.assertEqual(hist[0]["domain"], "https://new1.ssrmovies.page")
        self.assertEqual(hist[1]["domain"], "https://ssrmovies.surf")
        tmp.cleanup()

    def test_github_hit_when_cached_and_mirrors_fail(self):
        tmp, path = temp_registry({"hdhub4u": site_entry(
            active_base_url="https://new8.hdhub4u.cl",
            known_mirrors=["https://new8.hdhub4u.cl"],
            slug_variants=["hdhub4u"], tld_history=["cl"],
            api_type="xml_sitemap")})
        dr._GITHUB_CACHE["lists"] = {}
        dr._GITHUB_CACHE["fetched_at"] = 0.0
        stub = StubFetch({
            "https://raw.githubusercontent.com/SaurabhKaperwan/Utils/refs/heads/main/urls.json": (
                200, "https://raw.githubusercontent.com/x/urls.json",
                json.dumps({"hdhub4u": "https://new12.hdhub4u.cl"}), None),
            "https://raw.githubusercontent.com/phisher98/TVVVV/refs/heads/main/domains.json": (
                200, "https://raw.githubusercontent.com/x/domains.json",
                json.dumps({"hdhub4u": "https://new12.hdhub4u.cl"}), None),
            "https://new12.hdhub4u.cl/sitemap.xml": (
                200, "https://new12.hdhub4u.cl/sitemap.xml", SITEMAP_GOOD.replace(
                    "vegamovies.lease", "new12.hdhub4u.cl"), None),
        })
        # The sitemap fixture is vegamovies-shaped; rebuild it for hdhub4u.
        stub.routes["https://new12.hdhub4u.cl/sitemap.xml"] = (
            200, "https://new12.hdhub4u.cl/sitemap.xml",
            "<urlset>" + "".join(
                f"<url><loc>https://new12.hdhub4u.cl/post-{i}/</loc></url>"
                for i in range(12)) + "</urlset>", None)
        # The registry entry needs github_keys for the chain to consult the lists.
        reg = dr.load_registry(path)
        reg["sites"]["hdhub4u"]["github_keys"] = {"saurabh": "hdhub4u", "phisher": "hdhub4u"}
        dr.save_registry(reg, path)
        got = dr.resolve_site("hdhub4u", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://new12.hdhub4u.cl")
        tmp.cleanup()

    def test_tld_probe_tries_www_variant(self):
        # Chain gap (a): rareanimes.fans 301s to www.rareanimes.fans and the
        # bare probe never proves the site. The www variant must be tried.
        tmp, path = temp_registry({"rareanimes": site_entry(
            active_base_url="https://www.rareanimes.mov",
            known_mirrors=["https://www.rareanimes.mov"],
            slug_variants=["rareanimes"], tld_history=["fans", "mov"],
            api_type="wp_rest_api")})
        good_www = WP_GOOD.replace("new1.ssrmovies.page", "www.rareanimes.fans")
        stub = StubFetch({
            "https://www.rareanimes.fans/wp-json/wp/v2/posts": (
                200, "https://www.rareanimes.fans/wp-json/wp/v2/posts?per_page=3",
                good_www, None),
        })
        got = dr.resolve_site("rareanimes", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://www.rareanimes.fans")
        self.assertTrue(any("www.rareanimes.fans" in c for c in stub.calls))
        tmp.cleanup()

    def test_numeric_probe_finds_filmyzilla(self):
        tmp, path = temp_registry({"filmyzilla": site_entry(
            active_base_url="https://thefilmyzilla.in",
            known_mirrors=["https://thefilmyzilla.in"],
            slug_variants=["filmyzilla", "thefilmyzilla"], tld_history=["in", "com"],
            api_type="xml_sitemap",
            numeric_pattern={"stem": "filmyzilla", "tld": "com", "range": [70, 95]})})
        sitemap80 = ("<urlset>" + "".join(
            f"<url><loc>https://www.filmyzilla80.com/post-{i}/</loc></url>"
            for i in range(12)) + "</urlset>")
        stub = StubFetch({
            "https://www.filmyzilla80.com/sitemap.xml": (
                200, "https://www.filmyzilla80.com/sitemap.xml", sitemap80, None),
        })
        got = dr.resolve_site("filmyzilla", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://www.filmyzilla80.com")
        tmp.cleanup()

    def test_sister_harvest_finds_a_new_domain(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        homepage = ('<html><head><title>SSRMovies</title></head><body>'
                    '<a href="https://ssrmovies.foo/new-domain/">New domain</a>'
                    '</body></html>')
        stub = StubFetch({
            "https://new1.ssrmovies.page": (
                200, "https://new1.ssrmovies.page/", homepage, None),
            "https://ssrmovies.foo/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.foo/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "ssrmovies.foo"), None),
        })
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://ssrmovies.foo")
        tmp.cleanup()

    def test_ddg_hit_when_everything_else_fails(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            tld_history=["page"], known_mirrors=["https://new1.ssrmovies.page"])})
        ddg_page = ('<html><body>'
                    '<a class="result__a" href="//duckduckgo.com/l/?uddg='
                    'https%3A%2F%2Fnew9.ssrmovies.page%2F">ssrmovies new domain</a>'
                    '</body></html>')
        stub = StubFetch({
            "https://html.duckduckgo.com/html/?q=ssrmovies+new+domain+official+site": (
                200, "https://html.duckduckgo.com/html/?q=ssrmovies+new+domain+official+site",
                ddg_page, None),
            "https://new9.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new9.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "new9.ssrmovies.page"), None),
        })
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://new9.ssrmovies.page")
        tmp.cleanup()

    def test_ddg_returns_slug_hosts_only(self):
        # Live catch 2026-11-08: DDG returned www.geekextreme.com for the
        # hdtvb query; the non-slug tail of the ranking let it verify.
        ddg_page = ('<html><body>'
                    '<a class="result__a" href="//duckduckgo.com/l/?uddg='
                    'https%3A%2F%2Fwww.geekextreme.com%2F">geek extreme</a>'
                    '<a class="result__a" href="//duckduckgo.com/l/?uddg='
                    'https%3A%2F%2Fnew3.hdtvb.net%2F">hdtvb new domain</a>'
                    '</body></html>')
        stub = StubFetch({
            "https://html.duckduckgo.com/html/?q=hdtvb+new+domain+official+site": (
                200, "https://html.duckduckgo.com/html/?q=hdtvb+new+domain+official+site",
                ddg_page, None),
        })
        hosts, _note = dr.ddg_search("hdtvb", fetcher=stub)
        self.assertIn("new3.hdtvb.net", hosts)
        self.assertNotIn("www.geekextreme.com", hosts)

    def test_ddg_unrelated_host_never_verifies(self):
        # End-to-end version of the live catch: cached base and mirrors
        # are dead, the TLD sweep finds nothing, DDG returns an unrelated
        # host whose sitemap is structurally perfect — the chain must still
        # give up with the old base kept and status down.
        tmp, path = temp_registry({"hdtvb": site_entry(
            active_base_url="https://hdutv.com",
            known_mirrors=["https://hdutv.com", "https://hdtvb.net"],
            slug_variants=["hdtvb", "hdutv"], tld_history=["net", "com"],
            api_type="xml_sitemap", status="retired")})
        index = ("<sitemapindex>" + "".join(
            f"<sitemap><loc>https://www.geekextreme.com/s{i}.xml</loc></sitemap>"
            for i in range(19)) + "</sitemapindex>")
        ddg_page = ('<html><body>'
                    '<a class="result__a" href="//duckduckgo.com/l/?uddg='
                    'https%3A%2F%2Fwww.geekextreme.com%2F">geek extreme</a>'
                    '</body></html>')
        stub = StubFetch({
            "https://html.duckduckgo.com/html/?q=hdtvb+new+domain+official+site": (
                200, "https://html.duckduckgo.com/html/?q=hdtvb+new+domain+official+site",
                ddg_page, None),
            "https://www.geekextreme.com/sitemap.xml": (
                200, "https://www.geekextreme.com/sitemap.xml", index, None),
        })
        got = dr.resolve_site("hdtvb", registry_path=path, fetcher=stub)
        self.assertEqual(got, "")
        reg = dr.load_registry(path)
        entry = reg["sites"]["hdtvb"]
        self.assertEqual(entry["active_base_url"], "https://hdutv.com")
        self.assertEqual(entry["status"], "down")
        tmp.cleanup()

    def test_telegram_hit(self):
        # The Telegram step must be proven on its own: the announced host
        # (new9.vegamovies.lease) is NOT in the TLD candidate list, so the
        # chain can only find it through the channel post.
        tmp, path = temp_registry({"vegamovies": site_entry(
            active_base_url="https://vegamovies.gallery",
            known_mirrors=["https://vegamovies.gallery"],
            slug_variants=["vegamovies"], tld_history=["lease", "gallery"],
            api_type="xml_sitemap", telegram_channel="vega_officials")})
        tg_page = ('<html><body><div class="tgme_widget_message_text">'
                   'New Domain: https://new9.vegamovies.lease - bookmark it!</div></body></html>')
        sitemap_new9 = ("<urlset>" + "".join(
            f"<url><loc>https://new9.vegamovies.lease/post-{i}/</loc></url>"
            for i in range(12)) + "</urlset>")
        stub = StubFetch({
            "https://t.me/s/vega_officials": (
                200, "https://t.me/s/vega_officials", tg_page, None),
            "https://new9.vegamovies.lease/sitemap.xml": (
                200, "https://new9.vegamovies.lease/sitemap.xml", sitemap_new9, None),
        })
        got = dr.resolve_site("vegamovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://new9.vegamovies.lease")
        tmp.cleanup()

    def test_all_fail_keeps_old_base_and_marks_down(self):
        # The hard rule: never write a guessed domain.
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        stub = StubFetch({})
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "")
        reg = dr.load_registry(path)
        entry = reg["sites"]["ssrmovies"]
        self.assertEqual(entry["active_base_url"], "https://new1.ssrmovies.page")
        self.assertEqual(entry["status"], "down")
        self.assertTrue(entry["last_checked"])
        tmp.cleanup()

    def test_cf_only_marks_unverifiable_not_down(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        cf_body = "<html><title>Just a moment...</title></html>"
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                403, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                cf_body, None),
        })
        # The TLD sweep also hits the stub (unrouted -> status 0), so the
        # run is not CF-only; force it by routing every TLD candidate to CF.
        for cand in dr._tld_candidates(site_entry()):
            stub.routes[cand + "/wp-json/wp/v2/posts"] = (
                403, cand + "/wp-json/wp/v2/posts?per_page=3", cf_body, None)
        got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "")
        reg = dr.load_registry(path)
        self.assertEqual(reg["sites"]["ssrmovies"]["status"], "unverifiable")
        self.assertEqual(reg["sites"]["ssrmovies"]["active_base_url"],
                         "https://new1.ssrmovies.page")
        tmp.cleanup()

    def test_unknown_site_returns_empty(self):
        tmp, path = temp_registry({})
        self.assertEqual(dr.resolve_site("nosuchsite", registry_path=path,
                                         fetcher=StubFetch({})), "")
        tmp.cleanup()


class RecheckQueueTests(unittest.TestCase):
    """Self-healing Branch 4: the recheck queue trigger (design §1a),
    the promotion gate, and the rotation-history close-out."""

    def _queue(self):
        tmp = tempfile.TemporaryDirectory()
        return tmp, Path(tmp.name) / "domain_recheck_queue.db"

    def test_threshold_10_queues_9_does_not(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        qtmp, qpath = self._queue()
        try:
            self.assertFalse(dr.maybe_queue_site_recheck(
                "ssrmovies", 9, "batch-dead-rows:9", qpath, registry_path=path))
            self.assertIsNone(rq.get_entry(qpath, "ssrmovies"))
            self.assertTrue(dr.maybe_queue_site_recheck(
                "ssrmovies", 10, "batch-dead-rows:10", qpath, registry_path=path))
            entry = rq.get_entry(qpath, "ssrmovies")
            self.assertIsNotNone(entry)
            self.assertEqual(entry["dead_rows"], 10)
            self.assertEqual(entry["status"], "pending")
        finally:
            tmp.cleanup()
            qtmp.cleanup()

    def test_unknown_site_never_queued(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        qtmp, qpath = self._queue()
        try:
            self.assertFalse(dr.maybe_queue_site_recheck(
                "nosuchsite", 50, "batch-dead-rows:50", qpath, registry_path=path))
            self.assertIsNone(rq.get_entry(qpath, "nosuchsite"))
        finally:
            tmp.cleanup()
            qtmp.cleanup()

    def test_site_hosts_map_uses_active_base_only(self):
        tmp, path = temp_registry({
            "ssrmovies": site_entry(),
            "vegamovies": site_entry(
                active_base_url="https://vegamovies.lease",
                slug_variants=["vegamovies"], api_type="xml_sitemap")})
        try:
            self.assertEqual(dr.site_hosts_map(path), {
                "new1.ssrmovies.page": "ssrmovies",
                "vegamovies.lease": "vegamovies"})
        finally:
            tmp.cleanup()

    def test_parked_old_domain_is_closed_parked_on_promotion(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page",
                           "https://ssrmovies.surf"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                HOMEPAGE_PARKED, None),
            "https://ssrmovies.surf/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.surf/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "ssrmovies.surf"), None),
        })
        try:
            got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
            self.assertEqual(got, "https://ssrmovies.surf")
            reg = dr.load_registry(path)
            hist = reg["sites"]["ssrmovies"]["rotation_history"]
            self.assertEqual(hist[0]["domain"], "https://new1.ssrmovies.page")
            self.assertEqual(hist[0]["status"], "parked")
            self.assertTrue(hist[0]["reason"].startswith("parked-marker:"))
            self.assertTrue(hist[0]["seen_until"])
            self.assertEqual(hist[1]["domain"], "https://ssrmovies.surf")
            self.assertEqual(hist[1]["discovered_by"], "mirror")
            self.assertTrue(hist[1]["seen_from"])
            self.assertTrue(hist[1]["reason"])
        finally:
            tmp.cleanup()

    def test_dead_old_domain_is_closed_dead_on_promotion(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page",
                           "https://ssrmovies.surf"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                404, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                "", None),
            "https://ssrmovies.surf/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.surf/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "ssrmovies.surf"), None),
        })
        try:
            got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
            self.assertEqual(got, "https://ssrmovies.surf")
            reg = dr.load_registry(path)
            hist = reg["sites"]["ssrmovies"]["rotation_history"]
            self.assertEqual(hist[0]["status"], "dead")
            self.assertEqual(hist[0]["reason"], "http404")
        finally:
            tmp.cleanup()

    def test_blocked_old_domain_gets_no_status_on_promotion(self):
        # The old base answered with a Cloudflare challenge: unproven,
        # never guessed — the rotation entry closes without a status.
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page",
                           "https://ssrmovies.surf"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                403, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                "<html><head><title>Just a moment</title></head></html>", None),
            "https://ssrmovies.surf/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.surf/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "ssrmovies.surf"), None),
        })
        try:
            got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
            self.assertEqual(got, "https://ssrmovies.surf")
            reg = dr.load_registry(path)
            hist = reg["sites"]["ssrmovies"]["rotation_history"]
            self.assertNotIn("status", hist[0])
        finally:
            tmp.cleanup()

    def test_parked_old_domain_is_never_promoted(self):
        # The cached base is a parking page and every other candidate
        # fails: the chain returns "" and the old base stays — a parked
        # domain is never "discovered" as the site's new home, and no
        # rotation entry is written for a promotion that never happened.
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                HOMEPAGE_PARKED, None),
        })
        try:
            got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
            self.assertEqual(got, "")
            reg = dr.load_registry(path)
            entry = reg["sites"]["ssrmovies"]
            self.assertEqual(entry["active_base_url"],
                             "https://new1.ssrmovies.page")
            self.assertEqual(entry["status"], "down")
            self.assertNotIn("rotation_history", entry)
        finally:
            tmp.cleanup()

    def test_failed_candidate_is_never_written(self):
        # A TLD candidate answers wp-json with no quality marker:
        # verify_candidate rejects it, so the registry keeps the old
        # base, mirrors and rotation history untouched. (status and
        # last_checked ARE the run's own record — they move; the
        # candidate's domain must not.)
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page"])})
        before = dr.load_registry(path)["sites"]["ssrmovies"]
        no_marker = json.dumps([
            {"link": "https://ssrmovies.page/post/one/",
             "title": {"rendered": "A Quiet Drama Without Any Quality Tag"}},
        ])
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                404, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                "", None),
            "https://ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                no_marker, None),
        })
        try:
            got = dr.resolve_site("ssrmovies", registry_path=path, fetcher=stub)
            self.assertEqual(got, "")
            after = dr.load_registry(path)["sites"]["ssrmovies"]
            self.assertEqual(after["active_base_url"], before["active_base_url"])
            self.assertEqual(after["known_mirrors"], before["known_mirrors"])
            self.assertEqual(after.get("rotation_history"),
                             before.get("rotation_history"))
        finally:
            tmp.cleanup()

    def test_probe_all_sites_stale_window(self):
        # The 7-day window: a site verified 8 days ago is probed, one
        # verified an hour ago is skipped. The default (no window) still
        # uses the verify TTL (covered by the fresh-skip test above).
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        try:
            stale = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                  time.gmtime(time.time() - 8 * 86400))
            reg = dr.load_registry(path)
            reg["sites"]["ssrmovies"]["last_verified"] = stale
            dr.save_registry(reg, path)
            stub = StubFetch({
                "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                    200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                    WP_GOOD, None),
            })
            results = dr.probe_all_sites(only_stale=True, registry_path=path,
                                         fetcher=stub,
                                         stale_after_seconds=7 * 86400)
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0].get("skipped"))
            self.assertEqual(results[0]["status"], "active")
            reg = dr.load_registry(path)
            reg["sites"]["ssrmovies"]["last_verified"] = dr._now_iso()
            dr.save_registry(reg, path)
            results = dr.probe_all_sites(only_stale=True, registry_path=path,
                                         fetcher=StubFetch({}),
                                         stale_after_seconds=7 * 86400)
            self.assertTrue(results[0].get("skipped"))
        finally:
            tmp.cleanup()


class ResolveIfDeadTests(unittest.TestCase):
    def test_healthy_site_returns_empty(self):
        # A 0-post sync on a healthy site means "nothing new", not "dead":
        # no chain run, no retry.
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3", WP_GOOD, None),
        })
        self.assertEqual(dr.resolve_if_dead("ssrmovies", registry_path=path,
                                            fetcher=stub), "")
        self.assertEqual(len(stub.calls), 1)
        tmp.cleanup()

    def test_dead_site_returns_chain_result(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            known_mirrors=["https://new1.ssrmovies.page", "https://ssrmovies.surf"])})
        stub = StubFetch({
            "https://ssrmovies.surf/wp-json/wp/v2/posts": (
                200, "https://ssrmovies.surf/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD.replace("new1.ssrmovies.page", "ssrmovies.surf"), None),
        })
        got = dr.resolve_if_dead("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://ssrmovies.surf")
        tmp.cleanup()

    def test_retired_site_returns_empty_without_probing(self):
        # A retired site is never healed: no probe call, no chain, "".
        tmp, path = temp_registry({"hdtvb": site_entry(
            active_base_url="https://hdutv.com", status="retired")})
        stub = StubFetch({})
        self.assertEqual(dr.resolve_if_dead("hdtvb", registry_path=path,
                                            fetcher=stub), "")
        self.assertEqual(len(stub.calls), 0)
        tmp.cleanup()


class RegistryTests(unittest.TestCase):
    def test_get_active_base_url_fallback(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        self.assertEqual(dr.get_active_base_url("ssrmovies", "https://fallback.test",
                                                registry_path=path),
                         "https://new1.ssrmovies.page")
        self.assertEqual(dr.get_active_base_url("nosuchsite", "https://fallback.test",
                                                registry_path=path),
                         "https://fallback.test")
        self.assertEqual(dr.get_active_base_url("nosuchsite", registry_path=path), "")
        tmp.cleanup()

    def test_get_active_base_url_retired_returns_empty(self):
        # hdtvb is retired yet lists https://hdutv.com: the guard refuses
        # it outright, and the fallback must not resurrect it either.
        tmp, path = temp_registry({"hdtvb": site_entry(
            active_base_url="https://hdutv.com", status="retired")})
        self.assertEqual(dr.get_active_base_url("hdtvb", "https://fallback.test",
                                                registry_path=path), "")
        self.assertEqual(dr.get_active_base_url("hdtvb", registry_path=path), "")
        tmp.cleanup()

    def test_registry_v2_round_trip(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        reg = dr.load_registry(path)
        reg["sites"]["ssrmovies"]["last_verified"] = "2026-11-08T02:00:00Z"
        dr.save_registry(reg, path)
        again = dr.load_registry(path)
        self.assertEqual(again["version"], "2.0")
        self.assertEqual(again["sites"]["ssrmovies"]["last_verified"],
                         "2026-11-08T02:00:00Z")
        self.assertTrue(again["updated_at"])
        tmp.cleanup()

    def test_shipped_registry_is_v2_with_all_56_sites(self):
        reg = dr.load_registry()
        self.assertEqual(reg.get("version"), "2.0")
        self.assertEqual(len(reg["sites"]), 56)
        for name, entry in reg["sites"].items():
            self.assertTrue(entry.get("slug_variants"), name)
            self.assertTrue(entry.get("tld_history"), name)
            self.assertTrue(entry.get("api_type"), name)
            self.assertTrue(entry.get("active_base_url"), name)
        self.assertEqual(reg["sites"]["hdtvb"]["status"], "active")
        self.assertEqual(reg["sites"]["hdtvb"]["active_base_url"],
                         "https://hdhed.com")
        self.assertEqual(reg["sites"]["hdtvb"]["known_mirrors"][0],
                         "https://hdhed.com")
        self.assertEqual(reg["sites"]["vegamovies"]["telegram_channel"], "vega_officials")
        self.assertEqual(reg["sites"]["vegamovies"]["bookmark_domain"], "https://vglist.nl")
        self.assertEqual(reg["sites"]["hdhub4u"]["numeric_pattern"]["host"], "hdhub4u.cl")

    def test_probe_site_shift_updates_registry(self):
        tmp, path = temp_registry({"ssrmovies": site_entry(
            active_base_url="https://ssrmovies.surf",
            known_mirrors=["https://ssrmovies.surf", "https://new1.ssrmovies.page"])})
        stub = StubFetch({
            "https://new1.ssrmovies.page/wp-json/wp/v2/posts": (
                200, "https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=3",
                WP_GOOD, None),
        })
        res = dr.probe_site("ssrmovies", registry_path=path, fetcher=stub)
        self.assertEqual(res["status"], "active")
        self.assertTrue(res["domain_shifted"])
        self.assertEqual(res["final_base_url"], "https://new1.ssrmovies.page")
        reg = dr.load_registry(path)
        self.assertEqual(reg["sites"]["ssrmovies"]["active_base_url"],
                         "https://new1.ssrmovies.page")
        tmp.cleanup()

    def test_probe_all_sites_only_stale_skips_fresh(self):
        tmp, path = temp_registry({"ssrmovies": site_entry()})
        reg = dr.load_registry(path)
        reg["sites"]["ssrmovies"]["last_verified"] = dr._now_iso()
        dr.save_registry(reg, path)
        results = dr.probe_all_sites(only_stale=True, registry_path=path,
                                     fetcher=StubFetch({}))
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].get("skipped"))
        tmp.cleanup()

    def test_tld_candidates_history_first_and_bounded(self):
        cands = dr._tld_candidates(site_entry(tld_history=["page", "surf"]))
        self.assertEqual(cands[0], "https://ssrmovies.page")
        self.assertEqual(cands[1], "https://www.ssrmovies.page")  # www variant, gap (a)
        self.assertLessEqual(len(cands), dr.MAX_TLD_PROBES)


class ImporterWiringTests(unittest.TestCase):
    def test_every_importer_reads_the_registry(self):
        # Source scan, in the PhoneCredentialGuardTest pattern: the wiring
        # guarantee is about the import path, and the only thing that proves
        # it without a crawl is reading that path.
        importers = sorted(BASE_DIR.glob("import_*.py"))
        self.assertEqual(len(importers), 22)
        for path in importers:
            src = path.read_text(encoding="utf-8")
            self.assertIn("from domain_resolver import", src, path.name)
            self.assertIn("get_active_base_url(SITE_NAME", src, path.name)

    def test_real_clients_resolve_from_the_shipped_registry(self):
        import import_10xflix
        import import_ssrmovies
        import import_vegamovies
        reg = dr.load_registry()
        self.assertEqual(import_10xflix.TenXFlixClient().base_url,
                         reg["sites"]["10xflix"]["active_base_url"])
        self.assertEqual(import_ssrmovies.SSRMoviesClient().base_url,
                         reg["sites"]["ssrmovies"]["active_base_url"])
        self.assertEqual(import_vegamovies.VegamoviesClient().base_url,
                         reg["sites"]["vegamovies"]["active_base_url"])


class Phase1RegistryHardeningTests(unittest.TestCase):
    """Ported hardening pins from feat/phase1-resolved-cache (e33376c),
    adapted to main's Session 106 API (registry_path= + fetcher stub)."""

    def test_crash_during_dump_leaves_previous_file_intact(self):
        tmp, path = temp_registry(
            {"alpha": {"active_base_url": "https://alpha.foo"}})
        good = path.read_text(encoding="utf-8")
        boom = {"bad": {k: object() for k in ("x",)}}  # not JSON-serialisable
        with self.assertRaises(TypeError):
            dr.save_registry(boom, path)
        self.assertEqual(path.read_text(encoding="utf-8"), good,
                         "atomic replace must leave the target untouched")
        leftovers = [p for p in Path(tmp.name).iterdir()
                     if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], "temp file must be cleaned on failure")
        tmp.cleanup()

    def test_lock_is_exclusive(self):
        tmp, path = temp_registry(
            {"alpha": {"active_base_url": "https://alpha.foo"}})
        lock_path = str(path) + ".lock"
        held = open(lock_path, "w")
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        try:
            with self.assertRaises(BlockingIOError):
                fh = open(lock_path, "w")
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    fh.close()
        finally:
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)
            held.close()
        tmp.cleanup()

    def test_update_merges_mirrors_newest_first(self):
        tmp, path = temp_registry(
            {"alpha": {"active_base_url": "https://alpha.foo",
                       "known_mirrors": ["https://alpha.foo",
                                         "https://alpha.bar"]}})
        dr.update_site_registry("alpha", {
            "known_mirrors": ["https://alpha.new"],
            "status": "active"}, path)
        site = dr.load_registry(path)["sites"]["alpha"]
        self.assertEqual(site["known_mirrors"],
                         ["https://alpha.new", "https://alpha.foo",
                          "https://alpha.bar"])
        self.assertEqual(site["status"], "active")
        tmp.cleanup()

    def test_update_reloads_under_lock_not_caller_snapshot(self):
        # Simulate the lost-update hazard: a second writer lands a change for
        # ANOTHER site between our read and our update_site_registry call.
        tmp, path = temp_registry(
            {"alpha": {"active_base_url": "https://alpha.foo"},
             "beta": {"active_base_url": "https://beta.foo"}})
        stale = dr.load_registry(path)  # snapshot before the other writer runs
        dr.update_site_registry("beta", {"status": "down"}, path)
        dr.update_site_registry("alpha", {"status": "active"}, path)
        # the stale snapshot is never written back wholesale:
        final = dr.load_registry(path)
        self.assertEqual(final["sites"]["beta"]["status"], "down")
        self.assertEqual(final["sites"]["alpha"]["status"], "active")
        self.assertIn("beta", stale["sites"])  # (snapshot itself untouched)
        tmp.cleanup()

    def test_blocked_active_is_not_down_and_registry_untouched(self):
        tmp, path = temp_registry({"alpha": {
            "site_name": "alpha", "slug_variants": ["alpha"],
            "api_type": "homepage",
            "active_base_url": "https://alpha.foo",
            "known_mirrors": ["https://alpha.foo", "https://alpha-mirror.foo"],
            "status": "active"}})
        stub = StubFetch({
            "https://alpha.foo/": (403, "https://alpha.foo/", "Forbidden", None),
            "https://alpha-mirror.foo/": (429, "https://alpha-mirror.foo/",
                                          "Too many requests", None),
        })
        before = path.read_text(encoding="utf-8")
        res = dr.probe_site("alpha", registry_path=path, fetcher=stub)
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(path.read_text(encoding="utf-8"), before,
                         "a WAF refusal must not mutate the registry")
        tmp.cleanup()

    def test_http_error_500_is_a_failed_candidate_not_blocked(self):
        tmp, path = temp_registry({"alpha": {
            "site_name": "alpha", "slug_variants": ["alpha"],
            "api_type": "homepage",
            "active_base_url": "https://alpha.foo",
            "known_mirrors": ["https://alpha.foo", "https://alpha-mirror.foo"],
            "status": "active"}})
        mirror_body = (
            "<html><head><title>Alpha - Watch Movies Online</title></head><body>"
            + "<p>" + ("Alpha movie news, reviews and download updates. " * 80) + "</p>"
            + "".join(f'<a href="https://alpha-mirror.foo/movie-{i}/">Movie {i}</a>'
                      for i in range(5))
            + "</body></html>"
        )
        stub = StubFetch({
            "https://alpha.foo/": (500, "https://alpha.foo/", "Server error", None),
            "https://alpha-mirror.foo/": (200, "https://alpha-mirror.foo/",
                                          mirror_body, None),
        })
        res = dr.probe_site("alpha", registry_path=path, fetcher=stub)
        self.assertEqual(res["status"], "active")
        self.assertEqual(res["final_base_url"], "https://alpha-mirror.foo")
        tmp.cleanup()

    def test_blocked_reason_from_verify_candidate(self):
        _ok, reason, _ = dr.verify_candidate(
            {"site_name": "alpha", "slug_variants": ["alpha"],
             "api_type": "homepage"},
            "https://alpha.foo", 429, "https://alpha.foo", "Too many requests")
        self.assertEqual(reason, "blocked http429")


class TuningKnobsTests(unittest.TestCase):
    """The operator's tuning knobs drive the domain re-check interval.

    `domain_check_interval_min` is how long a verified domain is trusted
    (the re-check interval). An unwired panel answers the shipped 6h, so
    an unwired backend behaves exactly as it always did. A paused domain
    check (`domain_checks` pause) probes nothing at all.
    """

    def _panel(self, interval_min=None, paused=False):
        import os
        import sqlite3
        tmp = tempfile.TemporaryDirectory()
        path = os.path.join(tmp.name, "admin_v2.db")
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE tuning_settings (id INTEGER PRIMARY KEY, "
            "domain_check_interval_min INTEGER)")
        conn.execute(
            "INSERT INTO tuning_settings VALUES (1, ?)", (interval_min,))
        conn.execute(
            "CREATE TABLE pauses (id INTEGER PRIMARY KEY, target_type TEXT, "
            "target_id TEXT, is_paused INTEGER, resumed_at INTEGER)")
        if paused:
            conn.execute(
                "INSERT INTO pauses VALUES (1, 'domain_checks', 'all', 1, NULL)")
        conn.commit()
        conn.close()
        return tmp, path

    def test_verify_ttl_is_shipped_6h_when_unwired(self):
        self.assertEqual(dr._verify_ttl_seconds(), dr.VERIFY_TTL_SECONDS)
        self.assertEqual(dr._verify_ttl_seconds(), 6 * 3600.0)

    def test_verify_ttl_reads_operator_knob(self):
        from unittest import mock
        import os
        tmp, path = self._panel(interval_min=60)
        try:
            with mock.patch.dict(os.environ, {"RADD_ADMIN_V2_DB": path}):
                self.assertEqual(dr._verify_ttl_seconds(), 60 * 60.0)
        finally:
            tmp.cleanup()

    def test_verify_ttl_clamps_to_panel_bounds(self):
        from unittest import mock
        import os
        tmp, path = self._panel(interval_min=5)
        try:
            with mock.patch.dict(os.environ, {"RADD_ADMIN_V2_DB": path}):
                # The panel's bound is 30..1440 minutes.
                self.assertEqual(dr._verify_ttl_seconds(), 30 * 60.0)
        finally:
            tmp.cleanup()

    def test_domain_checks_pause_is_false_when_unwired(self):
        self.assertFalse(dr._domain_checks_paused())

    def test_domain_checks_pause_is_true_when_paused(self):
        from unittest import mock
        import os
        tmp, path = self._panel(paused=True)
        try:
            with mock.patch.dict(os.environ, {"RADD_ADMIN_V2_DB": path}):
                self.assertTrue(dr._domain_checks_paused())
        finally:
            tmp.cleanup()


class RegistryCorrections20261123Tests(unittest.TestCase):
    """Site-API hunt + scraper-audit corrections (23 Nov 2026):
    the six hunt fixes plus audit items 7 (xprimehub/toonworld4all
    WP REST), 8 (dramadog /api/), 9 (live sites must not be "down")
    and 10 (bollyflix unverifiable, not down — SUPERSEDED 2026-12-09:
    bollyflix3.asia re-verified live with HTTP 200, so the entry is
    now "live"; the guard that remains is that a live site is never
    marked "down" on weak evidence).

    Each test pins the corrected value in the SHIPPED registry, so a
    future refresh that reverts one of them goes red here. The probe
    tests use the stub fetcher only -- no live requests.
    """

    def test_katmoviehd_is_wp_rest_not_sveltekit(self):
        reg = dr.load_registry()
        entry = reg["sites"]["katmoviehd"]
        self.assertEqual(entry["api_type"], "wp_rest_api")
        self.assertEqual(entry["api_endpoint"], "/wp-json/wp/v2/posts")
        self.assertNotEqual(entry["api_endpoint"], "/__data.json")

    def test_themoviebox_lists_via_everyone_search(self):
        reg = dr.load_registry()
        entry = reg["sites"]["themoviebox"]
        self.assertEqual(entry["api_endpoint"],
                         "/wefeed-h5api-bff/subject/everyone-search")
        self.assertNotIn("subject/filter", entry["api_endpoint"])

    def test_10xflix_moved_to_beer(self):
        reg = dr.load_registry()
        entry = reg["sites"]["10xflix"]
        self.assertEqual(entry["active_base_url"], "https://10xflix.beer/m")
        self.assertIn("https://10xflix.beer", entry["known_mirrors"])
        # Retirement rule: the old base stays listed (needle superset).
        self.assertIn("https://10xflix.asia", entry["known_mirrors"])
        self.assertIn("beer", entry["tld_history"])

    def test_world4ufree_moved_to_men(self):
        reg = dr.load_registry()
        entry = reg["sites"]["world4ufree"]
        # The live catalog domain moves (new4 -> new5 -> new6); assert
        # the pattern, not the number — a pinned value drifts.
        self.assertRegex(entry["active_base_url"],
                         r"^https://new\d+\.world4ufree\.watch$")
        self.assertIn("https://world4ufree.men", entry["known_mirrors"])
        self.assertIn("https://world4ufree.gay", entry["known_mirrors"])
        self.assertIn("men", entry["tld_history"])

    def test_hdhub4u_moved_to_new16(self):
        reg = dr.load_registry()
        entry = reg["sites"]["hdhub4u"]
        self.assertEqual(entry["active_base_url"], "https://new16.hdhub4u.cl")
        self.assertIn("https://new16.hdhub4u.cl", entry["known_mirrors"])
        self.assertIn("https://new15.hdhub4u.cl", entry["known_mirrors"])
        rotations = [r["domain"] for r in entry["rotation_history"]]
        self.assertIn("https://new16.hdhub4u.cl", rotations)

    def test_hindilinks4u_needs_rest_route(self):
        reg = dr.load_registry()
        entry = reg["sites"]["hindilinks4u"]
        self.assertEqual(entry["api_type"], "wp_rest_api")
        self.assertEqual(entry["api_endpoint"], "/?rest_route=/wp/v2/posts")

    def test_shipped_hindilinks4u_entry_builds_rest_route_probe_url(self):
        reg = dr.load_registry()
        entry = reg["sites"]["hindilinks4u"]
        urls = dr._endpoint_urls(entry, entry["active_base_url"])
        self.assertEqual(urls, ["https://www.hindilinks4u.zip/"
                                "?rest_route=/wp/v2/posts&per_page=3"])
        self.assertEqual(urls[0].count("?"), 1)

    def test_shipped_katmoviehd_entry_builds_wp_posts_probe_url(self):
        reg = dr.load_registry()
        entry = reg["sites"]["katmoviehd"]
        urls = dr._endpoint_urls(entry, entry["active_base_url"])
        self.assertEqual(urls, ["https://katmoviehd.mom/"
                                "wp-json/wp/v2/posts?per_page=3"])

    def test_endpoint_urls_rest_route_joins_with_ampersand(self):
        entry = {"api_type": "wp_rest_api",
                 "api_endpoint": "/?rest_route=/wp/v2/posts"}
        urls = dr._endpoint_urls(entry, "https://www.hindilinks4u.zip")
        self.assertEqual(urls, ["https://www.hindilinks4u.zip/"
                                "?rest_route=/wp/v2/posts&per_page=3"])

    def test_probe_hindilinks4u_rest_route_with_stub(self):
        entry = {"site_name": "hindilinks4u",
                 "slug_variants": ["hindilinks4u"],
                 "api_type": "wp_rest_api",
                 "api_endpoint": "/?rest_route=/wp/v2/posts",
                 "active_base_url": "https://www.hindilinks4u.zip"}
        body = json.dumps([
            {"link": "https://www.hindilinks4u.zip/post/one/",
             "title": {"rendered": "Padosi Uncal (2026) UnCut Hindi 1080p"}},
            {"link": "https://www.hindilinks4u.zip/post/two/",
             "title": {"rendered": "Pushpa The Rule Part 2 2024 Hindi 720p"}},
        ])
        stub = StubFetch({
            "https://www.hindilinks4u.zip/"
            "?rest_route=/wp/v2/posts&per_page=3": (
                200,
                "https://www.hindilinks4u.zip/"
                "?rest_route=/wp/v2/posts&per_page=3",
                body, None),
        })
        res = dr.probe_endpoint(entry, "https://www.hindilinks4u.zip",
                                fetcher=stub)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verified_by"], "wp-json")

    def test_probe_katmoviehd_wp_posts_with_stub(self):
        entry = {"site_name": "katmoviehd",
                 "slug_variants": ["katmoviehd", "katmovieshd"],
                 "api_type": "wp_rest_api",
                 "api_endpoint": "/wp-json/wp/v2/posts",
                 "active_base_url": "https://katmoviehd.mom"}
        body = json.dumps([
            {"link": "https://katmoviehd.mom/post/one/",
             "title": {"rendered": "Sinners (2025) Hindi Dubbed 1080p"}},
            {"link": "https://katmoviehd.mom/post/two/",
             "title": {"rendered": "Max (2025) Hindi ORG Dubbed 720p"}},
        ])
        stub = StubFetch({
            "https://katmoviehd.mom/wp-json/wp/v2/posts?per_page=3": (
                200,
                "https://katmoviehd.mom/wp-json/wp/v2/posts?per_page=3",
                body, None),
        })
        res = dr.probe_endpoint(entry, "https://katmoviehd.mom",
                                fetcher=stub)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verified_by"], "wp-json")


    def test_xprimehub_is_wp_rest(self):
        reg = dr.load_registry()
        entry = reg["sites"]["xprimehub"]
        self.assertEqual(entry["api_type"], "wp_rest_api")
        self.assertEqual(entry["api_endpoint"], "/wp-json/wp/v2/posts")

    def test_toonworld4all_is_wp_rest(self):
        reg = dr.load_registry()
        entry = reg["sites"]["toonworld4all"]
        self.assertEqual(entry["api_type"], "wp_rest_api")
        self.assertEqual(entry["api_endpoint"], "/wp-json/wp/v2/posts")

    def test_shipped_xprimehub_and_toonworld4all_build_wp_probe_urls(self):
        reg = dr.load_registry()
        for site, base in (("xprimehub", "https://xprimehub.pics"),
                           ("toonworld4all", "https://toonworld4all.me")):
            urls = dr._endpoint_urls(reg["sites"][site], base)
            self.assertEqual(urls, [base + "/wp-json/wp/v2/posts?per_page=3"])

    def test_dramadog_has_proven_same_host_api(self):
        reg = dr.load_registry()
        entry = reg["sites"]["dramadog"]
        self.assertEqual(entry["api_type"], "json_api")
        self.assertEqual(entry["api_endpoint"], "/api/suggest")
        # Catalog enumeration stays the sitemap; the API is metadata-only.
        self.assertEqual(entry["sitemap_endpoint"], "/sitemap.xml")
        self.assertIn("/api/suggest", entry["notes"])

    def test_live_sites_are_not_marked_down(self):
        # Audit item 9: the 22 Nov probe run flipped these to "down" in
        # the live tree, but the hunt proved every one alive (themoviebox
        # + movienestbd APIs 200; harpalgeo homepage 200; 10xflix +
        # world4ufree alive as HTML on their new domains). hdtvb is
        # deliberately "retired" in main (pinned by
        # test_shipped_registry_is_v2_with_all_33_sites), not "down".
        reg = dr.load_registry()
        for site in ("themoviebox", "movienestbd", "harpalgeo",
                     "10xflix", "world4ufree"):
            self.assertNotEqual(reg["sites"][site]["status"], "down", site)

    def test_bollyflix_stays_unverifiable_not_down(self):
        # SUPERSEDED 2026-12-09 (B2 bollyflix): gen.in and io.in are both
        # Cloudflare-403 dead and the live base is the Next.js app
        # bollyflix3.asia, verified HTTP 200 from Frankfurt — so the entry
        # is "live" now, not "unverifiable". The guard that survives is
        # the name's promise: a live site is never marked "down".
        reg = dr.load_registry()
        entry = reg["sites"]["bollyflix"]
        self.assertEqual(entry["active_base_url"], "https://bollyflix3.asia")
        self.assertEqual(entry["status"], "live")
        self.assertEqual(entry["verified_by"], "http_200")
        self.assertNotEqual(entry["status"], "down")

    def test_probe_xprimehub_wp_posts_with_stub(self):
        entry = {"site_name": "xprimehub",
                 "slug_variants": ["xprimehub"],
                 "api_type": "wp_rest_api",
                 "api_endpoint": "/wp-json/wp/v2/posts",
                 "active_base_url": "https://xprimehub.pics"}
        body = json.dumps([
            {"link": "https://xprimehub.pics/post/one/",
             "title": {"rendered": "Series One (2026) Hindi 1080p"}},
            {"link": "https://xprimehub.pics/post/two/",
             "title": {"rendered": "Series Two (2026) Hindi 720p"}},
        ])
        stub = StubFetch({
            "https://xprimehub.pics/wp-json/wp/v2/posts?per_page=3": (
                200, "https://xprimehub.pics/wp-json/wp/v2/posts?per_page=3",
                body, None),
        })
        res = dr.probe_endpoint(entry, "https://xprimehub.pics",
                                fetcher=stub)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verified_by"], "wp-json")

    def test_probe_toonworld4all_wp_posts_with_stub(self):
        entry = {"site_name": "toonworld4all",
                 "slug_variants": ["toonworld4all"],
                 "api_type": "wp_rest_api",
                 "api_endpoint": "/wp-json/wp/v2/posts",
                 "active_base_url": "https://toonworld4all.me"}
        body = json.dumps([
            {"link": "https://toonworld4all.me/post/one/",
             "title": {"rendered": "The Apothecary Diaries S3 1080p"}},
            {"link": "https://toonworld4all.me/post/two/",
             "title": {"rendered": "Blue Box S2 Hindi 720p"}},
        ])
        stub = StubFetch({
            "https://toonworld4all.me/wp-json/wp/v2/posts?per_page=3": (
                200, "https://toonworld4all.me/wp-json/wp/v2/posts?per_page=3",
                body, None),
        })
        res = dr.probe_endpoint(entry, "https://toonworld4all.me",
                                fetcher=stub)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verified_by"], "wp-json")


class HdtvbRemap20261130Tests(unittest.TestCase):
    """hdtvb registry remap (30 Nov 2026): hdboss.in -> hdhubs4u.pro.

    The second-egress re-check said the site moved to hdhubs.in, but
    the 30 Nov Oracle-VM probe followed the chain one hop further:
    hdboss.in / hdtvb.net / hdutv.com all 301 to hdhubs.in, which 301s
    to hdhubs4u.pro — the only host that answers 200 with the site's
    content shape (same title as hdboss.in had, /sitemap.xml 5,883
    locs, a stored slug served 200 with 3 hubcdn.io /cloud/ refs).
    hdhubs.in is a redirect hop, never a content host, so the remap
    points at hdhubs4u.pro and keeps hdhubs.in as a mirror. The
    resolver can only accept that home because of the "hdhubs" slug
    alias — without it the final host fails host-no-site-slug, which
    is exactly what the 28 Nov re-verification saw.
    """

    def _hdtvb_entry(self, **over):
        entry = {
            "site_name": "hdtvb",
            "slug_variants": ["hdtvb", "hdutv", "hdboss", "hdhubs"],
            "api_type": "xml_sitemap",
            "active_base_url": "https://hdhubs4u.pro",
            "known_mirrors": ["https://hdhubs4u.pro", "https://hdhubs.in",
                              "https://hdboss.in", "https://hdtvb.net",
                              "https://hdutv.com"],
            "sitemap_endpoint": "/sitemap.xml",
            "status": "active",
        }
        entry.update(over)
        return entry

    def _sitemap(self, host="hdhubs4u.pro"):
        return ("<urlset>" + "".join(
            f"<url><loc>https://{host}/film-{i}-2026.html</loc></url>"
            for i in range(12)) + "</urlset>")

    def test_shipped_hdtvb_entry_points_at_hdhed_com(self):
        # 9 Dec 2026 remap: hdri.pro serves no sitemap, so the importer
        # yielded ~0; hdhed.com is the live DLE site with the 5,909-URL
        # sitemap, POST search and RSS (probed live from Frankfurt).
        # The 1 Dec hop (hdhubs4u.pro -> hdri.pro) stays in the history below.
        reg = dr.load_registry()
        entry = reg["sites"]["hdtvb"]
        self.assertEqual(entry["active_base_url"], "https://hdhed.com")
        self.assertEqual(entry["known_mirrors"][0], "https://hdhed.com")
        self.assertIn("https://hdri.pro", entry["known_mirrors"])
        self.assertIn("https://hdhubs4u.pro", entry["known_mirrors"])
        self.assertIn("https://hdhubs.in", entry["known_mirrors"])
        self.assertIn("https://hdboss.in", entry["known_mirrors"])
        self.assertIn("hdhubs", entry["slug_variants"])
        self.assertIn("pro", entry["tld_history"])
        rotations = [r["domain"] for r in entry["rotation_history"]]
        self.assertIn("https://hdhed.com", rotations)
        self.assertIn("https://hdri.pro", rotations)
        self.assertIn("https://hdhubs4u.pro", rotations)
        closed = [r for r in entry["rotation_history"]
                  if r["domain"] == "https://hdboss.in"][0]
        self.assertEqual(closed["seen_from"], "2026-11-23")
        self.assertEqual(closed["seen_until"], "2026-11-30")
        closed4u = [r for r in entry["rotation_history"]
                    if r["domain"] == "https://hdhubs4u.pro"][0]
        self.assertEqual(closed4u["seen_from"], "2026-11-30")
        self.assertEqual(closed4u["seen_until"], "2026-12-01")
        closed_hdri = [r for r in entry["rotation_history"]
                       if r["domain"] == "https://hdri.pro"][0]
        self.assertEqual(closed_hdri["seen_from"], "2026-12-01")
        self.assertEqual(closed_hdri["seen_until"], "2026-12-09")
        open_hdhed = [r for r in entry["rotation_history"]
                      if r["domain"] == "https://hdhed.com"][0]
        self.assertEqual(open_hdhed["seen_from"], "2026-12-09")
        self.assertNotIn("seen_until", open_hdhed)

    def test_verify_candidate_accepts_hdhubs4u_sitemap_via_alias(self):
        ok, reason, by = dr.verify_candidate(
            self._hdtvb_entry(), "https://hdhubs4u.pro", 200,
            "https://hdhubs4u.pro/sitemap.xml", self._sitemap())
        self.assertTrue(ok, reason)
        self.assertEqual(by, "sitemap")

    def test_verify_candidate_rejects_hdhubs4u_without_the_alias(self):
        # The 28 Nov failure, pinned: without "hdhubs" in slug_variants
        # the live home can never verify, however perfect its sitemap.
        entry = self._hdtvb_entry(
            slug_variants=["hdtvb", "hdutv", "hdboss"])
        ok, reason, _ = dr.verify_candidate(
            entry, "https://hdhubs4u.pro", 200,
            "https://hdhubs4u.pro/sitemap.xml", self._sitemap())
        self.assertFalse(ok)
        self.assertEqual(reason, "host-no-site-slug:hdhubs4u.pro")

    def test_resolve_site_follows_hdboss_hop_to_hdhubs4u_pro(self):
        # Old cached base, new alias: the chain follows the 301 hop and
        # promotes the final home — the shipped entry self-heals.
        tmp, path = temp_registry({
            "hdtvb": site_entry(
                active_base_url="https://hdboss.in",
                known_mirrors=["https://hdboss.in", "https://hdtvb.net",
                               "https://hdutv.com"],
                slug_variants=["hdtvb", "hdutv", "hdboss", "hdhubs"],
                tld_history=["net", "com", "in", "pro"],
                api_type="xml_sitemap", status="active")})
        stub = StubFetch({
            "https://hdboss.in/sitemap.xml": (
                200, "https://hdhubs4u.pro/sitemap.xml",
                self._sitemap(), None),
        })
        got = dr.resolve_site("hdtvb", registry_path=path, fetcher=stub)
        self.assertEqual(got, "https://hdhubs4u.pro")
        entry = dr.load_registry(path)["sites"]["hdtvb"]
        self.assertEqual(entry["active_base_url"], "https://hdhubs4u.pro")
        tmp.cleanup()


# ---------------------------------------------------------------------------
# HDTVB remap-script tests — folded in from test_remap_hdtvb.py (2026-12-01
# re-rebase): that module is deleted so this branch touches no workflow file;
# its 12 tests run here, in the already-registered test_domain_resolver.py.
# Offline tests for `remap_hdtvb.py`. Temp databases only, no network, never
# touches a real catalog. The fixture is a minimal `posts` table (id, url,
# poster_url, source_site, title) with one row per URL shape the live catalog
# actually carries, measured 2026-11-30 (posts.url: hdtvb.net 3,716 /
# hdutv.com 16 / hdboss.in 0 / hdhubs.in 0; poster_url: hdtvb.net 343; all
# 3,732 slugs distinct, no cross-host twin — so the rewrite cannot collide).
# ---------------------------------------------------------------------------

#: (url, poster_url, source_site) — the last two columns of the tuple
#: are the expected post-remap values, None when the column must not move.
FIXTURE = [
    # Plain hdtvb.net post + poster — the verdict's proof slug.
    ("https://hdtvb.net/" + rm.PROOF_SLUG,
     "https://hdtvb.net/uploads/posts/covers/photo_x.png", "hdtvb",
     "https://hdhubs4u.pro/" + rm.PROOF_SLUG,
     "https://hdhubs4u.pro/uploads/posts/covers/photo_x.png"),
    # hdutv.com post, http scheme + query preserved.
    ("http://hdutv.com/film-2026.html?x=1&y=2", None, "hdtvb",
     "http://hdhubs4u.pro/film-2026.html?x=1&y=2", None),
    # hdboss.in post (0 live rows, but the script must still catch one)
    # + port preserved.
    ("https://hdboss.in:8443/film-2025.html", None, "hdtvb",
     "https://hdhubs4u.pro:8443/film-2025.html", None),
    # hdhubs.in post (the 301 hop; 0 live rows) + fragment preserved.
    ("https://hdhubs.in/film-2024.html#part", None, "hdtvb",
     "https://hdhubs4u.pro/film-2024.html#part", None),
    # Already on the live domain — untouched.
    ("https://hdhubs4u.pro/film-2023.html", None, "hdtvb", None, None),
    # Another site's row pointing at the old host still moves —
    # the host is the authority, not the source_site label.
    ("https://hdtvb.net/other-site-film.html", None, "vegamovies",
     "https://hdhubs4u.pro/other-site-film.html", None),
    # Subdomain is a different host — left alone and reported.
    ("https://www.hdtvb.net/film-2022.html", None, "hdtvb", None, None),
    # Host substring, not host — left alone.
    ("https://evil-hdtvb.net/film-2021.html", None, "hdtvb", None, None),
    # Old host inside a path/query is not the host — left alone.
    ("https://example.com/dl?u=https://hdtvb.net/film-2020.html",
     None, "hdtvb", None, None),
    # Uppercase host — matched (LIKE + hostname lowercasing).
    ("https://HDTVB.NET/film-2019.html", None, "hdtvb",
     "https://hdhubs4u.pro/film-2019.html", None),
    # Poster on the old host while the post URL is already live.
    ("https://hdhubs4u.pro/film-2018.html",
     "https://hdtvb.net/uploads/posts/covers/photo_y.png", "hdtvb",
     None, "https://hdhubs4u.pro/uploads/posts/covers/photo_y.png"),
    # NULL / empty / malformed URLs — skipped, never a crash.
    (None, None, "hdtvb", None, None),
    ("", None, "hdtvb", None, None),
    ("not a url", None, "hdtvb", None, None),
]

REWRITE_CASES = [
    ("https://hdtvb.net/film-x.html", "https://hdhubs4u.pro/film-x.html"),
    ("https://hdutv.com/film-x.html", "https://hdhubs4u.pro/film-x.html"),
    ("https://hdboss.in/film-x.html", "https://hdhubs4u.pro/film-x.html"),
    ("https://hdhubs.in/film-x.html", "https://hdhubs4u.pro/film-x.html"),
    ("http://hdutv.com/film-x?q=1#f", "http://hdhubs4u.pro/film-x?q=1#f"),
    ("https://hdtvb.net:8443/film-x", "https://hdhubs4u.pro:8443/film-x"),
    ("https://user:pass@hdtvb.net/film-x",
     "https://user:pass@hdhubs4u.pro/film-x"),
    ("https://HDTVB.NET/film-x", "https://hdhubs4u.pro/film-x"),
    ("https://hdhubs4u.pro/film-x", None),
    ("https://www.hdtvb.net/film-x", None),
    ("https://evil-hdtvb.net/film-x", None),
    ("https://example.com/?u=https://hdtvb.net/film-x", None),
    ("hdtvb.net/film-x", None),  # no scheme, no netloc — not a URL row
    ("not a url", None),
    ("", None),
    (None, None),
]


class RemapHdtvbTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "remap.db"
        conn = sqlite3.connect(str(self.db_path))
        conn.execute(
            "CREATE TABLE posts (id INTEGER PRIMARY KEY,"
            " url TEXT UNIQUE, poster_url TEXT, source_site TEXT,"
            " title TEXT)")
        conn.executemany(
            "INSERT INTO posts (url, poster_url, source_site, title)"
            " VALUES (?, ?, ?, ?)",
            [(u, p, s, f"title {i}") for i, (u, p, s, _, _)
             in enumerate(FIXTURE)])
        # Report-only tables: a colliding post_sources twin pair
        # (same slug on both old hosts — the live table's exact shape)
        # plus empty download_sources / cat_links.
        conn.execute(
            "CREATE TABLE post_sources (post_id INTEGER NOT NULL,"
            " source_site TEXT NOT NULL, url TEXT NOT NULL,"
            " PRIMARY KEY (source_site, url))")
        conn.executemany(
            "INSERT INTO post_sources (post_id, source_site, url)"
            " VALUES (?, ?, ?)",
            [(1, "hdtvb", "https://hdtvb.net/twin-film.html"),
             (1, "hdtvb", "https://hdutv.com/twin-film.html")])
        conn.execute(
            "CREATE TABLE download_sources (id INTEGER PRIMARY KEY,"
            " source_url TEXT, final_url TEXT)")
        conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY, url TEXT)")
        conn.commit()
        conn.close()
        # The guards expect ~3,732 url / ~343 poster rows; the fixture
        # has 6 planned url rows and 2 planned poster rows, so tests
        # pass expected=6 / expected_poster=2 explicitly.
        self.expected = 6
        self.expected_poster = 2

    def tearDown(self):
        self.temp_dir.cleanup()

    def _row(self, row_id):
        with sqlite3.connect(str(self.db_path)) as conn:
            return conn.execute(
                "SELECT url, poster_url FROM posts WHERE id = ?",
                (row_id,)).fetchone()

    def test_rewrite_url_cases(self):
        for url, want in REWRITE_CASES:
            with self.subTest(url=url):
                self.assertEqual(rm.rewrite_url(url), want)

    def test_scan_plans_exactly_the_old_host_rows(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            plan = rm.scan(conn)
        self.assertEqual(len(plan["planned_url"]), 6)
        self.assertEqual(len(plan["planned_poster"]), 2)
        self.assertEqual(plan["skipped"], 3)
        self.assertEqual(plan["hdtvb_hosts"]["hdtvb.net"], 2)
        self.assertEqual(plan["hdtvb_hosts"]["hdhubs4u.pro"], 2)
        self.assertEqual(plan["post_sources_old_hosts"]["hdtvb.net"], 1)
        self.assertEqual(plan["post_sources_old_hosts"]["hdutv.com"], 1)
        self.assertEqual(plan["post_sources_colliding_slugs"], 1)
        self.assertEqual(
            sum(plan["download_sources_old_hosts"].values()), 0)
        self.assertEqual(sum(plan["cat_links_old_hosts"].values()), 0)

    def test_dry_run_writes_nothing(self):
        report = rm.run(self.db_path, apply=False, expected=self.expected,
                        expected_poster=self.expected_poster)
        self.assertEqual(report["planned_url"], 6)
        self.assertEqual(report["planned_poster"], 2)
        self.assertEqual(report["applied"], {"url": 0, "poster": 0})
        self.assertEqual(report["verified_remaining"], 6)
        with sqlite3.connect(str(self.db_path)) as conn:
            plan = rm.scan(conn)
        self.assertEqual(len(plan["planned_url"]), 6)

    def test_apply_rewrites_both_columns_and_keeps_other_columns(self):
        report = rm.run(self.db_path, apply=True, expected=self.expected,
                        expected_poster=self.expected_poster, progress=False)
        self.assertEqual(report["applied"], {"url": 6, "poster": 2})
        self.assertEqual(report["verified_remaining"], 0)
        for row_id, (_, _, _, want_url, want_poster) in enumerate(
                FIXTURE, start=1):
            url, poster_url = self._row(row_id)
            if want_url is not None:
                self.assertEqual(url, want_url, f"row {row_id}")
            if want_poster is not None:
                self.assertEqual(poster_url, want_poster, f"row {row_id}")
        # post_sources is report-only: the colliding twin pair survives.
        with sqlite3.connect(str(self.db_path)) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM post_sources").fetchone()[0]
        self.assertEqual(count, 2)

    def test_apply_is_idempotent(self):
        rm.run(self.db_path, apply=True, expected=self.expected,
               expected_poster=self.expected_poster, progress=False)
        with self.assertRaises(SystemExit):
            # Second run plans zero rows: the guard refuses, by design.
            rm.run(self.db_path, apply=True, expected=self.expected,
                   expected_poster=self.expected_poster, progress=False)

    def test_proof_slug_row_is_in_the_report(self):
        report = rm.run(self.db_path, apply=False, expected=self.expected,
                        expected_poster=self.expected_poster)
        row = report["proof_slug_row"]
        self.assertIsNotNone(row)
        self.assertIn(rm.PROOF_SLUG, row["before"])
        self.assertEqual(row["after"],
                         "https://hdhubs4u.pro/" + rm.PROOF_SLUG)

    def test_guard_refuses_zero_rows(self):
        empty = Path(self.temp_dir.name) / "empty.db"
        with sqlite3.connect(str(empty)) as conn:
            conn.execute(
                "CREATE TABLE posts (id INTEGER PRIMARY KEY,"
                " url TEXT UNIQUE, poster_url TEXT, source_site TEXT)")
            conn.execute(
                "INSERT INTO posts (url, source_site)"
                " VALUES ('https://hdhubs4u.pro/film-x.html', 'hdtvb')")
        with self.assertRaises(SystemExit):
            rm.run(empty, apply=False, expected=self.expected,
                   expected_poster=self.expected_poster)

    def test_guard_refuses_a_drifted_count(self):
        # 6 planned url rows against an expected 3,732 is outside +/-10%.
        with self.assertRaises(SystemExit):
            rm.run(self.db_path, apply=False, expected=3732,
                   expected_poster=self.expected_poster)

    def test_guard_accepts_within_tolerance(self):
        report = rm.run(self.db_path, apply=False, expected=7,
                        expected_poster=2, tolerance=0.20)
        self.assertEqual(report["planned_url"], 6)

    def test_collision_refuses_the_rewrite(self):
        # Same slug on hdtvb.net and hdutv.com: both would map to one
        # new URL, which posts.url UNIQUE forbids. The live table has
        # no such twin (measured 30 Nov); a drifted table must refuse.
        twin = Path(self.temp_dir.name) / "twin.db"
        with sqlite3.connect(str(twin)) as conn:
            conn.execute(
                "CREATE TABLE posts (id INTEGER PRIMARY KEY,"
                " url TEXT UNIQUE, poster_url TEXT, source_site TEXT)")
            conn.executemany(
                "INSERT INTO posts (url, poster_url, source_site)"
                " VALUES (?, ?, ?)",
                [("https://hdtvb.net/twin.html",
                  "https://hdtvb.net/uploads/posts/covers/t.png", "hdtvb"),
                 ("https://hdutv.com/twin.html", None, "hdtvb")])
        with self.assertRaises(SystemExit):
            rm.run(twin, apply=True, expected=2, expected_poster=1,
                   progress=False)

    def test_live_filename_refused_without_flag(self):
        live = Path(self.temp_dir.name) / "merged_catalog_20261025.db"
        live.touch()
        self.assertEqual(rm.main([str(live)]), 2)

    def test_main_dry_run_prints_the_plan(self):
        with patch("sys.stdout") as stdout:
            self.assertEqual(
                rm.main([str(self.db_path), "--expected", "6",
                         "--expected-poster", "2"]), 0)
        printed = "".join(c.args[0] for c in stdout.write.call_args_list)
        self.assertIn("planned url: 6", printed)
        self.assertIn("hdtvb.net: 2", printed)
        self.assertIn("post_sources old-host rows", printed)
        self.assertIn("dry run", printed)


# The live 60598 poster URL: a percent-encoded title string with no "/" after
# the scheme, so its brackets land in the netloc and urlparse refuses it.
BRACKET_NETLOC_URL = (
    "http://Legend%20of%20the%20Naga%20Pearls%202017%20720p%20BluRay%20"
    "[Hindi%20DD%202.0%20-%20Chinese%202.0]%20[Dual%20Audio]%20x264%20E-Subs%20-%20DREDD")


class SafeUrlparseTests(unittest.TestCase):
    def test_host_of_bracket_netloc_returns_empty(self):
        self.assertEqual(dr._host_of(BRACKET_NETLOC_URL), "")

    def test_host_of_plain_url_unchanged(self):
        self.assertEqual(dr._host_of("https://Example.COM/x"), "example.com")

    def test_safe_urlparse_bracket_returns_none(self):
        self.assertIsNone(dr._safe_urlparse(BRACKET_NETLOC_URL))

    def test_safe_urlparse_plain_parses(self):
        parsed = dr._safe_urlparse("https://example.com/x")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.scheme, "https")

    def test_verify_candidate_bracket_final_url_fails_not_raises(self):
        ok, reason, _ = dr.verify_candidate(
            home_entry(), "https://www.hindilinks4u.zip", 200,
            BRACKET_NETLOC_URL, HOMEPAGE_GOOD)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("host-no-site-slug:"))

    def test_probe_endpoint_bracket_final_url_fails_not_raises(self):
        entry = home_entry()
        stub = StubFetch({
            "https://www.hindilinks4u.zip/": (
                200, BRACKET_NETLOC_URL, HOMEPAGE_GOOD, None),
        })
        res = dr.probe_endpoint(entry, "https://www.hindilinks4u.zip",
                                fetcher=stub)
        self.assertFalse(res["ok"])


class ToonWorld4AllReaddTests(unittest.TestCase):
    """Re-verify 2026-12-09: ToonWorld4All was marked dead on the .top
    TLD, but .me was never dead — it serves current Dec 2026 posts.
    The shipped registry must keep .me as the live base with a fresh
    stamp, so no discovery chain re-demotes it and no harvester
    skips it."""

    def test_shipped_registry_keeps_me_live(self):
        reg = dr.load_registry(BASE_DIR / "domain_registry.json")
        entry = reg["sites"]["toonworld4all"]
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["active_base_url"],
                         "https://toonworld4all.me")
        self.assertEqual(entry["api_endpoint"], "/wp-json/wp/v2/posts")
        self.assertTrue(entry["last_verified"].startswith("2026-12-09"),
                        entry["last_verified"])
        self.assertNotIn("toonworld4all.top",
                         json.dumps(entry.get("known_mirrors", [])))
        self.assertIn(".top DNS-dead", entry["notes"])

    def test_resolver_returns_me_not_the_dead_top(self):
        self.assertEqual(
            dr.get_active_base_url("toonworld4all", None,
                                   BASE_DIR / "domain_registry.json"),
            "https://toonworld4all.me")


if __name__ == "__main__":
    unittest.main()
