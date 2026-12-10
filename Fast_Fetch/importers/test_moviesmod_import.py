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
* DETAIL_RE accepts any single-segment slug (typo prefixes, no-prefix,
  `18-download-`, alt families); only `__trashed-`, the homepage and
  multi-segment paths are dropped (measured 2026-12-10).
* Series posts carry `episodes.modpro.blog` hubs, not `links.modpro.blog`:
  one "Episode Links" hub + one "Batch/Zip File" hub per quality; an
  episode hub lists one thenaukriadda link per episode plus "All Episodes
  Batch"; a batch hub lists the batch sid plus "Fast Server 1/2 (G-Drive)".
  Fixtures follow the real Diagnosis S1 post + hubs fetched 2026-12-10.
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
WIDE_SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://moviesmod.free/</loc></url>
  <url><loc>https://moviesmod.free/dowload-black-book-2006-dutch-esubs-bluray-480p-720p-1080p/</loc></url>
  <url><loc>https://moviesmod.free/ownload-aarya-2021-season-1-hindi-hotstar-series-web-dl-4/</loc></url>
  <url><loc>https://moviesmod.free/mdownload-tumbbad-2018-hindi-movie-bluray-480p-500mb-720p-800mb-1080p-1-5gb/</loc></url>
  <url><loc>https://moviesmod.free/cobweb-2023-hindi-english-480p-720p-1080p/</loc></url>
  <url><loc>https://moviesmod.free/18-download-hostel-2005-hindi-english-480p-720p-1080p/</loc></url>
  <url><loc>https://moviesmod.free/__trashed-3/</loc></url>
  <url><loc>https://moviesmod.free/download-someones-gaze-hindi-dubbed/</loc></url>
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

# Series-post fixtures, shaped from the real Diagnosis S1 post + its four
# episodes.modpro.blog hubs fetched from Frankfurt on 2026-12-10 (sids
# shortened; the real batch sid is ~940 chars, episode sids ~344).
DIAGNOSIS_URL = ("https://moviesmod.free/download-diagnosis-season-1-"
                 "hindi-english-720p-1080p/")
