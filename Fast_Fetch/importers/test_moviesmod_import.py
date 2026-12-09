#!/usr/bin/env python3
"""
test_moviesmod_import.py — offline unit tests for the MoviesMod importer.

No test touches the network: the socket is replaced with a raiser for the
whole module, and http_get is monkeypatched per test. Fixtures follow the
shapes measured live from Frankfurt on 2026-12-09:

* sitemap_index.xml names 26 sub-sitemaps; post-sitemap.xml holds ~998
  `download-` posts (plus the homepage, which the filter drops).
* A post title carries per-quality sizes (`480p [30MB] || 720p [50MB] ||
  1080p [100MB]`), and one modpro bridge per quality, with the quality +
  size in the text right before the anchor.
* A modpro hub page carries five server buttons: thenaukriadda x2-3,
  gdrivepro x1, urlflix x1 — each with a `title` attribute naming the server.
* urlflix: GET /gets/<id> 302s to /views/<code>, whose page lists the real
  file links (anonfiles, bayfiles, dropapk, gofile, racaty).
* thenaukriadda is NOT followed headlessly (2-hop POST chain dead-ends at a
  blog post) — stored as an unverified bridge with the chain note.
* gdrivepro.xyz is a dead domain-for-sale page — stored with status `dead`.
"""

from __future__ import annotations

import contextlib
import io
import json
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_moviesmod as mod  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *args, **kwargs):
        raise AssertionError("offline suite attempted a live connection")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]


@contextlib.contextmanager
def silenced():
    buf = io.StringIO()
    with contextlib.ExitStack() as stack:
        for stream in ("stdout", "stderr"):
            stack.enter_context(mock.patch.object(sys, stream, buf))
        yield buf


INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://moviesmod.free/post-sitemap.xml</loc></sitemap>
  <sitemap><loc>https://moviesmod.free/post-sitemap2.xml</loc></sitemap>
  <sitemap><loc>https://moviesmod.free/page-sitemap.xml</loc></sitemap>
  <sitemap><loc>https://moviesmod.free/category-sitemap.xml</loc></sitemap>
</sitemapindex>"""
POST_SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://moviesmod.free/</loc></url>
  <url><loc>https://moviesmod.free/download-someones-gaze-hindi-dubbed/</loc><lastmod>2026-12-08T10:00:00+00:00</lastmod></url>
  <url><loc>https://moviesmod.free/download-king-kong-1976-multi-audio-hindi-english-tamil-720p-1gb/</loc></url>
  <url><loc>https://moviesmod.free/tags/download-two-weeks-kdrama-season-1-season-1080p-hd/</loc></url>
</urlset>"""

GAZE_URL = "https://moviesmod.free/download-someones-gaze-hindi-dubbed/"
KONG_URL = ("https://moviesmod.free/download-king-kong-1976-multi-audio-"
            "hindi-english-tamil-720p-1gb/")
SID_A = "NTlGdVJuSWpYR2dMY1JReTBkUlRNRklYMDdwTC8weGcwNmlPbXlMdXNoZGZWWnpKRlB5ZWlHV1Z5akZkSXVicA=="
SID_B = ("THpveVRFRjJpV3pwVUxzNUZOQk5KK2pWSkRsUXV6OC9TRkxtTXE2MWxwMGRXZ3RvRit3"
         "UFFNNGhsWUo3QjlXOHU1RGdpank4TkI1L2NkellmdG1zUDlRbDdOczdBVnZBV01md3dkNnpEaUlWRkU0cUl0dlh6K2k0S1RyWWR3SEt4THRtWnAwVDFIMzV5V0J3Unk2OHF4azNoK0FnbXV3MjBHeUVmSHJ6S2VPNXkvUDd5OWdp")
MODPRO_192 = "https://links.modpro.blog/archives/192"
MODPRO_195 = "https://links.modpro.blog/archives/195"
MODPRO_197 = "https://links.modpro.blog/archives/197"
MODPRO_2465 = "https://links.modpro.blog/archives/2465"

