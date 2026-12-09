#!/usr/bin/env python3
"""
Fast_Fetch/test_host_classifier.py — offline tests for host_classifier.py.

Every expected value is traceable to a statement in
docs-backup/radd-stream-host-knowledge/ (host-power-weakness.md, vidrift.md,
modiplay.md, iqsmart.md) or to the measured PixelDrain `hotlink_detected`
failure of 2026-11-04. No network, stdlib only.
"""

from __future__ import annotations

import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import host_classifier as hc

# resolved_cache is qoder12's uncommitted Phase-1 work in this lane. The
# cross-check below only runs where the module exists; the rest of the suite
# must not depend on it.
try:
    import resolved_cache as _rc
except ImportError:  # pragma: no cover - absent on master
    _rc = None
    _RC_REASON = "resolved_cache.py not present in this tree"
else:
    _RC_REASON = ""

HAS_RC = _rc is not None


def setUpModule():
    """Branch 2: ``record_resolved_cache`` now probes the URL at bank
    time. This suite banks fixture URLs offline, so the probe is faked
    as passing wherever resolved_cache exists — the refusal itself is
    proven by ``test_resolved_cache.TestBankRefusesNonMedia``."""
    global _probe_patcher
    _probe_patcher = None
    if _rc is not None:
        _probe_patcher = mock.patch.object(
            _rc, "_media_probe", return_value=(True, None))
        _probe_patcher.start()


def tearDownModule():
    if _probe_patcher is not None:
        _probe_patcher.stop()

try:
    import site_scout as _ss
except ImportError:  # pragma: no cover
    _ss = None
    _SS_REASON = "site_scout.py not importable"
else:
    _SS_REASON = ""

HAS_SS = _ss is not None

# The route-level download-gate test boots the real HTTP handler, so it needs
# the whole viewer stack importable. Guard it the same way resolved_cache is
# guarded: the rest of the suite must not depend on it.
try:
    import viewer as _viewer
    import fast_fetch as _ff
    import redact as _redact
except Exception as _viewer_exc:  # noqa: BLE001 - import fault = skip, not error
    _viewer = _ff = _redact = None
    HAS_VIEWER = False
    _VIEWER_REASON = f"viewer stack not importable: {_viewer_exc}"
else:
    HAS_VIEWER = True
    _VIEWER_REASON = ""


class TestCategoryA(unittest.TestCase):
    """Category A — direct file hosts."""

    def test_pixeldrain_page(self):
        c = hc.classify("https://pixeldrain.com/u/AbC_123-x")
        self.assertEqual(c.category, hc.CATEGORY_DIRECT_FILE)
        self.assertEqual(c.letter, "A")
        self.assertEqual(c.backend, "pixeldrain")
        self.assertEqual(c.source, "host")

    def test_pixeldrain_api_link_still_direct(self):
        c = hc.classify("https://pixeldrain.com/api/file/AbC123")
        self.assertEqual(c.category, hc.CATEGORY_DIRECT_FILE)

    def test_gdrive_family(self):
        for url in (
            "https://drive.google.com/file/d/1AbC/view",
            "https://drive.usercontent.google.com/download?id=1AbC",
            "https://video-downloads.googleusercontent.com/abc",
            "https://firebasestorage.googleapis.com/v0/b/x/o/y",
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_DIRECT_FILE)
                self.assertEqual(c.backend, "gdrive")

    def test_r2_hosts(self):
        for url in (
            "https://pub-abc.r2.dev/movie.mp4",
            "https://bucket.r2.cloudflarestorage.com/key?X-Amz-Signature=x",
        ):
            with self.subTest(url=url):
                self.assertEqual(hc.classify(url).letter, "A")

    def test_fastdl_beer_is_direct_but_other_fastdl_is_not_claimed(self):
        self.assertEqual(
            hc.classify("https://fastdl.beer/file/abc/movie.mkv").letter, "A")
        # fastdlserver.site was measured dead-404; the family is SPLIT, so an
        # unrecognised fastdl domain must not be auto-blessed as direct.
        c = hc.classify("https://fastdlserver.site/f/abc")
        self.assertNotEqual(c.category, hc.CATEGORY_DIRECT_FILE)

    def test_superduperload_is_bbupload_direct_file(self):
        # The file host the bbupload getdownload ajax mints (measured
        # 2026-11-21): a direct file under the bbupload backend.
        c = hc.classify("https://superduperload.site/get/9f8e7d6c5b4a")
        self.assertEqual(c.category, hc.CATEGORY_DIRECT_FILE)
        self.assertEqual(c.letter, "A")
        self.assertEqual(c.backend, "bbupload")
        self.assertEqual(c.source, "host")

    def test_gofile_and_classic_hosts(self):
        for url, backend in (
            ("https://gofile.io/d/abc", "gofile"),
            ("https://1fichier.com/?abc", "1fichier"),
            ("https://mega.nz/file/abc", "mega"),
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_DIRECT_FILE)
                self.assertEqual(c.backend, backend)