EP_69856 = "https://episodes.modpro.blog/archives/69856"
EP_69857 = "https://episodes.modpro.blog/archives/69857"
EP_69858 = "https://episodes.modpro.blog/archives/69858"
EP_69859 = "https://episodes.modpro.blog/archives/69859"
DIAGNOSIS_HTML = (
    "<html><head><title>Download Diagnosis (2019) Season 1 Dual Audio "
    "(Hindi-English) Esubs WeB-DL 720p [300MB] || 1080p [900MB] - MoviesMod"
    "</title></head><body>"
    # The real post carries a long synopsis before the buttons, so the
    # <title> sizes sit far outside the 500-char anchor windows; the filler
    # below reproduces that spacing (it carries no quality tokens).
    "<p>Diagnosis is a medical drama series following a brilliant young "
    "doctor as she uncovers a conspiracy inside a city hospital, balancing "
    "emergency cases with a personal mystery that stretches across the "
    "whole first season and keeps viewers guessing until the finale. The "
    "show features an ensemble cast, sharp writing, and tense cliffhangers "
    "in every single episode of this opening run of the series.</p>"
    "<p>Download Diagnosis Season 1 2019 Hindi-English 720p &amp; 1080p "
    "S01 Hindi-English 720p 10bit [300MB] "
    f'<a class="maxbutton-23 maxbutton maxbutton-episode-links" target="_blank" rel="nofollow noopener external noreferrer" href="{EP_69856}" data-wpel-link="external"><span class=\'mb-text\'>Episode Links</span></a></p>'
    '<p style="text-align: center;"> Episode Links '
    f'<a class="maxbutton-24 maxbutton maxbutton-batch-zip" target="_blank" rel="nofollow noopener external noreferrer" href="{EP_69858}" data-wpel-link="external"><span class=\'mb-text\'>Batch/Zip File</span></a></p>'
    "<p>S01 Hindi-English 1080p x264 [900MB] "
    f'<a class="maxbutton-23 maxbutton maxbutton-episode-links" target="_blank" rel="nofollow noopener external noreferrer" href="{EP_69857}" data-wpel-link="external"><span class=\'mb-text\'>Episode Links</span></a></p>'
    '<p style="text-align: center;"> Episode Links '
    f'<a class="maxbutton-24 maxbutton maxbutton-batch-zip" target="_blank" rel="nofollow noopener external noreferrer" href="{EP_69859}" data-wpel-link="external"><span class=\'mb-text\'>Batch/Zip File</span></a></p>'
    "</body></html>"
)
EPISODES_HUB_HTML = """
<html><head><title>Modpro.blog</title></head><body>
<a href="https://en.thenaukriadda.in/?sid=U0lEQmF0Y2g3MjA="><button>All Episodes Batch</button></a>
<a href="https://en.thenaukriadda.in/?sid=U0lERXAxNzIw">Episode 1</a>
<a href="https://en.thenaukriadda.in/?sid=U0lERXAyNzIw">Episode 2</a>
<a href="https://en.thenaukriadda.in/?sid=U0lERXAzNzIw">Episode 3</a>
<a href="https://en.thenaukriadda.in/?sid=U0lEQ29tbWVudA==">our comment section</a>
</body></html>
"""
BATCH_HUB_HTML = """
<html><head><title>Modpro.blog</title></head><body>
<a href="https://en.thenaukriadda.in/?sid=U0lEQmF0Y2g3MjA="><button>All Episodes Batch</button></a>
<a href="https://en.thenaukriadda.in/?sid=U0lERmFzdDE3MjA=">Fast Server 1 (G-Drive)</a>
<a href="https://en.thenaukriadda.in/?sid=U0lERmFzdDI3MjA=">Fast Server 2 (GDrive)</a>
<a href="https://en.thenaukriadda.in/?sid=U0lEQ29tbWVudA==">our comment section</a>
</body></html>
"""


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

    def test_parse_sitemap_keeps_typo_no_prefix_and_18_posts(self):
        # Census 2026-12-10: the old `download-` pattern dropped 48 real
        # posts; the wide pattern keeps them and still drops the homepage,
        # `__trashed-`, and multi-segment paths.
        rows = mod.parse_sitemap(WIDE_SITEMAP_XML)
        self.assertEqual([loc for loc, _ in rows], [
            "https://moviesmod.free/dowload-black-book-2006-dutch-esubs-bluray-480p-720p-1080p/",
            "https://moviesmod.free/ownload-aarya-2021-season-1-hindi-hotstar-series-web-dl-4/",
            "https://moviesmod.free/mdownload-tumbbad-2018-hindi-movie-bluray-480p-500mb-720p-800mb-1080p-1-5gb/",
            "https://moviesmod.free/cobweb-2023-hindi-english-480p-720p-1080p/",
            "https://moviesmod.free/18-download-hostel-2005-hindi-english-480p-720p-1080p/",
            GAZE_URL,
        ])

    def test_slug_from(self):
        self.assertEqual(mod.slug_from(GAZE_URL), "download-someones-gaze-hindi-dubbed")
        self.assertEqual(mod.slug_from("https://moviesmod.free/"), "")
        self.assertEqual(mod.slug_from(""), "")
        self.assertEqual(
            mod.slug_from("https://moviesmod.free/dowload-black-book-2006-dutch-esubs-bluray-480p-720p-1080p/"),
            "dowload-black-book-2006-dutch-esubs-bluray-480p-720p-1080p")
        self.assertEqual(
            mod.slug_from("https://moviesmod.free/18-download-hostel-2005-hindi-english-480p-720p-1080p/"),
            "18-download-hostel-2005-hindi-english-480p-720p-1080p")
        self.assertEqual(mod.slug_from("https://moviesmod.free/__trashed-3/"), "")
        self.assertEqual(
            mod.slug_from("https://moviesmod.free/tags/download-two-weeks-kdrama-season-1-season-1080p-hd/"),
            "")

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