GAZE_HTML = (
    "<html><head><title>Download Someone&#039;s Gaze {Hindi Dubbed Short Animation Movie} "
    "480p [30MB] || 720p [50MB] || 1080p [100MB] - MoviesMod | Movies Mod 2025, MoviesMod Official, MoviesMod.free</title>"
    '<meta property="og:image" content="https://image.tmdb.org/t/p/w500/gaze-poster.jpg" />'
    '<meta name="description" content="Someone&#039;s Gaze is a short animation film." />'
    '</head><body>'
    '<p><a href="https://www.imdb.com/title/tt1234567/">IMDb</a></p>'
    '<p>Download 480p [30MB] <a class="maxbutton-1 maxbutton maxbutton-download-links" '
    f'target="_blank" href="{MODPRO_192}">Download Links</a></p>'
    '<p>Download 720p [50MB] <a class="maxbutton-1 maxbutton maxbutton-download-links" '
    f'target="_blank" href="{MODPRO_195}">Download Links</a></p>'
    '<p>Download 1080p [100MB] <a class="maxbutton-1 maxbutton maxbutton-download-links" '
    f'target="_blank" href="{MODPRO_197}">Download Links</a></p>'
    "</body></html>"
)
KONG_HTML = (
    "<html><head><title>Download King Kong (1976) Multi Audio {Hindi-English-Tamil} "
    "720p [1GB] - MoviesMod | Movies Mod 2025, MoviesMod Official, MoviesMod.free</title></head><body>"
    "<p>Multi Audio Hindi-English-Tamil 720p &nbsp; [1GB] &nbsp; "
    f'<a class="maxbutton-1 maxbutton maxbutton-download-links" target="_blank" href="{MODPRO_2465}">Download Links</a></p>'
    "</body></html>"
)
MODPRO_HTML = (
    "<html><head><title>Modpro.blog</title></head><body>"
    f'<a target="_blank" class="maxbutton-1 maxbutton maxbutton-fast-server-gdrive" title="&#10004; Fast Google Drive Links (No Login Required)" href="https://en.thenaukriadda.in/?sid={SID_A}">GDrive</a>'
    f'<a target="_blank" class="maxbutton-2 maxbutton maxbutton-google-drive-server-2" title="&#10004; Fast Google Drive Links (No Need to Login)" href="https://en.thenaukriadda.in/?sid={SID_B}">GDrive 2</a>'
    '<a target="_blank" class="maxbutton-3 maxbutton maxbutton-g-direct external-css" title="&#10004; G-Drive Direct Links (Token Based - No Resume Support)" href="https://gdrivepro.xyz/r.php?id=TTJvRHQwQU9CU0xwYzNqTGExS0I2RkhxNy9mVEd4dXFPb2hncC9CZGlMNnBlTGpuck5GSzNwWm9haTd5blM2Mw==">G-Drive Direct</a>'
    f'<a target="_blank" class="maxbutton-4 maxbutton maxbutton-onedrive external-css" title="&#10004; OneDrive Direct Download (Best for Online Watch)" href="https://en.thenaukriadda.in/?sid={SID_A}">OneDrive</a>'
    '<a class="maxbutton-5 maxbutton maxbutton-other-download-links" title="&#10004; Other Storage Server Links (Mirror Links)" href="https://urlflix.xyz/gets/d7MrSFOSk8">Other Links</a>'
    "</body></html>"
)
URLFLIX_VIEW_HTML = (
    "<html><head><title>URLFlix - Protect Your Link And Texet!</title></head><body>"
    '<a href="https://anonfiles.com/l0n4mcI3o4/Someones.Gaze.480p.Hindi._MoviesFlix.in_mkv">anonfiles</a>'
    '<a href="https://bayfiles.com/f2ncm5Ifo1/Someones.Gaze.480p.Hindi._MoviesFlix.in_mkv">bayfiles</a>'
    '<a href="https://dropapk.to/769zm0dr2p8u/Someones.Gaze.480p.Hindi.[MoviesFlix.in].mkv">dropapk</a>'
    '<a href="https://gofile.io/d/aEoRiB">gofile</a>'
    '<a href="https://racaty.net/s5ehucekzt8a">racaty</a>'
    '<a href="https://urlflix.xyz/login.php">Login</a>'
    '<a href="https://urlflix.xyz/signup.php">Signup</a>'
    "</body></html>"
)


