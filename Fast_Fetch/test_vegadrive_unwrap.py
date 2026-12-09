#!/usr/bin/env python3
"""Offline tests for the VegaDrive rework (Tier 2, item 11, 2026-12-09).

Stdlib only, zero network: every fetch goes through the ``_http`` seam and
the gofile step through the ``_resolvers`` seam that
``fast_fetch.unwrap_vegadrive`` exposes, so no test can knock on a third
party or slow a CI box.

The chain under test is the one proven live from the browser traces of
9 Dec 2026: GET the /s/<id> file page (one.vegadrive.app 301s to
one.vegadrive.me), follow the /d/<id>/gofile mirror with the file page as
Referer -> 302 -> __vega_bridge/link/<token>?provider=gofile -> 302 ->
gofile.io/d/<id>, then resolve through the existing unwrap_gofile. The
buzzheavier mirror is fanned out in parallel; skydrop is JS-gated and
VikingFile is Turnstile-gated, so neither leg is attempted. Fixtures below
are small synthetic pages with the same structure as the real pages traced
that day — never the recorded pages (they carry a live bridge token).

    python3 -S Fast_Fetch/test_vegadrive_unwrap.py
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.resolve()))

import current_hosts  # noqa: E402
import fast_fetch  # noqa: E402
import import_xprimehub  # noqa: E402

FILE_ID = "gVl0qGOlQtUJ"
OTHER_ID = "tIMrSm1fM47i"
S_URL = f"https://one.vegadrive.app/s/{FILE_ID}"
S_PAGE = f"https://one.vegadrive.me/s/{FILE_ID}"
GOFILE_MIRROR = f"https://one.vegadrive.me/d/{FILE_ID}/gofile"
BUZZ_MIRROR = f"https://one.vegadrive.me/d/{FILE_ID}/buzzheavier"
SKYDROP_MIRROR = f"https://one.vegadrive.me/d/{FILE_ID}/skydrop"
VIKING_MIRROR = f"https://one.vegadrive.me/d/{FILE_ID}/vikingfile"
BRIDGE_TOKEN = "OFbHywdlB31bljervycNW0VNAK6exhhQOFVk1DJnKQulj4YD"
BRIDGE_URL = ("https://one.vegadrive.me/__vega_bridge/link/"
              + BRIDGE_TOKEN + "?provider=gofile")
GOFILE_PAGE = "https://gofile.io/d/YMaPY2YY"
DIRECT_MP4 = "https://store-xyz.gofile.io/download/abc/movie.mkv"
BZZHR_PAGE = "https://bzzhr.co/9hj46gt31o4r"
BUZZ_DIRECT = "https://cdn-bzzhr.example.net/files/movie.mkv"


def file_page(mirrors=True) -> str:
    anchors = ""
    if mirrors:
        anchors = (
            f'<a href="{GOFILE_MIRROR}">Gofile</a>'
            f'<a href="{BUZZ_MIRROR}">Buzzheavier</a>'
            f'<a href="{SKYDROP_MIRROR}">Vegadrop (10Gbps Direct)</a>'
            f'<a href="{VIKING_MIRROR}">VikingFile</a>'
        )
    return (
        "<html><head><title>How.to.Rob.a.Bank.2026.480p.WEB-DL — Vega Drive</title></head>"
        "<body><h1>How.to.Rob.a.Bank.2026.480p.WEB-DL.HIN-ENG.x264.ESub-VegaMoviez.TV.mkv</h1>"
        "<p>463.46 MB, Dec 08 2026, MKV, Passed Google Virus &amp; Threat Scan</p>"
        + anchors + "</body></html>"
    )


def buzz_page(direct: str | None = BUZZ_DIRECT) -> str:
    link = (f'<a href="{direct}">Download Now</a>' if direct else
            '<a href="/9hj46gt31o4r">Refresh</a>')
    return ("<html><head><title>movie.mkv — Buzzheavier</title></head><body>"
            + link + "</body></html>")


class FakeHttp:
    """The ``_http`` seam: canned (status, final_url, body) per method+URL."""

    def __init__(self, pages: dict):
        self.pages = pages
        self.calls: list = []

    def __call__(self, method, url, data=None, referer=None, timeout=12):
        self.calls.append((method, url, data, referer))
        return self.pages.get((method, url),
                              (404, url, ""))


class StubResolvers:
    """The ``_resolvers`` seam: canned gofile verdict, records every try."""

    def __init__(self, gofile=None):
        self.gofile = gofile
        self.tried: list = []

    def unwrap_gofile(self, url, verify=True):
        self.tried.append(url)
        return dict(self.gofile or {"status": "dead", "notes": ["stub"]})


def active_verdict(final_url: str) -> dict:
    return {"status": "active", "final_url": final_url,
            "content_type": "video/mp4", "size_bytes": 463460000,
            "http_status": 206, "is_temporary": 1, "notes": []}


def chain_http(gofile_status: str = "active",
               buzz_direct: str | None = BUZZ_DIRECT,
               s_status: int = 200) -> FakeHttp:
    """FakeHttp for the full chain: /s/ page, both mirrors, gofile page."""
    verdict = (active_verdict(DIRECT_MP4) if gofile_status == "active"
               else {"status": "dead", "notes": ["folder deleted"]})
    pages = {
        ("GET", S_URL): (s_status, S_PAGE if s_status == 200 else S_URL,
                         file_page() if s_status == 200 else ""),
        # An old banked stub URL (/d/<id>/skyd) re-resolves from the .me
        # host, so the .me file page is canned too.
        ("GET", S_PAGE): (s_status, S_PAGE if s_status == 200 else S_URL,
                          file_page() if s_status == 200 else ""),
        ("GET", GOFILE_MIRROR): (200, GOFILE_PAGE, ""),
        ("GET", BUZZ_MIRROR): (200, BZZHR_PAGE, buzz_page(buzz_direct)),
    }
    http = FakeHttp(pages)
    http.resolvers = StubResolvers(gofile=verdict)
    return http


class ExtractIdTests(unittest.TestCase):
    def test_s_url(self):
        self.assertEqual(fast_fetch._vegadrive_extract_id(S_URL), FILE_ID)

    def test_d_url(self):
        self.assertEqual(
            fast_fetch._vegadrive_extract_id(
                f"https://one.vegadrive.me/d/{OTHER_ID}/skyd"),
            OTHER_ID)

    def test_query_and_trailing_slash(self):
        self.assertEqual(
            fast_fetch._vegadrive_extract_id(S_URL + "/?x=1"), FILE_ID)

    def test_non_vegadrive_is_empty(self):
        self.assertEqual(fast_fetch._vegadrive_extract_id(
            "https://gofile.io/d/YMaPY2YY"), "")
        self.assertEqual(fast_fetch._vegadrive_extract_id(""), "")
        self.assertEqual(fast_fetch._vegadrive_extract_id(
            "https://one.vegadrive.me/"), "")


class MirrorLinksTests(unittest.TestCase):
    def test_anchors_parsed_skydrop_and_viking_ignored(self):
        gofile, buzz = fast_fetch._vegadrive_mirror_links(
            file_page(), FILE_ID, S_PAGE)
        self.assertEqual(gofile, GOFILE_MIRROR)
        self.assertEqual(buzz, BUZZ_MIRROR)

    def test_no_anchors_falls_back_to_construction(self):
        gofile, buzz = fast_fetch._vegadrive_mirror_links(
            file_page(mirrors=False), FILE_ID, S_PAGE)
        self.assertEqual(gofile, GOFILE_MIRROR)
        self.assertEqual(buzz, BUZZ_MIRROR)

    def test_anchor_for_another_id_is_ignored(self):
        page = file_page().replace(FILE_ID, OTHER_ID)
        gofile, buzz = fast_fetch._vegadrive_mirror_links(
            page, FILE_ID, S_PAGE)
        self.assertEqual(gofile, GOFILE_MIRROR)
        self.assertEqual(buzz, BUZZ_MIRROR)


class UnwrapTests(unittest.TestCase):
    def test_gofile_active_wins(self):
        http = chain_http()
        direct, rid, is_temp, verdict = fast_fetch.unwrap_vegadrive(
            S_URL, _http=http, _resolvers=http.resolvers)
        self.assertEqual(direct, DIRECT_MP4)
        self.assertEqual(rid, FILE_ID)
        self.assertEqual(is_temp, 1)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(http.resolvers.tried, [GOFILE_PAGE])

    def test_fanout_runs_both_legs_even_when_gofile_wins(self):
        http = chain_http()
        fast_fetch.unwrap_vegadrive(S_URL, _http=http,
                                    _resolvers=http.resolvers)
        fetched = [c[1] for c in http.calls]
        self.assertIn(GOFILE_MIRROR, fetched)
        self.assertIn(BUZZ_MIRROR, fetched)

    def test_mirror_gets_carry_the_file_page_as_referer(self):
        http = chain_http()
        fast_fetch.unwrap_vegadrive(S_URL, _http=http,
                                    _resolvers=http.resolvers)
        referers = {c[1]: c[3] for c in http.calls}
        self.assertEqual(referers[GOFILE_MIRROR], S_PAGE)
        self.assertEqual(referers[BUZZ_MIRROR], S_PAGE)

    def test_skydrop_and_vikingfile_are_never_fetched(self):
        http = chain_http()
        fast_fetch.unwrap_vegadrive(S_URL, _http=http,
                                    _resolvers=http.resolvers)
        fetched = [c[1] for c in http.calls]
        self.assertNotIn(SKYDROP_MIRROR, fetched)
        self.assertNotIn(VIKING_MIRROR, fetched)

    def test_gofile_dead_falls_through_to_buzzheavier(self):
        http = chain_http(gofile_status="dead")
        direct, rid, is_temp, verdict = fast_fetch.unwrap_vegadrive(
            S_URL, _http=http, _resolvers=http.resolvers)
        self.assertEqual(direct, BUZZ_DIRECT)
        self.assertEqual(rid, FILE_ID)
        self.assertEqual(is_temp, 1)
        self.assertIsNone(verdict)

    def test_all_mirrors_dead_is_bridge_fallback(self):
        http = chain_http(gofile_status="dead", buzz_direct=None)
        self.assertEqual(
            fast_fetch.unwrap_vegadrive(S_URL, _http=http,
                                        _resolvers=http.resolvers),
            (S_PAGE, FILE_ID, 0, None))

    def test_file_page_404_is_bridge_fallback_without_mirror_calls(self):
        http = chain_http(s_status=404)
        self.assertEqual(
            fast_fetch.unwrap_vegadrive(S_URL, _http=http,
                                        _resolvers=http.resolvers),
            (S_URL, FILE_ID, 0, None))
        self.assertEqual([c[1] for c in http.calls], [S_URL])

    def test_bridge_link_in_html_is_followed(self):
        bridge_page = (
            "<html><body><p>Please wait…</p>"
            f'<a href="{BRIDGE_URL}">Continue</a></body></html>')
        http = FakeHttp({
            ("GET", S_URL): (200, S_PAGE, file_page()),
            ("GET", GOFILE_MIRROR): (200, GOFILE_MIRROR, bridge_page),
            ("GET", BRIDGE_URL): (200, GOFILE_PAGE, ""),
            ("GET", BUZZ_MIRROR): (200, BZZHR_PAGE, buzz_page(None)),
        })
        resolvers = StubResolvers(gofile=active_verdict(DIRECT_MP4))
        direct, _rid, _temp, verdict = fast_fetch.unwrap_vegadrive(
            S_URL, _http=http, _resolvers=resolvers)
        self.assertEqual(direct, DIRECT_MP4)
        self.assertEqual(verdict["status"], "active")
        self.assertIn(BRIDGE_URL, [c[1] for c in http.calls])

    def test_no_resolvers_falls_through_to_buzzheavier(self):
        http = chain_http()
        with mock.patch.object(fast_fetch, "_embed_resolvers",
                               return_value=None):
            direct, _rid, is_temp, verdict = fast_fetch.unwrap_vegadrive(
                S_URL, _http=http)
        self.assertEqual(direct, BUZZ_DIRECT)
        self.assertEqual(is_temp, 1)
        self.assertIsNone(verdict)

    def test_non_vegadrive_url_never_fetches(self):
        http = FakeHttp({})
        resolvers = StubResolvers(gofile=active_verdict(DIRECT_MP4))
        self.assertEqual(
            fast_fetch.unwrap_vegadrive("https://gofile.io/d/YMaPY2YY",
                                        _http=http, _resolvers=resolvers),
            ("", "", 0, None))
        self.assertEqual(http.calls, [])
        self.assertEqual(resolvers.tried, [])

    def test_old_stub_skyd_url_re_resolves_by_id(self):
        http = chain_http()
        direct, rid, _temp, _v = fast_fetch.unwrap_vegadrive(
            f"https://one.vegadrive.me/d/{FILE_ID}/skyd",
            _http=http, _resolvers=http.resolvers)
        self.assertEqual(direct, DIRECT_MP4)
        self.assertEqual(rid, FILE_ID)


class ImporterCallerTests(unittest.TestCase):
    """The xprimehub nexdrive-bridge caller takes the reworked 4-tuple.

    A resolved file is playback_type "direct"; the bridge fallback is a
    page to re-resolve at press, so it is "url" — never "direct" for a
    URL that was never a file.
    """

    BRIDGE_POST_HTML = """