class TestCategoryB(unittest.TestCase):
    """Category B — HLS stream embeds."""

    def test_vidrift_movie_and_series_embeds(self):
        for url in (
            "https://embed.vidrift.net/embed/movie/533444",
            "https://embed.vidrift.net/embed/tv/91996/1/2",
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
                self.assertEqual(c.letter, "B")
                self.assertEqual(c.backend, "vidrift")

    def test_vidrift_master_playlist(self):
        c = hc.classify("https://embed.vidrift.net/api/orion/master.m3u8")
        self.assertEqual(c.backend, "vidrift")

    def test_streamhg_family(self):
        for url in (
            "https://hanerix.com/e/abc123",
            "https://vibuxer.com/e/abc123",
            "https://player.streamhg.cc/x",
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
                self.assertEqual(c.backend, "streamhg")

    def test_iqsmart_is_streamhg_backend(self):
        # iqsmart's proven chain terminates at hanerix/StreamHG.
        c = hc.classify("https://streams.iqsmartgames.com/embed/movie/123")
        self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
        self.assertEqual(c.backend, "streamhg")

    def test_modiplay_front_end(self):
        c = hc.classify(
            "https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=533444")
        self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
        self.assertEqual(c.backend, "modiplay")

    def test_vidly_and_filmu(self):
        self.assertEqual(hc.classify("https://vidly.life/embed.ashx?x").backend,
                         "vidly")
        self.assertEqual(hc.classify("https://filmu.xyz/watch/abc").backend,
                         "vidly")

    def test_embed_player_families(self):
        for url, backend in (
            ("https://streamtape.com/v/abc", "streamtape"),
            ("https://mixdrop.co/e/abc", "mixdrop"),
            ("https://dood.lat/f/abc", "dood"),
            ("https://vidmoly.to/embed-abc.html", "vidmoly"),
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
                self.assertEqual(c.backend, backend)

    def test_5movierulz_stream_hosts(self):
        # Trace §1.2.32 / lane-J (2026-12-09): the stream-button hrefs sit
        # in the post DOM (no click). Each host classifies Category B
        # under the backend the 5movierulz importer stamps, so a classified
        # row and an imported row agree on the dedup key.
        # minochinos is EarnVids, not Filelions: both its /f/ and /embed/
        # URLs 301 to callistanise.com (parent-verified live 2026-12-09).
        for url, backend in (
            ("https://ww7.vcdnlare.com/v/ADexglUCIwnKREi?sid=9481&t=hls",
             "streamlare"),
            ("https://www.uperbox.cx/wGYT2hIz", "uperbox"),
            ("https://www.easysyncr.me/BjouwLqX", "easysyncr"),
            ("https://minochinos.com/f/aaezcy3dxp82", "earnvids"),
            ("https://streamvin.com/video/3a15c7d0", "streamvin"),
            ("https://hglink.to/dqyazgvajunf", "streamwish"),
        ):
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
                self.assertEqual(c.backend, backend)
                self.assertEqual(c.source, "host")

    def test_5movierulz_service_labels_fall_back_without_a_host(self):
        # Label-only fallback: the service the importer stamps still
        # classifies when the URL carries no recognised host.
        for label in ("streamlare", "uperbox", "easysyncr", "filelions",
                      "streamvin", "streamwish"):
            with self.subTest(label=label):
                c = hc.classify("", label)
                self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
                self.assertEqual(c.backend, label)
                self.assertEqual(c.source, "label")


class TestCategoryC(unittest.TestCase):
    """Category C — bridges needing unwrapping."""

    def test_bridge_family(self):
        cases = (
            ("https://hubcloud.ist/drive/ABC123", "hubcloud"),
            ("https://hubdrive.vip/f/abc", "hubcloud"),
            ("https://nexdrive.site/abc", "nexdrive"),
            ("https://mobilejsr.us/gate/abc", "mobilejsr"),
            ("https://linkszilla.com/abc", "linkszilla"),
            ("https://10moviesz.win/gate/abc", "shortener"),
            ("https://greenmotors.land/x", "greenmotors"),
            ("https://linkrit.pro/x", "greenmotors"),
            ("https://gdflix.to/d/abc", "gdflix"),
            ("https://filebee.xyz/d/abc", "filebee"),
            # 50filebee-style prefix-mashed domains intentionally NO LONGER
            # match (strict SLD since order qoder14_repin item 3); if the
            # family really moves to those, domain_registry.json 'hosters'
            # overrides are the sanctioned way to bless them.
            ("https://new5.filebee.xyz/d/abc", "filebee"),
            ("https://filepress.to/d/abc", "filebee"),
            ("https://vegadrive.xyz/f/abc", "vegadrive"),
            ("https://direct-cloud.to/x", "direct-cloud"),
            ("https://vcloud.vote/embed-abc", "vcloud"),
            ("https://download.bbupload.to/download?v=BG863REX", "bbupload"),
            # cm7 / MovCloud (host-recrack report §3.5, 2026-12-09):
            # cm7.online is the strict registered domain; movcloud.click
            # is the rotating successor front (new4 today).
            ("https://cm7.online/download/fz9LJFcq0pL", "cm7"),
            ("https://new4.movcloud.click/s/4f229a7dcf1db1a6", "movcloud"),
        )
        for url, backend in cases:
            with self.subTest(url=url):
                c = hc.classify(url)
                self.assertEqual(c.category, hc.CATEGORY_BRIDGE, url)
                self.assertEqual(c.letter, "C")
                self.assertEqual(c.backend, backend)

    def test_direct_cloud_not_swallowed_by_r2_cloud_marker(self):
        c = hc.classify("https://direct-cloud.to/file/abc")
        self.assertEqual(c.category, hc.CATEGORY_BRIDGE)

    def test_legacy_hubcloud_ist_label_routes_to_hubcloud(self):
        # Trace §1.2.30: rows the multimovies importer stamped before
        # the hubcloud service normalisation carry "hubcloud-ist".
        # The label-only fallback must still route them to hubcloud.
        c = hc.classify("", "hubcloud-ist")
        self.assertEqual(c.category, hc.CATEGORY_BRIDGE)
        self.assertEqual(c.backend, "hubcloud")
        self.assertEqual(c.source, "label")

    def test_cm7_and_movcloud_labels_route_to_bridge(self):
        # The bolly4u importer stamps "movcloud" for movcloud.click
        # links; "cm7" is the service unwrap_cm7 serves. Both are
        # bridges: a label-only row must not read as a direct file.
        for label, backend in (("cm7", "cm7"), ("movcloud", "movcloud")):
            with self.subTest(label=label):
                c = hc.classify("", label)
                self.assertEqual(c.category, hc.CATEGORY_BRIDGE)
                self.assertEqual(c.backend, backend)
                self.assertEqual(c.source, "label")


class TestLabelsLie(unittest.TestCase):
    """Classify by link host, never by service label."""

    def test_gd_mirror_label_over_iqsmart_host(self):
        # ~87,700 multimovies rows labelled gd-mirror/gdmirror are iqsmart
        # watch pages. The host must win.
        c = hc.classify("https://streams.iqsmartgames.com/embed/movie/9",
                        service="gd-mirror")
        self.assertEqual(c.source, "host")
        self.assertEqual(c.backend, "streamhg")
        self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)

    def test_cineverse_label_over_vidrift_host(self):
        # A modiplay (Cineverse) row whose saved link is the vidrift embed is
        # a vidrift copy, not an independent Modiplay backup.
        c = hc.classify("https://embed.vidrift.net/embed/movie/533444",
                        service="cineverse")
        self.assertEqual(c.backend, "vidrift")

    def test_backend_of_gives_one_dedup_key(self):
        modiplay_bingr = hc.backend_of("https://embed.vidrift.net/embed/movie/1")
        direct_vidrift = hc.backend_of(
            "https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1",
            service="cineverse")
        self.assertEqual(modiplay_bingr, "vidrift")
        self.assertEqual(direct_vidrift, "modiplay")

    def test_label_used_only_without_host_evidence(self):
        c = hc.classify("", service="cineverse")
        self.assertEqual(c.source, "label")
        self.assertEqual(c.category, hc.CATEGORY_HLS_EMBED)
        self.assertEqual(c.backend, "modiplay")

    def test_unknown_host_and_label(self):
        c = hc.classify("https://some-unknown-host.example/x", service="weird")
        self.assertEqual(c.category, hc.CATEGORY_UNKNOWN)
        self.assertEqual(c.letter, "?")


class TestPixelDrainHeaderFix(unittest.TestCase):
    """The measured 2026-11-04 failure: `hotlink_detected` without correct
    headers. Fix = direct /api/file/ endpoint + foreign Referer/Origin gone."""

    def test_page_url_rewritten_to_api_endpoint(self):
        for shape, fid in (("/u/AbC123", "AbC123"), ("/d/AbC123", "AbC123"),
                           ("/api/file/AbC123", "AbC123")):
            url, headers = hc.prepare_request(
                f"https://pixeldrain.com{shape}",
                {"Referer": "https://multimovies.example/watch/x",
                 "Origin": "https://multimovies.example"})
            with self.subTest(shape=shape):
                self.assertEqual(url, "https://pixeldrain.com/api/file/AbC123?download")
                self.assertNotIn("Referer", headers)
                self.assertNotIn("Origin", headers)
                self.assertTrue(all(k.lower() not in ("referer", "origin")
                                    for k in headers))

    def test_foreign_referer_stripped_case_insensitively(self):
        url, headers = hc.prepare_request(
            "https://pixeldrain.com/u/X1",
            {"referer": "https://evil.example/", "USER-AGENT": "RaddPlayer/1"})
        self.assertTrue(all(k.lower() != "referer" for k in headers))
        self.assertEqual(headers.get("USER-AGENT"), "RaddPlayer/1")

    def test_pixeldrain_own_referer_is_kept(self):
        _url, headers = hc.prepare_request(
            "https://pixeldrain.com/api/file/X1",
            {"Referer": "https://pixeldrain.com/u/X1"})
        self.assertEqual(headers.get("Referer"), "https://pixeldrain.com/u/X1")

    def test_caller_dict_not_mutated(self):
        original = {"Referer": "https://other.example/"}
        hc.prepare_request("https://pixeldrain.com/u/X1", original)
        self.assertEqual(original, {"Referer": "https://other.example/"})

    def test_non_id_page_url_left_alone_but_referer_still_stripped(self):
        url, headers = hc.prepare_request(
            "https://pixeldrain.com/l/someSharedList",
            {"Referer": "https://other.example/"})
        self.assertEqual(url, "https://pixeldrain.com/l/someSharedList")
        self.assertNotIn("Referer", headers)

    def test_strip_hotlink_headers_helper(self):
        out = hc.strip_hotlink_headers(
            {"Origin": "https://a.example", "X-Keep": "1"})
        self.assertEqual(out, {"X-Keep": "1"})

    def test_file_id_extraction(self):
        self.assertEqual(hc.pixeldrain_file_id("https://pixeldrain.com/u/Ab1"),
                         "Ab1")
        self.assertIsNone(hc.pixeldrain_file_id("https://pixeldrain.com/l/Ab1"))
        self.assertIsNone(hc.pixeldrain_file_id(""))


class TestVidriftRefererRule(unittest.TestCase):
    """vidrift.md hard rule: master fetch without
    Referer: embed.vidrift.net answers 403."""

    def test_referer_forced_on_vidrift_fetch(self):
        url, headers = hc.prepare_request(
            "https://embed.vidrift.net/api/orion/master.m3u8",
            {"Referer": "https://rozgarlelo.modiplay.xyz/"})
        self.assertEqual(headers["Referer"], "https://embed.vidrift.net/")

    def test_referer_added_when_absent(self):
        _url, headers = hc.prepare_request(
            "https://embed.vidrift.net/embed/movie/533444")
        self.assertEqual(headers["Referer"], "https://embed.vidrift.net/")

    def test_bingr_front_end_link_gets_vidrift_referer(self):
        _url, headers = hc.prepare_request("https://bingr.xyz/e/abc")
        self.assertEqual(headers["Referer"], "https://embed.vidrift.net/")

    def test_other_backends_get_no_invented_referer(self):
        _url, headers = hc.prepare_request(
            "https://hanerix.com/e/abc")
        self.assertNotIn("Referer", headers)


class TestMalformedInput(unittest.TestCase):
    def test_empty_and_junk_urls_do_not_crash(self):
        for bad in ("", None, "not a url", "://", "https://"):
            with self.subTest(bad=bad):
                c = hc.classify(bad)
                self.assertIn(c.category, (hc.CATEGORY_UNKNOWN,))

    def test_unknown_scheme_is_not_direct(self):
        c = hc.classify("magnet:?xt=urn:btih:abc")
        self.assertEqual(c.category, hc.CATEGORY_UNKNOWN)


class TestStoragePredicates(unittest.TestCase):
    """Ruling item 2: explicit predicates, False for bridge and unknown, so a
    bridge/HTML landing page can never be stored as a cached playable row."""

    def test_is_direct_file(self):
        self.assertTrue(hc.is_direct_file("https://pixeldrain.com/u/AbC"))
        self.assertTrue(hc.is_direct_file("https://pub-x.r2.dev/movie.mp4"))
        self.assertFalse(hc.is_direct_file(
            "https://embed.vidrift.net/embed/movie/1"))
        self.assertFalse(hc.is_direct_file("https://hubcloud.ist/drive/X"))
        self.assertFalse(hc.is_direct_file("https://who-knows.example/x"))

    def test_is_playable_category_true_for_A_and_B(self):
        for url in (
            "https://pixeldrain.com/u/AbC",
            "https://embed.vidrift.net/embed/movie/1",
            "https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1",
            "https://hanerix.com/e/abc",
        ):
            with self.subTest(url=url):
                self.assertTrue(hc.is_playable_category(url))

    def test_is_playable_category_false_for_bridge_and_unknown(self):
        for url in (
            "https://hubcloud.ist/drive/ABC",
            "https://nexdrive.site/abc",
            "https://mobilejsr.us/gate/abc",
            "https://gdflix.to/d/abc",
            "https://filebee.xyz/d/abc",
            "https://totally-unknown-host.example/movie",
            "magnet:?xt=urn:btih:abc",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(hc.is_playable_category(url))

    def test_predicates_accept_classification_objects(self):
        c = hc.classify("https://hubcloud.ist/drive/ABC")
        self.assertFalse(hc.is_playable_category(c))
        self.assertFalse(hc.is_direct_file(c))
        self.assertTrue(hc.is_bridge_category(c))

    def test_predicates_honour_service_label_fallback(self):
        self.assertTrue(hc.is_direct_file("", service="pixeldrain"))
        self.assertFalse(hc.is_bridge_category("", service="cineverse"))
        self.assertTrue(hc.is_bridge_category("", service="hubcloud"))

    @unittest.skipUnless(HAS_RC, _RC_REASON)
    def test_hubdrive_service_label_maps_direct_file(self):
        # Same precedent as fastdl-beer: the label maps direct_file, but
        # an unresolved bridge-page row still caps at B — the AND rule
        # needs a direct-file host too (see TestTaxonomyCollisionGuard).
        self.assertTrue(hc.is_direct_file("", service="hubdrive"))
        self.assertEqual(
            _rc._derive_category({"service": "hubdrive"},
                                 "https://hubdrive.pics/file/123"), "B")

    @unittest.skipUnless(HAS_RC, _RC_REASON)
    def test_bbupload_service_label_maps_direct_file(self):
        # Same precedent as hubdrive: the label maps direct_file, but
        # an unresolved bridge-page row still caps at B — the AND rule
        # needs a direct-file host too. A resolved superduperload row
        # (label + file host agree) mints A.
        self.assertTrue(hc.is_direct_file("", service="bbupload"))
        self.assertTrue(hc.is_direct_file("", service="superduperload"))
        self.assertEqual(
            _rc._derive_category({"service": "bbupload"},
                                 "https://download.bbupload.to/download?v=X"),
            "B")
        self.assertEqual(
            _rc._derive_category({"service": "superduperload"},
                                 "https://superduperload.site/get/abc"), "A")

    def test_is_bridge_category_scoped_to_C(self):
        self.assertFalse(hc.is_bridge_category("https://pixeldrain.com/u/X"))
        self.assertFalse(hc.is_bridge_category("https://unknown.example/x"))


@unittest.skipUnless(HAS_RC, _RC_REASON)
class TestTaxonomyCollisionGuard(unittest.TestCase):
    """Ruling item 1: my CATEGORY_LABELS letters (host kind) and
    resolved_cache.category letters (cache horizon) are different systems.
    These tests prove the vocabularies cannot be conflated silently."""

    def test_host_kind_words_are_not_valid_cache_categories(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        _rc.init_resolved_cache(conn)
        for value in (hc.CATEGORY_DIRECT_FILE, hc.CATEGORY_HLS_EMBED,
                      hc.CATEGORY_BRIDGE, hc.CATEGORY_UNKNOWN):
            with self.subTest(value=value):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO resolved_cache (link_id, url, category,"
                        " kind, resolved_at, reverify_after)"
                        " VALUES (1, 'https://x.test/a', ?, 'file', 0, 0)",
                        (value,))

    def test_kind_letters_are_not_horizon_letters(self):
        # Re-pinned 2026-11-05 (crown order qoder14_repin item 1): the old
        # assertion here (hubcloud service + bridge URL == horizon A) pinned
        # THE DEFECT ITSELF — it has since been fixed to an AND rule
        # (trusted label AND direct-file host). The vocabularies are still
        # different axes — kind words vs horizon letters — and the hubcloud
        # kind-C/horizon-A reversal has collapsed into agreement: a bridge
        # is now capped B on BOTH sides. Storage gating remains the bool
        # predicates, never letters.
        bridge = "https://hubcloud.ist/drive/ABC"
        self.assertEqual(hc.classify(bridge).letter, "C")
        self.assertEqual(_rc._derive_category({"service": "hubcloud"}, bridge),
                         "B")
        self.assertFalse(hc.is_playable_category(bridge))
        self.assertFalse(hc.is_direct_file(bridge))


@unittest.skipUnless(HAS_RC, _RC_REASON)
class TestCategoryACrossCheckWithResolvedCache(unittest.TestCase):
    """Re-pinned 2026-11-05 to qoder12's AND rule (crown order
    qoder14_repin item 1). resolved_cache now mints horizon A only when
    BOTH hold: (1) the service label maps to direct_file in our
    _SERVICE_TABLE, and (2) the URL host classifies direct_file. Every
    expected value below carries a correctness verdict, not a copied
    output:

    * label + host agree -> A is CORRECT: two independent pieces of
      evidence for a 24h trust promise — the bar the hubcloud fail-open
      proved necessary.
    * shape-only (no label) -> B is CORRECT and the AND rule is NOT wrong
      for it: every real cache row is written from a resolve_live_source
      answer carrying download_sources.service, so a label-less URL is
      degenerate input; horizon A is a *cache trust claim*, distinct from
      the *host kind* claim (is_direct_file stays True for a bare
      pixeldrain.com/u/ link — only the horizon caps at the conservative
      6h, whose sole cost is an earlier pool re-verify).
    * label-only (trusted label, non-direct host) -> B is CORRECT: that is
      precisely the label-lie class (gd-mirror rows are iqsmart pages).

    The 14 rows the previous pin documented as URL-shape-only DISAGREE did
    not weaken: they were B with no label before and are B with no label
    now; with their true ledger label + true direct host they STRENGTHEN
    to A (a capability the old marker list had no way to earn for
    gofile/1fichier/megaup/hexload/desiupload-class hosts).
    """

    # (marker, real-world URL, ledger service label, resolved_cache answer, why)
    CROSS_CHECK = (
        ("pixeldrain.com", "https://pixeldrain.com/u/AbC", "pixeldrain", "A",
         "label+host agree"),
        ("drive.google.com",
         "https://drive.google.com/uc?export=download&id=1x",
         "google_cdn", "A", "label+host agree, byte path"),
        ("googleusercontent.com",
         "https://video-downloads.googleusercontent.com/abc", "google_cdn",
         "A", "label+host agree"),
        ("drive.usercontent.google.com",
         "https://drive.usercontent.google.com/download?id=1x", "google_cdn",
         "A", "label+host agree"),
        ("firebasestorage.googleapis.com",
         "https://firebasestorage.googleapis.com/v0/b/x/o/y", "google_cdn",
         "A", "label+host agree"),
        ("r2.dev", "https://pub-abc.r2.dev/movie.mp4", "fsl_r2", "A",
         "label+host agree"),
        ("r2.cloudflarestorage.com",
         "https://b.r2.cloudflarestorage.com/k?X-Amz=1", "fsl_r2", "A",
         "label+host agree"),
        ("cloudflarestorage.com", "https://b.cloudflarestorage.com/k",
         "fsl_r2", "A", "label+host agree"),
        ("fastdl.beer", "https://fastdl.beer/file/a/movie.mkv", "fastdl-beer",
         "A", "item-2 gap closed: without the fastdl-beer service spelling "
         "in _SERVICE_TABLE this row fell to B"),
        ("gofile.io", "https://gofile.io/d/abc", "gofile", "A",
         "label+host agree (was unreachable before the label was added)"),
        ("1fichier.com", "https://1fichier.com/?abc", "1fichier", "A",
         "label+host agree"),
        ("megaup.net", "https://megaup.net/abc", "megaup", "A",
         "label+host agree"),
        ("vikingfile.com", "https://vikingfile.com/f/abc", "vikingfile", "A",
         "label+host agree"),
        ("desiupload.co", "https://desiupload.co/abc", "desiupload", "A",
         "label+host agree"),
        ("hexload.com", "https://hexload.com/f-abc.html", "hexload", "A",
         "label+host agree"),
        ("dailyuploads.net", "https://dailyuploads.net/abc", "dailyuploads",
         "A", "label+host agree"),
        ("frdl.to", "https://frdl.to/abc", "frdl", "A", "label+host agree"),
        ("mega.nz", "https://mega.nz/file/abc#keyfrag", "mega", "B",
         "SHAPE-REJECTED (order qoder14_viewerA): mega downloads need the "
         "client-side fragment key, which never reaches the server — even "
         "label+host agreement must not earn the 24h horizon."),
        ("superduperload.site", "https://superduperload.site/get/abc",
         "superduperload", "A", "label+host agree"),
    )

    # Degenerate single-evidence rows: each must cap at B, by verdict above.
    SINGLE_EVIDENCE_ROWS = (
        ("shape only (no service label)", {},
         "https://pixeldrain.com/u/AbC", "B"),
        ("shape only (no service label)", {},
         "https://pub-abc.r2.dev/movie.mp4", "B"),
        ("shape only (no service label)", {},
         "https://fastdl.beer/file/a/movie.mkv", "B"),
        ("shape only (no service label)", {},
         "https://firebasestorage.googleapis.com/v0/b/x/o/y", "B"),
        ("label only (host is not a direct file)", {"service": "pixeldrain"},
         "https://viewer.evil.tld/watch/x", "B"),
        ("label only (host is an embed player)", {"service": "fastdl"},
         "https://player.mixdrop.co/e/abc", "B"),
        ("impostor host buys nothing", {"service": "pixeldrain"},
         "https://pixeldrain.dev/u/AbC", "B"),
    )

    def test_cross_check_tables_are_not_empty(self):
        # Sibling literal pins (crown self-audit order 2026-11-05): the two
        # class collections feed every loop below. The markers/covered equality
        # is bidirectional but a BOTH-empty mutant passes it; SINGLE rows had
        # NO pin at all and was MEASURED vacuous — emptied, the whole 73-test
        # suite stayed OK (illusion proven, then pinned). Counts are today's
        # literals; a deliberate row addition updates these numbers in the
        # same commit.
        self.assertEqual(len(self.CROSS_CHECK), 19)
        self.assertEqual(len(self.SINGLE_EVIDENCE_ROWS), 7)

    def test_every_category_a_marker_has_a_cross_check_row(self):
        markers_a = {marker for marker, category, _ in hc._HOST_TABLE
                     if category == hc.CATEGORY_DIRECT_FILE}
        covered = {name for name, _u, _s, _e, _w in self.CROSS_CHECK}
        self.assertEqual(markers_a, covered,
                         "a Category-A host was added without a "
                         "resolved_cache cross-check row")

    def test_label_and_host_agreement_mints_horizon_a(self):
        for name, url, service, expected, why in self.CROSS_CHECK:
            with self.subTest(name=name):
                # The label half is always trusted-kind (that is the row's
                # point); the URL half is shape-checked by qoder14_viewerA's
                # gate, so rows whose sample URL is a viewer/fragment shape
                # correctly cap at B despite label+host agreement.
                self.assertTrue(hc.is_direct_file("", service),
                                f"{name}: service {service!r} must map "
                                "direct_file in _SERVICE_TABLE")
                self.assertEqual(hc.is_direct_file(url), expected == "A",
                                 f"{name}: {why}")
                self.assertEqual(
                    _rc._derive_category({"service": service}, url), expected,
                    why)

    def test_single_evidence_never_mints_horizon_a(self):
        for why, data, url, expected in self.SINGLE_EVIDENCE_ROWS:
            with self.subTest(why=why, url=url):
                self.assertEqual(
                    _rc._derive_category(data, url), expected, why)

    def test_kind_claim_survives_the_horizon_cap(self):
        # The shape-only verdict must NOT have weakened the KIND side:
        # a bare pixeldrain.com link is still Category A for every caller
        # of the predicates; only the cache horizon is conservative.
        self.assertTrue(hc.is_direct_file("https://pixeldrain.com/u/AbC"))
        self.assertTrue(hc.is_playable_category(
            "https://fastdl.beer/file/a/movie.mkv"))


@unittest.skipUnless(HAS_SS, _SS_REASON)
class TestSiteScoutConsumesAuthority(unittest.TestCase):
    """Order qoder14 Task A: host_classifier is the single authority for
    hoster classification; site_scout consumes it, legacy rows are kept."""

    def test_authority_flag_is_live(self):
        self.assertEqual(_ss.HOSTER_AUTHORITY, "host_classifier")

    def test_authority_rows_lead_and_legacy_is_never_deleted(self):
        authority = hc.as_scout_hoster_kinds()
        merged = _ss.DEFAULT_HOSTER_KINDS
        self.assertEqual(merged[:len(authority)], authority)
        tail = merged[len(authority):]
        self.assertEqual(set(_ss._LEGACY_HOSTER_KINDS), set(tail),
                         "a legacy hoster row was deleted or altered — "
                         "AGENTS.md rule 4: extend, never remove")

    def test_every_authority_token_classifies_identically_in_scout(self):
        kinds = _ss.build_kinds_map({})
        authority = list(hc.as_scout_hoster_kinds())
        # Floor pin (self-audit): emptied, this loop was a pass-on-nothing
        # candidate; the merged/legacy equality above only catches a SIMULTANEOUS
        # authority+DEFAULT edit. 62 = measured today; deletions are forbidden
        # (AGENTS rule 4) so a shrink here is always a defect.
        self.assertGreaterEqual(len(authority), 62)
        for token, kind in authority:
            # Dotted markers are registrable domains (host IS the marker);
            # bare-label markers match <label>.<any-tld> exactly.
            host = token if "." in token else f"{token}.test"
            url = f"https://{host}/x"
            with self.subTest(token=token):
                self.assertEqual(_ss.classify_href(url, kinds), kind)
                # and the authority agrees on the same URL
                self.assertEqual(hc.SITE_SCOUT_KINDS.get(
                    hc.classify(url).category), kind)

    def test_scout_substring_matcher_is_the_residual_loose_side(self):
        # DOCUMENTED, not fixed: site_scout.classify_href matches tokens as
        # substrings of the whole URL — a pre-existing, CI-pinned behaviour
        # of the scout. The authority is strict, so on an impostor host the
        # two deliberately diverge and the STRICT answer governs storage
        # (is_direct_file / is_playable_category). Tightening scout's matcher
        # semantics too would be a crown order against test_site_scout's
        # pinned cases, not a side effect of this file.
        impostor = "https://pixeldrain.com.attacker.tld/u/AbC"
        self.assertEqual(hc.classify(impostor).category, hc.CATEGORY_UNKNOWN)
        self.assertFalse(hc.is_direct_file(impostor))
        self.assertEqual(
            _ss.classify_href(impostor, _ss.build_kinds_map({})), "direct")

    def test_vcloud_semantic_disagreement_resolved_to_bridge(self):
        # host-power-weakness.md: "VCloud / VegaCloud | Bridge -> Generate
        # -> servers". The authority says bridge; the legacy embed row exists
        # but must never win.
        self.assertEqual(hc.classify("https://vcloud.vote/embed-x").category,
                         hc.CATEGORY_BRIDGE)
        self.assertEqual(
            _ss.classify_href("https://vcloud.vote/embed-x",
                              _ss.build_kinds_map({})), "bridge")
        self.assertIn(("vcloud", "embed"), _ss._LEGACY_HOSTER_KINDS)

    def test_fastdl_split_family(self):
        kinds = _ss.build_kinds_map({})
        # measured: fastdl.beer serves a direct MKV; the legacy generic
        # 'fastdl' -> embed row keeps the rest of the family classified.
        self.assertEqual(
            _ss.classify_href("https://fastdl.beer/file/a/movie.mkv", kinds),
            "direct")
        self.assertEqual(
            _ss.classify_href("https://fastdl.example.com/f/abc", kinds),
            "embed")

    def test_registry_overrides_still_outrank_the_authority(self):
        kinds = _ss.build_kinds_map({"hosters": {"vcloud": "embed"}})
        self.assertEqual(
            _ss.classify_href("https://vcloud.vote/embed-x", kinds), "embed")

    def test_scout_kind_vocabulary_matches_categories(self):
        self.assertEqual(hc.SITE_SCOUT_KINDS, {
            hc.CATEGORY_DIRECT_FILE: "direct",
            hc.CATEGORY_HLS_EMBED: "embed",
            hc.CATEGORY_BRIDGE: "bridge",
        })
        self.assertNotIn(hc.CATEGORY_UNKNOWN, hc.SITE_SCOUT_KINDS)

    def test_new_hosts_now_known_to_scout(self):
        # Hosts the order measured as host_classifier-only must classify.
        kinds = _ss.build_kinds_map({})
        for url, expected in (
            ("https://gofile.io/d/abc", "direct"),
            ("https://1fichier.com/?abc", "direct"),
            ("https://embed.vidrift.net/embed/movie/1", "embed"),
            ("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1", "embed"),
            ("https://hanerix.com/e/abc", "embed"),
            ("https://gdflix.to/d/abc", "bridge"),
            ("https://bingr.xyz/e/abc", "embed"),
        ):
            with self.subTest(url=url):
                self.assertEqual(_ss.classify_href(url, kinds), expected)

    def test_unknown_hosts_stay_unknown_in_scout(self):
        # The CI-pinned sanity from test_site_scout must survive the merge:
        # authority tokens must not substring-collide with random paths.
        kinds = _ss.build_kinds_map({})
        for url in ("https://totally-unknown-xyz.example/a",
                    "https://randomhoster.example/file/xyz"):
            with self.subTest(url=url):
                self.assertEqual(_ss.classify_href(url, kinds), "unknown")


class TestAdversarialHostTrust(unittest.TestCase):
    """Crown order qoder14_repin item 3: substring host trust was the same
    class of hole as the hubcloud horizon bug, arriving from the other
    direction. The demanded impostors must NOT earn Category A — or any
    trust — while every legitimate subdomain of a trusted registrable
    domain still classifies."""

    def test_pixeldrain_impostors_are_not_category_a(self):
        for bad in (
            "https://pixeldrain.dev/u/AbC",
            "https://pixeldrain.dev/api/file/AbC?download",
            "https://xpixeldrain.com/u/AbC",
            "https://pixeldrain.com.attacker.tld/u/AbC",
            "https://notreallypixeldrain.net/u/AbC",
        ):
            with self.subTest(url=bad):
                c = hc.classify(bad)
                self.assertEqual(c.category, hc.CATEGORY_UNKNOWN, bad)
                self.assertFalse(hc.is_direct_file(bad))
                self.assertFalse(hc.is_playable_category(bad))
                self.assertFalse(hc.is_pixeldrain(bad))

    def test_trusted_pixeldrain_host_and_subdomains(self):
        for good in ("https://pixeldrain.com/u/AbC",
                     "https://api.pixeldrain.com/file/AbC"):
            with self.subTest(url=good):
                self.assertTrue(hc.is_pixeldrain(good))
                self.assertTrue(hc.is_direct_file(good))

    def test_impostor_page_is_not_rewritten_to_an_api_endpoint(self):
        url, headers = hc.prepare_request(
            "https://pixeldrain.dev/u/AbC",
            {"Referer": "https://multimovies.example/watch"})
        self.assertEqual(url, "https://pixeldrain.dev/u/AbC")
        self.assertEqual(headers.get("Referer"),
                         "https://multimovies.example/watch")

    def test_wrong_tld_on_strict_single_domain_hosts_classifies_unknown(self):
        # Deliberate conservatism: the docs prove exactly ONE registered
        # domain for these; an unexpected TLD is an unexpected service.
        for bad in ("https://gofile.xyz/d/abc", "https://megaup.com/x",
                    "https://1fichier.to/x", "https://drive.google.ru/x"):
            with self.subTest(url=bad):
                self.assertEqual(hc.classify(bad).category,
                                 hc.CATEGORY_UNKNOWN)

    def test_tld_rotating_families_match_any_tld_on_the_exact_label(self):
        for good, category in (
            ("https://hubcloud.foo/drive/x", hc.CATEGORY_BRIDGE),
            ("https://vidly.io/embed/x", hc.CATEGORY_HLS_EMBED),
            ("https://bingr.pw/e/x", hc.CATEGORY_HLS_EMBED),
            ("https://new5.filebee.xyz/d/x", hc.CATEGORY_BRIDGE),
            ("https://embed.vidrift.net/api/orion/master.m3u8",
             hc.CATEGORY_HLS_EMBED),
            ("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=1",
             hc.CATEGORY_HLS_EMBED),
        ):
            with self.subTest(url=good):
                self.assertEqual(hc.classify(good).category, category)
        for bad in ("https://xhubcloud.ist/drive/x",
                    "https://hubcloud.com.attacker.tld/f/x",
                    "https://evil-hubcloud.ist/f/x",
                    "https://notvidrift.net/x"):
            with self.subTest(rejected=bad):
                self.assertEqual(hc.classify(bad).category,
                                 hc.CATEGORY_UNKNOWN)

    def test_marker_names_are_all_valid_host_shapes(self):
        # Floor pin (self-audit): the table is the loop's collection — empty
        # it and every shape check below passes on nothing. 62 = measured
        # today; rows are never deleted, so a shrink is a defect.
        self.assertGreaterEqual(len(hc._HOST_TABLE), 62)
        for marker, _cat, _be in hc._HOST_TABLE:
            with self.subTest(marker=marker):
                self.assertNotIn("/", marker)
                self.assertFalse(marker.startswith("."))


class TestServiceLabelSpellings(unittest.TestCase):
    """Order qoder14_repin item 2: the label spellings the ledger writes must
    map to the same kind the host table gives — or single-evidence AND rows
    fall to the conservative cap for no reason."""

    def test_fastdl_beer_spelling_closes_the_gap(self):
        for label in ("fastdl-beer", "fastdl"):
            with self.subTest(label=label):
                self.assertTrue(hc.is_direct_file("", service=label))

    def test_classic_file_host_label_spellings_map_direct(self):
        for label in ("gofile", "1fichier", "megaup", "vikingfile",
                      "desiupload", "hexload", "dailyuploads", "frdl",
                      "mega", "pixeldrain", "fsl_r2", "google_cdn"):
            with self.subTest(label=label):
                self.assertTrue(hc.is_direct_file("", service=label))

    def test_no_service_label_maps_bridge_to_direct_or_vice_versa(self):
        for label, expect in (("hubcloud", hc.CATEGORY_BRIDGE),
                              ("hubcloud_10g", hc.CATEGORY_BRIDGE),
                              ("vegadrive", hc.CATEGORY_BRIDGE),
                              ("cineverse", hc.CATEGORY_HLS_EMBED),
                              ("gd-mirror", hc.CATEGORY_HLS_EMBED)):
            with self.subTest(label=label):
                c = hc.classify("", service=label)
                self.assertEqual(c.category, expect)


@unittest.skipUnless(HAS_RC, _RC_REASON)
class TestViewerShapeGate(unittest.TestCase):
    """CROWN ORDER qoder14_viewerA (2026-11-05).

    Volume named explicitly (test 5): this gate governs the two families
    measured in the coverage pass — google_cdn 116,604 links + mega 68,502
    links = 185,106 rows. Before the gate, ``drive…/file/d/x/view`` and
    ``mega.nz/file/x#key`` passed is_direct_file, banked horizon A (24 h)
    and were offered as kind='file' by /api/v1/download — the same class as
    the hubcloud HIGH defect, ~185k links instead of one family. If someone
    re-widens the gate, THESE subTests go red before that can miscache again.
    """

    VIEWER = "https://drive.google.com/file/d/1abc/view"
    MEGA_KEY = "https://mega.nz/file/AbCd#AESkeymaterial"
    PIXELDRAIN_REAL = "https://pixeldrain.com/u/abc123"
    EXT_REAL = "https://pub-abc.r2.dev/movies/folder/clip.mp4"
    # Named vocabularies (FLEET_NOTICE_vacuous_loops): a loop over an emptied
    # collection is VACUOUSLY GREEN, so each vocabulary is a literal here with
    # its length pinned by test_loop_vocabs_are_not_empty — an
    # empty-the-collection mutant turns that test RED, by construction.
    VIEWER_VOCAB = (VIEWER,
                    "https://drive.google.com/open?id=x&foo=bar#frag",
                    "https://drive.google.com/folderview?id=x",
                    "https://drive.google.com/fileview/x",
                    "https://docs.google.com/preview/x")
    FRAGMENT_VOCAB = (MEGA_KEY, PIXELDRAIN_REAL + "#note",
                      "https://pub-abc.r2.dev/movie.mp4#t=0,60")

    def test_loop_vocabs_are_not_empty(self):
        # Sibling non-emptiness assertion for every literal-vocabulary loop in
        # this class (crown fleet notice: "one of your mutants must be
        # empty-the-collection"). If someone deletes vocabulary entries, THIS
        # fails; the loops below would silently pass on nothing.
        self.assertEqual(len(self.VIEWER_VOCAB), 5)
        self.assertEqual(len(self.FRAGMENT_VOCAB), 3)
        self.assertEqual(len((self.VIEWER, self.MEGA_KEY,
                              self.PIXELDRAIN_REAL, self.EXT_REAL)), 4)

    def test_viewer_paths_rejected(self):
        for url in self.VIEWER_VOCAB:
            with self.subTest(url=url):
                self.assertFalse(hc.is_direct_file(url))
                self.assertFalse(hc.is_direct_file(url, "google_cdn"))

    def test_any_fragment_rejected_on_any_host(self):
        for url in self.FRAGMENT_VOCAB:
            with self.subTest(url=url):
                self.assertFalse(hc.is_direct_file(url))

    def test_mega_never_replayable_shape(self):
        self.assertFalse(hc.is_direct_file("https://mega.nz/file/AbCd"))
        # KIND stays honest: the host letter is still A for callers that ask
        # "what family is this" — only the byte-replay predicate says False.
        self.assertEqual(hc.classify("https://mega.nz/file/AbCd#k").category,
                         hc.CATEGORY_DIRECT_FILE)

    def test_real_direct_files_STILL_pass_the_gate(self):
        # Regression the other way (order: "I will reject a fix that
        # downgrades everything to B"): genuine byte GETs keep A.
        self.assertTrue(hc.is_direct_file(self.PIXELDRAIN_REAL))
        self.assertTrue(hc.is_direct_file(
            "https://drive.google.com/uc?export=download&id=1abc"))
        self.assertTrue(hc.is_direct_file(
            "https://video-downloads.googleusercontent.com/ADGPM2abc"))
        # Object-storage hosts are NOT page-capable: /folder//preview/ as an
        # object key must not be penalised (measured blowback when the rule
        # was host-agnostic).
        self.assertTrue(hc.is_direct_file(self.EXT_REAL))
        self.assertTrue(hc.is_direct_file(
            "https://x.r2.cloudflarestorage.com/preview/a.mp4"))
        # Label-only checks (the service half of the AND rule) see no URL
        # shape and must keep passing.
        self.assertTrue(hc.is_direct_file("", "google_cdn"))
        self.assertTrue(hc.is_direct_file("", "mega"))

    def _bank(self, conn, link_id, url, service, now):
        _rc.record_resolved_cache(conn, link_id,
                                  {"url": url, "service": service},
                                  now=now)
        return conn.execute(
            "SELECT category, reverify_after - resolved_at AS horizon, "
            "kind, url FROM resolved_cache WHERE link_id = ?",
            (link_id,)).fetchone()

    def test_horizon_deltas_measured_not_just_letters(self):
        # Assert the ACTUAL reverify_after delta (order item 2), not letters.
        import sqlite3 as _sql
        import time as _t
        conn = _sql.connect(":memory:")
        self.addCleanup(conn.close)
        _rc.init_resolved_cache(conn)
        now = _t.time()
        v = self._bank(conn, 1, self.VIEWER, "google_cdn", now)
        self.assertEqual(v[0], "B")
        self.assertLess(v[1], 7 * 3600, "viewer page must sit on the ~6h cap")
        self.assertGreater(v[1], 5 * 3600)
        m = self._bank(conn, 2, self.MEGA_KEY, "mega", now)
        self.assertEqual(m[0], "B")
        self.assertLess(m[1], 7 * 3600)
        p = self._bank(conn, 3, self.PIXELDRAIN_REAL, "pixeldrain", now)
        self.assertEqual(p[0], "A")
        self.assertGreater(p[1], 23 * 3600,
                           "a real direct file must keep the 24h horizon")
        self.assertLessEqual(p[1], 24 * 3600)

    @unittest.skipUnless(HAS_VIEWER, _VIEWER_REASON)
    def test_download_gate_refuses_viewer_shaped_rows(self):
        # ROUTE-level (order qoder14_viewerA item 1): /api/v1/download
        # actually refuses a viewer-shaped link — not lookup_cache in
        # isolation. The skip's reason (the KIND half blocked on
        # _derive_kind) died with task #24; keeping it skipped would have
        # left the route claim untested while a cache test borrowed its
        # name. Drives viewer.DashboardHandler.do_GET for real: temp
        # fixture DB (not a catalog copy), real socket on an ephemeral
        # port, signed stream tokens, the adult walk, the cache gate and
        # the 302 tail all run production code; ONLY the live resolver
        # (the network half) is stubbed, and the stub's call log is
        # itself an assertion — the route must reach it exactly when the
        # cache refuses.
        #
        # Legacy-bank simulation: rows are INSERTed with kind='file'
        # directly, bypassing record_resolved_cache — qoder12's own
        # lookup defence (law c) says stored kind is not evidence for
        # pre-shape-law rows, and THIS is the row shape that claim is
        # about. The positive case lives in the same test: a fix that
        # downgrades everything to non-file fails here instead of
        # passing (order item 4).
        import http.client
        import os
        import tempfile
        import threading

        import ops_db

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(tmp_fd)
        self.addCleanup(os.unlink, tmp_path)
        ops_path = str(ops_db.ops_path(tmp_path))
        self.addCleanup(lambda: os.path.exists(ops_path)
                        and os.unlink(ops_path))
        db = sqlite3.connect(tmp_path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, is_18_plus INTEGER DEFAULT 0)")
        db.execute("CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER)")
        db.execute("CREATE TABLE download_sources (id INTEGER PRIMARY KEY, release_id INTEGER)")
        for lid in (11, 12, 13, 14, 15, 16):
            db.execute("INSERT INTO posts (id, is_18_plus) VALUES (?, 0)", (lid,))
            db.execute("INSERT INTO releases (id, post_id) VALUES (?, ?)", (lid, lid))
            db.execute("INSERT INTO download_sources (id, release_id) VALUES (?, ?)", (lid, lid))
        db.commit()
        future = time.time() + 86400
        poison = (
            (11, self.VIEWER, "file"),            # drive /view as 'file' A
            (12, self.PIXELDRAIN_REAL, "file"),   # genuine direct file
            (13, self.MEGA_KEY, "file"),          # banked WITH fragment
            (14, "https://pub-zzz.r2.dev/folder/clip.mp4", "file"),  # object key w/ folder segment
            (15, "https://cdn.example.invalid/manifest.m3u8", "playlist"),  # legit playlist row
            (16, self.VIEWER, "file"),            # banked viewer URL, for the fault drill
        )
        # G3: the banked rows live in the ops file, not the ledger.
        with ops_db.ops_write(ledger_path=tmp_path) as ops:
            _rc.init_resolved_cache(ops)
            for lid, url, kind in poison:
                ops.execute("INSERT INTO resolved_cache (link_id, url, category, kind,"
                            " resolved_at, reverify_after) VALUES (?,?,'A',?,?,?)",
                            (lid, url, kind, time.time(), future))
        # Sibling non-emptiness assertion (FLEET_NOTICE_vacuous_loops): the
        # bank fixture is the collection every claim below loops its requests
        # over; emptied, the refusals would pass on absent rows. Pinned by
        # literal count AND by the DB itself.
        self.assertEqual(len(poison), 6)
        with ops_db.ops_read(ledger_path=tmp_path) as ops:
            self.assertEqual(
                ops.execute("SELECT count(*) FROM resolved_cache").fetchone()[0], 6)
            self.assertEqual(
                ops.execute("SELECT count(*) FROM resolved_cache "
                            "WHERE kind='file'").fetchone()[0], 5)

        saved_db, saved_secret = _viewer.DB_PATH, _viewer._SIGNING_SECRET
        _viewer.DB_PATH = tmp_path
        _viewer._SIGNING_SECRET = "route-gate-test-secret"
        saved_log = _viewer.DashboardHandler.log_message
        _viewer.DashboardHandler.log_message = lambda *a, **k: None
        resolved_calls = []

        def fake_resolver(link_id, *a, **k):
            lid = int(link_id)
            resolved_calls.append(lid)
            if lid == 16:
                # The fault drill's live answer: a URL that exists ONLY in
                # the resolver, so any 302 carrying the banked viewer URL is
                # provably not the live answer.
                return {"success": True,
                        "url": "https://pixeldrain.com/api/file/liveanswer16",
                        "mime_type": "video/mp4"}
            return {"success": False, "error": "offline-stub"}

        saved_resolve = getattr(_ff, "resolve_live_source")
        _ff.resolve_live_source = fake_resolver

        def restore():
            _viewer.DB_PATH = saved_db
            _viewer._SIGNING_SECRET = saved_secret
            _viewer.DashboardHandler.log_message = saved_log
            _ff.resolve_live_source = saved_resolve
        self.addCleanup(restore)

        srv = _viewer.ThreadedHTTPServer(("127.0.0.1", 0), _viewer.DashboardHandler)
        srv.operator = False
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]

        def request(link_id):
            token = _redact.mint_token(link_id, _viewer._SIGNING_SECRET)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            self.addCleanup(conn.close)
            conn.request("GET", f"/api/v1/download?id={token}&redirect=1",
                         headers={"Host": "127.0.0.1"})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", "replace")
            return resp.status, dict(resp.getheaders()), body

        # 1. viewer-shaped legacy bank row: the route must NOT 302 to the
        #    viewer page, and must fall through to the resolver (cache gate
        #    fired) rather than silently serving the HTML.
        status, hdrs, body = request(11)
        loc = hdrs.get("Location", "")
        self.assertFalse(status == 302 and ("drive.google.com" in loc or "/view" in loc),
                         f"/api/v1/download 302'd an HTML viewer page as a file "
                         f"(status {status}, Location {loc!r}) — order item 1")
        self.assertNotIn(self.VIEWER, loc)
        self.assertNotIn(self.VIEWER, body,
                         "the viewer URL must not be handed out in the JSON answer either")
        self.assertIn(11, resolved_calls,
                      "the route never reached the resolver — the cache gate "
                      "did not refuse as expected (or the route broke earlier)")

        # 2. mega cryptolink banked with its fragment: the key must never
        #    reach a public Location (order item 3).
        status, hdrs, body = request(13)
        self.assertNotIn("#", hdrs.get("Location", ""),
                         "a banked fragment (mega key) leaked into a public "
                         "302 Location")
        self.assertNotIn("#", body)

        # 3. POSITIVE, same route, same gate: a genuine direct file must
        #    still 302 to its bytes. Without this half, "refuse everything"
        #    would pass and the feature would be silently disabled.
        status, hdrs, body = request(12)
        self.assertEqual(status, 302,
                         f"a real pixeldrain direct file must answer the download "
                         f"route with a 302 (got {status}: {body[:120]})")
        self.assertIn("pixeldrain.com", hdrs.get("Location", ""))
        self.assertNotIn(12, resolved_calls,
                         "the cached real file must be served from the bank, "
                         "not re-resolved")

        # 4. object-store key with a folder segment (the rule's known safe
        #    zone): still downloadable — the shape gate must not have
        #    widened past page-capable hosts.
        status, hdrs, body = request(14)
        self.assertEqual(status, 302,
                         "r2 object keys with folder segments must stay "
                         f"downloadable (got {status}: {body[:120]})")
        self.assertIn("r2.dev", hdrs.get("Location", ""))

        # 5. THE DOUBLE GATE, half two (crown ruling 2026-11-05: "prove BOTH
        #    halves refuse a viewer row"). The cache's half is SQL
        #    `AND kind='file'` (resolved_cache.lookup_cache) — a legit
        #    playlist row (link 15) must fall through on its own:
        status, hdrs, body = request(15)
        self.assertIn(15, resolved_calls,
                      "kind='playlist' must not answer want='download'")
        self.assertNotEqual(status, 302,
                            "a banked playlist row answered the download "
                            "route: " + hdrs.get("Location", ""))
        # …but that fallthrough cannot tell WHICH half refused, so lie:
        # stub lookup_cache to hand the route exactly what its own SQL would
        # never return — a non-'file' hit — and prove the route's SECOND,
        # independent veto (viewer.py:3330 `hit.get("kind") == "file"`)
        # refuses it too. Defense-in-depth must be proven, not assumed.
        saved_lookup = _rc.lookup_cache

        def lying_lookup(conn, link_id, want="watch", **kw):
            if int(link_id) == 15:
                return {"kind": "playlist", "url": self.VIEWER,
                        "mime_type": None, "file_size_bytes": None,
                        "is_resumable": 0, "category": "A",
                        "expires_at": None, "expires_in": None,
                        "reverify_after": time.time() + 60}
            return saved_lookup(conn, link_id, want=want, **kw)
        _rc.lookup_cache = lying_lookup
        try:
            status, hdrs, body = request(15)
        finally:
            _rc.lookup_cache = saved_lookup
        self.assertNotEqual(status, 302,
                            "the route served a non-'file' cache hit it was "
                            "independently gated against")
        self.assertNotIn(self.VIEWER, hdrs.get("Location", "") + body,
                         "the vetoed hit's URL leaked into the answer")

        # 6. EXCEPT-FAULT drill (crown ruling item 3): the bare
        #    `except Exception: hit = None` at viewer.py:3328 falls through
        #    to the live resolver BY DESIGN — prove a raising cache yields
        #    the live answer and never the banked URL. Link 16 is banked
        #    with the viewer URL; the stub resolver answers a different,
        #    live URL; the 302 must carry the live one.
        def raising_lookup(conn, link_id, want="watch", **kw):
            if int(link_id) == 16:
                raise RuntimeError("drill: the cache itself is down")
            return saved_lookup(conn, link_id, want=want, **kw)
        _rc.lookup_cache = raising_lookup
        try:
            status, hdrs, body = request(16)
        finally:
            _rc.lookup_cache = saved_lookup
        self.assertIn(16, resolved_calls,
                      "a cache fault must fall through to the live resolver")
        self.assertEqual(status, 302,
                          f"the live answer must be served on a cache fault "
                          f"(got {status}: {body[:120]})")
        loc = hdrs.get("Location", "")
        self.assertIn("liveanswer16", loc,
                      "the fault fallback must serve the resolver's live URL")
        self.assertNotIn(self.VIEWER, loc + body,
                         "a cache fault must NEVER serve the banked viewer "
                         "URL — this is the exact half-truth the double gate "
                         "exists to prevent")

    @unittest.skipUnless(HAS_VIEWER, _VIEWER_REASON)
    def test_hit_path_connection_count_is_pinned(self):
        # CROWN ORDER qoder14 (2026-11-05): pin the number of distinct sqlite
        # connections ONE cache-hit /api/v1/download request opens, so a later
        # refactor cannot silently add another connect per request. Full audit
        # and per-line provenance: Fast_Fetch/HITPATH_CONNECTIONS.md.
        # Rebased onto main 14d9063 (2026-11-11): the catalog side opens 3 —
        # redact.link_is_adult (own connect), the quality gate
        # (quality_gate_block_reason -> get_db, main's security release),
        # the cache lookup (viewer.py -> get_db) — and the playback-analytics
        # tail opens 1–2 more on the user-state DB: usage_stats.record_event
        # every request, plus accounts_api.state_db's schema check once per
        # process (its _SCHEMA_READY global), so the analytics count is 1
        # when a previous request already warmed it, 2 on a cold process.
        # G3 (2026-12-06): the cache lookup's get_db is now a read-only
        # URI connect (counted as the catalog path after URI
        # normalisation, below), and the hit path opens 3 more on the
        # ops file beside the catalog — the ops read for the lookup
        # (which costs its own existence probe, `ops_db._has_resolved_cache`,
        # plus the read itself), and one short ops write for the
        # fill-hit counter. The branch's
        # shortener tail it counted opens nothing here: shortening runs
        # only for `?via=web` since the 2026-11-06 owner decision. The
        # route does NOT call _ensure_schema on this path,
        # signing_secret() is process-cached, and the limiter is in-memory.
        #
        # The counter wraps the stdlib sqlite3.connect attribute itself, so
        # every module that calls sqlite3.connect (viewer, redact, admin_panel
        # — one shared module object) is observed; a new per-request opener
        # anywhere in the hit path fails THIS pin, not just a viewer.py grep.
        import http.client
        import os
        import tempfile
        import threading

        import ops_db

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(tmp_fd)
        self.addCleanup(os.unlink, tmp_path)
        ops_path = str(ops_db.ops_path(tmp_path))
        self.addCleanup(lambda: os.path.exists(ops_path)
                        and os.unlink(ops_path))
        db = sqlite3.connect(tmp_path)
        db.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, is_18_plus INTEGER DEFAULT 0)")
        db.execute("CREATE TABLE releases (id INTEGER PRIMARY KEY, post_id INTEGER)")
        db.execute("CREATE TABLE download_sources (id INTEGER PRIMARY KEY, release_id INTEGER)")
        db.execute("INSERT INTO posts (id, is_18_plus) VALUES (21, 0)")
        db.execute("INSERT INTO releases (id, post_id) VALUES (21, 21)")
        db.execute("INSERT INTO download_sources (id, release_id) VALUES (21, 21)")
        db.commit()
        db.close()
        # G3: the warm-hit row lives in the ops file, not the ledger.
        with ops_db.ops_write(ledger_path=tmp_path) as ops:
            _rc.init_resolved_cache(ops)
            # The warm-hit row: a genuine direct file inside its horizon.
            ops.execute("INSERT INTO resolved_cache (link_id, url, category, kind,"
                        " resolved_at, reverify_after) VALUES (?,?,'A','file',?,?)",
                        (21, self.PIXELDRAIN_REAL, time.time(), time.time() + 86400))
        # fixture setup done — no setup connect may sit in the count

        saved_db, saved_secret = _viewer.DB_PATH, _viewer._SIGNING_SECRET
        saved_log = _viewer.DashboardHandler.log_message
        _viewer.DB_PATH = tmp_path
        _viewer._SIGNING_SECRET = "conn-count-test-secret"
        _viewer.DashboardHandler.log_message = lambda *a, **k: None

        def restore_globals():
            _viewer.DB_PATH = saved_db
            _viewer._SIGNING_SECRET = saved_secret
            _viewer.DashboardHandler.log_message = saved_log
        self.addCleanup(restore_globals)

        def boom(*a, **k):
            raise AssertionError("the hit path must not reach the live resolver")
        saved_resolve = getattr(_ff, "resolve_live_source")
        _ff.resolve_live_source = boom
        self.addCleanup(setattr, _ff, "resolve_live_source", saved_resolve)

        srv = _viewer.ThreadedHTTPServer(("127.0.0.1", 0), _viewer.DashboardHandler)
        srv.operator = False
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]

        connects = []
        real_connect = sqlite3.connect

        def counting_connect(*a, **k):
            # G3: get_db / ops_read connect by read-only URI
            # (``file:<path>?mode=ro``) — normalise to the plain path so
            # the pin counts files, not connect spellings.
            target = str(a[0] if a else k.get("database", ""))
            if target.startswith("file:"):
                target = target[5:].split("?", 1)[0]
            connects.append(target)
            return real_connect(*a, **k)

        sqlite3.connect = counting_connect
        try:
            token = _redact.mint_token(21, _viewer._SIGNING_SECRET)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", f"/api/v1/download?id={token}&redirect=1",
                         headers={"Host": "127.0.0.1"})
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
        finally:
            sqlite3.connect = real_connect

        self.assertEqual(resp.status, 302,
                         f"the pinned path must be a warm cache hit, not a "
                         f"fallthrough (got {resp.status}: {body[:120]!r})")
        # The catalog side is pinned exactly; the ops side is pinned
        # exactly (the lookup read plus its existence probe, and one
        # short write for the fill-hit counter); the analytics side is
        # pinned as a 1–2 range (state_db's once-per-process schema
        # check), and nothing may connect anywhere else. Changing any
        # of these numbers requires updating HITPATH_CONNECTIONS.md
        # WITH the code change.
        import accounts
        user_state = str(accounts.default_db_path())
        catalog = [p for p in connects if p == tmp_path]
        ops = [p for p in connects if p == ops_path]
        analytics = [p for p in connects if p == user_state]
        self.assertEqual(
            len(catalog), 3,
            "a cache-hit /api/v1/download request opened "
            f"{len(catalog)} catalog connections (pinned 3: adult gate, "
            "quality gate, cache lookup \u2014 see HITPATH_CONNECTIONS.md)")
        self.assertEqual(
            len(ops), 3,
            "a cache-hit /api/v1/download request opened "
            f"{len(ops)} ops connections (pinned 3: the lookup's "
            "existence probe + the lookup read, and the ops write for "
            "the fill-hit counter)")
        self.assertIn(
            len(analytics), (1, 2),
            "the playback-analytics tail must open 1\u20132 user-state "
            "connections (record_event every request + state_db's "
            f"once-per-process schema check), got {len(analytics)}")
        self.assertEqual(
            len(connects), len(catalog) + len(ops) + len(analytics),
            "every counted connect must target the fixture DB, the ops "
            f"DB or the user-state DB, got {connects}")

    def test_kind_gate_expectations(self):
        # THE HANDOFF ASSERTIONS (resolved_cache._derive_kind + fragment
        # handling — qoder12's file, NOT edited here):
        # MARKER REMOVED 2026-11-05: the handoff landed (task #24). It XPASSed
        # first, exactly as the comment predicted — that was the acceptance
        # signal, confirmed by the Crown Prince in the task order.
        import sqlite3 as _sql
        import time as _t
        conn = _sql.connect(":memory:")
        self.addCleanup(conn.close)
        _rc.init_resolved_cache(conn)
        now = _t.time()
        v = self._bank(conn, 10, self.VIEWER, "google_cdn", now)
        self.assertNotEqual(v[2], "file",
                            "an HTML viewer page is not a single-file "
                            "download candidate (order qoder14_viewerA #2)")
        m = self._bank(conn, 11, self.MEGA_KEY, "mega", now)
        self.assertNotEqual(m[2], "file")
        self.assertNotIn("#", m[3],
                         "fragment (mega key) must never be handed out in a "
                         "banked/public play_url (order item 3)")
        hit = _rc.lookup_cache(conn, 10, "download", now=now)
        self.assertIsNone(hit,
                          "/api/v1/download's own gate: a viewer-shaped row "
                          "must not answer the download route")
        # and the real file still passes the same route gate:
        real = self._bank(conn, 12, self.PIXELDRAIN_REAL, "pixeldrain", now)
        self.assertEqual(real[2], "file")
        self.assertIsNotNone(_rc.lookup_cache(conn, 12, "download", now=now))