def fake_http(mapping):
    def _get(url, timeout=60, retries=2, follow_redirects=True, referer=None):
        if url in mapping:
            status, final, body, headers = mapping[url]
            return status, final, body, headers
        return 404, url, "", {}
    return _get


class SitemapTests(unittest.TestCase):
    def test_parse_sitemap_keeps_download_posts_only(self):
        rows = mod.parse_sitemap(POST_SITEMAP_XML)
        self.assertEqual([loc for loc, _ in rows], [GAZE_URL, KONG_URL])

    def test_slug_from(self):
        self.assertEqual(mod.slug_from(GAZE_URL), "download-someones-gaze-hindi-dubbed")
        self.assertEqual(mod.slug_from("https://moviesmod.free/"), "")
        self.assertEqual(mod.slug_from(""), "")

    def test_title_sizes(self):
        sizes = mod.title_sizes("480p [30MB] || 720p [50MB] || 1080p [100MB]")
        self.assertEqual(sizes, {"480p": 30 * 1024 ** 2, "720p": 50 * 1024 ** 2,
                                 "1080p": 100 * 1024 ** 2})
        self.assertEqual(mod.title_sizes("720p [1GB]"), {"720p": 1024 ** 3})


class ModproParseTests(unittest.TestCase):
    def test_modpro_links_with_quality_from_context(self):
        links = mod.modpro_links(GAZE_HTML)
        self.assertEqual([l["archives_id"] for l in links], ["192", "195", "197"])
        self.assertEqual([l["quality"] for l in links], ["480p", "720p", "1080p"])
        self.assertEqual([l["size_bytes"] for l in links],
                         [30 * 1024 ** 2, 50 * 1024 ** 2, 100 * 1024 ** 2])

    def test_modpro_links_single_quality(self):
        links = mod.modpro_links(KONG_HTML)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["archives_id"], "2465")
        self.assertEqual(links[0]["quality"], "720p")
        self.assertEqual(links[0]["size_bytes"], 1024 ** 3)

    def test_modpro_servers_five_buttons(self):
        servers = mod.modpro_servers(MODPRO_HTML)
        self.assertEqual(len(servers["thenaukriadda"]), 3)
        self.assertEqual(len(servers["urlflix"]), 1)
        self.assertEqual(len(servers["gdrivepro"]), 1)
        self.assertEqual(servers["urlflix"][0]["id"], "d7MrSFOSk8")
        self.assertIn("OneDrive", servers["thenaukriadda"][2]["label"])

    def test_urlflix_files_excludes_nav(self):
        files = mod.urlflix_files(URLFLIX_VIEW_HTML)
        self.assertEqual(len(files), 5)
        self.assertTrue(any("gofile.io/d/aEoRiB" in f for f in files))
        self.assertTrue(all("urlflix.xyz" not in f for f in files))

    def test_follow_urlflix_gets_to_views(self):
        mapping = {
            "https://urlflix.xyz/gets/d7MrSFOSk8": (
                302, "https://urlflix.xyz/gets/d7MrSFOSk8", "",
                {"Location": "../views/5xsNsLLnms"}),
            "https://urlflix.xyz/views/5xsNsLLnms": (
                200, "https://urlflix.xyz/views/5xsNsLLnms", URLFLIX_VIEW_HTML, {}),
        }
        with mock.patch.object(mod, "http_get", fake_http(mapping)):
            files, note = mod.follow_urlflix("https://urlflix.xyz/gets/d7MrSFOSk8")
        self.assertEqual(note, "")
        self.assertEqual(len(files), 5)