<!DOCTYPE html>
<html>
<head><title>Sample Title 2026 English Adult Short Film 720p Download - XprimeHub</title></head>
<body>
    <h1>Sample Title 2026 English Adult Short Film 720p Download</h1>
    <div class="entry-content">
        <p><a href="https://nexdrive.beer/genxfm_xp_bridge/">\u26a1 Download Now \u26a1</a></p>
    </div>
</body>
</html>
"""

    BRIDGE_NEW_HTML = """
<html><head><title>Sample Title (2026) English WEB-DL Movie 720p [920MB] - Nexdrive.Beer</title></head>
<body>
<div class="entry-inner">
<div class="fittextedtextn2">Please Bookmark Our Websites <span><a href="https://vglist.cv">VgList.cv</a></span></div>
<p style="text-align: center;"><a href="https://fastdl.beer/embed.php?download=XPNEW123" target="_blank"><button>\u26a1 G-Direct [Instant]</button></a>
<a href="https://vcloud.my/afuumbg-55-wknh" target="_blank"><button>\u26a1 V-Cloud [Resumable]</button></a>
<a href="https://one.vegadrive.app/s/UrXEFfYUMRSY" target="_blank"><button>\u26a1 V-Drive [Multi]</button></a>
<a href="https://filebee.live/file/6b1707ca687b1ded0272945b" target="_blank"><button>\u26a1 Filepress [G-Drive]</button></a></p>
</div>
</body></html>
"""

    FASTDL_EMBED_HTML = """
