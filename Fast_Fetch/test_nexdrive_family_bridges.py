#!/usr/bin/env python3
"""Offline tests for the NexDrive-family bridge resolvers (get-everything §2B).

Stdlib only, zero network: every fetch goes through a mocked ``http_get``
and every downstream unwrap through a mocked helper, so no test can knock
on a third party or slow a CI box.

The chains under test are the ones proven live from the Oracle VM egress
on 9 Dec 2026:

* mdrive.sbs (Movies4U bridge): GET ``/mdisk/<id>`` -> 200, mirror list
  with labelled anchors — fastdl.beer ``/embed.php?download=<token>``
  ("G-Direct [Instant]"), filebee.live ``/file/<id>`` ("Filepress
  [G-Drive]"), vcloud.my ``/<id>`` ("V-Cloud [Resumable]"),
  one.vegadrive.app ``/s/<id>`` ("V-Drive [Multi]"), hubcloud.mov and
  gdflix.vip ``/file/<id>``. Sampled mdisk 103727 (Bigg Boss S20E01):
  40 fastdl + 41 filebee + 40 vcloud + 40 vegadrive + 60 hubcloud +
  60 gdflix anchors. Fixtures below are small synthetic pages with the
  same structure — never the recorded 176 KB page.
* vega-city.vip (Zeefliz bridge): GET ``/genxfm<digits>/`` -> 200, the
  same fan-out shape, with a fastdl-family twin (zee-dl.lol
  ``/embed.php?download=``) recognised by shape, not hostname, and a
  vglist.cv bookmark redirect recorded as a redirect, never a file.
* joya9links.com (Joya9tv bridge): GET ``/links/<id>/`` -> 301 ->
  ``/view/<id>`` -> 200, plain ``<li><a href="<mirror>">`` list whose
  anchor text is the URL itself.

    python3 -m pytest Fast_Fetch/test_nexdrive_family_bridges.py -q
    python3 -S Fast_Fetch/test_nexdrive_family_bridges.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.resolve()))

import fast_fetch  # noqa: E402

MDISK_URL = "https://mdrive.sbs/mdisk/103727"
GENXFM_URL = "https://vega-city.vip/genxfm784776524775/"
JOYA_LINKS_URL = "https://joya9tv1.com/links/lk8erbamt8/"
JOYA_VIEW_URL = "https://joya9links.com/view/X3wJBCWx"


def mdisk_page() -> str:
    """Synthetic mdisk page in the live shape (one anchor per host)."""
    return (
        "<html><head><title>Bigg Boss Season 20 {HiNDi-Series} 480p"
        " &#8211; NEX DRIVE</title></head><body>\n"
        '<a href="https://mdrive.sbs/">NEX DRIVE</a>\n'
        '<a href="https://fastdl.beer/embed.php?download=tokFast1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; G-Direct [Instant]</a>\n"
        '<a href="https://filebee.live/file/fpFile1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; Filepress [G-Drive]</a>\n"
        '<a href="https://vcloud.my/vcCloud1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; V-Cloud [Resumable]</a>\n"
        '<a href="https://one.vegadrive.app/s/vdDrive1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; V-Drive [Multi]</a>\n"
        '<a href="https://hubcloud.mov/drive/hcHub1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; HubCloud [10Gbps]</a>\n"
        '<a href="https://new1.gdflix.vip/file/gdFlix1"'
        ' target="_blank" rel="nofollow noopener noreferrer">'
        "&#9889; GDFlix [Google Drive]</a>\n"
        '<a href="https://t.me/movies4u">Telegram</a>\n'
        "</body></html>"
    )


def vegacity_page() -> str:
    """Synthetic vega-city genxfm page in the live shape."""
    return (
        "<html><head><title>Banaras (2026) Hindi Hdts Full Movie 480P"
        " X264 [330Mb] &#8211; Nexdrive.Beer &#8211; Nexdrive</title>"
        "</head><body>\n"
        '<a href="https://zee-dl.lol/embed.php?download=tokZee1"'
        ' target="_blank">&#9889; G-Direct [Instant]</a>\n'
        '<a href="https://zcloud.lat/aarju3tuk_zr_f9"'
        ' target="_blank">&#9889; Zee-Cloud [Resumable]</a>\n'
        '<a href="https://one.vegadrive.app/s/vdDrive2"'
        ' target="_blank">&#9889; V-Drive [Multi]</a>\n'
        '<a href="https://filebee.live/file/fpFile2"'
        ' target="_blank">&#9889; Filepress [G-Drive]</a>\n'
        '<a href="https://vglist.cv" target="_blank">VgList.cv</a>\n'
        "</body></html>"
    )


def joya_view_page() -> str:
    """Synthetic joya9links view page in the live shape: bare-URL anchors."""
    return (
        "<html><head><title>View Links</title></head><body>\n"
        '<ul class="px-4 py-6 list-none bg-gray-100 rounded-lg">\n'
        '<li class="py-2 border-b"><a href="https://gdxfiles.com/file/gdX1"'
        ' class="break-words" rel="nofollow noopener" target="_blank">'
        "https://gdxfiles.com/file/gdX1</a></li>\n"
        '<li class="py-2 border-b"><a href="https://new1.gdflix.vip/file/gdFlix2"'
        ' class="break-words" rel="nofollow noopener" target="_blank">'
        "https://new1.gdflix.vip/file/gdFlix2</a></li>\n"
        '<li class="py-2 border-b"><a href="https://new4.filepress.lat/file/fpFile3"'
        ' class="break-words" rel="nofollow noopener" target="_blank">'
        "https://new4.filepress.lat/file/fpFile3</a></li>\n"
        '<li class="py-2 border-b"><a'
        ' href="https://new3.multicloudlinks.com/view/mcView1"'
        ' class="break-words" rel="nofollow noopener" target="_blank">'
        "https://new3.multicloudlinks.com/view/mcView1</a></li>\n"
        "</ul></body></html>"
    )


class NexdriveFamilyBridgeTests(unittest.TestCase):
    def _unwrap_mocks(self, **overrides):
        """Default mocked downstream unwrappers; ``overrides`` replace any."""
        defaults = {
            "unwrap_fastdl": (
                "https://video-downloads.googleusercontent.com/file/fd1",
                "tokFast1", 1),
            "unwrap_vcloud": [("V-Cloud [FSL Cloudflare R2]", "fsl_r2",
                               "https://r2.dev/vc1", 0)],
            "unwrap_vegadrive": (
                "https://one.vegadrive.me/d/vdDrive1/skyd", "vdDrive1", 0),
            "unwrap_filepress": (
                "https://filebee.live/file/fpFile1", "fpFile1", 0),
            "unwrap_hubcloud": (
                "https://video-downloads.googleusercontent.com/file/hc1",
                "google_cdn", 1),
            "unwrap_gdflix": (
                "https://video-downloads.googleusercontent.com/file/gd1",
                "gdFlix1", 1),
            "unwrap_pixeldrain": (
                "https://pixeldrain.com/api/file/pd1", "pd1", 0),
            "unwrap_multicloudlinks": None,
        }
        defaults.update(overrides)
        patches = []
        for name, value in defaults.items():
            patches.append(mock.patch.object(
                fast_fetch, name, return_value=value))
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])

    def test_extract_anchors_drops_self_links_and_noise(self):
        anchors = fast_fetch.extract_bridge_mirror_anchors(
            mdisk_page(), bridge_host="mdrive.sbs")
        hrefs = [h for h, _ in anchors]
        self.assertEqual(len(anchors), 6)
        self.assertTrue(all("mdrive.sbs" not in h for h in hrefs))
        self.assertTrue(all("t.me" not in h for h in hrefs))
        self.assertEqual(anchors[0][1], "⚡ G-Direct [Instant]")

    def test_extract_anchors_dedupes_and_keeps_bare_url_label(self):
        anchors = fast_fetch.extract_bridge_mirror_anchors(
            joya_view_page(), bridge_host="joya9links.com")
        self.assertEqual(len(anchors), 4)
        self.assertEqual(anchors[0][0], "https://gdxfiles.com/file/gdX1")
        self.assertEqual(anchors[0][1], "https://gdxfiles.com/file/gdX1")

    def test_vegacity_entry_point_fans_out(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, GENXFM_URL, vegacity_page())):
            sources = fast_fetch.unwrap_vegacity(GENXFM_URL)
        self.assertEqual(len(sources), 5)
        by_service = {s["service"]: s for s in sources}
        self.assertEqual(by_service["fastdl"]["source_url"],
                         "https://zee-dl.lol/embed.php?download=tokZee1")
        self.assertEqual(by_service["zcloud"]["final_url"],
                         "https://zcloud.lat/aarju3tuk_zr_f9")
        self.assertEqual(by_service["vegadrive"]["final_url"],
                         "https://one.vegadrive.me/d/vdDrive1/skyd")
        self.assertEqual(by_service["filepress"]["final_url"],
                         "https://filebee.live/file/fpFile1")
        self.assertEqual(by_service["vglist"]["source_name"],
                         "VgList [Redirect]")
        for s in sources:
            self.assertNotEqual(
                s["source_url"].split("/")[2], "vega-city.vip",
                "no self-link may survive as a source")

    def test_joya_entry_point_follows_redirect_and_fans_out(self):
        self._unwrap_mocks()
        # http_get follows the /links/<id>/ 301 to the /view/<id> page.
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, JOYA_VIEW_URL, joya_view_page())):
            sources = fast_fetch.unwrap_joya9links(JOYA_LINKS_URL)
        self.assertEqual(len(sources), 4)
        by_service = {s["service"]: s for s in sources}
        self.assertEqual(by_service["gdxfiles"]["final_url"],
                         "https://gdxfiles.com/file/gdX1")
        self.assertEqual(by_service["gdflix"]["final_url"],
                         "https://video-downloads.googleusercontent.com/file/gd1")
        self.assertEqual(by_service["filepress"]["final_url"],
                         "https://filebee.live/file/fpFile1")
        self.assertEqual(by_service["multicloud"]["final_url"],
                         "https://new3.multicloudlinks.com/view/mcView1")
        for s in sources:
            self.assertNotEqual(
                s["source_url"].split("/")[2], "joya9links.com",
                "no self-link may survive as a source")

    def test_mdrive_fans_out_all_six_hosts(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, MDISK_URL, mdisk_page())):
            sources = fast_fetch.unwrap_mdrive(MDISK_URL)
        self.assertEqual(len(sources), 6)
        by_service = {}
        for s in sources:
            by_service.setdefault(s["service"], []).append(s)
        self.assertEqual(by_service["fastdl"][0]["final_url"],
                         "https://video-downloads.googleusercontent.com/file/fd1")
        self.assertEqual(by_service["fastdl"][0]["resource_id"], "tokFast1")
        self.assertEqual(by_service["fastdl"][0]["is_temporary"], 1)
        self.assertEqual(by_service["fsl_r2"][0]["final_url"],
                         "https://r2.dev/vc1")
        self.assertEqual(by_service["vegadrive"][0]["final_url"],
                         "https://one.vegadrive.me/d/vdDrive1/skyd")
        self.assertEqual(by_service["filepress"][0]["final_url"],
                         "https://filebee.live/file/fpFile1")
        self.assertEqual(by_service["google_cdn"][0]["final_url"],
                         "https://video-downloads.googleusercontent.com/file/hc1")
        self.assertEqual(by_service["gdflix"][0]["final_url"],
                         "https://video-downloads.googleusercontent.com/file/gd1")
        for s in sources:
            self.assertNotEqual(
                s["source_url"].split("/")[2], "mdrive.sbs",
                "no self-link may survive as a source")

    def test_vegacity_fastdl_shape_twin_and_vglist_redirect(self):
        self._unwrap_mocks()
        anchors = fast_fetch.extract_bridge_mirror_anchors(
            vegacity_page(), bridge_host="vega-city.vip")
        sources = fast_fetch.resolve_nexdrive_family_anchors(anchors)
        self.assertEqual(len(sources), 5)
        by_service = {s["service"]: s for s in sources}
        # zee-dl.lol/embed.php?download= takes the fastdl path by shape.
        self.assertIn("fastdl", by_service)
        self.assertEqual(
            by_service["fastdl"]["source_url"],
            "https://zee-dl.lol/embed.php?download=tokZee1")
        # zcloud.lat has no resolver: recorded as-is, domain as service.
        self.assertEqual(by_service["zcloud"]["final_url"],
                         "https://zcloud.lat/aarju3tuk_zr_f9")
        self.assertEqual(by_service["zcloud"]["is_temporary"], 0)
        # vglist.cv is a redirect record, never a file.
        self.assertEqual(by_service["vglist"]["source_name"],
                         "VgList [Redirect]")
        self.assertEqual(by_service["vglist"]["final_url"],
                         "https://vglist.cv")

    def test_joya_view_page_fans_out_with_multicloud_fallback(self):
        self._unwrap_mocks()
        anchors = fast_fetch.extract_bridge_mirror_anchors(
            joya_view_page(), bridge_host="joya9links.com")
        sources = fast_fetch.resolve_nexdrive_family_anchors(anchors)
        self.assertEqual(len(sources), 4)
        by_service = {s["service"]: s for s in sources}
        # gdxfiles has no resolver: as-is, domain as service.
        self.assertEqual(by_service["gdxfiles"]["final_url"],
                         "https://gdxfiles.com/file/gdX1")
        self.assertEqual(by_service["gdflix"]["final_url"],
                         "https://video-downloads.googleusercontent.com/file/gd1")
        self.assertEqual(by_service["filepress"]["final_url"],
                         "https://filebee.live/file/fpFile1")
        # multicloudlinks returned None in the mocks: as-is fallback.
        self.assertEqual(by_service["multicloud"]["final_url"],
                         "https://new3.multicloudlinks.com/view/mcView1")
        self.assertEqual(by_service["multicloud"]["is_temporary"], 0)

    def test_joya_multicloud_player_resolves_when_present(self):
        mc = {"source_name": "⚡ MultiCloud [Direct]",
              "service": "multicloud", "resource_id": "mcView1",
              "source_url": "https://new3.multicloudlinks.com/view/mcView1",
              "final_url": "https://dr1.multidownload.click/d/ab12cd34",
              "is_temporary": 1, "expires_at": None}
        self._unwrap_mocks(unwrap_multicloudlinks=mc)
        anchors = fast_fetch.extract_bridge_mirror_anchors(
            joya_view_page(), bridge_host="joya9links.com")
        sources = fast_fetch.resolve_nexdrive_family_anchors(anchors)
        by_service = {s["service"]: s for s in sources}
        self.assertEqual(by_service["multicloud"]["final_url"],
                         "https://dr1.multidownload.click/d/ab12cd34")
        self.assertEqual(by_service["multicloud"]["is_temporary"], 1)

    def test_vegacity_dead_page_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(0, GENXFM_URL, "")):
            sources = fast_fetch.unwrap_vegacity(GENXFM_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "vegacity")
        self.assertEqual(sources[0]["final_url"], GENXFM_URL)
        self.assertEqual(sources[0]["is_temporary"], 0)

    def test_joya_dead_page_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(0, JOYA_LINKS_URL, "")):
            sources = fast_fetch.unwrap_joya9links(JOYA_LINKS_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "joya9links")
        self.assertEqual(sources[0]["final_url"], JOYA_LINKS_URL)
        self.assertEqual(sources[0]["is_temporary"], 0)

    def test_mdrive_dead_page_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(0, MDISK_URL, "")):
            sources = fast_fetch.unwrap_mdrive(MDISK_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "mdrive")
        self.assertEqual(sources[0]["final_url"], MDISK_URL)
        self.assertEqual(sources[0]["is_temporary"], 0)

    def test_vegacity_empty_mirror_list_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, GENXFM_URL,
                              "<html><body>no mirrors here</body></html>")):
            sources = fast_fetch.unwrap_vegacity(GENXFM_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "vegacity")
        self.assertEqual(sources[0]["final_url"], GENXFM_URL)

    def test_joya_empty_mirror_list_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, JOYA_VIEW_URL,
                              "<html><body>no mirrors here</body></html>")):
            sources = fast_fetch.unwrap_joya9links(JOYA_LINKS_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "joya9links")
        self.assertEqual(sources[0]["final_url"], JOYA_LINKS_URL)

    def test_mdrive_empty_mirror_list_returns_bridge_fallback(self):
        self._unwrap_mocks()
        with mock.patch.object(
                fast_fetch, "http_get",
                return_value=(200, MDISK_URL,
                              "<html><body>no mirrors here</body></html>")):
            sources = fast_fetch.unwrap_mdrive(MDISK_URL)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "mdrive")
        self.assertEqual(sources[0]["final_url"], MDISK_URL)

    def test_pixeldrain_anchor_unwraps(self):
        self._unwrap_mocks()
        sources = fast_fetch.resolve_nexdrive_family_anchors(
            [("https://pixeldrain.com/u/pd1", "PixelDrain Mirror")])
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["service"], "pixeldrain")
        self.assertEqual(sources[0]["final_url"],
                         "https://pixeldrain.com/api/file/pd1")

    def test_vegacity_is_bridge_url(self):
        self.assertTrue(fast_fetch.is_bridge_url(
            "https://vega-city.vip/genxfm784776524775/"))
        self.assertFalse(fast_fetch.is_bridge_url(
            "https://video-downloads.googleusercontent.com/file/fd1"))

    def test_joya9links_is_bridge_url(self):
        self.assertTrue(fast_fetch.is_bridge_url(
            "https://joya9links.com/view/X3wJBCWx"))
        self.assertTrue(fast_fetch.is_bridge_url(
            "https://joya9tv1.com/links/lk8erbamt8/"))
        self.assertFalse(fast_fetch.is_bridge_url(
            "https://video-downloads.googleusercontent.com/file/fd1"))

    def test_mdrive_and_dotflix_are_bridge_urls(self):
        self.assertTrue(fast_fetch.is_bridge_url(
            "https://mdrive.sbs/mdisk/103727"))
        self.assertTrue(fast_fetch.is_bridge_url(
            "https://dt2.dotflix.website/share/B4950725"))
        self.assertFalse(fast_fetch.is_bridge_url(
            "https://video-downloads.googleusercontent.com/file/fd1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