class EpisodesParseTests(unittest.TestCase):
    def test_episodes_links_kinds_and_quality(self):
        links = mod.episodes_links(DIAGNOSIS_HTML)
        self.assertEqual([l["archives_id"] for l in links],
                         ["69856", "69858", "69857", "69859"])
        self.assertEqual([l["kind"] for l in links],
                         ["episodes", "batch", "episodes", "batch"])
        self.assertEqual([l["quality"] for l in links],
                         ["720p", "720p", "1080p", "1080p"])
        # The hub labels read `720p 10bit [300MB]` / `1080p x264 [900MB]`,
        # which TITLE_SIZE_RE does not match (a token sits between the
        # quality and the bracket) — sizes stay None here and the batch
        # release falls back to the title sizes instead.
        self.assertEqual([l["size_bytes"] for l in links], [None] * 4)

    def test_episodes_hub_links_per_episode(self):
        entries = mod.episodes_hub_links(EPISODES_HUB_HTML)
        self.assertEqual([e["episode"] for e in entries], [None, 1, 2, 3])
        self.assertEqual([e["batch"] for e in entries],
                         [True, False, False, False])
        # The 'our comment section' link is the modpro hub's own sid, not
        # an episode — it must not become a release.
        self.assertTrue(all("comment" not in e["label"].lower()
                            for e in entries))

    def test_episodes_hub_links_batch_zip(self):
        entries = mod.episodes_hub_links(BATCH_HUB_HTML)
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(e["batch"] for e in entries))
        self.assertIn("Fast Server 1", entries[1]["label"])
        self.assertIn("Fast Server 2", entries[2]["label"])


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

    def _episode_bridges(self):
        bridges = []
        for link in mod.episodes_links(DIAGNOSIS_HTML):
            hub = (BATCH_HUB_HTML if link["kind"] == "batch"
                   else EPISODES_HUB_HTML)
            bridges.append({**link, "episodes": mod.episodes_hub_links(hub),
                            "episodes_note": None})
        return bridges

    def test_diagnosis_series_record(self):
        record = mod.build_record(DIAGNOSIS_URL, DIAGNOSIS_HTML,
                                  self._episode_bridges())
        assert record is not None
        self.assertEqual(record["title"], "Diagnosis")
        self.assertEqual(record["year"], 2019)
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(record["seasons"], "[1]")
        # Per episode hub: 3 episode releases + 1 batch release;
        # per batch hub: 1 batch release. 4 hubs -> 10 releases.
        self.assertEqual(len(record["releases"]), 10)
        by_label = {r["label"]: r for r in record["releases"]}
        ep = by_label["Diagnosis S01E02 [720p]"]
        self.assertEqual(ep["season_number"], 1)
        self.assertEqual(ep["episode_number"], 2)
        self.assertIsNone(ep["size_bytes"])  # per-episode size unknown
        self.assertEqual(len(ep["sources"]), 2)
        self.assertEqual(
            sorted(s["service"] for s in ep["sources"]),
            ["modpro", "thenaukriadda"])
        self.assertIsNone(
            [s for s in ep["sources"]
             if s["service"] == "thenaukriadda"][0]["final_url"])
        batch = by_label["Diagnosis S01 [Batch] [1080p]"]
        self.assertIsNone(batch["episode_number"])
        self.assertEqual(batch["size_bytes"], 900 * 1024 ** 2)
        # The batch release on the episode hub carries 1 modpro + 1
        # thenaukriadda source; the batch-zip hub's carries 1 + 3.
        batch_sources = sorted(
            len(r["sources"]) for r in record["releases"]
            if "[Batch]" in r["label"])
        self.assertEqual(batch_sources, [2, 2, 4, 4])


class FetchRecordTests(unittest.TestCase):
    def setUp(self):
        # The fetch_record chains below exercise hub parsing, not the
        # pacer: pin the interval to 0 so the global 2.5 s pace does not
        # sleep real time in every chain (the pacing itself is covered
        # by test_hub_pace_spaces_attempts with mocked time).
        self._pace_patch = mock.patch.object(mod, "HUB_MIN_INTERVAL", 0)
        self._pace_patch.start()
        self.addCleanup(self._pace_patch.stop)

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

    def test_fetch_record_series_full_chain(self):
        # The series post carries no links.modpro.blog bridges at all —
        # before the episodes fix it failed with 'no-links'.
        mapping = {
            DIAGNOSIS_URL: (200, DIAGNOSIS_URL, DIAGNOSIS_HTML, {}),
            EP_69856: (200, EP_69856, EPISODES_HUB_HTML, {}),
            EP_69857: (200, EP_69857, EPISODES_HUB_HTML, {}),
            EP_69858: (200, EP_69858, BATCH_HUB_HTML, {}),
            EP_69859: (200, EP_69859, BATCH_HUB_HTML, {}),
        }
        with mock.patch.object(mod, "http_get", fake_http(mapping)):
            record, failure = mod.fetch_record(
                DIAGNOSIS_URL, mod.slug_from(DIAGNOSIS_URL))
        self.assertIsNone(failure)
        assert record is not None
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(len(record["releases"]), 10)
        total_sources = sum(len(r["sources"]) for r in record["releases"])
        # 6 episode releases x 2 + 2 ep-hub batches x 2 + 2 zip-hub batches x 4.
        self.assertEqual(total_sources, 24)
        labels = sorted(r["label"] for r in record["releases"])
        self.assertIn("Diagnosis S01E01 [720p]", labels)
        self.assertIn("Diagnosis S01 [Batch] [1080p]", labels)

    def test_fetch_record_episodes_hub_down_is_no_links(self):
        mapping = {
            DIAGNOSIS_URL: (200, DIAGNOSIS_URL, DIAGNOSIS_HTML, {}),
            EP_69856: (500, EP_69856, "", {}),
            EP_69857: (500, EP_69857, "", {}),
            EP_69858: (500, EP_69858, "", {}),
            EP_69859: (500, EP_69859, "", {}),
        }
        with mock.patch.object(mod, "http_get", fake_http(mapping)):
            record, failure = mod.fetch_record(
                DIAGNOSIS_URL, mod.slug_from(DIAGNOSIS_URL))
        self.assertIsNone(record)
        assert failure is not None
        self.assertEqual(failure["kind"], "no-links")

    def test_fetch_record_modpro_hub_429_then_ok(self):
        # A burst 429 on the first hub fetch must not thin the release:
        # the retry repopulates the servers.
        mapping = dict(self._mapping())
        state = {"n": 0}
        real_get = fake_http(mapping)

        def flaky(url, timeout=60, retries=2, follow_redirects=True,
                  referer=None):
            if url == MODPRO_192 and state["n"] == 0:
                state["n"] += 1
                return 429, url, "", {}
            return real_get(url, timeout, retries, follow_redirects, referer)

        with (mock.patch.object(mod, "http_get", side_effect=flaky),
              mock.patch.object(mod.time, "sleep")):
            record, failure = mod.fetch_record(GAZE_URL, mod.slug_from(GAZE_URL))
        self.assertIsNone(failure)
        assert record is not None
        self.assertEqual(len(record["releases"]), 3)
        self.assertEqual(
            sum(len(r["sources"]) for r in record["releases"]), 3 * 10)