<html><head><title>redirecting ...</title></head><body>
<script>
var reurl = "https://fastdl.beer/dl.php?link=https://video-downloads.googleusercontent.com/ADGPM2testTOKEN123";
</script>
</body></html>
"""

    def _extract(self, unwrap_result):
        class FakeClient:
            def get_text(self, url, referer=None, timeout=15):
                return 200, url, ImporterCallerTests.BRIDGE_NEW_HTML

        def fake_http_get(url, timeout=10, max_retries=1, clearance=None):
            if "fastdl.beer" in url:
                return 200, url, self.FASTDL_EMBED_HTML
            return 0, url, ""

        with mock.patch.object(fast_fetch, "http_get",
                               side_effect=fake_http_get):
            with mock.patch.object(fast_fetch, "unwrap_vegadrive",
                                   return_value=unwrap_result):
                return import_xprimehub.extract_post_data_xprimehub(
                    "https://xprimehub.pics/sample-title-2026-english-adult-short-film-720p-download/",
                    self.BRIDGE_POST_HTML,
                    client=FakeClient(), resolve_bridges=True)

    def _vegadrive_row(self, data):
        rows = [s for s in data["releases"][0]["sources"]
                if s["service"] == "vegadrive"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_resolved_file_is_direct(self):
        data = self._extract((DIRECT_MP4, "UrXEFfYUMRSY", 1,
                              active_verdict(DIRECT_MP4)))
        row = self._vegadrive_row(data)
        self.assertEqual(row["final_url"], DIRECT_MP4)
        self.assertEqual(row["playback_type"], "direct")

    def test_bridge_fallback_is_url_not_direct(self):
        data = self._extract((S_PAGE, "UrXEFfYUMRSY", 0, None))
        row = self._vegadrive_row(data)
        self.assertEqual(row["final_url"], S_PAGE)
        self.assertEqual(row["playback_type"], "url")

    def test_empty_answer_records_nothing(self):
        data = self._extract(("", "", 0, None))
        services = [s["service"] for s in data["releases"][0]["sources"]]
        self.assertNotIn("vegadrive", services)


class PressTimeTests(unittest.TestCase):
    """The resolve_live_source vegadrive branch takes the reworked 4-tuple.

    A gofile verdict is the gate evidence (the bare gofile link 302s
    without its guest Authorization header); a bridge fallback serves
    nothing and records the failure.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_path_patch = mock.patch.object(fast_fetch, "DB_PATH",
                                               self.db_path)
        self.db_path_patch.start()
        self.cinemeta_patch = mock.patch.object(
            fast_fetch, "fetch_cinemeta_metadata", return_value=None)
        self.cinemeta_patch.start()
        self.stage2_probe_patch = mock.patch.object(
            fast_fetch, "_stage2_probe",
            return_value={"ok": True, "kind": "file", "mime": "video/mp4",
                          "size": None, "resumable": True, "renditions": [],
                          "failure": None})
        self.stage2_probe_patch.start()
        self.stage1_backend_patch = mock.patch.object(
            current_hosts, "classify_backend", return_value="unknown")
        self.stage1_backend_patch.start()
        # The success path measures the fresh URL's TTL over the network;
        # stub it like test_database does — no test knocks on a third party.
        self.ttl_patch = mock.patch.object(
            fast_fetch, "probe_url_ttl",
            return_value=(None, {"observed": False, "reason": "no_directive"}))
        self.ttl_patch.start()
        fast_fetch.init_db()

    def tearDown(self):
        self.ttl_patch.stop()
        self.stage1_backend_patch.stop()
        self.stage2_probe_patch.stop()
        self.cinemeta_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def _stage_vegadrive_source(self):
        media = {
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
                "release_title": "Example Film 1080p",
                "quality": "1080p",
                "codec": "x264",
                "size": "1GB",
                "languages": "English",
                "season": None,
                "episode": None,
                "intermediate_url": "https://site-a.example/release",
                "sources": [{
                    "source_name": "V-Drive [10Gbps]",
                    "service": "vegadrive",
                    "resource_id": FILE_ID,
                    "source_url": S_URL,
                    "final_url": S_PAGE,
                    "is_temporary": 0,
                }],
            }],
        }
        fast_fetch.save_scraped_data(media)
        with fast_fetch.get_db() as conn:
            return conn.execute(
                "SELECT id FROM download_sources LIMIT 1").fetchone()["id"]

    def test_press_serves_the_verdict_proved_file(self):
        source_id = self._stage_vegadrive_source()
        with mock.patch.object(
                fast_fetch, "unwrap_vegadrive",
                return_value=(DIRECT_MP4, FILE_ID, 1,
                              active_verdict(DIRECT_MP4))):
            res = fast_fetch.resolve_live_source(source_id)
        self.assertTrue(res["success"], res)
        self.assertEqual(res["url"], DIRECT_MP4)

    def test_press_with_bridge_fallback_serves_nothing(self):
        source_id = self._stage_vegadrive_source()
        with mock.patch.object(
                fast_fetch, "unwrap_vegadrive",
                return_value=(S_PAGE, FILE_ID, 0, None)):
            res = fast_fetch.resolve_live_source(source_id)
        self.assertFalse(res["success"], res)


if __name__ == "__main__":
    unittest.main(verbosity=2)
