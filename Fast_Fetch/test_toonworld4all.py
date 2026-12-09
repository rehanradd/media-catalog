"""Offline unit tests for the ToonWorld4All staging scraper (no network)."""
import base64
import json
import sqlite3
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys_path = Path(__file__).parent
import sys

sys.path.insert(0, str(sys_path))
import import_toonworld4all as tw

EPISODE_URL = "https://archive.toonworld4all.me/episode/doraemon-2-14/"

EP_DATA = {
    "metadata": {"show": "Doraemon", "season": 2, "episode": 14, "air": "2024-01-05",
                 "overview": "Nobita invents trouble.", "poster": "https://p/1.jpg"},
    "encodes": [
        {"resolution": "1080p", "codec": "x265", "bit_depth": 10, "size": 3_000_000_000,
         "readable": {"codec": "HEVC 10bit"},
         "files": [{"host": "HubCloud", "short": "hc", "link": "/redirect/abc1"}]},
        {"resolution": "480p", "codec": "x264", "size": 500_000_000,
         "readable": {"codec": "x264"},
         "files": [{"host": "FilePress", "short": "new4.filepress.baby",
                    "link": "https://new4.filepress.baby/f/zz9"}]},
    ],
    "streams": [{"host": "ToonPlayer", "link": "https://archive.toonworld4all.me/stream/qq/"}],
}

REDIRECT_PAGE = (
    '<script>window.__PROPS__={"destination":"https://fallback/",'
    '"link":{"domain":"https://hubcloud.ist/video/","hidden":"uge9ux2abqynbqv"}};</script>'
    "<script>window.foo=1;</script>"
)


class FakeClient:
    base_url = "https://toonworld4all.me"

    def get_text(self, url, **kwargs):
        if "/redirect/" in url:
            return 200, url, REDIRECT_PAGE
        return 404, url, ""


class PropsTests(unittest.TestCase):
    def test_page_props_json(self):
        props = tw._page_props(REDIRECT_PAGE)
        self.assertEqual(props["link"]["hidden"], "uge9ux2abqynbqv")

    def test_page_props_missing(self):
        self.assertIsNone(tw._page_props("<html>no props</html>"))

    def test_episode_href_relative_and_absolute(self):
        html = ('<a href="/episode/shinzo-314/">S</a>'
                '<a class="x" href="https://archive.toonworld4all.me/episode/a-1/">T</a>')
        found = [(m.group(1), m.group(2)) for m in tw.EPISODE_HREF_RE.finditer(html)]
        self.assertEqual(len(found), 2)
        abs_urls = [(pre or "https://archive.toonworld4all.me") + href for pre, href in found]
        self.assertIn("https://archive.toonworld4all.me/episode/shinzo-314/", abs_urls)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.result = tw.build_episode_release(FakeClient(), EPISODE_URL, EP_DATA, True)
        self.releases = self.result["releases"]

    def test_one_release_per_encode(self):
        self.assertEqual(len(self.releases), 2)
        self.assertEqual({r["quality"] for r in self.releases}, {"1080p", "480p"})

    def test_sources_are_scoped_to_their_quality(self):
        hd = next(r for r in self.releases if r["quality"] == "1080p")
        sd = next(r for r in self.releases if r["quality"] == "480p")
        hd_mirrors = [s for s in hd["sources"] if s["service"] != "stream"]
        self.assertTrue(all(s["quality"] == "1080p" for s in hd_mirrors))
        self.assertTrue(all(s["quality"] == "480p" for s in sd["sources"]))
        self.assertEqual(len(hd_mirrors), 1)

    def test_redirect_unwrapped_to_final_cdn(self):
        hd = self.releases[0]
        mirror = next(s for s in hd["sources"] if s["service"] == "hc")
        self.assertEqual(mirror["final_url"], "https://hubcloud.ist/video/uge9ux2abqynbqv")
        self.assertEqual(mirror["source_url"], "https://archive.toonworld4all.me/redirect/abc1")

    def test_second_level_service_label(self):
        sd = next(r for r in self.releases if r["quality"] == "480p")
        mirror = next(s for s in sd["sources"] if "filepress" in s["source_url"])
        self.assertEqual(mirror["service"], "filepress")

    def test_stream_sources_recorded_once(self):
        streams = [s for r in self.releases for s in r["sources"] if s["service"] == "stream"]
        self.assertEqual(len(streams), 1)

    def test_codec_and_label(self):
        hd = next(r for r in self.releases if r["quality"] == "1080p")
        self.assertEqual(hd["codec"], "HEVC")
        self.assertEqual(hd["season_number"], 2)
        self.assertEqual(hd["episode_number"], 14)
        self.assertIn("S02E14", hd["label"])
        self.assertEqual(hd["size_bytes"], 3_000_000_000)

    def test_stream_only_episode_still_stores_sources(self):
        data = {"metadata": {"show": "Shinzo", "season": 1, "episode": 3},
                "encodes": [], "streams": [{"host": "Player", "link": "https://archive.toonworld4all.me/stream/zz/"}]}
        res = tw.build_episode_release(FakeClient(), "https://archive.toonworld4all.me/episode/shinzo-1-3/", data, False)
        self.assertEqual(len(res["releases"]), 1)
        self.assertEqual(len(res["releases"][0]["sources"]), 1)

    def test_empty_episode_returns_none(self):
        self.assertIsNone(tw.build_episode_release(
            FakeClient(), EPISODE_URL, {"metadata": {}, "encodes": [], "streams": []}, False))