class HubRetryTests(unittest.TestCase):
    def test_hub_pace_spaces_attempts(self):
        # Two hub attempts 0.2 s apart must sleep ~2.3 s before the second.
        clock = {"now": 1000.0}
        sleeps = []

        def fake_mono():
            return clock["now"]

        def fake_sleep(s):
            sleeps.append(round(s, 2))
            clock["now"] += s

        mod._HUB_LAST[0] = 0.0
        self.addCleanup(lambda: mod._HUB_LAST.__setitem__(0, 0.0))  # the
        # fake clock leaves _HUB_LAST ~1002.5, far ahead of a fresh
        # runner's real monotonic — restore it so later tests never
        # inherit a future timestamp (belt-and-braces with the clamp
        # in _pace_hub itself).
        with (mock.patch.object(mod.time, "monotonic", side_effect=fake_mono),
              mock.patch.object(mod.time, "sleep", side_effect=fake_sleep)):
            mod._pace_hub()
            clock["now"] += 0.2
            mod._pace_hub()
        self.assertEqual(sleeps, [2.3])

    def test_hub_get_retries_429_then_succeeds(self):
        calls = {"n": 0}

        def flaky(url, timeout=60, retries=1):
            calls["n"] += 1
            if calls["n"] == 1:
                return 429, url, "", {}
            return 200, url, MODPRO_HTML, {}

        with (mock.patch.object(mod, "http_get", side_effect=flaky),
              mock.patch.object(mod, "_pace_hub"),
              mock.patch.object(mod.time, "sleep") as slept):
            status, _final, body, _h = mod._hub_get(MODPRO_192)
        self.assertEqual(status, 200)
        self.assertEqual(body, MODPRO_HTML)
        self.assertEqual(calls["n"], 2)
        slept.assert_called_once_with(5.0)

    def test_hub_get_gives_up_after_retries(self):
        def always_429(url, timeout=60, retries=1):
            return 429, url, "", {}

        with (mock.patch.object(mod, "http_get", side_effect=always_429),
              mock.patch.object(mod, "_pace_hub"),
              mock.patch.object(mod.time, "sleep") as slept):
            status, _final, _body, _h = mod._hub_get(MODPRO_192)
        self.assertEqual(status, 429)
        self.assertEqual([c.args[0] for c in slept.call_args_list],
                         [5.0, 15.0])

    def test_hub_get_honours_retry_after(self):
        def once_429(url, timeout=60, retries=1):
            if not hasattr(once_429, "seen"):
                once_429.seen = True
                return 429, url, "", {"Retry-After": "3"}
            return 200, url, MODPRO_HTML, {}

        with (mock.patch.object(mod, "http_get", side_effect=once_429),
              mock.patch.object(mod, "_pace_hub"),
              mock.patch.object(mod.time, "sleep") as slept):
            status, _final, _body, _h = mod._hub_get(MODPRO_192)
        self.assertEqual(status, 200)
        slept.assert_called_once_with(3.0)


class SyncCrawlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "moviesmod.db"
        # Same as FetchRecordTests: the crawl chain is not a pacer test.
        self._pace_patch = mock.patch.object(mod, "HUB_MIN_INTERVAL", 0)
        self._pace_patch.start()
        self.addCleanup(self._pace_patch.stop)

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