class BuildRecordTests(unittest.TestCase):
    def _bridges(self):
        servers = mod.modpro_servers(MODPRO_HTML)
        for srv in servers["urlflix"]:
            srv["files"] = mod.urlflix_files(URLFLIX_VIEW_HTML)
        bridges = []
        for link in mod.modpro_links(GAZE_HTML):
            bridges.append({**link, "servers": servers, "urlflix_note": None})
        return bridges

    def test_gaze_record(self):
        record = mod.build_record(GAZE_URL, GAZE_HTML, self._bridges())
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["canonical_key"], "download-someones-gaze-hindi-dubbed")
        self.assertEqual(record["title"], "Someone's Gaze")
        self.assertEqual(record["year"], None)  # no (year) in this title
        self.assertEqual(record["imdb_id"], "tt1234567")
        self.assertEqual(record["poster_url"],
                         "https://image.tmdb.org/t/p/w500/gaze-poster.jpg")
        self.assertEqual(len(record["releases"]), 3)
        rel = record["releases"][0]
        self.assertEqual(rel["quality"], "480p")
        self.assertEqual(rel["size_bytes"], 30 * 1024 ** 2)
        services = [s["service"] for s in rel["sources"]]
        self.assertIn("modpro", services)
        self.assertEqual(services.count("thenaukriadda"), 3)
        self.assertIn("gdrivepro", services)
        self.assertTrue(any(s.startswith("urlflix-") for s in services))
        dead = [s for s in rel["sources"] if s["service"] == "gdrivepro"][0]
        self.assertEqual(dead["status"], "dead")
        gofile = [s for s in rel["sources"] if "gofile.io" in (s["final_url"] or "")][0]
        self.assertEqual(gofile["final_url"], "https://gofile.io/d/aEoRiB")
        self.assertEqual(gofile["status"], "unverified")
        thk = [s for s in rel["sources"] if s["service"] == "thenaukriadda"][0]
        self.assertIsNone(thk["final_url"])
        self.assertIn("blog post", rel["raw_meta"]["thenaukriadda"])

    def test_kong_record_multi_audio(self):
        bridges = []
        for link in mod.modpro_links(KONG_HTML):
            bridges.append({**link, "servers": {"thenaukriadda": [], "urlflix": [],
                                                "gdrivepro": []},
                            "urlflix_note": None})
        record = mod.build_record(KONG_URL, KONG_HTML, bridges)
        assert record is not None
        self.assertEqual(record["title"], "King Kong")
        self.assertEqual(record["year"], 1976)
        self.assertEqual(len(record["releases"]), 1)
        self.assertIn("Multi Audio", record["raw_meta"]["audio_labels"])
        self.assertIn("Hindi-English",
                      " ".join(record["raw_meta"]["audio_labels"]))

    def test_no_bridges_no_releases(self):
        record = mod.build_record(GAZE_URL, GAZE_HTML, [])
        assert record is not None
        self.assertEqual(record["releases"], [])