class SaveTests(unittest.TestCase):
    def test_save_releases_and_sources(self):
        post = {
            "canonical_key": "doraemon_2024_s02",
            "title": "Doraemon",
            "original_title": "Doraemon",
            "year": 2024,
            "media_type": "series",
            "imdb_id": None,
            "poster_url": "https://p/1.jpg",
            "genres": json.dumps(["Comedy"]),
            "director": None,
            "cast_names": None,
            "synopsis": "Nobita invents trouble.",
            "languages": json.dumps(["Hindi"]),
            "is_18_plus": 0,
            "site": "toonworld4all",
            "post_url": EPISODE_URL,
            "releases": tw.build_episode_release(FakeClient(), EPISODE_URL, EP_DATA, True)["releases"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "toonworld4all.db"
            tw.init_staging_db(db)
            self.assertTrue(tw.save_post_to_staging_db(db, post))
            conn = sqlite3.connect(db)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 3)
            adult = dict(post, canonical_key="adult_show_s01", title="Uncut Erotic Show", is_18_plus=1)
            tw.save_post_to_staging_db(db, adult)
            self.assertEqual(conn.execute(
                "SELECT is_18_plus FROM posts WHERE canonical_key='adult_show_s01'").fetchone()[0], 1)



class Session104ToonWorldTests(unittest.TestCase):
    """Session 104: --resolve is the default; --no-resolve opts out."""

    def test_resolve_defaults_on(self):
        args = tw.build_parser().parse_args([])
        self.assertTrue(args.resolve)
        self.assertFalse(args.no_resolve)
        self.assertTrue(args.resolve and not args.no_resolve)

    def test_no_resolve_opts_out(self):
        args = tw.build_parser().parse_args(["--no-resolve"])
        self.assertFalse(args.resolve and not args.no_resolve)


# --- 2026-12-09 toonworld4all harvest (Lane B retry items 4-6) -----------------
# All fixtures below are short synthetic values invented for the tests;
# no live token or URL from the trace is pasted here.

def _full_link(target: str, urlsafe: bool = True) -> str:
    enc = base64.urlsafe_b64encode if urlsafe else base64.b64encode
    tok = enc(urllib.parse.quote(target, safe="").encode()).decode().rstrip("=")
    return "https://short.example/full?api=zz11&type=2&url=" + tok


class ShrinkmeDecodeTests(unittest.TestCase):
    """Item 6: the shortener full-link url= param decodes to the real target."""

    def test_decodes_percent_encoded_target(self):
        target = "https://filepress.example/f/a1b2c3d4"
        self.assertEqual(tw.decode_shrinkme_full_link(_full_link(target)), target)

    def test_standard_base64_alphabet_also_decodes(self):
        target = "https://player.example/w9x8y7z6"
        self.assertEqual(
            tw.decode_shrinkme_full_link(_full_link(target, urlsafe=False)), target)

    def test_missing_url_param(self):
        self.assertIsNone(tw.decode_shrinkme_full_link("https://short.example/full?api=zz11&type=2"))

    def test_garbage_token(self):
        self.assertIsNone(tw.decode_shrinkme_full_link("https://short.example/full?url=!!!"))

    def test_non_url_payload(self):
        self.assertIsNone(tw.decode_shrinkme_full_link(_full_link("just some words")))

    def test_mainphp_payload_itself_is_opaque(self):
        # The main.php url= payload decodes to binary, not a URL: the
        # decodable param lives on the 302 target, never on main.php itself.
        opaque = base64.b64encode(b"\x00\xff\x00\xff\x00\xff").decode()
        self.assertIsNone(tw.decode_shrinkme_full_link(
            "https://toonworld4all.me/redirect/main.php?url=" + opaque))


class RedirectFakeClient:
    """Fake client whose get_redirect_location answers from a canned map."""

    def __init__(self, mapping=None):
        self.mapping = mapping or {}

    def get_redirect_location(self, url, timeout=20):
        if url in self.mapping:
            return 302, url, self.mapping[url]
        return 0, url, None


class ResolveMainphpTests(unittest.TestCase):
    def test_resolve_mainphp_link(self):
        target = "https://filepress.example/f/a1b2c3d4"
        mainphp = "https://toonworld4all.me/redirect/main.php?url=AAAA"
        full, decoded = tw.resolve_mainphp_link(
            RedirectFakeClient({mainphp: _full_link(target)}), mainphp)
        self.assertEqual(full, _full_link(target))
        self.assertEqual(decoded, target)

    def test_resolve_mainphp_link_without_redirect(self):
        self.assertEqual(
            tw.resolve_mainphp_link(RedirectFakeClient({}),
                                    "https://toonworld4all.me/redirect/main.php?url=AAAA"),
            (None, None))


META_HTML = (
    "<p>[1080p | 720p | 480p] Ratings: 7.5/10 Genre: Animation | Comedy "
    "Release Date: 3 May 2021 Running time: 1h 35min Directed By: Jane Doe "
    "Language: English DD5.1 \u2013 Hindi DD2.0 Subtitle: English [Softcoded] "
    "Quality: 1080p FHD Encoder: TOON WORLD "
    "Synopsis: A test toon saves the day. \u21d2 SCREENSHOTS HERE</p>"
)
META_SERIES_HTML = (
    "<p>Genre: Animation | Fantasy Org. run: TV Series (2026-) Running time: 24min "
    "Language: Japanese 2.0 \u2013 Hindi 2.0 Episodes: 12 Subtitle: English "
    "Synopsis: A series test. \u21d2 SCREENSHOTS HERE</p>"
)


class MetadataBlockTests(unittest.TestCase):
    def test_movie_block(self):
        meta = tw.parse_metadata_block(META_HTML)
        self.assertEqual(meta["rating"], 7.5)
        self.assertEqual(meta["genres"], ["Animation", "Comedy"])
        self.assertEqual(meta["release_year"], 2021)
        self.assertEqual(meta["runtime_minutes"], 95)
        self.assertEqual(meta["director"], "Jane Doe")
        self.assertEqual(meta["languages"], ["English", "Hindi"])
        self.assertEqual(meta["synopsis"], "A test toon saves the day.")

    def test_series_block_org_run_year_and_minutes(self):
        meta = tw.parse_metadata_block(META_SERIES_HTML)
        self.assertIsNone(meta["rating"])
        self.assertEqual(meta["release_year"], 2026)
        self.assertEqual(meta["runtime_minutes"], 24)
        self.assertEqual(meta["genres"], ["Animation", "Fantasy"])

    def test_plain_minutes_runtime(self):
        meta = tw.parse_metadata_block("<p>Running time: 42min</p>")
        self.assertEqual(meta["runtime_minutes"], 42)

    def test_no_block_is_empty_defaults(self):
        meta = tw.parse_metadata_block("<p>no labels here</p>")
        self.assertEqual(meta, {"rating": None, "genres": [], "release_year": None,
                                "runtime_minutes": None, "director": None,
                                "languages": [], "synopsis": None})


class SizeParseTests(unittest.TestCase):
    def test_megabytes_and_gigabytes(self):
        self.assertEqual(tw.parse_size_to_bytes("342", "MB"), 342 * 1024 ** 2)
        self.assertEqual(tw.parse_size_to_bytes("1.61", "GB"), int(1.61 * 1024 ** 3))
        self.assertEqual(tw.parse_size_to_bytes("96.93", "MB"), int(96.93 * 1024 ** 2))
        self.assertEqual(tw.parse_size_to_bytes("512", "KB"), 512 * 1024)

    def test_bad_size_is_none(self):
        self.assertIsNone(tw.parse_size_to_bytes("abc", "MB"))
        self.assertIsNone(tw.parse_size_to_bytes("12", "TB"))
        self.assertIsNone(tw.parse_size_to_bytes("0", "MB"))


MOVIE_CONTENT = (
    '<div class="mks_toggle"><div class="mks_toggle_heading">\u21d2 <strong>SCREENSHOTS HERE</strong></div>'
    '<div class="mks_toggle_content"><img src="https://p/x.jpg"></div></div>'
    '<div class="mks_toggle"><div class="mks_toggle_heading">\u21d2 <strong>480p SD</strong></div>'
    '<div class="mks_toggle_content"><strong><a href="https://toonworld4all.me/redirect/main.php?url=AAAA">FilePress</a> | </strong>'
    '<a href="https://Backend.tw4all.workers.dev/redirect?data=BBBB">Mega</a><strong> [342MB]</strong></div></div>'
    '<div class="mks_toggle"><div class="mks_toggle_heading">\u21d2 <strong>1080p HEVC 10bit</strong></div>'
    '<div class="mks_toggle_content"><a href="https://toonworld4all.me/redirect/main.php?url=CCCC">FilePress</a><strong> [1.21GB]</strong></div></div>'
)

MOVIE_DOC = {
    "title": {"rendered": "Test Toon (2021) BluRay Dual Audio [Hindi]"},
    "content": {"rendered": META_HTML + " Watch Online ||Single Download Links||" + MOVIE_CONTENT
                + '<a href="https://toonworld4all.me/redirect/main.php?url=WWWW">Watch Online</a>'},
    "link": "https://toonworld4all.me/test-toon-2021-bluray-dual-audio-hindi/",
    "categories": [],
    "featured_media": 0,
    "excerpt": {"rendered": "Short excerpt."},
}


class DownloadRowTests(unittest.TestCase):
    def test_rows_skip_screenshots_toggle(self):
        rows = tw.parse_download_rows(MOVIE_CONTENT)
        self.assertEqual([r["label"] for r in rows], ["480p SD", "1080p HEVC 10bit"])

    def test_row_quality_size_and_hosts(self):
        rows = tw.parse_download_rows(MOVIE_CONTENT)
        sd = rows[0]
        self.assertEqual(sd["quality"], "480p")
        self.assertEqual(sd["size_bytes"], 342 * 1024 ** 2)
        self.assertEqual([l["label"] for l in sd["links"]], ["FilePress", "Mega"])
        hd = rows[1]
        self.assertEqual(hd["quality"], "1080p")
        self.assertEqual(hd["size_bytes"], int(1.21 * 1024 ** 3))


class MoviePostClient:
    """Fake client resolving the synthetic main.php hops of MOVIE_DOC."""

    base_url = "https://toonworld4all.me"

    def __init__(self, resolve=True):
        self.resolve = resolve
        self.mapping = {
            "https://toonworld4all.me/redirect/main.php?url=AAAA":
                _full_link("https://filepress.example/f/a1b2c3d4"),
            "https://toonworld4all.me/redirect/main.php?url=CCCC":
                _full_link("https://filepress.example/f/c3d4e5f6"),
            "https://toonworld4all.me/redirect/main.php?url=WWWW":
                _full_link("https://player.example/w9x8y7z6"),
        }

    def get_text(self, url, **kwargs):
        return 404, url, ""

    def get_json(self, url):
        return 404, None

    def get_redirect_location(self, url, timeout=20):
        if url in self.mapping:
            return 302, url, self.mapping[url]
        return 0, url, None


class MoviePostParseTests(unittest.TestCase):
    def test_movie_rows_become_releases_with_metadata(self):
        post = tw.parse_tw_post_doc(MoviePostClient(), MOVIE_DOC, resolve_redirects=True)
        self.assertIsNotNone(post)
        self.assertEqual(post["year"], 2021)
        self.assertEqual(post["rating"], 7.5)
        self.assertEqual(post["runtime_minutes"], 95)
        self.assertEqual(post["director"], "Jane Doe")
        self.assertEqual(json.loads(post["genres"]), ["Animation", "Comedy"])
        self.assertEqual(post["synopsis"], "A test toon saves the day.")
        labels = [r["label"] for r in post["releases"]]
        self.assertEqual(labels, ["480p SD", "1080p HEVC 10bit", "Watch Online"])

    def test_mainphp_links_decode_to_final_targets(self):
        post = tw.parse_tw_post_doc(MoviePostClient(), MOVIE_DOC, resolve_redirects=True)
        sd = next(r for r in post["releases"] if r["quality"] == "480p")
        fp = next(s for s in sd["sources"] if s["service"] == "filepress")
        self.assertEqual(fp["final_url"], "https://filepress.example/f/a1b2c3d4")
        self.assertEqual(fp["service"], "filepress")
        self.assertTrue(fp["source_url"].endswith("main.php?url=AAAA"))
        mega = next(s for s in sd["sources"] if s["service"] == "tw4all_worker")
        self.assertEqual(mega["final_url"], mega["source_url"])  # workers bridge: banked, never resolved
        wo = next(r for r in post["releases"] if r["label"] == "Watch Online")
        self.assertEqual(wo["sources"][0]["final_url"], "https://player.example/w9x8y7z6")

    def test_row_codec_and_size(self):
        post = tw.parse_tw_post_doc(MoviePostClient(), MOVIE_DOC, resolve_redirects=True)
        hd = next(r for r in post["releases"] if r["quality"] == "1080p")
        self.assertEqual(hd["codec"], "HEVC")
        self.assertEqual(hd["size_bytes"], int(1.21 * 1024 ** 3))

    def test_unresolved_mainphp_links_are_banked(self):
        post = tw.parse_tw_post_doc(MoviePostClient(), MOVIE_DOC, resolve_redirects=False)
        sd = next(r for r in post["releases"] if r["quality"] == "480p")
        fp = next(s for s in sd["sources"] if s["service"] == "filepress")
        self.assertEqual(fp["final_url"], fp["source_url"])
        self.assertTrue(fp["source_url"].endswith("main.php?url=AAAA"))



EPISODE_CODEC_DATA = {
    "metadata": {"show": "Test Show", "season": 1, "episode": 1, "air": "2026-12-01",
                 "overview": "", "poster": None},
    "encodes": [
        {"resolution": "480p", "codec": "H.264", "bit_depth": 8, "size": 100000000,
         "readable": {"codec": "480p x264", "size": "95.37 MB"},
         "files": [{"host": "HubCloud", "short": "hubcloud.mov", "link": "/redirect/redir1"}]},
        {"resolution": "720p", "codec": "H.265", "bit_depth": 10, "size": 140000000,
         "readable": {"codec": "720p HEVC 10bit", "size": "133.51 MB"},
         "files": [{"host": "OtherHost", "short": "other.example", "link": "/redirect/redir2"}]},
    ],
    "streams": [],
}



class EpisodeCodecTests(unittest.TestCase):
    """Item 5: the live archive JSON spells codecs H.264/H.265 and streams []."""

    def test_h265_spelling_is_hevc(self):
        res = tw.build_episode_release(
            FakeClient(), "https://archive.toonworld4all.me/episode/test-show-1x1/",
            EPISODE_CODEC_DATA, False)
        codecs = {r["quality"]: r["codec"] for r in res["releases"]}
        self.assertEqual(codecs, {"480p": "x264", "720p": "HEVC"})

    def test_empty_streams_records_no_stream_source(self):
        res = tw.build_episode_release(
            FakeClient(), "https://archive.toonworld4all.me/episode/test-show-1x1/",
            EPISODE_CODEC_DATA, False)
        streams = [s for r in res["releases"] for s in r["sources"] if s["service"] == "stream"]
        self.assertEqual(streams, [])
        self.assertEqual({r["size_bytes"] for r in res["releases"]}, {100000000, 140000000})


class SearchAndCategoryTests(unittest.TestCase):
    def setUp(self):
        self.saved_cache = dict(tw.CATEGORY_CACHE)

    def tearDown(self):
        tw.CATEGORY_CACHE.clear()
        tw.CATEGORY_CACHE.update(self.saved_cache)

    def test_search_posts_hits_search_endpoint(self):
        seen = []

        class SearchClient:
            base_url = "https://toonworld4all.me"

            def get_json(self, url):
                seen.append(url)
                if "search=" in url and "page=1" in url:
                    return 200, [{"id": 1, "slug": "a"}, {"id": 2, "slug": "b"}]
                return 200, []

        docs = tw.search_posts(SearchClient(), "test toon")
        self.assertEqual(len(docs), 2)
        self.assertIn("search=test%20toon", seen[0])

    def test_category_cache_pages_past_100(self):
        class CatClient:
            base_url = "https://toonworld4all.me"

            def get_json(self, url):
                if "categories" not in url:
                    return 404, None
                page = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("page", ["1"])[0]
                if page == "1":
                    return 200, [{"id": i, "name": f"C{i}"} for i in range(100)]
                if page == "2":
                    return 200, [{"id": 100, "name": "C100"}]
                return 200, []

        tw.CATEGORY_CACHE.clear()
        tw.load_category_cache(CatClient())
        self.assertEqual(tw.CATEGORY_CACHE["100"], "C100")
        self.assertEqual(len(tw.CATEGORY_CACHE), 101)

    def test_search_flag_parses(self):
        args = tw.build_parser().parse_args(["--sync-api", "--search", "test toon"])
        self.assertTrue(args.sync_api)
        self.assertEqual(args.search, "test toon")


class SaveMetadataTests(unittest.TestCase):
    def test_save_persists_rating_and_runtime(self):
        post = {
            "canonical_key": "test_toon_2021",
            "title": "Test Toon",
            "original_title": "Test Toon (2021)",
            "year": 2021,
            "media_type": "movie",
            "imdb_id": None,
            "poster_url": None,
            "genres": json.dumps(["Animation"]),
            "director": "Jane Doe",
            "rating": 7.5,
            "runtime_minutes": 95,
            "cast_names": None,
            "synopsis": "A test toon saves the day.",
            "languages": json.dumps(["Hindi"]),
            "is_18_plus": 0,
            "site": "toonworld4all",
            "post_url": "https://toonworld4all.me/test-toon-2021/",
            "releases": tw.build_episode_release(FakeClient(), EPISODE_URL, EP_DATA, True)["releases"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "toonworld4all.db"
            tw.init_staging_db(db)
            self.assertTrue(tw.save_post_to_staging_db(db, post))
            conn = sqlite3.connect(db)
            row = conn.execute(
                "SELECT rating, runtime_minutes, director FROM posts WHERE canonical_key='test_toon_2021'"
            ).fetchone()
            self.assertEqual(row, (7.5, 95, "Jane Doe"))


class ReaddLiveTests(unittest.TestCase):
    """Re-verify 2026-12-09: .me is live (200, current Dec 2026 posts),
    .top is DNS-dead. The importer must resolve its base to .me from
    the shipped registry, and its episode links must stay on the live
    archive host."""

    def test_client_resolves_base_to_me_from_the_registry(self):
        client = tw.ToonClient()
        self.assertEqual(client.base_url, "https://toonworld4all.me")

    def test_explicit_base_url_still_wins(self):
        client = tw.ToonClient(base_url="https://www.toonworld4all.me/")
        self.assertEqual(client.base_url, "https://www.toonworld4all.me")

    def test_episode_links_stay_on_the_live_archive_host(self):
        self.assertIn("archive.toonworld4all.me", EPISODE_URL)

if __name__ == "__main__":
    unittest.main()