class TestIpBoundHosts(unittest.TestCase):
    """API-01 (F-01): the proven-IP-bound table — 6 hosts, two layers.

    Every expected value traces to the final-origin map (2026-11-23): the
    same URL answers 200/206 from the Oracle egress and 403/404 from the
    hatch egress. VOE is /16-bound (`i=` embeds the minting /16); the rest
    match exact-IP only — no wider scope was measured. Host first, label
    second, same evidence order as `classify`.
    """

    # Final URLs as the origin map records them.
    STREAMTAPE_URL = "https://12345.tapecontent.net/radosgw/abc/token/file.mp4?expires=1893456000"
    MIXDROP_URL = "https://a.mxcontent.net/v2/xyz.mp4?token=abc"
    VIDHIDE_URL = "https://x.cdn-centaurus.com/hls2/01/123/abc_n/master.m3u8?t=1&s=2&e=129600"
    VOE_URL = "https://y.cloudwindow-route.com/engine/hls2/abc/master.m3u8?t=1&s=2&e=14400&i=92.4"
    PLAYER_URL = "https://cdn30091.asrmo449ddj.com/stream2/cdn/0123456789abcdef0123456789abcdef/sig/index.m3u8"
    MEGA_URL = "https://gfs123.userstorage.mega.co.nz/dl/TOKEN"

    def test_scope_by_service_label_for_the_six_hosts(self):
        self.assertEqual(hc.ip_binding_scope(service="mixdrop"), "ip")
        self.assertEqual(hc.ip_binding_scope(service="pkembed"), "ip")
        self.assertEqual(hc.ip_binding_scope(service="vidhide"), "ip")
        self.assertEqual(hc.ip_binding_scope(service="streamtape"), "ip")
        self.assertEqual(hc.ip_binding_scope(service="voe"), "/16")
        self.assertEqual(hc.ip_binding_scope(service="1xplayer"), "ip")
        self.assertEqual(hc.ip_binding_scope(service="mega"), "ip")

    def test_scope_by_final_url_host_for_the_six_hosts(self):
        self.assertEqual(hc.ip_binding_scope(self.MIXDROP_URL), "ip")
        self.assertEqual(hc.ip_binding_scope(self.VIDHIDE_URL), "ip")
        self.assertEqual(hc.ip_binding_scope(self.STREAMTAPE_URL), "ip")
        self.assertEqual(hc.ip_binding_scope(self.VOE_URL), "/16")
        self.assertEqual(hc.ip_binding_scope(self.PLAYER_URL), "ip")
        self.assertEqual(hc.ip_binding_scope(self.MEGA_URL), "ip")

    def test_proven_not_ip_bound_hosts_have_no_scope(self):
        for service in ("greenmotors", "hubcloud", "hubcloud_10g", "hubcdn",
                        "pixeldrain", "gdrive", "gdflix", "mediafire",
                        "themoviebox", "vidrift", "vidmoly"):
            with self.subTest(service=service):
                self.assertIsNone(hc.ip_binding_scope(service=service))
        self.assertIsNone(hc.ip_binding_scope(
            "https://pixeldrain.com/api/file/s2yMcLkb", "pixeldrain"))
        self.assertIsNone(hc.ip_binding_scope(
            "https://dr1.multidownload.click/d/1?token=x", "greenmotors"))

    def test_host_beats_label_and_label_covers_a_rotated_host(self):
        # A vidrift label cannot unbind an mxcontent URL: the host is evidence.
        self.assertEqual(
            hc.ip_binding_scope(self.MIXDROP_URL, "vidrift"), "ip")
        # A rotated final host keeps the label's verdict.
        self.assertEqual(
            hc.ip_binding_scope("https://cdn.example.test/file.mp4", "voe"),
            "/16")
        self.assertIsNone(
            hc.ip_binding_scope("https://cdn.example.test/file.mp4", "vidrift"))

    def test_attacker_suffix_cannot_imitate_a_bound_host(self):
        self.assertIsNone(hc.ip_binding_scope(
            "https://mxcontent.net.evil.test/v2/x.mp4"))
        self.assertIsNone(hc.ip_binding_scope(
            "https://nottapecontent.net/file.mp4"))

    def test_exact_ip_scope(self):
        self.assertTrue(hc.ip_matches_scope("ip", "203.0.113.7", "203.0.113.7"))
        self.assertFalse(hc.ip_matches_scope("ip", "203.0.113.7", "203.0.113.8"))
        self.assertFalse(hc.ip_matches_scope("ip", "203.0.113.7", ""))
        self.assertFalse(hc.ip_matches_scope("ip", "", "203.0.113.7"))
        self.assertFalse(hc.ip_matches_scope("ip", "not-an-ip", "203.0.113.7"))

    def test_sixteen_scope_is_the_first_two_octets(self):
        self.assertTrue(hc.ip_matches_scope("/16", "92.4.95.252", "92.4.7.19"))
        self.assertTrue(hc.ip_matches_scope("/16", "92.4.95.252", "92.4.95.252"))
        self.assertFalse(hc.ip_matches_scope("/16", "92.4.95.252", "93.4.95.252"))
        self.assertFalse(hc.ip_matches_scope("/16", "92.4.95.252", "92.5.95.252"))

    def test_ipv6_matches_exact_only(self):
        self.assertTrue(hc.ip_matches_scope(
            "ip", "2001:DB8::1", "2001:db8:0:0:0:0:0:1"))
        self.assertFalse(hc.ip_matches_scope(
            "ip", "2001:db8::1", "2001:db8::2"))
        # A /16 scope on IPv6 has no octet meaning: exact only.
        self.assertTrue(hc.ip_matches_scope(
            "/16", "2001:db8::1", "2001:db8::1"))
        self.assertFalse(hc.ip_matches_scope(
            "/16", "2001:db8::1", "2001:db8::2"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