class FetchRecordTests(unittest.TestCase):
    def _mapping(self):
        return {
            GAZE_URL: (200, GAZE_URL, GAZE_HTML, {}),
            MODPRO_192: (200, MODPRO_192, MODPRO_HTML, {}),
            MODPRO_195: (200, MODPRO_195, MODPRO_HTML, {}),
            MODPRO_197: (200, MODPRO_197, MODPRO_HTML, {}),
            "https://urlflix.xyz/gets/d7MrSFOSk8": (
                302, "https://urlflix.xyz/gets/d7MrSFOSk8", "",
                {"Location": "../views/5xsNsLLnms"}),
            "https://urlflix.xyz/views/5xsNsLLnms": (
                200, "https://urlflix.xyz/views/5xsNsLLnms", URLFLIX_VIEW_HTML, {}),
        }

    def test_fetch_record_full_chain(self):
        with mock.patch.object(mod, "http_get", fake_http(self._mapping())):
            record, failure = mod.fetch_record(GAZE_URL, mod.slug_from(GAZE_URL))
        self.assertIsNone(failure)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(len(record["releases"]), 3)
        total_sources = sum(len(r["sources"]) for r in record["releases"])
        # per release: 1 modpro + 3 thenaukriadda + 1 gdrivepro + 5 urlflix files
        self.assertEqual(total_sources, 3 * 10)

    def test_fetch_record_no_modpro_is_no_links(self):
        mapping = {GAZE_URL: (200, GAZE_URL, "<html><head><title>X (2026)</title></head><body>none</body></html>", {})}
        with mock.patch.object(mod, "http_get", fake_http(mapping)):
            record, failure = mod.fetch_record(GAZE_URL, mod.slug_from(GAZE_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "no-links")

    def test_fetch_record_modpro_down_keeps_bridge(self):
        mapping = dict(self._mapping())
        mapping[MODPRO_192] = (500, MODPRO_192, "", {})
        mapping[MODPRO_195] = (500, MODPRO_195, "", {})
        mapping[MODPRO_197] = (500, MODPRO_197, "", {})
        with mock.patch.object(mod, "http_get", fake_http(mapping)):
            record, failure = mod.fetch_record(GAZE_URL, mod.slug_from(GAZE_URL))
        self.assertIsNone(failure)
        assert record is not None
        self.assertEqual(len(record["releases"]), 3)
        self.assertTrue(all(len(r["sources"]) == 1 for r in record["releases"]))


class SyncCrawlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "moviesmod.db"

    def test_sync_queues_post_sitemaps_only(self):
        mapping = {
            mod.SITEMAP_INDEX_URL: (200, mod.SITEMAP_INDEX_URL, INDEX_XML, {}),
            "https://moviesmod.free/post-sitemap.xml": (200, "", POST_SITEMAP_XML, {}),
            "https://moviesmod.free/post-sitemap2.xml": (200, "", POST_SITEMAP_XML, {}),
        }
        with mock.patch.object(mod, "http_get", fake_http(mapping)), silenced():
            count = mod.sync_catalog(db_path=self.db)
        self.assertEqual(count, 2)
        conn = sqlite3.connect(self.db)
        rows = conn.execute("SELECT loc FROM sitemap_cache ORDER BY loc").fetchall()
        conn.close()
        self.assertEqual(sorted(r[0] for r in rows), sorted([GAZE_URL, KONG_URL]))

    def test_crawl_end_to_end(self):
        mapping = {
            mod.SITEMAP_INDEX_URL: (200, mod.SITEMAP_INDEX_URL, INDEX_XML, {}),
            "https://moviesmod.free/post-sitemap.xml": (200, "", POST_SITEMAP_XML, {}),
            "https://moviesmod.free/post-sitemap2.xml": (200, "", POST_SITEMAP_XML, {}),
            GAZE_URL: (200, GAZE_URL, GAZE_HTML, {}),
            KONG_URL: (200, KONG_URL, KONG_HTML, {}),
            MODPRO_192: (200, MODPRO_192, MODPRO_HTML, {}),
            MODPRO_195: (200, MODPRO_195, MODPRO_HTML, {}),
            MODPRO_197: (200, MODPRO_197, MODPRO_HTML, {}),
            MODPRO_2465: (200, MODPRO_2465, MODPRO_HTML, {}),
            "https://urlflix.xyz/gets/d7MrSFOSk8": (
                302, "https://urlflix.xyz/gets/d7MrSFOSk8", "",
                {"Location": "../views/5xsNsLLnms"}),
            "https://urlflix.xyz/views/5xsNsLLnms": (
                200, "https://urlflix.xyz/views/5xsNsLLnms", URLFLIX_VIEW_HTML, {}),
        }
        with mock.patch.object(mod, "http_get", fake_http(mapping)), silenced():
            self.assertEqual(mod.sync_catalog(db_path=self.db), 2)
            totals = mod.crawl_pending(db_path=self.db, workers=1, delay=0, verbose=False)
        self.assertEqual(totals["posts"], 2)
        self.assertEqual(totals["releases"], 4)
        self.assertEqual(totals["sources"], 3 * 10 + 10)
        conn = sqlite3.connect(self.db)
        n_dead = conn.execute(
            "SELECT COUNT(*) FROM sources WHERE status = 'dead'").fetchone()[0]
        conn.close()
        self.assertEqual(n_dead, 4)  # one gdrivepro button per release


if __name__ == "__main__":
    unittest.main(verbosity=2)
