#!/usr/bin/env python3
"""
Offline tests for host_resolvers.py — no live socket, no database, no pip.

The fixtures are real: `PACKED_PAGE` is the mxdrop embed HTML for
`/e/7kk0mpgdsmoqd4` as fetched from this host on 2026-10-28 (the packer call is
verbatim, the surrounding markup reduced to what the unpacker has to survive),
and `UNPACKED_CONFIG` is what the packer's own loop produces for it.
`PK_PACKED_PAGE` is the same for `/embed-g64v61whic26.html` on pkembed.site —
whole, including its base-36 packer call, so the unpacker is tested against the
bytes the host actually served. The stale signature case is the response the
CDN actually returns for an expired `e`.

Every request goes through an injected `fetch`, so the network code is covered
by calling the real functions with a fake transport, never by monkey-patching a
call away. `socket.socket` is replaced with a raiser so an accidental live
request fails the run instead of passing it.
"""

from __future__ import annotations

import io
import base64
import gzip
import hashlib
import json
import runpy
import socket
import ssl
import sys
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Fast_Fetch/ too: host_resolvers imports warp_proxy from there.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import host_resolvers as hr  # noqa: E402


class _NoLiveSocket:
    def __init__(self, *a, **k):
        raise AssertionError("test attempted a live socket")


socket.socket = _NoLiveSocket  # type: ignore[attr-defined]


@contextmanager
def silenced():
    out, err = sys.stdout, sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()
    try:
        yield sys.stdout
    finally:
        sys.stdout, sys.stderr = out, err


PACKED_PAGE = """<html><head><title>MXDrop</title></head><body>
<div id="video-holder"></div>
<script type="text/javascript">
eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w...
}('1.26="//2.5.4/25/24.23";1.22=" ";1.21="//2.5.4/20/19.3?18=17&16=15&14=13";1.12="11.3";1.10="2";1.9="";1.8=0;1.7="";1.6="";',10,27,'|MDCore|n1sxu2vld|mp4|net|mxcontent|referrer|adTagUrl|chromeInject|remotesub|vserver|1556c1dc1420032a1cb272746a51ce74|vfile|1793145991|_t|1793165221|e|48AjKsiDaW4sYoHGdYvQiA|s|7kk0mpgdsmoqd4|v2|wurl|furl|jpg|7kk0mpgdsmoqd4_4x4|thumbs|poster'.split('|'),0,{}))
</script>
</body></html>"""

UNPACKED_CONFIG = (
    'MDCore.poster="//n1sxu2vld.mxcontent.net/thumbs/7kk0mpgdsmoqd4_4x4.jpg";'
    'MDCore.furl=" ";'
    'MDCore.wurl="//n1sxu2vld.mxcontent.net/v2/7kk0mpgdsmoqd4.mp4'
    '?s=48AjKsiDaW4sYoHGdYvQiA&e=1793165221&_t=1793145991";'
    'MDCore.vfile="1556c1dc1420032a1cb272746a51ce74.mp4";'
    'MDCore.vserver="n1sxu2vld";MDCore.remotesub="";MDCore.chromeInject=0;'
    'MDCore.adTagUrl="";MDCore.referrer="";')

WURL = ("https://n1sxu2vld.mxcontent.net/v2/7kk0mpgdsmoqd4.mp4"
        "?s=48AjKsiDaW4sYoHGdYvQiA&e=1793165221&_t=1793145991")
EMBED = "https://mxdrop.to/e/7kk0mpgdsmoqd4"
POSTER = "https://n1sxu2vld.mxcontent.net/thumbs/7kk0mpgdsmoqd4_4x4.jpg"

PK_PACKED_PAGE = """<html><head><title>pkembed</title></head><body>
<div id="vplayer" style="width:100%;height:100%;"></div>
<script type='text/javascript'>eval(function(p,a,c,k,e,d){while(c--)if(k[c])p=p.replace(new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}('$(\\'#1f\\').4g(\\'<q 4f="1t" 4e="11:j%; z:j%;" 4d="4c"><20 x="2://1e.1d.1c/v/1b/1a/4b/l.r?t=4a-49&s=13&e=1z&v=14&1y=1x&i=0.3" 1w="q/r" 1v="48 47 1u"><20 x="2://1e.1d.1c/v/1b/1a/46/n.r?t=45&s=13&e=1z&v=14&1y=1x&i=0.3" 1w="q/r" 1v="44 43 1u"> </q>\\');12 b=42(\\'1t\\',{41:{40:\\'2://1e.1d.1c/i/1b/1a/1i.3z\\',3y:\\'3x\\',3w:a,3v:{3u:a,3t:5,3s:19},3r:{3q:a,3p:[{3o:\\'2://w.u\\',3n:\\'3m\\'}]},3l:a,3k:19,3j:{1r:a},},3i:(1s)=>{1s.3h=19},3g:{3f:a,3e:[{9:\\'3d\\',8:\\'\\'},{9:\\'p\\',8:\\'2://6.g.f/6?d=c\\',o:y},{9:\\'p\\',8:\\'2://6.g.f/6?d=c\\',o:3c},{9:\\'p\\',8:\\'2://6.g.f/6?d=c\\',o:3b},{9:\\'p\\',8:\\'2://6.g.f/6?d=c\\',o:3a},{9:\\'39\\',8:\\'2://6.g.f/6?d=c\\'}]},});12 16,17;b.18(\\'1h\\',7(){1p()});b.18(\\'38\\',7(){$(\\'k.1o\\').1r()});b.18(\\'37\\',7(1q){15(5>0&&1q>=5&&17!=1){17=1;$(\\'k.36\\').35(\\'34\\')}});7 1p(){$(\\'k.1o\\').33();15(16)32;16=1;m=0;15(31.30==1){m=1}$.2z(\\'2://w.u/2y?1j=2x&2w=14&2v=13-2u&2t=1&m=\\'+m,7(1n){$(\\'#2s\\').2r(1n)})}7 2q(){2p(\\'2o\\').2n();12 $h=$("<k />").1m({2m:"2l",11:"j%",z:"j%",2k:0,1k:0,1l:2j,2i:"2h(10%, 10%, 10%, 0.4)","2g-2f":"2e"});$("<2d />").1m({11:"y%",z:"y%",1l:2c,"2b-1k":"2a"}).29({\\'x\\':\\'2://w.u/?1j=28&27=1i\\',\\'26\\':\\'0\\',\\'25\\':\\'24\\'}).1g($h);$h.23(7(){$(22).21();b.1h()});$h.1g($(\\'#1f\\'))}',36,161,'||https||||vast|function|vastTag|roll|true|player|1472528|spot_id||xyz|yomeno|dd||100|div||adb||timer|midRoll|video|mp4|||net||vkplus|src|60|height||width|var|1793148018|77081502|if|vvplay|vvad|on|false|00002|01|site|vkpluscdn|plus1|vplayer|appendTo|play|g64v61whic26|op|top|zIndex|css|data|video_ad|doPlay|currentTime|show|request|fplayer|kbps|title|type|3000|sp|43200|source|remove|this|click|no|scrolling|frameborder|file_code|upload_srt|prop|50px|margin|1000001|iframe|center|align|text|rgba|background|1000000|left|absolute|position|pause|vjsplayer|videojs|showCCform|html|fviews|embed|796a58cbca5e373b628b4f97be6ace2e|hash|view_id|view|dl|get|adbon|window|return|hide|slow|fadeIn|video_ad_fadein|timeupdate|ended|postRoll|1500|900|300|preRoll|adList|allowVPAID|vastOptions|withCredentials|onBeforeXMLHttpRequest|controlForwardBackward|allowTheatre|playbackRateEnabled|VkPlus|label|href|links|controls|contextMenu|animated|autoHideTimeout|autoHide|controlBar|playButtonShowing|auto|preload|jpg|posterImage|layoutControls|fluidPlayer|562|480p|BqXY2lCE5L77IMC9sybLm7pa1NHMqtCctY4RKPSO9ug|g64v61whic26_n|326|360p|fqbbp3Q|KHH6I0tMZ1p4B6gjpVUIrfGYldCDbEHRVS4|g64v61whic26_l|anonymous|crossOrigin|style|id|append'.split('|')))
</script>
</body></html>"""

PK_EMBED = "https://pkembed.site/embed-g64v61whic26.html"
PK_BARE_EMBED = "https://pkembed.site/zp8vd43rpa80.html"
PK_L_MP4 = ("https://plus1.vkpluscdn.site/v/01/00002/g64v61whic26_l/l.mp4"
            "?t=KHH6I0tMZ1p4B6gjpVUIrfGYldCDbEHRVS4-fqbbp3Q&s=1793148018&e=43200"
            "&v=77081502&sp=3000&i=0.3")
PK_N_MP4 = ("https://plus1.vkpluscdn.site/v/01/00002/g64v61whic26_n/n.mp4"
            "?t=BqXY2lCE5L77IMC9sybLm7pa1NHMqtCctY4RKPSO9ug&s=1793148018&e=43200"
            "&v=77081502&sp=3000&i=0.3")
PK_POSTER = "https://plus1.vkpluscdn.site/i/01/00002/g64v61whic26.jpg"

# The other CDN the same host was measured on (owner, 2026-10-28): a rendition
# list must accept either hostname, because the payload names it and we do not.
VKCDN5_CONFIG = (
    '\'<video id="fplayer"><source '
    'src="https://stoplus.vkcdn5.com/v/01/00002/fi_l/l.mp4'
    '?t=sig&s=1793147688&e=43200&v=77&sp=3000&i=0.3" '
    'type="video/mp4" title="480p 658 kbps"> </video>\';')

# Google Drive, as the owner measured it live on 2026-10-28 against a real
# animahd.com episode id: the download endpoint answers a large file with this
# "Virus scan warning" page, and the form it publishes is what replayed with a
# Range header returns 206, `Content-Range bytes 0-511/253161185` and body bytes
# starting `1A 45 DF A3` under `Content-Type: application/octet-stream`.
GD_FILE_ID = "1BvFM6gGdKlXkL8d5sJ7hQ9wZ3tR2yP4c"
GD_DOWNLOAD_PAGE = f"https://drive.google.com/uc?export=download&id={GD_FILE_ID}"
GD_UUID = "8c9f0d2e-1c4a-4a55-9b23-2a1a2b3c4d5e"
GD_REPLAY = ("https://drive.usercontent.google.com/download?"
             f"id={GD_FILE_ID}&export=download&confirm=t&uuid={GD_UUID}")
GD_INTERSTITIAL = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>animahd-ep-01.mkv - Google Drive</title></head><body>
<div class="drive-file-msg-title">Can't view this file in Preview</div>
<form id="download-form" action="https://drive.usercontent.google.com/download" method="get">
  <input type="hidden" name="id" value="{GD_FILE_ID}">
  <input type="hidden" name="export" value="download">
  <input type="hidden" name="confirm" value="t">
  <input type="hidden" name="uuid" value="{GD_UUID}">
  <input id="downloadButton" type="submit" class="ldl43c" value="Download anyway">
</form></body></html>"""
# What a private file answers instead: the same endpoint, a sign-in wall, and no
# form that would ever lead to bytes.
GD_SIGNIN_WALL = """<!DOCTYPE html><html><head><title>Sign in</title></head>
<body><form action="https://accounts.google.com/ServiceLogin" method="get">
<input type="hidden" name="continue" value="https://drive.google.com/uc">
</form></body></html>"""
GD_MKV_HEAD = b"\x1a\x45\xdf\xa3\x01\x00\x00\x00\x00\x00\x00\x1f\x42\x82\x45\x9c"

# AnimaHD's own player, as saved from this host on 2026-10-28 into
# /tmp/animahd_player_194_0.html (84,066 bytes) and
# /tmp/animahd_secure_194_0.html (57,526 bytes) for file id
# `10i-vf0OzJqDkR0-a7MpPWKI0qERYAOp1` (Naruto Shippuden S01E01). What is kept
# below is each page's own markup verbatim, reduced to what the resolver has to
# read; the redirect literal, the `<source>` tag and the quota wording are the
# bytes the hosts served. The `eid` is real; the `token` is its first 64
# characters — the live value runs to 2,732 characters and is this host's
# per-load secret, which the resolver is not allowed to need. Replaying the
# saved chain answered 206, `video/x-matroska`,
# `Content-Range bytes 0-511/253161185`, EBML magic, with no Referer sent.
AH_FILE_ID = "10i-vf0OzJqDkR0-a7MpPWKI0qERYAOp1"
AH_PLAYER_URL = f"https://animahd.com/player/?file_id={AH_FILE_ID}&show_id=194&ep=0"
AH_EID = ("MjAyMTc4M2M2Nzc3MjE1ZTZiNWI2MDU1N2E0MzIxM2M3MDI2NWM2MTQxNDY1YTU4"
          "MjE2MDU0NDM0ODUwNWU2MTIw")
AH_TOKEN = "Njg3MDIzMjgzZjcyM2Y3MjIxNTA0YjI1NzM1ZjYxNGIyMDVmMjkyOTdhNzY2MzVjN2E3"
AH_WORKER_URL = ("https://cdndirectstreamwithoutbreaking.animahd011.workers.dev/"
                 f"?eid={AH_EID}&token={AH_TOKEN}&v=0&ext=.mp4")
AH_SECURE_URL = f"https://theultimateanimehub.animahd.fun/?id={AH_FILE_ID}"
AH_PLAYER_PAGE = """<!DOCTYPE html><html><head><title>ANIMAHD</title></head><body>
<div class="cinema-deck-frame">
    <div class="animesuki-loader"><span></span><span></span><span></span></div>
    <div class="loading-text-anim">Connecting to Secure Player...</div>
</div>

<script>
document.addEventListener('DOMContentLoaded', () => {
    const targetStreamUrl = "https://theultimateanimehub.animahd.fun/?id=10i-vf0OzJqDkR0-a7MpPWKI0qERYAOp1";

    if (targetStreamUrl) {
        // Use location.replace() so users don't get trapped in a back-button loop
        setTimeout(() => {
            window.location.replace(targetStreamUrl);
        }, 800); // 800ms delay to allow the animation to display smoothly
    }
});
</script>
</body></html>"""
AH_SECURE_PAGE = """<!DOCTYPE html><html><head>
<title>[ANIMAHD.COM] S01E01 Naruto Shippuden.mkv</title></head><body>
<video id="player" playsinline controls preload="metadata">
    <source src="%(worker)s" type="video/mp4" onerror="window.handleVideoError()" />
</video>
<script>
    function handleVideoError() {
        container.innerHTML = '<h3>Stream Locked by Google</h3>'
            + '<p>The API limit has been reached. Auto-switching to the Alternative '
            + 'Player in 3 seconds...</p>';
        window.location.href = '?eid=%(eid)s&fallback=1';
    }
    window.proxyDownloadUrl = '%(worker)s&filename=%%5BANIMAHD.COM%%5D.mkv&v=0';
</script>
</body></html>""" % {"worker": AH_WORKER_URL, "eid": AH_EID}
AH_WORKER_HEAD = b"\x1a\x45\xdf\xa3\x01\x00\x00\x00\x00\x00\x00\x1f\x42\x82\x45\x9c"



class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, url="https://x.test/"):
        self.status = status
        self._body = body if isinstance(body, bytes) else str(body).encode()
        self.headers = dict(headers or {})
        self.url = url

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def getheaders(self):
        return list(self.headers.items())

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def scripted_fetch(script):
    """
    A `fetch(url, headers, timeout, method, follow, data)` stand-in.

    `script` maps a URL (or the substring a URL must contain) to either a
    (status, body, headers) triple or an Exception to raise.
    """
    calls = []
    kw_calls = []

    def fetch(url, headers=None, timeout=None, method="GET", follow=True, data=None,
              transport_retries=None):
        calls.append((url, headers or {}, method))
        kw_calls.append({"timeout": timeout,
                         "transport_retries": transport_retries})
        for key, value in script.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                status, body, extra = value
                merged = {"content-type": "text/html"}
                merged.update(extra or {})
                return status, body, merged, url
        return 404, b"", {"content-type": "text/html"}, url
    fetch.calls = calls                                    # type: ignore[attr-defined]
    fetch.kw_calls = kw_calls                              # type: ignore[attr-defined]
    return fetch


# ---------------------------------------------------------------------------
# The packer
# ---------------------------------------------------------------------------

class TestBaseConversion(unittest.TestCase):
    def test_zero_is_the_first_digit(self):
        self.assertEqual(hr.to_base(0, 10), "0")

    def test_decimal_and_radix62(self):
        self.assertEqual(hr.to_base(9, 10), "9")
        self.assertEqual(hr.to_base(27, 10), "27")
        self.assertEqual(hr.to_base(35, 62), "z")
        self.assertEqual(hr.to_base(61, 62), "Z")
        self.assertEqual(hr.to_base(62, 62), "10")

    def test_unsupported_radix_is_refused(self):
        for base in (1, len(hr.BASE_ALPHABET) + 1):
            with self.assertRaises(ValueError):
                hr.to_base(5, base)


class TestUnpacker(unittest.TestCase):
    def test_real_page_unpacks_to_the_stored_config(self):
        self.assertEqual(hr.find_packed_config(PACKED_PAGE), UNPACKED_CONFIG)

    def test_page_without_a_packer_yields_nothing(self):
        self.assertEqual(hr.find_packed_config("<html><body>no script</body></html>"), "")
        self.assertEqual(hr.find_packed_config(""), "")

    def test_digits_inside_an_inserted_value_are_not_re_read(self):
        # Index 12 of this key list is a hash made of digits; the packer walks
        # highest-first, so "13" must survive the substitution of "12".
        keys = [""] * 14
        keys[13] = "TAIL"
        keys[12] = "9e1462c13"
        out = hr.unpack_packed_js('a="12";b="13"', 10, 14, keys)
        self.assertEqual(out, 'a="9e1462c13";b="TAIL"')

    def test_empty_key_slots_are_skipped(self):
        self.assertEqual(hr.unpack_packed_js("1 2 3", 10, 3, ["", "x", ""]), "x 2 3")

    def test_count_larger_than_the_keylist_is_bounded(self):
        self.assertEqual(hr.unpack_packed_js("1 9", 10, 99, ["", "x"]), "x 9")


class TestConfigParsing(unittest.TestCase):
    def test_string_fields(self):
        fields = hr.parse_mdcore(UNPACKED_CONFIG)
        self.assertEqual(fields["vfile"], "1556c1dc1420032a1cb272746a51ce74.mp4")
        self.assertEqual(fields["vserver"], "n1sxu2vld")
        self.assertEqual(fields["poster"], POSTER.replace("https:", ""))

    def test_array_field_parsed_as_json_pairs(self):
        fields = hr.parse_mdcore('MDCore.sublangs=[["English","//h/en.vtt"]];')
        self.assertEqual(fields["sublangs"], [("English", "//h/en.vtt")])

    def test_array_field_parsed_by_regex_when_json_is_malformed(self):
        fields = hr.parse_mdcore('MDCore.sublangs=[["Hindi","//h/hi.vtt",],];')
        self.assertEqual(fields["sublangs"], [("Hindi", "//h/hi.vtt")])

    def test_array_field_with_no_pairs_is_dropped(self):
        self.assertNotIn("sublangs", hr.parse_mdcore("MDCore.sublangs=[oops];"))

    def test_scalar_array_is_dropped(self):
        self.assertNotIn("flags", hr.parse_mdcore("MDCore.flags=[1,2];"))

    def test_absolutize_forms(self):
        self.assertEqual(hr.absolutize("//h/a"), "https://h/a")
        self.assertEqual(hr.absolutize("https://h/a"), "https://h/a")
        self.assertEqual(hr.absolutize("  "), "")


class TestExpiryAndSigning(unittest.TestCase):
    def test_expiry_is_read_from_the_signed_query(self):
        expires_at, delta = hr.expiry_from_url(WURL)
        self.assertEqual(expires_at, 1793165221)
        self.assertIsInstance(delta, int)

    def test_alternative_expiry_names(self):
        self.assertEqual(hr.expiry_from_url("https://h/f?expires=1793165221")[0], 1793165221)
        self.assertEqual(hr.expiry_from_url("https://h/f?exp=1793165221")[0], 1793165221)

    def test_missing_or_silly_expiry_is_none(self):
        self.assertEqual(hr.expiry_from_url("https://h/f"), (None, None))
        self.assertEqual(hr.expiry_from_url("https://h/f?e=abc"), (None, None))
        self.assertEqual(hr.expiry_from_url("https://h/f?e=123"), (None, None))

    def test_signature_params_are_masked(self):
        self.assertEqual(hr.signature_params(WURL),
                         {"_t": "present", "e": "present", "s": "present"})
        self.assertEqual(hr.signature_params(""), {})


class TestEmbedRecognition(unittest.TestCase):
    def test_mxdrop_embed_shapes(self):
        for url in (EMBED, "//mxdrop.top/e/abc123", "https://mxdrop.to/embed/abc",
                    "https://mxdrop.to/e/abc/"):
            self.assertTrue(hr.is_mxdrop_embed(url), url)

    def test_mxdrop_catalog_tlds_are_recognised(self):
        # 2026-11-22: the catalog stores mixdrop rows on eight TLDs the old
        # allowlist did not cover (mixdrop.co 27,046, .is 2,583, .gl 412,
        # .vc 239, .ch 83, .ps 57, .cv 5, .ms 1 — 30,426 rows). The recogniser
        # must accept them or the sweep leaves those rows no_verdict. This
        # exercises the REAL is_mxdrop_embed, not a mock: reverting the
        # allowlist fails it.
        for tld in ("co", "is", "gl", "vc", "ch", "ps", "cv", "ms"):
            url = f"https://mixdrop.{tld}/e/abc123"
            self.assertTrue(hr.is_mxdrop_embed(url), url)
        # A look-alike that merely contains the word is still rejected.
        self.assertFalse(hr.is_mxdrop_embed("https://mixdropjmk.pw/e/abc123"))

    def test_other_hosts_and_paths_are_not_mxdrop(self):
        for url in ("https://pkembed.site/e/abc", "https://notmxdrop.to/e/abc",
                    "https://mxdrop.to/other/abc", "https://mxdrop.to/", ""):
            self.assertFalse(hr.is_mxdrop_embed(url), url)


# ---------------------------------------------------------------------------
# The transport seam
# ---------------------------------------------------------------------------

# http_request used to BE the urllib transport; since the 2026-11-23
# keep-alive change it delegates HTTP(S) to the shared pool and the
# urllib body lives in _http_request_urllib (the fallback for
# non-HTTP(S) URLs). These tests pin the urllib path through that
# name; http_request-through-the-pool is covered by
# test_http_keepalive.py.

class TestTransport(unittest.TestCase):
    def test_urllib_request_returns_the_response_shape(self):
        def fake_open(request, timeout, follow=True):
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("User-agent"), hr.USER_AGENT)
            self.assertIsNone(request.get_header("Referer"))
            self.assertEqual(timeout, 5)
            self.assertTrue(follow)
            return FakeResponse(200, "ok", {"Content-Type": "text/plain"}, "https://x.test/a")
        with mock.patch.object(hr, "_open", fake_open):
            status, body, headers, final = hr._http_request_urllib("https://x.test/a", timeout=5)
        self.assertEqual((status, body, final), (200, b"ok", "https://x.test/a"))
        self.assertEqual(headers["content-type"], "text/plain")

    def test_urllib_request_passes_extra_headers_and_method(self):
        seen = {}

        def fake_open(request, timeout, follow=True):
            seen["range"] = request.get_header("Range")
            seen["method"] = request.get_method()
            return FakeResponse(206, b"x")
        with mock.patch.object(hr, "_open", fake_open):
            hr._http_request_urllib("https://x.test/a", headers={"Range": "bytes=0-1"},
                            method="GET")
        self.assertEqual(seen, {"range": "bytes=0-1", "method": "GET"})

    def test_urllib_no_follow_is_passed_to_the_primitive(self):
        seen = {}

        def fake_open(request, timeout, follow):
            seen["timeout"], seen["follow"] = timeout, follow
            return FakeResponse(302, b"")
        with mock.patch.object(hr, "_open", fake_open):
            status, _body, _headers, _final = hr._http_request_urllib(
                "https://x.test/a", follow=False, timeout=7)
        self.assertEqual((status, seen), (302, {"timeout": 7, "follow": False}))

    def test_urllib_http_error_becomes_a_status_and_a_body(self):
        error = urllib.error.HTTPError("https://x.test/a", 403, "Forbidden",
                                       {"Content-Type": "text/html"}, io.BytesIO(b"no"))
        with mock.patch.object(hr, "_open", side_effect=error):
            status, body, headers, final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, body), (403, b"no"))
        self.assertEqual(headers["content-type"], "text/html")
        self.assertEqual(final, "https://x.test/a")

    def test_urllib_http_error_without_headers_still_reports(self):
        error = urllib.error.HTTPError("https://x.test/a", 500, "Err", None, None)
        with mock.patch.object(hr, "_open", side_effect=error):
            status, _body, headers, _final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, headers), (500, {}))

    def test_urllib_transport_failure_reports_status_zero(self):
        with mock.patch.object(hr, "_open", side_effect=OSError("dns down")):
            status, body, headers, final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, body, headers, final), (0, "dns down", {}, "https://x.test/a"))

    def test_urllib_transport_failure_is_retried_then_succeeds(self):
        # Session 126 follow-up: the MovieBox edge resets ~2 of 3 handshakes,
        # so the first reset must not be the verdict — a retry that answers
        # is a success, not a transport failure.
        calls = {"n": 0}

        def flaky_open(request, timeout, follow=True):
            calls["n"] += 1
            if calls["n"] < 3:
                raise OSError("TLS reset")
            return FakeResponse(200, "ok", {}, "https://x.test/a")

        with mock.patch.object(hr, "_open", flaky_open), \
                mock.patch.object(time, "sleep"):
            status, body, _headers, _final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, body, calls["n"]), (200, b"ok", 3))

    def test_urllib_transport_failure_after_all_retries_reports_status_zero(self):
        calls = {"n": 0}

        def dead_open(request, timeout, follow=True):
            calls["n"] += 1
            raise OSError("TLS reset")

        with mock.patch.object(hr, "_open", dead_open), \
                mock.patch.object(time, "sleep"):
            status, _body, _headers, _final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, calls["n"]),
                         (0, hr.TRANSPORT_RETRIES + 1))

    def test_urllib_http_error_is_never_retried(self):
        # An HTTP answer is evidence about the URL, not the network: a 429
        # returns at once, however many transport retries are budgeted.
        error = urllib.error.HTTPError("https://x.test/a", 429, "Slow down",
                                       {}, io.BytesIO(b"slow"))
        calls = {"n": 0}

        def counting_open(request, timeout, follow=True):
            calls["n"] += 1
            raise error

        with mock.patch.object(hr, "_open", counting_open), \
                mock.patch.object(time, "sleep"):
            status, _body, _headers, _final = hr._http_request_urllib("https://x.test/a")
        self.assertEqual((status, calls["n"]), (429, 1))

    def test_urllib_explicit_zero_retries_means_one_attempt(self):
        calls = {"n": 0}

        def dead_open(request, timeout, follow=True):
            calls["n"] += 1
            raise OSError("TLS reset")

        with mock.patch.object(hr, "_open", dead_open), \
                mock.patch.object(time, "sleep"):
            status, _body, _headers, _final = hr._http_request_urllib(
                "https://x.test/a", transport_retries=0)
        self.assertEqual((status, calls["n"]), (0, 1))

    def test_open_picks_the_opener_the_caller_asked_for(self):
        calls = []

        class Opener:
            def __init__(self, name):
                self.name = name

            def open(self, request, timeout):
                calls.append((self.name, timeout))
                return FakeResponse(200, b"body")

        # _open re-derives its openers from _build_openers (cached by
        # context + proxy setting) instead of the import-time _FOLLOW /
        # _NO_FOLLOW pair, so the proxy setting is honoured live.
        pair = (Opener("follow"), Opener("strict"))
        with mock.patch.object(hr, "_build_openers", return_value=pair):
            first = hr._open(urllib.request.Request("https://x.test/a"), 3)
            second = hr._open(urllib.request.Request("https://x.test/a"), 3,
                              follow=False)
        self.assertEqual(calls, [("follow", 3), ("strict", 3)])
        self.assertEqual((first.read(4), second.read(4)), (b"body", b"body"))

    def test_openers_are_cached_per_context(self):
        context = ssl.create_default_context()
        self.assertIs(hr._build_openers(context), hr._build_openers(context))
        self.assertEqual(hr._build_openers(hr._SSL_CONTEXT),
                         (hr._FOLLOW, hr._NO_FOLLOW))
        # An omitted context means "make a fresh one", so two calls are two caches.
        self.assertIsNot(hr._build_openers(), hr._build_openers())

    def test_stop_redirect_handler_refuses_to_follow(self):
        handler = hr._StopRedirect()
        request = urllib.request.Request("https://x.test/a")
        self.assertIsNone(handler.redirect_request(
            request, None, 302, "Found", {}, "https://x.test/b"))


# ---------------------------------------------------------------------------
# Range probe
# ---------------------------------------------------------------------------

class TestRangeProbe(unittest.TestCase):
    def test_206_video_is_active_with_a_size(self):
        fetch = scripted_fetch({WURL: (206, b"\x00\x00\x00 ftypisom",
                                       {"content-type": "video/mp4",
                                        "content-range": "bytes 0-511/425208621"})})
        verdict = hr.probe_range(WURL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["size_bytes"], 425208621)
        self.assertEqual(verdict["content_type"], "video/mp4")
        self.assertEqual(fetch.calls[0][1]["Range"], "bytes=0-511")

    def test_206_without_a_range_header_has_no_size(self):
        fetch = scripted_fetch({"a": (206, b"x", {"content-type": "video/mp4"})})
        self.assertIsNone(hr.probe_range("https://h/a", fetch=fetch)["size_bytes"])

    def test_206_of_the_wrong_type_is_unknown(self):
        fetch = scripted_fetch({"a": (206, b"x", {"content-type": "text/html"})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual((verdict["status"], verdict["reason"]), ("unknown", "206 text/html"))

    def test_200_video_is_active_and_flagged_full_body(self):
        fetch = scripted_fetch({"a": (200, b"x" * 40, {"content-type": "video/mp4"})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual((verdict["status"], verdict["reason"], verdict["size_bytes"]),
                         ("active", "full_body", 40))

    def test_200_html_is_blocked(self):
        fetch = scripted_fetch({"a": (200, b"x", {"content-type": "text/html"})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual((verdict["status"], verdict["reason"]), ("blocked", "200 text/html"))

    def test_206_octet_stream_holding_ebml_is_active_because_of_its_header(self):
        # Drive's answer: no video content type, a real Matroska stream. Without
        # the container check this probe could never report a Drive file active.
        fetch = scripted_fetch({"a": (206, GD_MKV_HEAD, {
            "content-type": "application/octet-stream",
            "content-range": "bytes 0-511/253161185"})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual((verdict["status"], verdict["size_bytes"]),
                         ("active", 253161185))
        self.assertIn("holds a matroska container", verdict["reason"])

    def test_200_octet_stream_holding_ftyp_is_active_and_flagged_full_body(self):
        fetch = scripted_fetch({"a": (200, b"\x00\x00\x00 ftypisom" + b"z" * 20,
                                      {"content-type": "application/octet-stream"})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertIn("full_body", verdict["reason"])
        self.assertEqual(verdict["size_bytes"], 32)

    def test_403_is_blocked_and_404_is_dead(self):
        fetch = scripted_fetch({"a": (403, b"no", {}), "b": (404, b"", {})})
        self.assertEqual(hr.probe_range("https://h/a", fetch=fetch)["status"], "blocked")
        self.assertEqual(hr.probe_range("https://h/b", fetch=fetch)["status"], "dead")

    def test_410_is_dead(self):
        fetch = scripted_fetch({"b": (410, b"", {})})
        self.assertEqual(hr.probe_range("https://h/b", fetch=fetch)["status"], "dead")

    def test_server_error_and_unexpected_status_are_errors(self):
        fetch = scripted_fetch({"a": (503, b"", {}), "b": (302, b"", {}),
                                "c": (204, b"", {})})
        self.assertEqual(hr.probe_range("https://h/a", fetch=fetch)["status"], "error")
        self.assertEqual(hr.probe_range("https://h/b", fetch=fetch)["reason"], "HTTP 302")
        self.assertEqual(hr.probe_range("https://h/c", fetch=fetch)["reason"], "HTTP 204")

    def test_transport_failure_is_reported_as_error(self):
        fetch = scripted_fetch({"a": (0, "timeout", {})})
        verdict = hr.probe_range("https://h/a", fetch=fetch)
        self.assertEqual((verdict["status"], verdict["reason"]), ("error", "timeout"))

    def test_custom_probe_size(self):
        fetch = scripted_fetch({"a": (206, b"", {"content-type": "video/mp4"})})
        hr.probe_range("https://h/a", size=64, fetch=fetch)
        self.assertEqual(fetch.calls[0][1]["Range"], "bytes=0-63")


class TestPosterLiveness(unittest.TestCase):
    def test_no_poster_is_an_unknown(self):
        self.assertIsNone(hr.host_is_alive("", fetch=lambda *a, **k: (200, b"", {}, "")))

    def test_image_answer_is_alive(self):
        fetch = scripted_fetch({POSTER: (200, b"j", {"content-type": "image/jpeg"})})
        self.assertTrue(hr.host_is_alive(POSTER, fetch=fetch))

    def test_200_with_no_type_is_still_the_host_answering(self):
        fetch = scripted_fetch({POSTER: (200, b"j", {"content-type": ""})})
        self.assertTrue(hr.host_is_alive(POSTER, fetch=fetch))

    def test_refused_poster_is_not_alive(self):
        fetch = scripted_fetch({POSTER: (403, b"", {"content-type": "text/html"})})
        self.assertFalse(hr.host_is_alive(POSTER, fetch=fetch))


# ---------------------------------------------------------------------------
# unwrap_mxdrop
# ---------------------------------------------------------------------------

class TestUnwrapMxdrop(unittest.TestCase):
    def test_full_chain_active(self):
        fetch = scripted_fetch({
            EMBED: (200, PACKED_PAGE, {}),
            ".mp4": (206, b"\x00\x00\x00 ftypisom",
                     {"content-type": "video/mp4", "content-range": "bytes 0-511/999"}),
        })
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "mxdrop")
        self.assertTrue(verdict["is_temporary"])

    def test_full_chain_active_on_catalog_tld(self):
        # 2026-11-22: the sweep routes mixdrop.vc/.is/.co links through this
        # resolver, so unwrap_mxdrop must not reject them at the host gate.
        # Same packed page as test_full_chain_active, served for a .vc URL.
        # This exercises the REAL host validation inside unwrap_mxdrop: with
        # the old allowlist it returns 'unknown' ("not an mxdrop embed URL").
        embed = "https://mixdrop.vc/e/7kk0mpgdsmoqd4"
        fetch = scripted_fetch({
            embed: (200, PACKED_PAGE, {}),
            ".mp4": (206, b"\x00\x00\x00 ftypisom",
                     {"content-type": "video/mp4", "content-range": "bytes 0-511/999"}),
        })
        verdict = hr.unwrap_mxdrop(embed, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "mxdrop")
        self.assertEqual(verdict["final_url"], WURL)
        self.assertEqual(verdict["poster_url"], POSTER)
        self.assertEqual(verdict["vfile"], "1556c1dc1420032a1cb272746a51ce74.mp4")
        self.assertEqual(verdict["vserver"], "n1sxu2vld")
        self.assertEqual(verdict["signed_params"], ["_t", "e", "s"])
        self.assertEqual(verdict["size_bytes"], 999)
        self.assertEqual(verdict["subtitles"], [])
        self.assertIn("48AjKsiDaW4sYoHGdYvQiA", json.dumps(verdict))

    def test_no_media_request_carries_the_catalog_referer(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        hr.unwrap_mxdrop(EMBED, fetch=fetch, referer="https://www.moviesmela.com/x/")
        for _url, headers, _method in fetch.calls:
            self.assertNotIn("Referer", headers)

    def test_an_allowed_referer_is_passed_through(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        hr.unwrap_mxdrop(EMBED, fetch=fetch, referer="https://mxdrop.top/e/x")
        self.assertNotIn("withheld", json.dumps(
            hr.unwrap_mxdrop(EMBED, fetch=fetch, referer="https://mxdrop.top/e/x")["notes"]))

    def test_forbidden_referer_is_withheld_and_said_so(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch,
                                   referer="https://www.moviesmela.com/watch/x/")
        self.assertIn("referrer withheld", verdict["notes"][0])

    def test_verify_off_unpacks_without_touching_the_cdn(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], WURL)
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_host_that_ignores_range_is_active_and_says_so(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (200, b"y" * 64,
                                         {"content-type": "video/mp4"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["notes"], ["full_body"])

    def test_non_mxdrop_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_mxdrop("https://pkembed.site/e/abc", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_embed_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown"), (204, "unknown")):
            fetch = scripted_fetch({EMBED: (status, b"", {})})
            verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertEqual(verdict["notes"], [f"embed page HTTP {status}"])

    def test_page_without_a_packer_is_unknown(self):
        fetch = scripted_fetch({EMBED: (200, "<html>plain</html>", {})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no recognisable packed config", verdict["notes"][0])

    def test_a_deleted_file_page_is_dead_not_unknown(self):
        # Measured 2026-11-13: mxdrop serves HTTP 200 + MDCore + no packer for
        # a deleted file, with its own "WE ARE SORRY" words. That is a dead
        # file, not an unpacking failure.
        page = ('<html><head></head><body>'
                '<script>MDCore.ref = "9nlmvvemfxe1gr";</script>'
                '<div class="tb error"><h2>WE ARE SORRY</h2>'
                "<p>We can't find the video you are looking for.</p></div>"
                '</body></html>')
        fetch = scripted_fetch({EMBED: (200, page, {})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("cannot be found", json.dumps(verdict["notes"]))

    def test_the_mxdrop_click_domain_is_recognised(self):
        # The pages moved mxdrop.to -> mxdrop.click (measured 2026-11-13: the
        # old host 301s to the new one); the recogniser already covers it.
        self.assertTrue(hr.is_mxdrop_embed("https://mxdrop.click/e/abc123"))
        self.assertTrue(hr.is_mxdrop_embed("https://mxdrop.to/e/abc123"))

    def test_missing_wurl_is_unknown(self):
        page = PACKED_PAGE.replace(
            '1.21="//2.5.4/20/19.3?18=17&16=15&14=13"', '1.21=""')
        fetch = scripted_fetch({EMBED: (200, page, {})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("MDCore.wurl", verdict["notes"][0])

    def test_relative_only_config_is_unknown(self):
        page = PACKED_PAGE.replace(
            '1.21="//2.5.4/20/19.3?18=17&16=15&14=13"', '1.21="/only/path"')
        fetch = scripted_fetch({EMBED: (200, page, {})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")

    def test_unparsable_expiry_is_recorded(self):
        page = PACKED_PAGE.replace("16=15", "16=1x").replace("|e|", "|x|")
        fetch = scripted_fetch({EMBED: (200, page, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertIsNone(verdict["expires_in"])
        self.assertIn("no parsable expiry", json.dumps(verdict["notes"]))

    def test_subtitles_come_from_sublangs_and_the_subs_param(self):
        page = PACKED_PAGE.replace(
            "1.9=", '1.sublangs=[["English","//h/en.vtt"],["Hindi","//h/hi.vtt"]];1.9=')
        fetch = scripted_fetch({EMBED: (200, page, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["subtitles"],
                         [{"language": "English", "url": "https://h/en.vtt"},
                          {"language": "Hindi", "url": "https://h/hi.vtt"}])

    def test_subs_query_param_becomes_a_track(self):
        page = PACKED_PAGE.replace(
            '14=13"', '14=13&subs=//h/en.vtt"')
        fetch = scripted_fetch({EMBED: (200, page, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["subtitles"],
                         [{"language": "subs", "url": "https://h/en.vtt"}])

    def test_remotesub_is_not_invented_as_a_track(self):
        page = PACKED_PAGE.replace('1.9=""', '1.9="//h/orphan.vtt"')
        fetch = scripted_fetch({EMBED: (200, page, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        fields = hr.parse_mdcore(hr.find_packed_config(page))
        self.assertEqual(fields["remotesub"], "//h/orphan.vtt")
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["subtitles"], [])

    def test_blocked_media_with_a_live_poster_is_an_expired_signature(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (403, b"<html>403</html>",
                                         {"content-type": "text/html"}),
                                "thumbs": (200, b"j", {"content-type": "image/jpeg"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("signature expired", json.dumps(verdict["notes"]))

    def test_blocked_media_with_a_dead_poster_is_dead(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (403, b"", {"content-type": "text/html"}),
                                "thumbs": (404, b"", {"content-type": "text/html"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("host no longer serves", json.dumps(verdict["notes"]))

    def test_blocked_media_with_no_poster_says_so(self):
        page = PACKED_PAGE.replace("1.26=", "1.98=")
        fetch = scripted_fetch({EMBED: (200, page, {}),
                                ".mp4": (403, b"", {"content-type": "text/html"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("poster unavailable", json.dumps(verdict["notes"]))

    def test_unknown_media_verdict_is_carried_into_the_notes(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (500, b"", {"content-type": "text/html"})})
        verdict = hr.unwrap_mxdrop(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "error")
        self.assertIn("HTTP 500", json.dumps(verdict["notes"]))


# ---------------------------------------------------------------------------
# pkembed — recognition, the base-36 packer, renditions, expiry
# ---------------------------------------------------------------------------

class TestPkembedRecognition(unittest.TestCase):
    def test_the_real_embed_shape_is_accepted(self):
        self.assertTrue(hr.is_pkembed_embed(PK_EMBED))

    def test_the_bare_filecode_page_is_a_pkembed_too(self):
        """`/<code>.html` is the second shape the host serves, measured live.

        `pkembed.site/zp8vd43rpa80.html` answers 200 with the same packed config
        as `/embed-<code>.html` and probes `206 video/mp4`; it is what this
        catalog writes into a `download` row. Requiring the `embed-` prefix would
        leave a resolvable file filed as an iframe.
        """
        self.assertTrue(hr.is_pkembed_embed(PK_BARE_EMBED))

    def test_an_ordinary_page_on_the_host_is_not_a_filecode(self):
        for url in ("https://pkembed.site/index.html",
                    "https://pkembed.site/embed-x.html",
                    "https://pkembed.site/",
                    "https://pkembed.site/embed-g64v61whic26"):
            self.assertFalse(hr.is_pkembed_embed(url), url)

    def test_a_protocol_relative_embed_url_is_accepted(self):
        # MoviesMela publishes some players as `//host/…`; a matcher that
        # requires a scheme would drop them.
        self.assertTrue(hr.is_pkembed_embed("//pkembed.site/embed-g64v61whic26.html"))

    def test_mxdrop_path_shape_is_not_a_pkembed(self):
        # The owner's trap in both directions: a matcher written for `/e/<id>`
        # finds zero pkembeds, and a pkembed matcher must not claim mxdrop's.
        self.assertFalse(hr.is_pkembed_embed("https://pkembed.site/e/g64v61whic26"))
        self.assertFalse(hr.is_mxdrop_embed(PK_EMBED))

    def test_a_look_alike_host_is_not_pkembed(self):
        self.assertFalse(hr.is_pkembed_embed(
            "https://pkembed.site.evil.test/embed-x.html"))
        self.assertFalse(hr.is_pkembed_embed("https://notpkembed.site/embed-x.html"))

    def test_an_empty_or_pathless_url_is_nothing(self):
        self.assertFalse(hr.is_pkembed_embed(""))
        self.assertFalse(hr.is_pkembed_embed("/embed-x.html"))
        self.assertFalse(hr.is_mxdrop_embed(""))


class TestPkembedPacker(unittest.TestCase):
    def test_the_four_argument_base_36_call_unpacks_to_the_player(self):
        config = hr.find_packed_config(PK_PACKED_PAGE)
        self.assertIn('<source src="https://plus1.vkpluscdn.site/v/01/00002'
                      '/g64v61whic26_l/l.mp4', config)
        self.assertIn("posterImage:'" + PK_POSTER + "'", config)

    def test_js_escapes_are_resolved_before_the_substitutions_run(self):
        # The packer substitutes on the parsed string value, so `\'` is a quote
        # by the time the indices are walked. Substituting first would leave a
        # backslash inside every inserted key.
        config = hr.find_packed_config(PK_PACKED_PAGE)
        self.assertNotIn("\\", config)
        self.assertIn("$('#vplayer').append(", config)

    def test_indices_are_written_in_base_36_not_in_decimal(self):
        keys = [""] * 52
        keys[10], keys[35], keys[36], keys[51] = "TEN", "THIRTYFIVE", "THIRTYSIX", "FIFTYONE"
        # 10 -> "a", 35 -> "z", 36 -> "10", 51 -> "1f". A decimal-only unpacker
        # would leave every one of these four untouched.
        out = hr.unpack_packed_js("v1=a v2=z v3=10 v4=1f", 36, 52, keys)
        self.assertEqual(out, "v1=TEN v2=THIRTYFIVE v3=THIRTYSIX v4=FIFTYONE")

    def test_base_36_renderings(self):
        self.assertEqual(hr.to_base(10, 36), "a")
        self.assertEqual(hr.to_base(35, 36), "z")
        self.assertEqual(hr.to_base(36, 36), "10")

    def test_the_empty_first_key_leaves_literal_zeros_alone(self):
        # Every real pkembed call has k[0] == ''. Replacing "0" with it — even
        # with the empty string — would eat the zeros out of the file path and
        # the player settings.
        payload = "i=0.3;sp=3000;p=01/00002"
        self.assertEqual(hr.unpack_packed_js(payload, 36, 2, ["", "X"]), payload)


class TestPkembedRenditions(unittest.TestCase):
    def test_both_tags_are_kept_with_the_host_s_own_labels(self):
        renditions = hr.pkembed_renditions(hr.find_packed_config(PK_PACKED_PAGE))
        self.assertEqual([item["url"] for item in renditions], [PK_L_MP4, PK_N_MP4])
        self.assertEqual([item["label"] for item in renditions],
                         ["360p 326 kbps", "480p 562 kbps"])
        self.assertEqual([item["mime"] for item in renditions], ["video/mp4", "video/mp4"])

    def test_the_media_host_is_whatever_the_payload_says(self):
        # plusN.vkpluscdn.site and stoplus.vkcdn5.com were both measured; the
        # hostname is never pinned, so a rendition on either is accepted.
        found = hr.pkembed_renditions(VKCDN5_CONFIG)
        self.assertEqual(len(found), 1)
        self.assertIn("stoplus.vkcdn5.com", found[0]["url"])

    def test_the_l_rendition_is_preferred(self):
        renditions = hr.pkembed_renditions(hr.find_packed_config(PK_PACKED_PAGE))
        self.assertEqual(hr.select_rendition(renditions)["url"], PK_L_MP4)

    def test_the_n_rendition_is_the_fallback(self):
        only_n = [{"url": PK_N_MP4, "mime": "video/mp4", "label": "480p"}]
        self.assertEqual(hr.select_rendition(only_n)["url"], PK_N_MP4)

    def test_any_rendition_is_better_than_none(self):
        other = [{"url": "https://h/v/x.mp4", "mime": "", "label": ""}]
        self.assertEqual(hr.select_rendition(other)["url"], "https://h/v/x.mp4")
        self.assertIsNone(hr.select_rendition([]))

    def test_a_media_url_without_a_source_tag_is_still_found(self):
        found = hr.pkembed_renditions('file:"//c.site/v/a.m3u8",x:1')
        self.assertEqual(found, [{"url": "https://c.site/v/a.m3u8", "mime": "",
                                  "label": ""}])

    def test_a_poster_is_never_a_rendition(self):
        self.assertEqual(
            hr.pkembed_renditions("posterImage:'https://h/i/x.jpg'"), [])

    def test_a_source_tag_without_a_media_extension_is_ignored(self):
        self.assertEqual(hr.pkembed_renditions('<source src="https://h/track">'), [])


class TestPkembedExpiry(unittest.TestCase):
    def test_lifetime_expiry_is_the_issue_epoch_plus_the_window(self):
        expires_at, expires_in = hr.duration_expiry_from_url(PK_L_MP4)
        self.assertEqual(expires_at, 1793148018 + 43200)
        self.assertAlmostEqual(expires_in, expires_at - time.time(), delta=5)

    def test_mxdrop_absolute_expiry_is_not_read_as_a_lifetime(self):
        # mxdrop's `s` is the signature, not a timestamp, so the lifetime reader
        # refuses it instead of inventing an expiry.
        self.assertEqual(hr.duration_expiry_from_url(WURL), (None, None))

    def test_pkembed_lifetime_is_not_read_as_an_absolute_expiry(self):
        # `e=43200` read as an epoch is 1970: a live file would be reported as
        # long expired. The digit-count guard is what keeps the two hosts apart.
        self.assertEqual(hr.expiry_from_url(PK_L_MP4), (None, None))

    def test_a_query_without_both_numbers_has_no_expiry(self):
        self.assertEqual(hr.duration_expiry_from_url(
            "https://h/x.mp4?s=1793148018"), (None, None))
        self.assertEqual(hr.duration_expiry_from_url(
            "https://h/x.mp4?s=123&e=43200"), (None, None))


class TestUnwrapPkembed(unittest.TestCase):
    def scripted(self, **over):
        script = {PK_EMBED: (200, PK_PACKED_PAGE, {}),
                  ".mp4": (206, b"\x00\x00\x00 ftypisom",
                           {"content-type": "video/mp4",
                            "content-range": "bytes 0-511/201886684"})}
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active(self):
        fetch = self.scripted()
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "pkembed")
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["embed_url"], PK_EMBED)
        self.assertEqual(verdict["final_url"], PK_L_MP4)
        self.assertEqual(verdict["poster_url"], PK_POSTER)
        self.assertEqual(verdict["quality"], "360p 326 kbps")
        self.assertEqual([item["url"] for item in verdict["sources"]],
                         [PK_L_MP4, PK_N_MP4])
        self.assertEqual(verdict["signed_params"], ["e", "s", "t"])
        self.assertEqual(verdict["size_bytes"], 201886684)
        self.assertEqual(verdict["subtitles"], [])
        self.assertEqual(verdict["notes"], [])

    def test_the_bare_filecode_page_resolves_through_the_same_chain(self):
        fetch = self.scripted(**{PK_BARE_EMBED: (200, PK_PACKED_PAGE, {})})
        verdict = hr.unwrap_pkembed(PK_BARE_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["embed_url"], PK_BARE_EMBED)
        self.assertEqual([item["url"] for item in verdict["sources"]],
                         [PK_L_MP4, PK_N_MP4])

    def test_the_signed_url_is_reported_not_stored(self):
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=self.scripted())
        # The durable field is the embed URL; the media URL is only ever a
        # return value, so a caller that persists `embed_url` keeps nothing that
        # expires.
        self.assertEqual(verdict["embed_url"], PK_EMBED)
        self.assertTrue(verdict["final_url"].startswith("https://plus1.vkpluscdn.site/"))

    def test_no_media_request_carries_a_referer(self):
        fetch = self.scripted()
        hr.unwrap_pkembed(PK_EMBED, fetch=fetch,
                          referer="https://www.moviesmela.com/watch/x/")
        for _url, headers, _method in fetch.calls:
            self.assertNotIn("Referer", headers)

    def test_a_forbidden_referer_is_recorded_as_withheld(self):
        verdict = hr.unwrap_pkembed(
            PK_EMBED, fetch=self.scripted(), referer="https://www.moviesmela.com/x")
        self.assertIn("referrer withheld", verdict["notes"][0])

    def test_verify_off_is_one_request_and_says_so(self):
        fetch = scripted_fetch({PK_EMBED: (200, PK_PACKED_PAGE, {})})
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_pkembed_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_pkembed(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a pkembed embed URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_embed_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown"), (204, "unknown")):
            fetch = scripted_fetch({PK_EMBED: (status, b"", {})})
            verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertEqual(verdict["notes"], [f"embed page HTTP {status}"])

    def test_a_page_that_publishes_no_media_url_is_unknown(self):
        # A page that unpacks but names no byte endpoint (a deleted file, a
        # premium gate) is reported as unknown, not as a dead host.
        config = "$('#vplayer').append('<div>upgrade to watch</div>');"
        fetch = scripted_fetch({PK_EMBED: (200, PK_PACKED_PAGE, {})})
        with mock.patch.object(hr, "find_packed_config", lambda _html: config):
            verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")
        self.assertIn("publishes no media URL", json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 1)

    def test_blocked_media_with_a_live_poster_is_an_expired_signature(self):
        fetch = self.scripted(**{
            ".mp4": (403, b"<html>no</html>", {"content-type": "text/html"}),
            ".jpg": (200, b"j", {"content-type": "image/jpeg"})})
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("signature expired", json.dumps(verdict["notes"]))

    def test_blocked_media_with_a_dead_poster_is_dead(self):
        fetch = self.scripted(**{
            ".mp4": (403, b"", {"content-type": "text/html"}),
            ".jpg": (404, b"", {"content-type": "text/html"})})
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("host no longer serves", json.dumps(verdict["notes"]))

    def test_media_that_answers_html_is_not_called_active(self):
        fetch = self.scripted(**{".mp4": (206, b"<html>", {"content-type": "text/html"})})
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("206 text/html", json.dumps(verdict["notes"]))

    def test_a_published_caption_url_becomes_a_track(self):
        config = ('<source src="//c.site/v/x_l/l.mp4?t=1&s=1793148018&e=43200"'
                  ' type="video/mp4">tracks:[{file:"//c.site/v/x.en.vtt"}]')
        with mock.patch.object(hr, "find_packed_config", lambda _html: config):
            verdict = hr.unwrap_pkembed(PK_EMBED, fetch=self.scripted())
        self.assertEqual(verdict["subtitles"],
                         [{"language": "subtitle", "url": "https://c.site/v/x.en.vtt"}])

    def test_the_view_ping_is_not_mistaken_for_a_caption(self):
        # pkembed's script mentions `upload_srt` as a query parameter on its own
        # statistics call; a parameter name is not a track.
        verdict = hr.unwrap_pkembed(PK_EMBED, fetch=self.scripted())
        self.assertEqual(verdict["subtitles"], [])

    def test_unparsable_expiry_is_recorded(self):
        config = ('<source src="//c.site/v/x_l/l.mp4?t=1&s=12&e=43200" '
                  'type="video/mp4">')
        with mock.patch.object(hr, "find_packed_config", lambda _html: config):
            verdict = hr.unwrap_pkembed(PK_EMBED, fetch=self.scripted())
        self.assertIsNone(verdict["expires_in"])
        self.assertIn("no parsable expiry", json.dumps(verdict["notes"]))


# ---------------------------------------------------------------------------
# Vidbolt & Vibuxer
# ---------------------------------------------------------------------------

class TestVidboltRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_vidbolt_embed("https://vidbolt.xyz/movie/550"))
        self.assertTrue(hr.is_vidbolt_embed("https://vidbolt.xyz/embed/movie/550"))
        self.assertTrue(hr.is_vidbolt_embed("https://vidbolt.pro/movie/550"))

    def test_tv_url_is_recognized(self):
        self.assertTrue(hr.is_vidbolt_embed("https://vidbolt.xyz/tv/194718/1/1"))
        self.assertTrue(hr.is_vidbolt_embed("https://vidbolt.xyz/embed/tv/194718/1/1"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_vidbolt_embed("https://vidbolt.xyz/"))
        self.assertFalse(hr.is_vidbolt_embed("https://vidbolt.xyz/about"))
        self.assertFalse(hr.is_vidbolt_embed("https://evilvidbolt.xyz/movie/550"))

    def test_url_parser_extracts_content_keys(self):
        movie = hr.vidbolt_parse_url("https://vidbolt.xyz/movie/550")
        self.assertEqual(movie, {"type": "movie", "tmdb_id": "550", "season": None, "episode": None})
        tv = hr.vidbolt_parse_url("https://vidbolt.xyz/tv/194718/2/5")
        self.assertEqual(tv, {"type": "tv", "tmdb_id": "194718", "season": "2", "episode": "5"})


class TestVibuxerRecognition(unittest.TestCase):
    def test_embed_url_is_recognized(self):
        self.assertTrue(hr.is_vibuxer_embed("https://vibuxer.com/e/i4p45adamelv"))
        self.assertTrue(hr.is_vibuxer_embed("https://vibuxer.com/embed/i4p45adamelv"))
        # DB row may have a tab character before path
        self.assertTrue(hr.is_vibuxer_embed("https://vibuxer.com\t/e/i4p45adamelv"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_vibuxer_embed("https://vibuxer.com/"))
        self.assertFalse(hr.is_vibuxer_embed("https://vibuxer.com/login"))
        self.assertFalse(hr.is_vibuxer_embed("https://evilvibuxer.com/e/i4p45adamelv"))


class TestVidriftRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_vidrift_embed("https://embed.vidrift.net/embed/movie/550"))
        self.assertTrue(hr.is_vidrift_embed("https://embed.vidrift.net/movie/550"))

    def test_tv_url_is_recognized(self):
        self.assertTrue(hr.is_vidrift_embed("https://embed.vidrift.net/embed/tv/194718/1/1"))
        self.assertTrue(hr.is_vidrift_embed("https://embed.vidrift.net/tv/194718/1/1"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_vidrift_embed("https://embed.vidrift.net/"))
        self.assertFalse(hr.is_vidrift_embed("https://embed.vidrift.net/about"))
        self.assertFalse(hr.is_vidrift_embed("https://fakevidrift.net/movie/550"))

    def test_url_parser_extracts_content_keys(self):
        movie = hr.vidrift_parse_url("https://embed.vidrift.net/embed/movie/550")
        self.assertEqual(movie, {"type": "movie", "tmdb_id": "550", "season": None, "episode": None})
        tv = hr.vidrift_parse_url("https://embed.vidrift.net/embed/tv/194718/2/5")
        self.assertEqual(tv, {"type": "tv", "tmdb_id": "194718", "season": "2", "episode": "5"})


class TestIqsmartRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_iqsmart_embed("https://streams.iqsmartgames.com/embed/movie/tt35786199?key=abc"))
        self.assertTrue(hr.is_iqsmart_embed("https://streams.iqsmartgames.com/embed/movie/12345?key=abc"))

    def test_tv_url_is_recognized(self):
        self.assertTrue(hr.is_iqsmart_embed("https://streams.iqsmartgames.com/embed/tv/139512/2/2?key=abc"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_iqsmart_embed("https://streams.iqsmartgames.com/"))
        self.assertFalse(hr.is_iqsmart_embed("https://fakegames.com/embed/movie/123"))

    def test_url_parser_extracts_content_keys(self):
        movie = hr.iqsmart_parse_url("https://streams.iqsmartgames.com/embed/movie/tt35786199?key=mykey")
        self.assertEqual(movie, {"type": "movie", "id": "tt35786199", "season": None, "episode": None, "key": "mykey"})
        tv = hr.iqsmart_parse_url("https://streams.iqsmartgames.com/embed/tv/139512/2/3?key=mykey")
        self.assertEqual(tv, {"type": "tv", "id": "139512", "season": "2", "episode": "3", "key": "mykey"})


class TestFilmuRecognition(unittest.TestCase):
    def test_filmu_url_is_recognized(self):
        self.assertTrue(hr.is_filmu_embed("https://embed.filmu.in/movie/550"))
        self.assertTrue(hr.is_filmu_embed("https://embed.filmu.in/tv/194718/1/1"))

    def test_vidly_url_is_recognized(self):
        self.assertTrue(hr.is_filmu_embed("https://vidly.pro/movie/550"))
        self.assertTrue(hr.is_filmu_embed("https://vidly.pro/tv/194718/1/1"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_filmu_embed("https://embed.filmu.in/"))
        self.assertFalse(hr.is_filmu_embed("https://evilfilmu.in/movie/550"))


class TestCineverseRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_cineverse_embed("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550"))

    def test_tv_url_is_recognized(self):
        self.assertTrue(hr.is_cineverse_embed("https://rozgarlelo.modiplay.xyz/embed/tmdb/tv?id=194718&s=1&e=1"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_cineverse_embed("https://rozgarlelo.modiplay.xyz/"))
        self.assertFalse(hr.is_cineverse_embed("https://fakemodiplay.xyz/embed/tmdb/movie?id=550"))


class TestVidboltUnpack(unittest.TestCase):
    def test_movie_resolve_active(self):
        api_resp = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidbolt")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/stream.m3u8")
        self.assertEqual(verdict["expires_in"], hr.VIDBOLT_DEFAULT_EXPIRY_SECONDS)

    def test_empty_stream_is_dead(self):
        api_resp = json.dumps({"stream": None}).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/999999", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("returned no stream", json.dumps(verdict["notes"]))

    def test_fetch_runs_under_the_vidbolt_budget(self):
        # 2026-11-23 (press-timing lane): a live vidbolt resolve ran 69 s
        # then 404'd — the API fetch and the media probe used http_request's
        # 25 s x 4 attempts. Both calls in this chain must carry the capped
        # budget (10 s, 1 retry), so the worst case is ~40 s, not ~200 s.
        api_resp = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(len(fetch.kw_calls), 2,
                         "one API fetch plus one media probe")
        for kw in fetch.kw_calls:
            self.assertEqual(kw["timeout"], hr.VIDBOLT_FETCH_TIMEOUT_SECONDS)
            self.assertEqual(kw["transport_retries"], hr.VIDBOLT_FETCH_RETRIES)

    def test_resolve_uses_the_proven_shape(self):
        # Netcap rollout §7: /api/resolve?type=movie&id=<tmdb>&hevc=0 with
        # the PLAYER URL as Referer (the homepage Referer 404s the player
        # route; the resolve call needs the player page as its referer).
        api_resp = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        api_call = fetch.calls[0]
        self.assertIn("type=movie&id=550&hevc=0", api_call[0])
        self.assertEqual(api_call[1].get("Referer"), "https://vidbolt.xyz/movie/550")
        self.assertIn("vidbolt server orion", json.dumps(verdict["notes"]))

    def test_tv_resolve_shape(self):
        api_resp = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/tv/194718/2/5", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        api_call = fetch.calls[0]
        self.assertIn("type=tv&id=194718&season=2&episode=5&hevc=0", api_call[0])
        self.assertEqual(api_call[1].get("Referer"), "https://vidbolt.xyz/tv/194718/2/5")

    def test_resolve_403_is_blocked(self):
        # The live answer from the Mumbai VM (re-probed 2026-12-09): the
        # Cloudflare block, not a dead title.
        fetch = scripted_fetch({
            "api/resolve": (403, b"", {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("vidbolt api HTTP 403", json.dumps(verdict["notes"]))


class TestVidboltInlineMaster(unittest.TestCase):
    MASTER = (
        "#EXTM3U\n#EXT-X-VERSION:3\n"
        '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",'
        'URI="https://cdn.example.com/subs/en.vtt"\n'
        '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Arabic",LANGUAGE="ar",'
        'URI="https://cdn.example.com/subs/ar.vtt"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,NAME="1080p Full HD",AUDIO="aac",SUBTITLES="subs"\n'
        "https://cdn.example.com/media/abc123/index-1080p.m3u8\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,NAME="720p HD",AUDIO="aac",SUBTITLES="subs"\n'
        "https://cdn.example.com/media/abc123/index-720p.m3u8\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=854x480,NAME="480p SD",AUDIO="aac",SUBTITLES="subs"\n'
        "/media/abc123/index-480p.m3u8\n")

    def test_master_parses_variants_and_subtitles(self):
        parsed = hr.vidbolt_parse_master(
            self.MASTER, "https://cdn.example.com/media/abc123/index.m3u8")
        self.assertEqual(
            [(v["label"], v["bandwidth"], v["resolution"]) for v in parsed["variants"]],
            [("1080p Full HD", 5000000, "1920x1080"),
             ("720p HD", 2000000, "1280x720"),
             ("480p SD", 800000, "854x480")])
        # The relative variant URL resolves against the source URL.
        self.assertEqual(parsed["variants"][2]["url"],
                         "https://cdn.example.com/media/abc123/index-480p.m3u8")
        self.assertEqual(parsed["subtitles"], [
            {"language": "English", "url": "https://cdn.example.com/subs/en.vtt"},
            {"language": "Arabic", "url": "https://cdn.example.com/subs/ar.vtt"}])

    def test_empty_master_parses_to_nothing(self):
        self.assertEqual(hr.vidbolt_parse_master(""), {"variants": [], "subtitles": []})
        self.assertEqual(hr.vidbolt_parse_master("#EXTM3U\n"),
                         {"variants": [], "subtitles": []})

    def test_unwrap_carries_the_inline_master(self):
        api_resp = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [{
                    "url": "https://cdn.example.com/media/abc123/index.m3u8",
                    "kind": "hls", "quality": "1080p", "master": self.MASTER,
                }],
                "freshUntil": int(time.time()) + 3600,
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, api_resp, {"content-type": "application/json"}),
            "index.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidbolt("https://vidbolt.xyz/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        # final_url stays the master handle; the variants ride along.
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/media/abc123/index.m3u8")
        self.assertEqual(len(verdict["variants"]), 3)
        self.assertEqual(verdict["variants"][0]["label"], "1080p Full HD")
        self.assertEqual(len(verdict["subtitles"]), 2)
        self.assertEqual(verdict["subtitles"][0]["language"], "English")
        self.assertAlmostEqual(verdict["expires_in"], 3600, delta=5)

    def test_fresh_until_shapes(self):
        now = int(time.time())
        self.assertAlmostEqual(
            hr._vidbolt_fresh_seconds({"freshUntil": now + 600}), 600, delta=5)
        self.assertAlmostEqual(
            hr._vidbolt_fresh_seconds({"freshUntil": (now + 600) * 1000}), 600, delta=5)
        self.assertAlmostEqual(
            hr._vidbolt_fresh_seconds({"freshUntil": str(now + 600)}), 600, delta=5)
        self.assertIsNone(hr._vidbolt_fresh_seconds({"freshUntil": "soon"}))
        self.assertIsNone(hr._vidbolt_fresh_seconds({}))


class TestVibuxerUnpack(unittest.TestCase):
    def test_full_chain_active(self):
        packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=1794021195&e=129600\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        html = f"<html><body><script>{packed}</script></body></html>"
        fetch = scripted_fetch({
            "vibuxer.com/e/": (200, html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-STREAM-INF\nv.m3u8", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vibuxer("https://vibuxer.com/e/i4p45adamelv", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vibuxer")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/hls/master.m3u8?s=1794021195&e=129600")
        self.assertAlmostEqual(verdict["expires_in"], (1794021195 + 129600) - time.time(), delta=10)

    def test_no_m3u8_in_script_is_unknown(self):
        packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"no video\";',10,3,'|var|links'.split('|'),0,{}))"
        )
        html = f"<html><body><script>{packed}</script></body></html>"
        fetch = scripted_fetch({
            "vibuxer.com/e/": (200, html, {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_vibuxer("https://vibuxer.com/e/i4p45adamelv", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("publishes no m3u8", json.dumps(verdict["notes"]))


# --- Streamwish fixtures ----------------------------------------------------
# The captured vibuxer.com page (HAR 2026-11-13, hglink.to/g70gj3eith1c,
# "Rescue Dawn"): a P.A.C.K.E.R. block that unpacks to a JWPlayer setup with
# hls4 (a relative path, rebuilt against vibuxer.com), hls3 (an absolute
# master.txt) and hls2 (an absolute signed master.m3u8, s=<now>&e=129600).
# The packer tokens are 1 -> "var", 2 -> "links" (the same truncated wrapper
# the TestVibuxerUnpack fixtures use). SW_NOW is taken at import time so the
# hls2 signature is fresh; the expiry assertion uses a generous delta.
SW_NOW = int(time.time())
SW_PACKED_PAYLOAD = (
    '1.2={"hls4":"/stream/1hsAmr3JFtRqTbKoPag8QA/kjhhiuahiuhgihdf/'
    '1794585247/72545528/master.m3u8",'
    f'"hls2":"https://cdn.example.com/hls2/01/14509/g70gj3eith1c_n/'
    f'master.m3u8?s={SW_NOW}&e=129600&f=72545528&srv=0wnh534rdgf989",'
    '"hls3":"https://pv.example.cyou/0wnh534rdgf989/hls3/01/14509/'
    'g70gj3eith1c_n/master.txt"};'
    'jwplayer("vplayer").setup({sources:[{file:2.hls4||2.hls3||2.hls2,'
    'type:"hls"}],qualityLabels:{"1361":"720p"}});'
)
SW_PACKED_PAGE = (
    "<html><head><title>Rescue Dawn (2006) BluRay - 720p</title></head><body>"
    "<div id=\"vplayer\"></div><script>"
    "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
    "}('"
    + SW_PACKED_PAYLOAD
    + "',10,3,'|var|links'.split('|'),0,{}))"
    "</script></body></html>"
)
SW_HLS = b"#EXTM3U\n#EXT-X-STREAM-INF\nv.m3u8"


class TestUnwrapStreamwish(unittest.TestCase):
    def test_recognition(self):
        self.assertTrue(hr.is_hglink_loader("https://hglink.to/g70gj3eith1c"))
        self.assertTrue(hr.is_hglink_loader("https://hglink.to/g70gj3eith1c/"))
        self.assertFalse(hr.is_hglink_loader("https://hglink.to/"))
        self.assertFalse(hr.is_hglink_loader("https://evilhglink.to/g70gj3eith1c"))
        self.assertEqual(
            hr.streamwish_vibuxer_url("https://hglink.to/g70gj3eith1c"),
            "https://vibuxer.com/g70gj3eith1c")
        self.assertEqual(
            hr.streamwish_vibuxer_url("https://vibuxer.com/g70gj3eith1c"),
            "https://vibuxer.com/g70gj3eith1c")
        # The /e/<id> embed shape stays unwrap_vibuxer's, not this chain's.
        self.assertEqual(
            hr.streamwish_vibuxer_url("https://vibuxer.com/e/i4p45adamelv"), "")
        self.assertEqual(hr.streamwish_vibuxer_url("https://vibuxer.com/"), "")

    def test_full_chain_active_prefers_hls4(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html><body>loading</body></html>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "master.m3u8": (200, SW_HLS,
                            {"content-type": "application/vnd.apple.mpegurl"}),
            "master.txt": (200, SW_HLS,
                           {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "streamwish")
        self.assertEqual(
            verdict["final_url"],
            "https://vibuxer.com/stream/1hsAmr3JFtRqTbKoPag8QA/kjhhiuahiuhgihdf/"
            "1794585247/72545528/master.m3u8")
        self.assertEqual(verdict["quality"], "720p")
        self.assertEqual([s["label"] for s in verdict["sources"]],
                         ["hls4", "hls3", "hls2"])
        self.assertAlmostEqual(verdict["expires_in"], 129600, delta=300)
        self.assertIn("s", verdict["signed_params"])
        self.assertIn("e", verdict["signed_params"])

    def test_bare_vibuxer_url_skips_the_loader(self):
        fetch = scripted_fetch({
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "master.m3u8": (200, SW_HLS,
                            {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_streamwish("https://vibuxer.com/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertFalse(any("hglink.to" in url for url, _h, _m in fetch.calls))
        self.assertEqual(verdict["bridge_url"], "https://vibuxer.com/g70gj3eith1c")

    def test_fallback_to_hls3_when_hls4_is_refused(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "vibuxer.com/stream/": (403, b"forbidden",
                                     {"content-type": "text/html"}),
            "master.txt": (200, SW_HLS,
                           {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(
            verdict["final_url"],
            "https://pv.example.cyou/0wnh534rdgf989/hls3/01/14509/"
            "g70gj3eith1c_n/master.txt")

    def test_media_refused_is_unknown_not_dead(self):
        # The media hosts refuse this egress (403/stall), so no probe outcome
        # here proves the file is gone — the link stays unknown, never dead.
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "master.m3u8": (403, b"forbidden",
                            {"content-type": "text/html"}),
            "master.txt": (403, b"forbidden",
                           {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(len(verdict["sources"]), 3)
        self.assertIn("unproven", json.dumps(verdict["notes"]))

    def test_loader_404_is_dead(self):
        fetch = scripted_fetch({
            "hglink.to/deadid123": (404, b"not found",
                                    {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/deadid123",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_vibuxer_404_is_dead(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (404, b"not found",
                                         {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_no_packed_config_is_unknown(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (
                200, b"<html><body>no video here</body></html>",
                {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_unverified_skips_the_byte_probe(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_streamwish("https://hglink.to/g70gj3eith1c",
                                       fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(len(verdict["sources"]), 3)
        self.assertFalse(any("master" in url for url, _h, _m in fetch.calls))

    def test_main_routes_hglink(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "master.m3u8": (200, SW_HLS,
                            {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://hglink.to/g70gj3eith1c"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "streamwish")
        self.assertEqual(printed["status"], "active")


class TestVidriftUnpack(unittest.TestCase):
    def test_movie_resolve_active(self):
        page_html = """
        <html><body>
        <script>
        var embedMeta = {
            "tmdbId": "550",
            "type": "movie",
            "orionStreams": [
                {"url": "/api/orion/abc123hash/master.m3u8?s=123&e=456", "type": "hls", "name": "Orion · Original"}
            ],
            "bigbangSubtitles": [{"label": "English", "url": "/sub.vtt"}]
        };
        </script>
        </body></html>
        """
        fetch = scripted_fetch({
            "embed/movie/550": (200, page_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidrift("https://embed.vidrift.net/embed/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidrift")
        self.assertEqual(verdict["final_url"], "https://embed.vidrift.net/api/orion/abc123hash/master.m3u8?s=123&e=456")
        self.assertEqual(len(verdict["subtitles"]), 1)

    def test_empty_streams_is_dead(self):
        page_html = '<html><script>var embedMeta = {"orionStreams": []};</script></html>'
        fetch = scripted_fetch({
            "embed/movie/999": (200, page_html, {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_vidrift("https://embed.vidrift.net/embed/movie/999", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("publishes no active streams", json.dumps(verdict["notes"]))

    def test_embed_fetch_sends_browser_headers_and_reads_gzip(self):
        # 2026-11-23: Cloudflare 403s the embed page on a UA-only (or
        # UA + Referer) fetch; only the full Chrome header set answers
        # 200, and it answers gzip, which stdlib cannot decode alone.
        page_html = """
        <html><body>
        <script>
        var embedMeta = {
            "tmdbId": "550",
            "type": "movie",
            "orionStreams": [
                {"url": "/api/orion/abc123hash/master.m3u8?s=123&e=456", "type": "hls", "name": "Orion · Original"}
            ],
            "bigbangSubtitles": []
        };
        </script>
        </body></html>
        """
        gzipped = gzip.compress(page_html.encode("utf-8"))
        fetch = scripted_fetch({
            "embed/movie/550": (200, gzipped, {"content-type": "text/html",
                                               "content-encoding": "gzip"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_vidrift("https://embed.vidrift.net/embed/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], "https://embed.vidrift.net/api/orion/abc123hash/master.m3u8?s=123&e=456")
        embed_calls = [c for c in fetch.calls if "embed/movie/550" in c[0]]
        self.assertEqual(len(embed_calls), 1)
        sent = embed_calls[0][1]
        for key in ("Accept", "Accept-Language", "Accept-Encoding",
                    "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site",
                    "Sec-Fetch-User", "sec-ch-ua", "sec-ch-ua-mobile",
                    "sec-ch-ua-platform", "Upgrade-Insecure-Requests",
                    "User-Agent"):
            self.assertIn(key, sent, f"embed fetch missing header {key}")
        self.assertNotIn("br", sent["Accept-Encoding"],
                         "Accept-Encoding must not offer Brotli: stdlib cannot decode it")
        probe_calls = [c for c in fetch.calls if "master.m3u8" in c[0]]
        self.assertEqual(len(probe_calls), 1)
        probe_headers = probe_calls[0][1]
        self.assertEqual(probe_headers.get("Referer"), "https://embed.vidrift.net/")
        self.assertIn("sec-ch-ua", probe_headers)


# Fixtures for TestUnwrapVidout, taken from the probed live shapes
# (2026-11-13, Phase C item 3): the wecollege find answer, the GitHub API
# movie text / TV season JSON, and a master + variant playlist pair in the
# urlset shape the live Kites master carries.
VIDOUT_WECOLLEGE_MOVIE = json.dumps({
    "movie_results": [{"id": 960875, "title": "The Chalk Line"}],
    "tv_results": [], "person_results": [],
}).encode("utf-8")
VIDOUT_WECOLLEGE_TV = json.dumps({
    "movie_results": [],
    "tv_results": [{"id": 1396, "name": "Breaking Bad"}],
    "person_results": [],
}).encode("utf-8")
VIDOUT_GITHUB_MOVIE = b"https://cdn.example.com/hls3/01/08725/2ryp7m05xrsm_,l,n,h,.urlset/master.txt"
VIDOUT_GITHUB_TV_S1 = json.dumps({
    "1": "https://cdn.example.com/v4/epu/99occ/cf-master.1760494247.txt",
    "2": "https://cdn.example.com/v4/epu/99occ/cf-master.1760494248.txt",
}).encode("utf-8")
VIDOUT_MASTER = (
    "#EXTM3U\n"
    "#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"audio0\",NAME=\"English\",LANGUAGE=\"en\","
    "AUTOSELECT=YES,DEFAULT=YES,CHANNELS=\"2\",URI=\"index-f1-a1.txt\"\n"
    "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=522386,RESOLUTION=852x480,"
    "FRAME-RATE=24.000,CODECS=\"avc1.64001e,mp4a.40.2\",VIDEO-RANGE=SDR,AUDIO=\"audio0\"\n"
    "index-f1-v1-a1.txt\n"
    "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1045047,RESOLUTION=1280x720,"
    "FRAME-RATE=24.000,CODECS=\"avc1.64001f,mp4a.40.2\",VIDEO-RANGE=SDR,AUDIO=\"audio0\"\n"
    "index-f2-v1-a1.txt\n"
    "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=2164674,RESOLUTION=1920x1080,"
    "FRAME-RATE=24.000,CODECS=\"avc1.640028,mp4a.40.2\",VIDEO-RANGE=SDR,AUDIO=\"audio0\"\n"
    "index-f3-v1-a1.txt\n"
).encode("utf-8")
# The live variant playlist: segments wear a .woff2 name (disguised MPEG-TS,
# served as video/MP2T) on absolute paths — no .ts line anywhere.
VIDOUT_VARIANT = (
    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n"
    "#EXTINF:10.0,\n/hls3/01/08725/seg-1-f3-v1-a1.woff2\n"
    "#EXTINF:10.0,\n/hls3/01/08725/seg-2-f3-v1-a1.woff2\n"
).encode("utf-8")
# A plain .ts variant playlist, for the .ts-first branch of _first_media_segment.
VIDOUT_VARIANT_TS = (
    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n"
    "#EXTINF:10.0,\nseg-0001.ts\n#EXTINF:10.0,\nseg-0002.ts\n"
).encode("utf-8")
# A Shaka Packager (fMP4/CMAF) master + variant, the shape the CloudFront TV
# masters carry: variants are h264_*.m3u8, segments are .m4s under ../dash/.
VIDOUT_MASTER_FMP4 = (
    "#EXTM3U\n"
    "## Generated with https://github.com/google/shaka-packager version v2.4.3-dd9870075f-release\n\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=2136250,CODECS=\"avc1.640028,mp4a.40.2\",RESOLUTION=852x480,FRAME-RATE=25.000,VIDEO-RANGE=SDR,AUDIO=\"audio\"\n"
    "h264_480_high_1750k.m3u8\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=12335566,CODECS=\"avc1.640028,mp4a.40.2\",RESOLUTION=1920x1080,FRAME-RATE=25.000,VIDEO-RANGE=SDR,AUDIO=\"audio\"\n"
    "h264_1080_high_5800k.m3u8\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=504022,CODECS=\"avc1.640028,mp4a.40.2\",RESOLUTION=320x180,FRAME-RATE=25.000,VIDEO-RANGE=SDR,AUDIO=\"audio\"\n"
    "h264_180_high_235k.m3u8\n"
).encode("utf-8")
VIDOUT_VARIANT_FMP4 = (
    "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:6\n#EXT-X-PLAYLIST-TYPE:VOD\n"
    "#EXT-X-MAP:URI=\"../dash/h264_high_segments/h264_1080_high_5800k.mp4\"\n"
    "#EXTINF:6.000,\n../dash/h264_high_segments/h264_1080_high_5800k_1.m4s\n"
    "#EXTINF:6.000,\n../dash/h264_high_segments/h264_1080_high_5800k_2.m4s\n"
).encode("utf-8")
# A 512-byte fMP4 segment slice: an styp box (size 36) with isom/iso8/mp41/
# dash/avc1 brands — the exact first 32 bytes of a live CloudFront segment.
VIDOUT_FMP4_BYTES = (b"\x00\x00\x00\x24stypisom\x00\x00\x00\x00iso8mp41dashavc1"
                     + b"\x00" * 480)
# A 512-byte MPEG-TS slice: 0x47 sync at offset 0 and offset 188.
VIDOUT_TS_BYTES = b"\x47" + b"\x00" * 187 + b"\x47" + b"\x00" * 323


class TestVidoutRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_vidout_page("https://vidout.pages.dev/movie/tt12683756"))

    def test_tv_url_is_recognized(self):
        self.assertTrue(hr.is_vidout_page("https://vidout.pages.dev/tv/tt0903747"))
        self.assertTrue(hr.is_vidout_page("https://vidout.pages.dev/tv/tt0903747/1/2"))
        # The TMDB-id TV shape: /tv/<tmdb>/s<season>/e<episode>.
        self.assertTrue(hr.is_vidout_page("https://vidout.pages.dev/tv/315036/s1/e31"))

    def test_invalid_url_is_rejected(self):
        self.assertFalse(hr.is_vidout_page("https://vidout.pages.dev/movie/"))
        self.assertFalse(hr.is_vidout_page("https://vidout.pages.dev/about"))
        self.assertFalse(hr.is_vidout_page("https://vidout.pages.dev/movie/abc"))
        self.assertFalse(hr.is_vidout_page("https://fakevidout.pages.dev/movie/tt12683756"))
        self.assertFalse(hr.is_vidout_page("https://vidout.pages.dev/movie/tt12683756/extra/deep"))
        self.assertFalse(hr.is_vidout_page("https://vidout.pages.dev/tv/315036/s1"))

    def test_url_parser_extracts_content_keys(self):
        movie = hr.vidout_parse_url("https://vidout.pages.dev/movie/tt12683756")
        self.assertEqual(movie, {"type": "movie", "imdb_id": "tt12683756",
                                 "tmdb_id": None, "season": None, "episode": None})
        tv = hr.vidout_parse_url("https://vidout.pages.dev/tv/tt0903747/1/2")
        self.assertEqual(tv, {"type": "tv", "imdb_id": "tt0903747",
                              "tmdb_id": None, "season": "1", "episode": "2"})
        tmdb_tv = hr.vidout_parse_url("https://vidout.pages.dev/tv/315036/s1/e31")
        self.assertEqual(tmdb_tv, {"type": "tv", "imdb_id": None,
                                   "tmdb_id": "315036", "season": "1", "episode": "31"})


class TestUnwrapVidout(unittest.TestCase):
    def _movie_fetch(self, master_status=200, master_body=VIDOUT_MASTER):
        return scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (200, VIDOUT_GITHUB_MOVIE,
                                 {"content-type": "text/plain"}),
            "urlset/master.txt": (master_status, master_body,
                                  {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })

    def test_movie_resolve_active(self):
        fetch = self._movie_fetch()
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidout")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/hls3/01/08725/2ryp7m05xrsm_,l,n,h,.urlset/master.txt")
        # The highest variant wins, so the quality is the 1080p rendition.
        self.assertEqual(verdict["quality"], "1080p")
        # The manifest fetch is a ranged GET carrying the vidout page as Referer.
        master_calls = [c for c in fetch.calls if "master.txt" in c[0]]
        self.assertEqual(len(master_calls), 1)
        self.assertEqual(master_calls[0][1].get("Referer"),
                         "https://vidout.pages.dev/movie/tt12683756")
        self.assertEqual(master_calls[0][1].get("Range"), "bytes=0-1023")
        # The segment probe carries the same Referer.
        seg_calls = [c for c in fetch.calls if "seg-1-f3-v1-a1.woff2" in c[0]]
        self.assertEqual(len(seg_calls), 1)
        self.assertEqual(seg_calls[0][1].get("Referer"),
                         "https://vidout.pages.dev/movie/tt12683756")

    def test_tv_resolve_active(self):
        fetch = scripted_fetch({
            "3/find/tt0903747": (200, VIDOUT_WECOLLEGE_TV,
                                 {"content-type": "application/json"}),
            "hls/tv/1396/S1.json": (200, VIDOUT_GITHUB_TV_S1,
                                    {"content-type": "application/json"}),
            "cf-master.1760494247.txt": (200, VIDOUT_MASTER,
                                         {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/tv/tt0903747/1/1",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidout")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/v4/epu/99occ/cf-master.1760494247.txt")
        self.assertEqual(verdict["quality"], "1080p")

    def test_tv_tmdb_shape_skips_wecollege_find(self):
        # /tv/<tmdb>/s<s>/e<e> already carries the TMDB id: no find request
        # is made (scripted_fetch 404s unmatched URLs, so a find attempt
        # would surface as "wecollege find HTTP 404").
        fetch = scripted_fetch({
            "hls/tv/1396/S1.json": (200, VIDOUT_GITHUB_TV_S1,
                                    {"content-type": "application/json"}),
            "cf-master.1760494247.txt": (200, VIDOUT_MASTER,
                                         {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/tv/1396/s1/e1",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidout")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/v4/epu/99occ/cf-master.1760494247.txt")
        self.assertFalse(any("3/find/" in c[0] for c in fetch.calls))

    def test_master_requires_referer(self):
        # The CDN 404s a bare master GET and answers 200 with the vidout
        # page as Referer — if the resolver ever stops sending it, this fails.
        page = "https://vidout.pages.dev/movie/tt12683756"

        def fetch(url, headers=None, timeout=None, method="GET", follow=True, data=None):
            headers = headers or {}
            if "3/find/" in url:
                return 200, VIDOUT_WECOLLEGE_MOVIE, {"content-type": "application/json"}, url
            if "hls/movie/" in url:
                return 200, VIDOUT_GITHUB_MOVIE, {"content-type": "text/plain"}, url
            if "master.txt" in url or "index-f" in url or ".woff2" in url:
                if headers.get("Referer") != page:
                    return 404, b"", {"content-type": "text/html"}, url
                if "master.txt" in url:
                    return 200, VIDOUT_MASTER, {"content-type": "application/vnd.apple.mpegurl"}, url
                if "index-f" in url:
                    return 200, VIDOUT_VARIANT, {"content-type": "application/vnd.apple.mpegurl"}, url
                return 206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}, url
            return 404, b"", {"content-type": "text/html"}, url

        verdict = hr.unwrap_vidout(page, fetch=fetch)
        self.assertEqual(verdict["status"], "active")

    def test_github_404_is_unknown_not_dead(self):
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (404, b"", {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not in the API", json.dumps(verdict["notes"]))

    def test_wecollege_no_match_is_unknown(self):
        empty = json.dumps({"movie_results": [], "tv_results": [],
                            "person_results": []}).encode("utf-8")
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, empty, {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no movie match", json.dumps(verdict["notes"]))

    def test_master_404_is_unknown_not_dead(self):
        # A master that 404s is a stale/expired URL — the API may refresh
        # it — so it is "unknown", never "dead".
        fetch = self._movie_fetch(master_status=404, master_body=b"")
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("master playlist HTTP 404", json.dumps(verdict["notes"]))

    def test_segment_probe_failure_is_unknown(self):
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (200, VIDOUT_GITHUB_MOVIE,
                                 {"content-type": "text/plain"}),
            "urlset/master.txt": (200, VIDOUT_MASTER,
                                  {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (404, b"", {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("segment probe HTTP 404", json.dumps(verdict["notes"]))

    def test_ts_segments_still_work(self):
        # A variant playlist whose segments are plain .ts takes the
        # .ts-first branch of _first_media_segment.
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (200, VIDOUT_GITHUB_MOVIE,
                                 {"content-type": "text/plain"}),
            "urlset/master.txt": (200, VIDOUT_MASTER,
                                  {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT_TS,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-0001.ts": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        seg_calls = [c for c in fetch.calls if "seg-0001.ts" in c[0]]
        self.assertEqual(len(seg_calls), 1)

    def test_fmp4_segments_are_active(self):
        # The CloudFront TV masters are Shaka Packager fMP4: the segments
        # are .m4s (styp box, binary/octet-stream), not MPEG-TS — they
        # still count as active.
        github_tv = json.dumps({
            "9": "https://cdn.example.com/video/abc123/2/hls/h264_master.m3u8",
        }).encode("utf-8")
        fetch = scripted_fetch({
            "hls/tv/92779/S1.json": (200, github_tv,
                                     {"content-type": "application/json"}),
            "h264_master.m3u8": (200, VIDOUT_MASTER_FMP4,
                                 {"content-type": "application/vnd.apple.mpegurl"}),
            "h264_1080_high_5800k.m3u8": (200, VIDOUT_VARIANT_FMP4,
                                          {"content-type": "application/vnd.apple.mpegurl"}),
            "h264_1080_high_5800k_1.m4s": (206, VIDOUT_FMP4_BYTES,
                                           {"content-type": "binary/octet-stream"}),
        })
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/tv/92779/s1/e9",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vidout")
        self.assertEqual(verdict["quality"], "1080p")

    def test_fmp4_segment_detection(self):
        self.assertTrue(hr._is_fmp4_segment(VIDOUT_FMP4_BYTES))
        self.assertTrue(hr._is_fmp4_segment(b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"))
        self.assertTrue(hr._is_fmp4_segment(b"\x00\x00\x10\x00moof" + b"\x00" * 100))
        self.assertFalse(hr._is_fmp4_segment(b""))
        self.assertFalse(hr._is_fmp4_segment(b"\x00\x00\x00\x08xxxx"))
        self.assertFalse(hr._is_fmp4_segment(VIDOUT_TS_BYTES))

    def test_verify_false_skips_probing(self):
        fetch = self._movie_fetch(master_status=404, master_body=b"")
        verdict = hr.unwrap_vidout("https://vidout.pages.dev/movie/tt12683756",
                                   fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/hls3/01/08725/2ryp7m05xrsm_,l,n,h,.urlset/master.txt")

    def test_not_a_vidout_url_is_unknown(self):
        verdict = hr.unwrap_vidout("https://example.com/movie/tt12683756",
                                   fetch=self._movie_fetch())
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a vidout page URL", json.dumps(verdict["notes"]))


class TestIqsmartUnpack(unittest.TestCase):
    def test_movie_resolve_active(self):
        api_resp = json.dumps({"data": [{"fileslug": "slug123"}]}).encode("utf-8")
        mresult_raw = json.dumps({"smwh": "hanerix_hash"}).encode("utf-8")
        mresult_b64 = base64.b64encode(mresult_raw).decode("utf-8")
        helper_resp = json.dumps({"mresult": mresult_b64}).encode("utf-8")
        han_packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=123&e=456\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        han_html = f"<html><script>{han_packed}</script></html>"

        fetch = scripted_fetch({
            "mymovieapi": (200, api_resp, {"content-type": "application/json"}),
            "embedhelper2.php": (200, helper_resp, {"content-type": "application/json"}),
            "hanerix.com/e/": (200, han_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_iqsmart("https://streams.iqsmartgames.com/embed/movie/tt35786199?key=mykey", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "iqsmart")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/hls/master.m3u8?s=123&e=456")

    def test_tv_resolve_active(self):
        api_resp = json.dumps({"data": [{"fileslug": "slug_tv"}]}).encode("utf-8")
        mresult_raw = json.dumps({"smwh": "han_tv"}).encode("utf-8")
        mresult_b64 = base64.b64encode(mresult_raw).decode("utf-8")
        helper_resp = json.dumps({"mresult": mresult_b64}).encode("utf-8")
        han_packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/tv_master.m3u8?s=123&e=456\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        han_html = f"<html><script>{han_packed}</script></html>"

        fetch = scripted_fetch({
            "myseriesapi": (200, api_resp, {"content-type": "application/json"}),
            "embedhelper2.php": (200, helper_resp, {"content-type": "application/json"}),
            "hanerix.com/e/": (200, han_html, {"content-type": "text/html"}),
            "tv_master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_iqsmart("https://streams.iqsmartgames.com/embed/tv/139512/2/2?key=mykey", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/hls/tv_master.m3u8?s=123&e=456")

    def test_empty_api_is_dead(self):
        api_resp = json.dumps({"data": []}).encode("utf-8")
        fetch = scripted_fetch({
            "mymovieapi": (200, api_resp, {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_iqsmart("https://streams.iqsmartgames.com/embed/movie/tt999999?key=mykey", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_list_mresult_is_unknown_not_a_crash(self):
        # final-origin-map: unwrap_iqsmart crashed (AttributeError) when
        # mresult decoded to a list. The shared decoder answers None.
        api_resp = json.dumps({"data": [{"fileslug": "slug123"}]}).encode("utf-8")
        mresult_b64 = base64.b64encode(b"[]").decode("utf-8")
        helper_resp = json.dumps({"mresult": mresult_b64}).encode("utf-8")
        fetch = scripted_fetch({
            "mymovieapi": (200, api_resp, {"content-type": "application/json"}),
            "embedhelper2.php": (200, helper_resp, {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_iqsmart("https://streams.iqsmartgames.com/embed/movie/tt35786199?key=mykey", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a mirror map", json.dumps(verdict["notes"]))


class TestTheneozenRecognition(unittest.TestCase):
    def test_recognises_movie_and_tv_embeds(self):
        self.assertTrue(hr.is_theneozen_embed("https://streams.theneozen.com/embed/movie/tt39139925?key=abc"))
        self.assertTrue(hr.is_theneozen_embed("https://streams.theneozen.com/embed/movie/12345?key=abc"))
        self.assertTrue(hr.is_theneozen_embed("https://streams.theneozen.com/embed/tv/139512/2/2?key=abc"))

    def test_rejects_non_embeds(self):
        self.assertFalse(hr.is_theneozen_embed("https://streams.theneozen.com/"))
        self.assertFalse(hr.is_theneozen_embed("https://pro.theneozen.com/svid/abc123"))
        self.assertFalse(hr.is_theneozen_embed("https://streams.iqsmartgames.com/embed/movie/tt35786199?key=abc"))

    def test_parse_url(self):
        movie = hr.theneozen_parse_url("https://streams.theneozen.com/embed/movie/tt39139925?key=mykey")
        self.assertEqual(movie, {"type": "movie", "id": "tt39139925",
                                 "season": None, "episode": None, "key": "mykey"})
        tv = hr.theneozen_parse_url("https://streams.theneozen.com/embed/tv/139512/2/3?key=mykey")
        self.assertEqual(tv, {"type": "tv", "id": "139512",
                              "season": "2", "episode": "3", "key": "mykey"})


# ---------------------------------------------------------------------------
# theneozen — file-index API (netcap multimovies §5)
# ---------------------------------------------------------------------------

THENEOZEN_FILES = [
    {"filename": "Title 2026 Hindi Hdtc 1080P X264 Avc Hc Esub",
     "fileslug": "hdtc1080", "fsize": "4.4 GB"},
    {"filename": "Title 2026 1080p NF WEB DL Hindi DDP5 1 H 265",
     "fileslug": "webdl1080", "fsize": "3.94 GB"},
    {"filename": "Title 2026 Hindi HDTC 720p x265 HEVC HC ESub",
     "fileslug": "hdtc720", "fsize": "1.19 GB"},
    {"filename": "Title 2026 1080p NF WEB DL Hindi DDP5 1 H 265",
     "fileslug": "webdl1080b", "fsize": "3.94 GB"},
]

THENEOZEN_HAN_PACKED = (
    "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
    "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=123&e=456\";',10,3,"
    "'|var|links'.split('|'),0,{}))"
)
THENEOZEN_HAN_HTML = f"<html><script>{THENEOZEN_HAN_PACKED}</script></html>"


def _theneozen_helper(mresult_map):
    mresult_b64 = base64.b64encode(
        json.dumps(mresult_map).encode("utf-8")).decode("utf-8")
    return json.dumps({
        "sources": {
            "smwh": {"siteUrl": "https://hanerix.com/e/",
                     "friendlyName": "streamhg",
                     "encryptedValue": "enc-value",
                     "encryptedSiteName": "enc-site",
                     "encryptedApiKey": "enc-key"},
            "flmn": {"siteUrl": "https://bysetayico.com/e/",
                     "friendlyName": "byse",
                     "encryptedValue": "enc-value-2",
                     "encryptedSiteName": "enc-site-2",
                     "encryptedApiKey": "enc-key-2"},
            "flls": {"siteUrl": "https://morencius.com/v/",
                     "friendlyName": "earnvids",
                     "encryptedValue": "enc-value-3",
                     "encryptedSiteName": "enc-site-3",
                     "encryptedApiKey": "enc-key-3"},
        },
        "mresult": mresult_b64, "sid": "webdl1080",
        "dl_icon": True, "domain_blocked": False,
    }).encode("utf-8")


def _theneozen_fetch(files=THENEOZEN_FILES, helper=None, check_body=b"Online",
                     evid=None):
    api_resp = json.dumps({"success": True, "message": "ok",
                           "data": files}).encode("utf-8")
    script = {
        "mymovieapi": (200, api_resp, {"content-type": "application/json"}),
        "myseriesapi": (200, api_resp, {"content-type": "application/json"}),
        "embedhelper2.php": (200, helper if helper is not None else
                             _theneozen_helper({"smwh": "hanerixcode1",
                                                "flls": "earncode1234",
                                                "flmn": "bysecode1234"}),
                             {"content-type": "application/json"}),
        "check_st_strm.php": (200, check_body, {"content-type": "text/html"}),
        "hanerix.com/e/": (200, THENEOZEN_HAN_HTML, {"content-type": "text/html"}),
        "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3",
                        {"content-type": "application/vnd.apple.mpegurl"}),
    }
    if evid is not None:
        script = {"evid/webdl1080": evid, **script}
    script["evid/"] = (302, b"", {"location": "https://pro.theneozen.com/svid/faketoken123"})
    script["svid/"] = (200, "<html>player</html>", {"content-type": "text/html"})
    return scripted_fetch(script)


class TestTheneozenUnpack(unittest.TestCase):
    URL = "https://streams.theneozen.com/embed/movie/tt39139925?key=mykey"

    def test_movie_resolve_active_prefers_webdl_over_hdtc(self):
        verdict = hr.unwrap_theneozen(self.URL, fetch=_theneozen_fetch())
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "theneozen")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example.com/hls/master.m3u8?s=123&e=456")
        # The 4.4 GB HDTC is bigger but a worse print: the 3.94 GB WEB-DL wins.
        self.assertIn("WEB DL", verdict["file"]["filename"])
        self.assertEqual(verdict["file"]["fsize"], "3.94 GB")
        self.assertEqual(len(verdict["files"]), 4)
        self.assertIn("Online", json.dumps(verdict["notes"]))
        fetch = _theneozen_fetch()
        hr.unwrap_theneozen(self.URL, fetch=fetch)
        api_call = [c for c in fetch.calls if "mymovieapi" in c[0]][0]
        self.assertEqual(api_call[1].get("Referer"), self.URL)

    def test_first_file_without_svid_falls_through_to_next(self):
        # "evid/webdl1080" is a substring of both WEB-DL evid URLs, so
        # both WEB-DL copies fail the svid step and the HDTC copy serves.
        fetch = _theneozen_fetch(evid=(200, b"<html>no redirect</html>", {}))
        verdict = hr.unwrap_theneozen(self.URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertIn("Hdtc", verdict["file"]["filename"])

    def test_list_mresult_is_unknown_not_a_crash(self):
        helper = json.dumps({
            "sources": {}, "mresult": base64.b64encode(b"[]").decode("utf-8"),
            "sid": "webdl1080", "domain_blocked": False,
        }).encode("utf-8")
        verdict = hr.unwrap_theneozen(self.URL, fetch=_theneozen_fetch(helper=helper))
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a mirror map", json.dumps(verdict["notes"]))

    def test_no_streamhg_mirror_names_alternates(self):
        helper = _theneozen_helper({"flls": "earncode1234", "flmn": "bysecode1234"})
        verdict = hr.unwrap_theneozen(self.URL, fetch=_theneozen_fetch(helper=helper))
        self.assertEqual(verdict["status"], "unknown")
        notes = json.dumps(verdict["notes"])
        self.assertIn("no streamhg mirror", notes)
        self.assertIn("byse", notes)
        self.assertIn("earnvids", notes)

    def test_empty_index_is_dead(self):
        verdict = hr.unwrap_theneozen(self.URL, fetch=_theneozen_fetch(files=[]))
        self.assertEqual(verdict["status"], "dead")

    def test_missing_key_is_unknown(self):
        verdict = hr.unwrap_theneozen(
            "https://streams.theneozen.com/embed/movie/tt39139925",
            fetch=_theneozen_fetch())
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no key", json.dumps(verdict["notes"]))

    def test_tv_calls_myseriesapi(self):
        fetch = _theneozen_fetch()
        verdict = hr.unwrap_theneozen(
            "https://streams.theneozen.com/embed/tv/139512/2/2?key=mykey", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        api_call = [c for c in fetch.calls if "myseriesapi" in c[0]][0]
        self.assertIn("season=2&epname=2", api_call[0])
        self.assertIn("tmdbid=139512", api_call[0])

    def test_health_check_not_online_is_a_note_not_a_failure(self):
        fetch = _theneozen_fetch(check_body=b"Invalid Links")
        verdict = hr.unwrap_theneozen(self.URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertIn("Invalid Links", json.dumps(verdict["notes"]))

    def test_file_ranking(self):
        ranked = hr._theneozen_rank_files(THENEOZEN_FILES)
        self.assertIn("WEB DL", ranked[0]["filename"])
        self.assertIn("WEB DL", ranked[1]["filename"])
        self.assertIn("Hdtc 1080P", ranked[2]["filename"])
        self.assertIn("HDTC 720p", ranked[3]["filename"])
        self.assertEqual(hr._theneozen_parse_size("3.94 GB"), 4230542786)
        self.assertEqual(hr._theneozen_parse_size("700 MB"), 734003200)
        self.assertEqual(hr._theneozen_parse_size("nonsense"), 0)


class TestFilmuUnpack(unittest.TestCase):
    def test_hls_stream_active(self):
        page_html = (
            '<html><body>'
            'var stream = "https://dash-hls-bridge.workers.dev/?url=https%3A%2F%2Fsacdn.example.com%2Fmaster.m3u8\\u0026Policy=abc";'
            '</body></html>'
        )
        fetch = scripted_fetch({
            "vidly.pro/movie/550": (200, page_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_filmu("https://vidly.pro/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "filmu")
        self.assertEqual(verdict["final_url"], "https://dash-hls-bridge.workers.dev/?url=https%3A%2F%2Fsacdn.example.com%2Fmaster.m3u8&Policy=abc")

    def test_no_stream_is_dead(self):
        page_html = "<html><body>No stream available</body></html>"
        fetch = scripted_fetch({
            "vidly.pro/movie/999": (200, page_html, {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_filmu("https://vidly.pro/movie/999", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")


class TestCineverseUnpack(unittest.TestCase):
    def test_direct_vidrift_active(self):
        proxy_html = (
            '<html><script>'
            'var src="https:\\/\\/embed.vidrift.net\\/api\\/orion\\/abcdef123\\/master.m3u8";'
            '</script></html>'
        )
        fetch = scripted_fetch({
            "proxy.php": (200, proxy_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_cineverse("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"], "https://embed.vidrift.net/api/orion/abcdef123/master.m3u8")

    def test_vidbolt_fallback_active(self):
        proxy_html = (
            '<html><script>'
            'var EMBED_URL="https:\\/\\/vidbolt.xyz\\/embed\\/movie\\/550?autoPlay=true";'
            '</script></html>'
        )
        vb_api = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "proxy.php": (200, proxy_html, {"content-type": "text/html"}),
            "api/resolve": (200, vb_api, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_cineverse("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/stream.m3u8")

    def test_relative_stream_proxy_url_active(self):
        proxy_html = (
            '<html><script>'
            r'var src="\/stream_proxy.php?url=https%3A%2F%2Fexample.com%2Fmaster.m3u8";'
            '</script></html>'
        )
        fetch = scripted_fetch({
            "stream_proxy.php": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
            "/proxy.php": (200, proxy_html, {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_cineverse("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"], "https://rozgarlelo.modiplay.xyz/stream_proxy.php?url=https%3A%2F%2Fexample.com%2Fmaster.m3u8")

    def test_vidrift_iframe_fallback_active(self):
        # Measured 2026-11-13: the proxy page is now a wrapper with an
        # <iframe> to the vidrift embed instead of a directSrc or EMBED_URL.
        proxy_html = (
            '<html><head></head><body>'
            '<iframe id="emb" src="https://embed.vidrift.net/embed/movie/550" '
            'allowfullscreen="true"></iframe></body></html>'
        )
        vidrift_html = """
        <html><body><script>
        var embedMeta = {
            "tmdbId": "550",
            "type": "movie",
            "orionStreams": [
                {"url": "/api/orion/abc123hash/master.m3u8?s=123&e=456", "type": "hls", "name": "Orion"}
            ],
            "bigbangSubtitles": []
        };
        </script></body></html>
        """
        fetch = scripted_fetch({
            "proxy.php": (200, proxy_html, {"content-type": "text/html"}),
            "embed/movie/550": (200, vidrift_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_cineverse("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"], "https://embed.vidrift.net/api/orion/abc123hash/master.m3u8?s=123&e=456")
        self.assertIn("chained through vidrift", json.dumps(verdict["notes"]))

    def test_a_proxy_page_with_no_offer_is_unknown_not_dead(self):
        # A proxy page that carries none of the three known offers is a shape
        # that moved again, not a dead file.
        proxy_html = '<html><body><p>player loading</p></body></html>'
        fetch = scripted_fetch({
            "proxy.php": (200, proxy_html, {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_cineverse("https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no vidrift stream, vidrift embed, or supported fallback embed",
                      json.dumps(verdict["notes"]))


# ---------------------------------------------------------------------------
# Doodstream: recognition + the pass_md5 chain (Phase C item 6)
#
# The fixtures follow the documented CloudStream/JDownloader chain — no live
# file was found in the 2026-11-13 sample to read the literal page shape
# from, so the tests pin the chain the code implements and the live yield
# probe (not these fixtures) is what proves a real file resolves.
# ---------------------------------------------------------------------------

DOOD_EMBED = "https://doodstream.com/e/valrxqbg7maz"
DOOD_FILE = "https://doodstream.com/d/valrxqbg7maz"
DOOD_PASS = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
DOOD_EMBED_PAGE = (
    '<html><head></head><body>'
    '<script>var pass_md5 = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6";</script>'
    '</body></html>'
)
DOOD_DIRECT = ("https://xyz.doodcdn.co/ab12cd34ef56/valrxqbg7maz.mp4"
               "?token=abcdef123456&expiry=1799999999")


class TestCineversePerTitleServers(unittest.TestCase):
    """Double-verify correction: the modiplay sub-server set is per-title
    (vsembed absent on some titles) — unwrap_cineverse must parse the
    embed page's proxy.php list fresh and fall back when vsembed is not
    listed, or when its chain fails."""

    _EMBED_URL = "https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550"

    def _embed_page(self, servers):
        links = "".join(
            '<a href="/proxy.php?p=%s&amp;c=%s">%s</a>' % (name, code, name)
            for name, code in servers)
        return "<html><body><div class=\"servers\">%s</div></body></html>" % links

    def _bingr_direct_src(self):
        # Same escaped proxy page as test_direct_vidrift_active.
        return "<html><script>var src=\"https:\\/\\/embed.vidrift.net\\/api\\/orion\\/abcdef123\\/master.m3u8\";</script></html>"

    def test_vsembed_listed_is_tried_first(self):
        epoch = int(time.time()) + 5 * 3600
        fetch = scripted_fetch({
            "embed/tmdb/movie?id=550": (200, self._embed_page(
                [("vsembed", "zl1it"), ("vidrift", "550%3Amovie%3A0%3A0")]),
                {"content-type": "text/html"}),
            "api/download/tiers": (200, VSEMBED_TIERS_ZL1IT,
                                   {"content-type": "application/json"}),
            "api/download/get": (302, b"",
                                 {"location": _vsembed_file_url(epoch)}),
            _vsembed_file_url(epoch).split("//", 1)[1].split("/", 1)[0]: (
                206, b"\x00\x00\x00\x18ftypisom",
                {"content-type": "video/mp4"}),
        })
        verdict = hr.unwrap_cineverse(self._EMBED_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"], _vsembed_file_url(epoch))
        self.assertIn("chained through vsembed", verdict["notes"][0])

    def test_vsembed_absent_falls_back_to_bingr(self):
        fetch = scripted_fetch({
            "embed/tmdb/movie?id=550": (200, self._embed_page(
                [("vidrift", "550%3Amovie%3A0%3A0")]),
                {"content-type": "text/html"}),
            "proxy.php": (200, self._bingr_direct_src(),
                          {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3",
                            {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_cineverse(self._EMBED_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "cineverse")
        self.assertEqual(verdict["final_url"],
                         "https://embed.vidrift.net/api/orion/abcdef123/master.m3u8")

    def test_vsembed_listed_but_dead_falls_back_to_bingr(self):
        fetch = scripted_fetch({
            "embed/tmdb/movie?id=550": (200, self._embed_page(
                [("vsembed", "zl1it"), ("vidrift", "550%3Amovie%3A0%3A0")]),
                {"content-type": "text/html"}),
            "api/download/tiers": (404, b"not found",
                                   {"content-type": "text/plain"}),
            "proxy.php": (200, self._bingr_direct_src(),
                          {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3",
                            {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_cineverse(self._EMBED_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"],
                         "https://embed.vidrift.net/api/orion/abcdef123/master.m3u8")


class TestDoodstreamRecognition(unittest.TestCase):
    def test_both_published_shapes_name_the_same_file(self):
        self.assertEqual(hr.doodstream_parse_url(DOOD_EMBED), {"id": "valrxqbg7maz"})
        self.assertEqual(hr.doodstream_parse_url(DOOD_FILE), {"id": "valrxqbg7maz"})
        self.assertTrue(hr.is_doodstream_url(DOOD_EMBED))
        self.assertTrue(hr.is_doodstream_url(DOOD_FILE))

    def test_mirrors_and_the_redirect_target_are_doodstream(self):
        self.assertTrue(hr.is_doodstream_url("https://dood.watch/e/abc123"))
        self.assertTrue(hr.is_doodstream_url("https://dood.pm/d/abc123"))
        self.assertTrue(hr.is_doodstream_url("https://playmogo.com/e/abc123"))

    def test_phase5_hosts_are_doodstream(self):
        # Phase 5 census (2026-11-29): the `dood` label also rides
        # dood.yt, and `dooood` (dooood.com) carries the same /d/ shape.
        self.assertTrue(hr.is_doodstream_url("https://dood.yt/d/abc123"))
        self.assertTrue(hr.is_doodstream_url("https://dooood.com/d/abc123"))
        self.assertEqual(hr.doodstream_parse_url("https://dood.yt/d/abc123"),
                         {"id": "abc123"})
        self.assertEqual(hr.doodstream_parse_url("https://dooood.com/e/abc123"),
                         {"id": "abc123"})

    def test_wf_and_ws_mirrors_are_doodstream(self):
        # 2026-12-09: dood.wf and dood.ws 301 to playmogo.com (live probe
        # from the VM), so they are Dood brand hosts; the /d/ and /e/
        # shapes parse the same as on the other mirrors.
        self.assertTrue(hr.is_doodstream_url("https://dood.wf/d/imgvt2uc8oci"))
        self.assertTrue(hr.is_doodstream_url("https://dood.ws/e/n2gcyy8nb1tu"))
        self.assertEqual(hr.doodstream_parse_url("https://dood.wf/d/imgvt2uc8oci"),
                         {"id": "imgvt2uc8oci"})
        self.assertEqual(hr.doodstream_parse_url("https://dood.ws/e/n2gcyy8nb1tu"),
                         {"id": "n2gcyy8nb1tu"})
        # The unproven lookalikes stay out: dood.work does not resolve,
        # doodrive.com 403s, doods.pro and dood.re reset the connection —
        # none of them proved a redirect to the brand host.
        for url in ("https://dood.work/d/t9fcz6yryzy8",
                    "https://doodrive.com/f/8x1woo",
                    "https://doods.pro/d/j0qpug3wnu6u",
                    "https://dood.re/d/npvw6cz50erg"):
            self.assertFalse(hr.is_doodstream_url(url), url)

    def test_other_hosts_and_paths_are_not_doodstream(self):
        for url in ("https://doodstream.com/x/abc123",
                    "https://doodstream.com/e/",
                    "https://example.com/e/abc123",
                    "https://doodstream.com.evil.test/e/abc123",
                    "not a url"):
            self.assertFalse(hr.is_doodstream_url(url), url)


class TestUnwrapDoodstream(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "doodstream.com/e/": (200, DOOD_EMBED_PAGE, {"content-type": "text/html"}),
            "pass_md5/": (200, DOOD_DIRECT, {"content-type": "text/plain"}),
            ".mp4": (206, b"\x00\x00\x00 ftypisom",
                     {"content-type": "video/mp4", "content-range": "bytes 0-511/999"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_embed_page(self):
        fetch = self.scripted()
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "doodstream")
        self.assertEqual(verdict["final_url"], DOOD_DIRECT)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 999)

    def test_the_file_page_runs_the_same_chain(self):
        fetch = self.scripted()
        verdict = hr.unwrap_doodstream(DOOD_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], DOOD_DIRECT)
        # The /d/ page is normalised to the /e/ embed page before any fetch.
        self.assertTrue(fetch.calls[0][0].endswith("/e/valrxqbg7maz"))

    def test_the_pass_md5_step_runs_on_the_host_the_embed_landed_on(self):
        # Measured 2026-11-13: doodstream.com/e/<id> 302s to
        # playmogo.com/e/<id>; the /pass_md5/ step must run there, not on the
        # host the catalog row named. scripted_fetch cannot return a different
        # final URL, so this one uses a hand-rolled fetch.
        calls = []

        def fetch(url, headers=None, timeout=None, method="GET", follow=True, data=None):
            calls.append((url, headers or {}))
            if url == DOOD_EMBED:
                return 200, DOOD_EMBED_PAGE, {"content-type": "text/html"}, \
                    "https://playmogo.com/e/valrxqbg7maz"
            if url == "https://playmogo.com/pass_md5/" + DOOD_PASS:
                return 200, DOOD_DIRECT, {"content-type": "text/plain"}, url
            if url == DOOD_DIRECT:
                return 206, b"\x00\x00\x00 ftypisom", \
                    {"content-type": "video/mp4",
                     "content-range": "bytes 0-511/999"}, url
            return 404, b"", {"content-type": "text/html"}, url

        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual([u for u, _h in calls],
                         [DOOD_EMBED,
                          "https://playmogo.com/pass_md5/" + DOOD_PASS,
                          DOOD_DIRECT])
        self.assertEqual(calls[1][1].get("Referer"),
                         "https://playmogo.com/e/valrxqbg7maz")

    def test_a_removed_file_is_dead_not_unknown(self):
        # Measured 2026-11-13: the host's own words, served with HTTP 200.
        page = ("The resource you are looking for has been removed "
                "or is temporarily unavailable.")
        fetch = self.scripted(**{"doodstream.com/e/": (200, page, {})})
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("has been removed", json.dumps(verdict["notes"]))

    def test_an_embed_page_with_no_pass_md5_is_unknown(self):
        fetch = self.scripted(**{
            "doodstream.com/e/": (200, "<html><body>player</body></html>", {})})
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no pass_md5", json.dumps(verdict["notes"]))

    def test_a_pass_md5_step_that_refuses_is_unknown(self):
        fetch = self.scripted(**{"pass_md5/": (403, b"", {})})
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("pass_md5 HTTP 403", json.dumps(verdict["notes"]))

    def test_a_pass_md5_answer_that_is_not_a_url_is_unknown(self):
        fetch = self.scripted(**{"pass_md5/": (200, b"not a link", {})})
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a direct URL", json.dumps(verdict["notes"]))

    def test_embed_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = self.scripted(**{"doodstream.com/e/": (status, b"", {})})
            verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"embed page HTTP {status}", json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_pass_md5_answer(self):
        fetch = self.scripted()
        verdict = hr.unwrap_doodstream(DOOD_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], DOOD_DIRECT)
        self.assertEqual(len(fetch.calls), 2)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_doodstream_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_doodstream("https://example.com/e/abc123", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a doodstream URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])


# ---------------------------------------------------------------------------
# MediaFire (2026-12-09, re-crack report §16): file page -> Download
# button href -> direct file. The direct URL below is the live one from
# the world4ufree Dark S01E01 trace (download2288, 1.09 GB mkv); the
# token is minted per page load, so tests never fetch it live.
# ---------------------------------------------------------------------------

MF_FILE = "https://www.mediafire.com/file/afb8uo7pw1lonob/"
MF_DIRECT = ("https://download2288.mediafire.com/"
             "y3e74qoxyshgPhzLdRNOvmKriKfJXqAG1ORvxCglWOncKbuGuOueKfs0I8MIzbtMYjG3uknJuMP-ul6Mk2KlnTS3xlCDhBWdoMZfvj6cv1hhzKSqBkibhX-4-HmgcMinFMEc-erXTrRjmsWS3m5asUC4YbOdLeprwj2cn-F4QHxku4M/"
             "afb8uo7pw1lonob/Drk.S1E1.108p_w4ufree.site.mkv")
MF_PAGE = ('<html><head><title>Drk.S1E1.108p_w4ufree.site.mkv</title></head>'
           '<body><a id="downloadButton" href="' + MF_DIRECT + '">Download</a>'
           '</body></html>')


class TestMediafireRecognition(unittest.TestCase):
    def test_file_page_recognised_with_or_without_filename(self):
        self.assertTrue(hr.is_mediafire_file(MF_FILE))
        self.assertTrue(hr.is_mediafire_file(
            MF_FILE + "Drk.S1E1.108p_w4ufree.site.mkv"))
        self.assertFalse(hr.is_mediafire_file(MF_DIRECT))
        self.assertFalse(hr.is_mediafire_file(
            "https://www.mediafire.com/folder/abc123/shared"))
        self.assertFalse(hr.is_mediafire_file("https://example.com/file/abc"))


class TestUnwrapMediafire(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "mediafire.com/file/": (200, MF_PAGE, {"content-type": "text/html"}),
            "download2288.mediafire.com": (
                206, b"\x1a\x45\xdf\xa3",
                {"content-type": "video/x-matroska",
                 "content-range": "bytes 0-511/1166506558"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_file_page(self):
        fetch = self.scripted()
        verdict = hr.unwrap_mediafire(MF_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "mediafire")
        self.assertEqual(verdict["final_url"], MF_DIRECT)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 1166506558)
        self.assertEqual(verdict["sources"][0]["label"],
                         "Drk.S1E1.108p_w4ufree.site.mkv")

    def test_the_page_fetch_carries_browser_headers(self):
        # Measured 2026-12-09: a bare UA answers 403 on the file page;
        # the fuller browser set answers 200.
        fetch = self.scripted()
        hr.unwrap_mediafire(MF_FILE, fetch=fetch)
        headers = fetch.calls[0][1]
        self.assertEqual(headers.get("Sec-Fetch-Dest"), "document")
        self.assertEqual(headers.get("Referer"), "https://www.mediafire.com/")

    def test_a_deleted_file_is_dead_not_unknown(self):
        fetch = self.scripted(**{"mediafire.com/file/": (404, b"", {})})
        verdict = hr.unwrap_mediafire(MF_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("file page HTTP 404", json.dumps(verdict["notes"]))

    def test_a_file_page_with_no_download_link_is_unknown(self):
        fetch = self.scripted(**{
            "mediafire.com/file/": (200, "<html><body>no link</body></html>", {})})
        verdict = hr.unwrap_mediafire(MF_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no download link", json.dumps(verdict["notes"]))

    def test_file_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = self.scripted(**{"mediafire.com/file/": (status, b"", {})})
            verdict = hr.unwrap_mediafire(MF_FILE, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"file page HTTP {status}", json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_href(self):
        fetch = self.scripted()
        verdict = hr.unwrap_mediafire(MF_FILE, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], MF_DIRECT)
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_mediafire_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_mediafire("https://example.com/file/abc123", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a mediafire file page URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_the_file_page_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("mediafire"),
                         hr.unwrap_mediafire)
        self.assertTrue(any(
            pred(MF_FILE) and fn is hr.unwrap_mediafire
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))



# ---------------------------------------------------------------------------
# bfdl.link (2026-12-09, re-crack report §11): Bollyflix bridge.
# Download page -> /go/ tokens -> go.moviesdl.site -> dl1.moviesdl.site.
# The tokens, hosts, and final file below are the live Gunmaaster G9
# chain; the md5/expires on the server-2 final URL are invented
# (server 2 was traced only to its go.moviesdl.site hop).
# ---------------------------------------------------------------------------

BFDL_PAGE = ("https://bfdl.link/download/"
             "watch-gunmaaster-g9-2026-hindi-hd?v=0")
BFDL_TOKEN_1 = "Z3VubWFhc3Rlci1nOS0yMDI2OjA6MA.N06afbn4T5da"
BFDL_TOKEN_2 = "Z3VubWFhc3Rlci1nOS0yMDI2OjA6MQ.dqyZhDfVcbxn"
BFDL_GO_1 = f"https://bfdl.link/go/{BFDL_TOKEN_1}"
BFDL_GO_2 = f"https://bfdl.link/go/{BFDL_TOKEN_2}"
BFDL_MID_1 = ("https://go.moviesdl.site/d/gunmaaster-g9-2026/"
              "gunmaaster-g9-2026-720p-v2.mkv")
BFDL_MID_2 = ("https://go.moviesdl.site/d/gunmaaster-g9-2026/"
              "gunmaaster-g9-2026-720p.mkv")
BFDL_FINAL_1 = ("https://dl1.moviesdl.site/dl/gunmaaster-g9-2026/"
                "gunmaaster-g9-2026-720p-v2.mkv"
                "?md5=yI6r9mvONDZ5j3L1N3O5Iw&expires=1796789095")
BFDL_FINAL_2 = ("https://dl1.moviesdl.site/dl/gunmaaster-g9-2026/"
                "gunmaaster-g9-2026-720p.mkv"
                "?md5=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAA&expires=1796789095")
BFDL_PAGE_HTML = (
    '<html><body><h1>Gunmaaster G9 (2026) Hindi - 720p.mkv</h1>'
    f'<a data-go="bfdl.link/go/{BFDL_TOKEN_1}">Download</a>'
    f'<a data-go="bfdl.link/go/{BFDL_TOKEN_2}">Download</a>'
    '</body></html>')


class TestBfdlRecognition(unittest.TestCase):
    def test_download_page_and_go_link_recognised(self):
        self.assertTrue(hr.is_bfdl_url(BFDL_PAGE))
        self.assertTrue(hr.is_bfdl_url(BFDL_GO_1))
        self.assertFalse(hr.is_bfdl_url("https://go.moviesdl.site/d/x/y.mkv"))
        self.assertFalse(hr.is_bfdl_url("https://bfdl.link/other"))
        self.assertFalse(hr.is_bfdl_url("https://example.com/go/abc"))


class TestUnwrapBfdl(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "bfdl.link/download/": (200, BFDL_PAGE_HTML, {"content-type": "text/html"}),
            BFDL_TOKEN_1: (302, b"", {"location": BFDL_MID_1}),
            BFDL_TOKEN_2: (302, b"", {"location": BFDL_MID_2}),
            BFDL_MID_1: (302, b"", {"location": BFDL_FINAL_1}),
            BFDL_MID_2: (302, b"", {"location": BFDL_FINAL_2}),
            "dl1.moviesdl.site": (
                206, b"\x1a\x45\xdf\xa3",
                {"content-type": "video/x-matroska",
                 "content-range": "bytes 0-511/1186193011"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_download_page(self):
        fetch = self.scripted()
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "bfdl")
        self.assertEqual(verdict["final_url"], BFDL_FINAL_1)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 1186193011)
        self.assertIsNotNone(verdict["expires_in"])
        # The signed URL's expires= epoch is read as-is: ~6 h from the
        # live trace, so pin the arithmetic, not the remaining window.
        self.assertAlmostEqual(
            verdict["expires_in"], 1796789095 - int(time.time()), delta=5)

    def test_relative_go_hrefs_on_the_live_page_shape_resolve(self):
        # The live Gunmaaster G9 page (re-fetched 2026-12-09) prints the
        # tokens as root-relative href="/go/<token>" anchors — the absolute
        # bfdl.link/go/ form appears nowhere on it. The old regex found
        # zero tokens on that page ("download page carries no server
        # link"); the relative form must resolve the same chain.
        page = (
            '<html><body><h1>Gunmaaster G9 (2026) Hindi - 720p.mkv</h1>'
            f'<a href="/go/{BFDL_TOKEN_1}" target="_blank" '
            'rel="noopener noreferrer nofollow">Download</a>'
            f'<a href="/go/{BFDL_TOKEN_2}" target="_blank" '
            'rel="noopener noreferrer nofollow">Download</a>'
            '</body></html>')
        fetch = self.scripted(**{"bfdl.link/download/": (200, page, {})})
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], BFDL_FINAL_1)
        self.assertEqual(verdict["size_bytes"], 1186193011)

    def test_duplicate_tokens_across_forms_are_followed_once(self):
        # The live page carries each token twice (static HTML + embedded
        # payload), once absolute and once relative. The unwrap dedupes by
        # token, in page order — server 1 is followed exactly once.
        page = (
            '<html><body>'
            f'<a data-go="bfdl.link/go/{BFDL_TOKEN_1}">Download</a>'
            f'<a href="/go/{BFDL_TOKEN_2}">Download</a>'
            f'<a href="/go/{BFDL_TOKEN_1}">Download</a>'
            '</body></html>')
        fetch = self.scripted(**{"bfdl.link/download/": (200, page, {})})
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], BFDL_FINAL_1)
        token1_calls = [u for u, _h, _m in fetch.calls
                        if BFDL_TOKEN_1 in u]
        self.assertEqual(len(token1_calls), 1, token1_calls)

    def test_a_go_link_skips_the_page_fetch(self):
        fetch = self.scripted()
        verdict = hr.unwrap_bfdl(BFDL_GO_1, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], BFDL_FINAL_1)
        self.assertFalse(any("download/" in u for u, _h, _m in fetch.calls))

    def test_server1_failure_falls_through_to_server2(self):
        fetch = self.scripted(**{BFDL_MID_1: (404, b"", {})})
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], BFDL_FINAL_2)

    def test_a_download_page_with_no_server_link_is_unknown(self):
        fetch = self.scripted(**{
            "bfdl.link/download/": (200, "<html><body>no links</body></html>", {})})
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no server link", json.dumps(verdict["notes"]))

    def test_download_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = self.scripted(**{"bfdl.link/download/": (status, b"", {})})
            verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"download page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_redirect_chain(self):
        fetch = self.scripted()
        verdict = hr.unwrap_bfdl(BFDL_PAGE, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], BFDL_FINAL_1)
        # Page + go hop + mid hop + final-URL confirm (the follow loop
        # fetches the landing URL once to confirm the chain ended);
        # no probe call after that.
        self.assertEqual(len(fetch.calls), 4)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_bfdl_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_bfdl("https://example.com/download/x", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a bfdl.link URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("bfdl"), hr.unwrap_bfdl)
        self.assertTrue(any(
            pred(BFDL_PAGE) and fn is hr.unwrap_bfdl
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


FILESDL_PAGE = "https://new6.filesdl.top/cloud/3jwaZ6JStR"
FILESDL_API_1 = "https://pixeldrain.dev/api/file/dVxS7fAr"
FILESDL_API_2 = "https://pixeldrain.dev/api/file/YWwy8Fft"
FILESDL_PAGE_HTML = (
    "<html><body>"
    '<a href="https://aws_amzdlbuket.iwebp.store/u/dVxS7fAr?download">Pixeldrain -1</a>'
    '<a href="https://aws_amzdlbuket.iwebp.store/u/YWwy8Fft?download">Pixeldrain -2</a>'
    '<a href="https://hubcloud.mov/drive/abc123">HubCloud</a>'
    '<a href="https://gofile.io/d/xyz789">GoFile</a>'
    '<a href="https://gdflix.filesdl.in/file/qqq">GDFLIX</a>'
    '<a href="https://fffast.filesdl.in/zdownload.php">Direct Download (10Gbps)</a>'
    '<a href="https://t.me/filesdlb_bot">Telegram</a>'
    '<a href="https://new6.filesdl.top/cloud/3jwaZ6JStR">self</a>'
    "</body></html>"
)


class TestUnwrapFilesdl(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "new6.filesdl.top/cloud/": (200, FILESDL_PAGE_HTML, {}),
            "pixeldrain.dev/api/file/dVxS7fAr": (
                206, b"\x1a\x45\xdf\xa3",
                {"content-type": "video/x-matroska",
                 "content-range": "bytes 0-511/652015503"}),
            "pixeldrain.dev/api/file/YWwy8Fft": (
                206, b"\x1a\x45\xdf\xa3",
                {"content-type": "video/x-matroska",
                 "content-range": "bytes 0-511/652015503"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_pixeldrain_first(self):
        fetch = self.scripted()
        verdict = hr.unwrap_filesdl(FILESDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "filesdl")
        self.assertEqual(verdict["final_url"], FILESDL_API_1)
        self.assertEqual(verdict["size_bytes"], 652015503)
        self.assertTrue(verdict["is_temporary"])
        # The verified Pixeldrain URL leads the mirror set; the unprobed
        # mirrors follow, in page order, minus the page's own host.
        urls = [s["url"] for s in verdict["sources"]]
        self.assertEqual(urls[0], FILESDL_API_1)
        self.assertIn("https://hubcloud.mov/drive/abc123", urls)
        self.assertIn("https://gofile.io/d/xyz789", urls)
        self.assertIn("https://gdflix.filesdl.in/file/qqq", urls)
        self.assertIn("https://fffast.filesdl.in/zdownload.php", urls)
        self.assertNotIn(FILESDL_PAGE, urls)

    def test_first_pixeldrain_dead_falls_through_to_second(self):
        fetch = self.scripted(**{
            "pixeldrain.dev/api/file/dVxS7fAr": (404, b"", {})})
        verdict = hr.unwrap_filesdl(FILESDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], FILESDL_API_2)

    def test_no_pixeldrain_mirror_is_unknown_with_mirror_set(self):
        page = ("<html><body>"
                '<a href="https://hubcloud.mov/drive/abc123">HubCloud</a>'
                '<a href="https://gofile.io/d/xyz789">GoFile</a>'
                "</body></html>")
        fetch = self.scripted(**{"new6.filesdl.top/cloud/": (200, page, {})})
        verdict = hr.unwrap_filesdl(FILESDL_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no Pixeldrain mirror", json.dumps(verdict["notes"]))
        self.assertEqual(len(verdict["sources"]), 2)

    def test_mirror_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = self.scripted(**{
                "new6.filesdl.top/cloud/": (status, b"", {})})
            verdict = hr.unwrap_filesdl(FILESDL_PAGE, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"mirror page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_verify_off_stops_before_the_probe(self):
        fetch = self.scripted()
        verdict = hr.unwrap_filesdl(FILESDL_PAGE, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], "")
        self.assertIn("not probed", json.dumps(verdict["notes"]))
        self.assertTrue(any("hubcloud.mov" in s["url"]
                            for s in verdict["sources"]))
        # Page fetch only — no Pixeldrain probe call.
        self.assertEqual(len(fetch.calls), 1)

    def test_a_non_filesdl_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_filesdl("https://example.com/cloud/x", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a filesdl URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_front_variants_accepted(self):
        for url in ("https://new1.filesdl.co/cloud/abc",
                    "https://new2.filesdl.in/cloud/abc",
                    "https://new5.filesdl.site/drive/abc",
                    "https://new6.filesdl.top/cloud/abc",
                    "https://botdrivea.filesdl.in/xfile.php?id=abc"):
            self.assertTrue(hr.is_filesdl_url(url), url)
        for url in ("https://new6.filesdl.top/",
                    "https://filesdl.example.com/cloud/abc",
                    "https://example.com/cloud/abc"):
            self.assertFalse(hr.is_filesdl_url(url), url)

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("filesdl"), hr.unwrap_filesdl)
        self.assertTrue(any(
            pred(FILESDL_PAGE) and fn is hr.unwrap_filesdl
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# hubcloud.ist (trace §1.2.30, 2026-12-09): the multimovies /download/
# episode page lists HubCloud (Direct) mirrors at hubcloud.ist/drive/<id>.
# Fixtures model that chain: drive page -> gamerxyt bridge -> FSL button
# -> Range probe. The drive id and token are invented; the shapes are the
# live ones (drive page <a id="download">, gamerxyt btn-class anchors
# dispatched by id).
# ---------------------------------------------------------------------------

HUBCLOUD_DRIVE = "https://hubcloud.ist/drive/ABC123"
HUBCLOUD_DRIVE_PAGE = """<html><body>
<a id="download" href="https://gamerxyt.com/hubcloud.php?host=hubcloud&id=ABC123&token=TOKEN60CHARSAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA">Download</a>
</body></html>"""
HUBCLOUD_GX_PAGE = """<html><body>
<h2>Friends Sex and Games 480p</h2>
<a class="btn" id="fsl" href="https://cdn.example.com/file.mp4">FSL</a>
<a class="btn" href="https://t.me/join">Telegram</a>
</body></html>"""


class TestUnwrapHubcloud(unittest.TestCase):
    def _fetch(self):
        return scripted_fetch({
            HUBCLOUD_DRIVE: (200, HUBCLOUD_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, HUBCLOUD_GX_PAGE, {}),
            ".mp4": (206, b"\x00\x00\x00\x18ftypisom",
                     {"content-type": "video/mp4",
                      "content-range": "bytes 0-511/999"}),
        })

    def test_hubcloud_ist_drive_resolves_to_active(self):
        verdict = hr.unwrap_hubcloud(HUBCLOUD_DRIVE, fetch=self._fetch())
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "hubcloud")
        self.assertEqual(verdict["final_url"], "https://cdn.example.com/file.mp4")
        self.assertEqual(verdict["size_bytes"], 999)
        self.assertEqual(verdict["sources"][0]["kind"], "fsl")

    def test_non_hubcloud_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_hubcloud("https://example.com/drive/ABC123",
                                     fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_drive_page_404_is_dead(self):
        fetch = scripted_fetch({HUBCLOUD_DRIVE: (404, b"", {})})
        verdict = hr.unwrap_hubcloud(HUBCLOUD_DRIVE, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_drive_page_without_a_download_link_is_unknown(self):
        fetch = scripted_fetch({HUBCLOUD_DRIVE: (200, "<html></html>", {})})
        verdict = hr.unwrap_hubcloud(HUBCLOUD_DRIVE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no download link", json.dumps(verdict["notes"]))

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("hubcloud"),
                         hr.unwrap_hubcloud)
        self.assertTrue(any(
            pred(HUBCLOUD_DRIVE) and fn is hr.unwrap_hubcloud
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# Nexus (moviesnexus.fun) — PoW challenge -> /api/extract -> hex URLs
#
# Fixtures are synthetic: the decode key, the action id, the challenge
# fields and every URL below are invented (no live token, no live file).
# The one hardcoded hex literal pins the decoder against a value
# computed independently of the code under test.
# ---------------------------------------------------------------------------

#: Synthetic decode key for the fixtures (invented; NOT the site's key).
NEXUS_TEST_KEY = "test-decode-key-7"
#: "https://example.workers.dev/bcdnxw/convert-h264/abc123.mp4?sign=test&t=1796800000"
#: XORed with NEXUS_TEST_KEY per nexus_decode_hex, computed offline.
NEXUS_HEX_MP4 = (
    "1c1107045e5e4a4c0a1c04401b091c03401b1718115f174b070a124a4f08011755405b"
    "061c1a5b011717420c571b5f4a184f544557405a4014515c1c0d024356111c5e4352114e"
    "451a5d535b5f54551d5b")
NEXUS_MP4_URL = ("https://example.workers.dev/bcdnxw/convert-h264/abc123.mp4"
                 "?sign=test&t=1796800000")
NEXUS_MASTER_1080P_URL = ("https://example.workers.dev/animesalt/master.m3u8"
                          "?m=teneighty")
NEXUS_MASTER_4K_URL = ("https://example4k.workers.dev/animesalt/master.m3u8"
                       "?m=fourk")
#: Synthetic 42-hex server-action id (invented; NOT the site's id —
#: the live id is 42 hex chars, not 40).
NEXUS_TEST_ACTION_ID = "a" * 42


def _nx_hex(plain: str) -> str:
    """Hex-encode `plain` with the fixture key (the site's XOR scheme)."""
    key = NEXUS_TEST_KEY
    return "".join(
        f"{ord(ch) ^ ord(key[i % len(key)]):02x}"
        for i, ch in enumerate(plain))


NEXUS_PAGE_HTML = """<html><head><title>Movies Nexus</title></head><body>
<script src="/_next/static/chunks/152-test.js" async=""></script>
<script src="/_next/static/chunks/405-test.js" async=""></script>
</body></html>"""

#: First chunk carries neither the decoder nor the action id; the second
#: carries both, so the scan loop is exercised.
NEXUS_CHUNK_PLAIN = """(self.webpackChunk_N_E=self.webpackChunk_N_E||[]).push(
[[152],{1234:(e,t,r)=>{"use strict";r.d(t,{x:()=>1})}}]);"""
NEXUS_CHUNK_DECODE = (
    """(self.webpackChunk_N_E=self.webpackChunk_N_E||[]).push([[405],{
6405:(e,t,r)=>{"use strict";var H="test-decode-key-7";
function q(e){if(!e)return e;try{let t="";for(let r=0;r<e.length;r+=2){
let n=parseInt(e.substring(r,r+2),16)^H.charCodeAt(r/2%H.length);
t+=String.fromCharCode(n)}return t}catch{return e}}
6272:(e,t,r)=>{"use strict";var n=r(9339);
let s=(0,n.createServerReference)("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
n.callServer,void 0,n.findSourceMapURL,"getSecureExtractionToken")}}}]);
""")

NEXUS_FLIGHT = (
    '0:{"a":"$@1","q":"?sv=multi-audio","i":false}\n'
    '1:{"token":"test-token","nonce":"test-nonce","timestamp":1796784304406,'
    '"challengeSeed":"nexus-test-seed","difficulty":"00"}\n')


def _nexus_extract_json():
    return json.dumps({
        "success": True, "mediaType": "movie", "tmdbId": "1582770",
        "imdbId": None, "providers": ["Movy4K", "MovieBox", "VidLink"],
        "servers": [
            {"id": "multi-audio", "name": "Multi-Audio", "type": "mp4",
             "quality": "1080p", "headers": {"Referer": "https://mzfi.me/"},
             "url": NEXUS_HEX_MP4,
             "audioTracks": [{"label": "Hindi (Original)",
                              "url": _nx_hex("https://example.workers.dev/audio/hindi.mp4")}],
             "subtitles": [{"label": "English", "lang": "en",
                            "url": "https://subs5.strem.io/en/download/x.vtt"}]},
            {"id": "server-4k", "name": "Server 4K (Ultra HD)", "type": "m3u8",
             "quality": "4K", "headers": {"Referer": "https://www.movy.sx/"},
             "url": _nx_hex(NEXUS_MASTER_4K_URL),
             "subtitles": [{"label": "English", "lang": "en",
                            "url": "https://example.workers.dev/eng.vtt"}]},
            {"id": "server-1080p", "name": "Server 1080p (FHD)", "type": "m3u8",
             "quality": "1080p", "headers": {"Referer": "https://www.movy.sx/"},
             "url": _nx_hex(NEXUS_MASTER_1080P_URL),
             "subtitles": [{"label": "English", "lang": "en",
                            "url": "https://example.workers.dev/eng1080.vtt"}]},
        ],
    }).encode("utf-8")


class TestNexusRecognition(unittest.TestCase):
    def test_movie_url_is_recognized(self):
        self.assertTrue(hr.is_nexus_embed("https://www.moviesnexus.fun/movie/1582770"))
        self.assertTrue(hr.is_nexus_embed("https://www.moviesnexus.fun/movie/1582770?sv=multi-audio"))
        self.assertTrue(hr.is_nexus_embed("https://moviesnexus.fun/movie/550"))

    def test_tv_and_other_paths_are_rejected(self):
        self.assertFalse(hr.is_nexus_embed("https://www.moviesnexus.fun/tv/1396/1/1"))
        self.assertFalse(hr.is_nexus_embed("https://www.moviesnexus.fun/"))
        self.assertFalse(hr.is_nexus_embed("https://www.moviesnexus.fun/movie/"))
        self.assertFalse(hr.is_nexus_embed("https://www.moviesnexus.fun/movie/abc"))
        self.assertFalse(hr.is_nexus_embed("https://evil-moviesnexus.fun/movie/550"))

    def test_url_parser_extracts_tmdb_id(self):
        self.assertEqual(hr.nexus_parse_url(
            "https://www.moviesnexus.fun/movie/1582770?sv=multi-audio"),
            {"tmdb_id": "1582770"})


class TestNexusPow(unittest.TestCase):
    def test_known_answers(self):
        # Computed independently with hashlib before the tests were written.
        self.assertEqual(hr.nexus_solve_pow("nexus-test-seed", "00"), "216")
        self.assertEqual(hr.nexus_solve_pow("nexus-test-seed", "000"), "3338")

    def test_answer_verifies_against_the_challenge(self):
        answer = hr.nexus_solve_pow("nexus-test-seed", "00")
        digest = hashlib.sha256(
            f"nexus-test-seed:{answer}".encode("utf-8")).hexdigest()
        self.assertTrue(digest.startswith("00"))

    def test_impossible_difficulty_falls_back_to_zero(self):
        # Twelve leading zeros: no counter below the 200,000 cap matches.
        self.assertEqual(hr.nexus_solve_pow("nexus-test-seed", "000000000000"), "0")

    def test_empty_difficulty_uses_the_live_default(self):
        self.assertEqual(hr.nexus_solve_pow("nexus-test-seed", ""),
                         hr.nexus_solve_pow("nexus-test-seed", "000"))


class TestNexusHexDecode(unittest.TestCase):
    def test_hardcoded_literal_decodes_to_the_exact_url(self):
        self.assertEqual(hr.nexus_decode_hex(NEXUS_HEX_MP4, NEXUS_TEST_KEY),
                         NEXUS_MP4_URL)

    def test_roundtrip_through_the_fixture_encoder(self):
        for plain in (NEXUS_MASTER_1080P_URL, NEXUS_MASTER_4K_URL,
                      "https://example.workers.dev/audio/hindi.mp4"):
            self.assertEqual(hr.nexus_decode_hex(_nx_hex(plain), NEXUS_TEST_KEY),
                             plain)

    def test_non_hex_and_odd_length_pass_through(self):
        self.assertEqual(hr.nexus_decode_hex("https://example.com/x.mp4", NEXUS_TEST_KEY),
                         "https://example.com/x.mp4")
        self.assertEqual(hr.nexus_decode_hex("abc", NEXUS_TEST_KEY), "abc")
        self.assertEqual(hr.nexus_decode_hex("", NEXUS_TEST_KEY), "")
        self.assertEqual(hr.nexus_decode_hex(NEXUS_HEX_MP4, ""), NEXUS_HEX_MP4)


class TestNexusChunkParsing(unittest.TestCase):
    def test_decode_key_found_by_decoder_shape(self):
        self.assertEqual(hr.nexus_find_decode_key(NEXUS_CHUNK_DECODE),
                         NEXUS_TEST_KEY)

    def test_decode_key_uses_whatever_variable_the_chunk_uses(self):
        chunk = ('let Q="other-key-99";'
                 'parseInt(e.substring(r,r+2),16)^Q.charCodeAt(r/2%Q.length);')
        self.assertEqual(hr.nexus_find_decode_key(chunk), "other-key-99")

    def test_decode_key_absent_without_a_decoder(self):
        self.assertIsNone(hr.nexus_find_decode_key(NEXUS_CHUNK_PLAIN))
        self.assertIsNone(hr.nexus_find_decode_key(""))

    def test_action_id_found(self):
        self.assertEqual(hr.nexus_find_action_id(NEXUS_CHUNK_DECODE),
                         NEXUS_TEST_ACTION_ID)

    def test_action_id_absent_without_the_reference(self):
        self.assertIsNone(hr.nexus_find_action_id(NEXUS_CHUNK_PLAIN))

    def test_page_chunks_in_order_deduped(self):
        html = ('<script src="/_next/static/chunks/152-a.js"></script>'
                '<script src="/_next/static/chunks/405-b.js"></script>'
                '<script src="/_next/static/chunks/152-a.js"></script>')
        self.assertEqual(hr.nexus_page_chunks(html), [
            "/_next/static/chunks/152-a.js", "/_next/static/chunks/405-b.js"])

    def test_challenge_parsed_from_the_flight_line(self):
        challenge = hr.nexus_parse_challenge(NEXUS_FLIGHT)
        self.assertEqual(challenge["challengeSeed"], "nexus-test-seed")
        self.assertEqual(challenge["difficulty"], "00")
        self.assertEqual(challenge["token"], "test-token")

    def test_challenge_absent_is_none(self):
        self.assertIsNone(hr.nexus_parse_challenge("0:{\"a\":\"$@1\"}\n"))
        self.assertIsNone(hr.nexus_parse_challenge(""))


class TestUnwrapNexus(unittest.TestCase):
    def scripted(self, **over):
        calls = []

        def fetch(url, headers=None, timeout=None, method="GET", follow=True,
                  data=None, transport_retries=None):
            calls.append((url, headers or {}, method))
            if method == "POST" and "moviesnexus.fun/movie/" in url:
                return over.get("challenge", (200, NEXUS_FLIGHT, {})) + (url,)
            if "moviesnexus.fun/movie/" in url:
                return over.get("page", (200, NEXUS_PAGE_HTML, {})) + (url,)
            if "152-test.js" in url:
                return over.get("chunk1", (200, NEXUS_CHUNK_PLAIN, {})) + (url,)
            if "405-test.js" in url:
                return over.get("chunk2", (200, NEXUS_CHUNK_DECODE, {})) + (url,)
            if "api/extract" in url:
                return over.get("extract", (200, _nexus_extract_json(), {})) + (url,)
            if "convert-h264" in url:
                return over.get("mp4", (200, b"OK",
                                        {"content-type": "text/plain"})) + (url,)
            if "example4k.workers.dev" in url:
                return over.get("master4k", (200, b"OK",
                                             {"content-type": "text/plain"})) + (url,)
            if "example.workers.dev/animesalt" in url:
                return over.get("master1080", (
                    200, b"#EXTM3U\n#EXT-X-VERSION:6\n"
                         b"#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080\n"
                         b"variant.m3u8\n",
                    {"content-type": "application/vnd.apple.mpegurl"})) + (url,)
            return (404, b"", {}) + (url,)

        fetch.calls = calls  # type: ignore[attr-defined]
        return fetch

    def test_full_chain_active_via_the_1080p_master(self):
        fetch = self.scripted()
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "nexus")
        self.assertEqual(verdict["final_url"], NEXUS_MASTER_1080P_URL)
        self.assertEqual(verdict["quality"], "1080p")
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(len(verdict["sources"]), 3)
        self.assertEqual(verdict["sources"][0]["url"], NEXUS_MP4_URL)
        self.assertEqual(verdict["subtitles"],
                         [{"language": "English",
                           "url": "https://example.workers.dev/eng1080.vtt"}])
        # Audio comes from the multi-audio server: the verified HLS
        # server carries none.
        self.assertEqual(verdict["audio_tracks"],
                         [{"label": "Hindi (Original)",
                           "url": "https://example.workers.dev/audio/hindi.mp4"}])
        self.assertIn("verified server server-1080p", json.dumps(verdict["notes"]))
        # The mp4 was probed first and fell through on the relay's "OK".
        self.assertTrue(any("convert-h264" in u for u, _h, _m in fetch.calls))
        # The challenge answer the PoW solver produced rides the extract URL.
        extract_calls = [u for u, _h, _m in fetch.calls if "api/extract" in u]
        self.assertEqual(len(extract_calls), 1)
        self.assertIn("challengeAnswer=216", extract_calls[0])
        # …but the verdict itself never carries the live token.
        self.assertNotIn("test-token", json.dumps(verdict))

    def test_mp4_and_4k_ok_replies_are_not_media(self):
        fetch = self.scripted(**{
            "master1080": (200, b"OK", {"content-type": "text/plain"})})
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no server endpoint proved", json.dumps(verdict["notes"]))

    def test_extract_without_servers_is_dead(self):
        empty = json.dumps({"success": True, "servers": []}).encode("utf-8")
        fetch = self.scripted(**{"extract": (200, empty, {})})
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("no servers", json.dumps(verdict["notes"]))

    def test_extract_failure_shapes(self):
        for status, expected in ((404, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = self.scripted(**{"extract": (status, b"", {})})
            verdict = hr.unwrap_nexus(
                "https://www.moviesnexus.fun/movie/1582770", fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"nexus extract HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (403, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(**{"page": (status, b"", {})})
            verdict = hr.unwrap_nexus(
                "https://www.moviesnexus.fun/movie/1582770", fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"nexus movie page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_chunks_without_a_decode_key_are_unknown(self):
        fetch = self.scripted(**{
            "chunk2": (200, NEXUS_CHUNK_PLAIN, {})})
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no hex-decode key", json.dumps(verdict["notes"]))

    def test_challenge_without_a_seed_is_unknown(self):
        fetch = self.scripted(**{
            "challenge": (200, '0:{"a":"$@1"}\n', {})})
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no challengeSeed", json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_unpacking(self):
        fetch = self.scripted()
        verdict = hr.unwrap_nexus("https://www.moviesnexus.fun/movie/1582770",
                                  fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(len(verdict["sources"]), 3)
        self.assertFalse(any("workers.dev" in u for u, _h, _m in fetch.calls))
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_nexus_url_is_refused_before_any_request(self):
        fetch = self.scripted()
        verdict = hr.unwrap_nexus("https://example.com/movie/550", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a Nexus movie page URL", json.dumps(verdict["notes"]))
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("nexus"), hr.unwrap_nexus)
        self.assertTrue(any(
            pred("https://www.moviesnexus.fun/movie/550") and fn is hr.unwrap_nexus
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# moviezzwaphd.xyz (2026-12-09, get-everything §2B item 13 / §6B item 20):
# MoviezWap direct MP4 — post -> dwload.php -> download.php -> signed .mp4.
#
# Fixtures follow the live Modern Missamma (2026) trace (file ids
# 85224/85225, 320p/480p) with an invented st token and a dynamic expiry
# (~19 h out, as minted live); no real token, no real file.
# ---------------------------------------------------------------------------

MZW_EXP = int(time.time()) + 19 * 3600
MZW_DWLOAD = "https://www.moviezwap.tours/dwload.php?file=85224"
MZW_DOWNLOAD = "https://www.moviezwap.tours/download.php?file=85224"
MZW_MP4_RAW = ("https://10g1.moviezzwaphd.xyz/Telugu (2026) Movies/"
               "Modern-Missamma-(2026)-Telugu-ORG/"
               "Modern-Missamma-(2026)-Telugu-ORG-HDRip-320p-HQ.mp4"
               f"?st=FAKETOKEN0123456789abcdef&e={MZW_EXP}")
MZW_MP4 = ("https://10g1.moviezzwaphd.xyz/Telugu%20%282026%29%20Movies/"
           "Modern-Missamma-%282026%29-Telugu-ORG/"
           "Modern-Missamma-%282026%29-Telugu-ORG-HDRip-320p-HQ.mp4"
           f"?st=FAKETOKEN0123456789abcdef&e={MZW_EXP}")
MZW_FILENAME = "Modern-Missamma-(2026)-Telugu-ORG-HDRip-320p-HQ.mp4"
MZW_DWLOAD_HTML = (
    '<html><body><a href="/download.php?file=85224">'
    '<b>Click to Go to Download Page</b></a></body></html>')
MZW_DOWNLOAD_HTML = (
    "<html><body><div class='cat'>Download Servers Below</div>"
    f"<a href='{MZW_MP4_RAW}'>{MZW_FILENAME}</a></body></html>")


class TestMoviezzwaphdRecognition(unittest.TestCase):
    def test_hop_urls_and_direct_file_recognised(self):
        self.assertTrue(hr.is_moviezzwaphd_url(MZW_DWLOAD))
        self.assertTrue(hr.is_moviezzwaphd_url(MZW_DOWNLOAD))
        self.assertTrue(hr.is_moviezzwaphd_url(MZW_MP4))
        self.assertTrue(hr.is_moviezzwaphd_url(MZW_MP4_RAW))

    def test_post_pages_and_other_hosts_refused(self):
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://www.moviezwap.tours/movie/Modern-Missamma-(2026)-Telugu-ORG.html"))
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://www.moviezwap.tours/category/Telugu-(2026)-Movies.html"))
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://www.moviezwap.tours/dwload.php"))
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://www.moviezwap.tours/dwload.php?file=abc"))
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://10g1.moviezzwaphd.xyz/Telugu%20Movies/index.html"))
        self.assertFalse(hr.is_moviezzwaphd_url(
            "https://example.com/dwload.php?file=85224"))


class TestUnwrapMoviezzwaphd(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "dwload.php?file=85224": (200, MZW_DWLOAD_HTML,
                                      {"content-type": "text/html"}),
            "download.php?file=85224": (200, MZW_DOWNLOAD_HTML,
                                        {"content-type": "text/html"}),
            "moviezzwaphd.xyz": (
                206, b"\x00\x00\x00\x20ftypisom",
                {"content-type": "video/mp4",
                 "content-range": "bytes 0-511/324009984"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_dwload_link(self):
        fetch = self.scripted()
        verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "moviezzwaphd")
        self.assertEqual(verdict["final_url"], MZW_MP4)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["quality"], "320p")
        self.assertEqual(verdict["sources"][0]["label"], MZW_FILENAME)
        self.assertEqual(verdict["size_bytes"], 324009984)
        self.assertEqual(verdict["signed_params"], ["e", "st"])
        self.assertAlmostEqual(verdict["expires_in"], MZW_EXP - int(time.time()),
                               delta=5)

    def test_the_path_spaces_are_percent_encoded_in_the_final_url(self):
        fetch = self.scripted()
        verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch)
        self.assertNotIn(" ", verdict["final_url"])
        self.assertIn("%20", verdict["final_url"])
        self.assertIn("%282026%29", verdict["final_url"])

    def test_a_download_link_skips_the_dwload_hop(self):
        fetch = self.scripted()
        verdict = hr.unwrap_moviezzwaphd(MZW_DOWNLOAD, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], MZW_MP4)
        self.assertFalse(any("dwload.php" in u for u, _h, _m in fetch.calls))

    def test_a_direct_file_url_probes_without_any_page_fetch(self):
        fetch = self.scripted()
        verdict = hr.unwrap_moviezzwaphd(MZW_MP4, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], MZW_MP4)
        self.assertEqual(len(fetch.calls), 1)

    def test_page_failure_shapes(self):
        for page_key, note in (
                ("dwload.php?file=85224", "dwload page HTTP"),
                ("download.php?file=85224", "download page HTTP")):
            for status, expected in ((404, "dead"), (410, "dead"),
                                     (403, "blocked"), (429, "blocked"),
                                     (500, "unknown")):
                fetch = self.scripted(**{page_key: (status, b"", {})})
                verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch)
                self.assertEqual(verdict["status"], expected, status)
                self.assertIn(f"{note} {status}", json.dumps(verdict["notes"]))

    def test_a_dwload_page_with_no_download_link_is_unknown(self):
        fetch = self.scripted(**{
            "dwload.php?file=85224": (200, "<html><body>no link</body></html>", {})})
        verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no download link", json.dumps(verdict["notes"]))

    def test_a_download_page_with_no_file_link_is_unknown(self):
        fetch = self.scripted(**{
            "download.php?file=85224": (200, "<html><body>no file</body></html>", {})})
        verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no direct file link", json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_href(self):
        fetch = self.scripted()
        verdict = hr.unwrap_moviezzwaphd(MZW_DWLOAD, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], MZW_MP4)
        self.assertEqual(len(fetch.calls), 2)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_default_user_agent_stays_a_full_browser_string(self):
        # Measured 2026-12-09: the short "Mozilla/5.0" UA answers 301 to
        # the site root while the full Chrome UA answers 206, so the
        # probe relies on the transport default — pin it here.
        self.assertTrue(hr.USER_AGENT.startswith("Mozilla/5.0 ("))
        self.assertIn("Chrome/", hr.USER_AGENT)

    def test_a_non_moviezwap_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_moviezzwaphd("https://example.com/dwload.php?file=1",
                                         fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a moviezwap hop", json.dumps(verdict["notes"]))
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("moviezzwaphd"),
                         hr.unwrap_moviezzwaphd)
        self.assertTrue(any(
            pred(MZW_DWLOAD) and fn is hr.unwrap_moviezzwaphd
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# modlist.in / mmodlist.org (2026-12-09, get-everything §2B item 14 /
# §6B item 23): link-list hubs — landing page -> ?type= meta-refresh.
#
# Fixtures are compact models of the live pages (all seven types,
# measured redirect targets); no live HTML is copied wholesale.
# ---------------------------------------------------------------------------

MODLIST_TARGETS = {
    "telegram": "https://telegram.dog/moviesmod_2025",
    "gamesleech": "https://gamesleech.com",
    "softleech": "https://softwareleech.com",
    "uhdmovies": "https://uhdmovies.ceo",
    "bollywood": "https://moviesleech.help",
    "animeflix": "https://animeflix.dad",
    "hollywood": "https://moviesmod.free",
}
MODLIST_HUB_HTML = (
    "<html><head><title>MoviesMod 2024 Site</title></head><body>"
    "<a href=\"https://modlist.in/?type=telegram\" data-wpel-link=\"external\">"
    "<img alt=\"MoviesMod 2024 Site\" src=\"https://example.invalid/img.jpg\">"
    "</a><br><br>"
    "<span class=\"badge rounded-pill bg-dark\">https://gamesleech.com</span><br>"
    "<a href =https://modlist.in/?type=gamesleech type=\"button\">"
    "<i class=\"bi bi-controller\"></i> GAMESLEECH - PC GAMES </a><br><hr>"
    "<span class=\"badge rounded-pill bg-secondary\">https://softwareleech.com</span><br>"
    "<a href =https://modlist.in/?type=softleech type=\"button\">"
    "<i class=\"bi bi-controller\"></i> SOFTWARE LEECH </a><br><hr>"
    "<span class=\"badge rounded-pill bg-warning\">https://uhdmovies.ceo</span><br>"
    "<a href =https://modlist.in/?type=uhdmovies type=\"button\">"
    "<i class=\"bi bi-badge-4k-fill\"></i> UHDMOVIES - 4K & UHD </a><br><hr>"
    "<span class=\"badge rounded-pill bg-primary\">https://moviesleech.help</span><br>"
    "<a href =https://modlist.in/?type=bollywood type=\"button\">"
    "<i class=\"bi bi-film\"></i> MOVIESLEECH - BOLLYWOOD </a><br><hr>"
    "<span class=\"badge rounded-pill bg-danger\">https://animeflix.dad</span><br>"
    "<a href =https://modlist.in/?type=animeflix type=\"button\">"
    "<i class=\"bi bi-play-btn\"></i> ANIMEFLIX - ANIME </a><br><hr>"
    "<span class=\"badge rounded-pill bg-success\">https://moviesmod.free</span><br>"
    "<a href =https://modlist.in/?type=hollywood type=\"button\">"
    "<i class=\"bi bi-download\"></i> MOVIESMOD - HOLLYWOOD </a><br><hr>"
    "</body></html>")


def _modlist_type_html(type_name):
    target = MODLIST_TARGETS[type_name]
    return (
        "<html><head><title>REDIRECT</title>"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        f"<meta http-equiv=\"refresh\" content=\"1;url={target}\" />"
        "</head><body>"
        f"<h4>Redirecting to {target}</h4></body></html>")


class TestModlistRecognition(unittest.TestCase):
    def test_hub_and_type_pages_recognised_on_both_domains(self):
        self.assertTrue(hr.is_modlist_url("https://modlist.in/"))
        self.assertTrue(hr.is_modlist_url("https://modlist.in"))
        self.assertTrue(hr.is_modlist_url("https://www.modlist.in/"))
        self.assertTrue(hr.is_modlist_url("https://mmodlist.org/"))
        self.assertTrue(hr.is_modlist_url("https://modlist.in/?type=bollywood"))
        self.assertTrue(hr.is_modlist_url("https://mmodlist.org/?type=telegram"))

    def test_other_hosts_and_paths_refused(self):
        self.assertFalse(hr.is_modlist_url("https://example.com/?type=bollywood"))
        self.assertFalse(hr.is_modlist_url("https://modlist.in/search?q=x"))
        self.assertFalse(hr.is_modlist_url("https://modlist.in/?type="))
        self.assertFalse(hr.is_modlist_url("https://modlist.in/?type=Nope!"))


class TestModlistHubParser(unittest.TestCase):
    def test_all_seven_types_listed_in_order_with_badge_sites(self):
        links = hr.modlist_hub_links(MODLIST_HUB_HTML)
        self.assertEqual([item["type"] for item in links],
                         ["telegram", "gamesleech", "softleech", "uhdmovies",
                          "bollywood", "animeflix", "hollywood"])
        self.assertEqual([item["site"] for item in links],
                         ["", "https://gamesleech.com",
                          "https://softwareleech.com", "https://uhdmovies.ceo",
                          "https://moviesleech.help", "https://animeflix.dad",
                          "https://moviesmod.free"])
        self.assertEqual(links[1]["label"], "GAMESLEECH - PC GAMES")
        self.assertEqual(links[4]["label"], "MOVIESLEECH - BOLLYWOOD")
        self.assertEqual(links[0]["label"], "")

    def test_a_page_with_no_buttons_lists_nothing(self):
        self.assertEqual(hr.modlist_hub_links("<html><body>empty</body></html>"),
                         [])
        self.assertEqual(hr.modlist_hub_links(""), [])


class TestModlistRedirectTarget(unittest.TestCase):
    def test_all_seven_measured_targets(self):
        for type_name, target in MODLIST_TARGETS.items():
            self.assertEqual(
                hr.modlist_redirect_target(_modlist_type_html(type_name)),
                target, type_name)

    def test_attribute_order_does_not_matter(self):
        html = ('<html><head><meta content="1;url=https://example.invalid/x" '
                'http-equiv="refresh"></head></html>')
        self.assertEqual(hr.modlist_redirect_target(html),
                         "https://example.invalid/x")

    def test_a_page_with_no_refresh_has_no_target(self):
        self.assertEqual(
            hr.modlist_redirect_target("<html><body>no refresh</body></html>"),
            "")


class TestUnwrapModlist(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "modlist.in/": (200, MODLIST_HUB_HTML, {"content-type": "text/html"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_a_type_page_resolves_to_its_destination_site(self):
        for type_name, target in MODLIST_TARGETS.items():
            fetch = scripted_fetch({
                f"?type={type_name}": (200, _modlist_type_html(type_name),
                                      {"content-type": "text/html"})})
            verdict = hr.unwrap_modlist(
                f"https://modlist.in/?type={type_name}", fetch=fetch)
            self.assertEqual(verdict["status"], "unverified", type_name)
            self.assertEqual(verdict["service"], "modlist")
            self.assertEqual(verdict["final_url"], target)
            self.assertFalse(verdict["is_temporary"])
            self.assertIsNone(verdict["expires_in"])

    def test_a_hub_page_lists_its_destinations_in_sources(self):
        fetch = self.scripted()
        verdict = hr.unwrap_modlist("https://modlist.in/", fetch=fetch)
        self.assertEqual(verdict["status"], "unverified", verdict["notes"])
        self.assertEqual(verdict["final_url"], "")
        self.assertEqual(len(verdict["sources"]), 7)
        self.assertEqual([item["label"] for item in verdict["sources"]],
                         ["telegram", "gamesleech", "softleech", "uhdmovies",
                          "bollywood", "animeflix", "hollywood"])
        self.assertEqual(verdict["sources"][5]["url"], "https://animeflix.dad")

    def test_hub_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(**{"modlist.in/": (status, b"", {})})
            verdict = hr.unwrap_modlist("https://modlist.in/", fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"hub page HTTP {status}", json.dumps(verdict["notes"]))

    def test_a_type_page_with_no_refresh_is_unknown(self):
        fetch = self.scripted(**{
            "?type=bollywood": (200, "<html><body>no refresh</body></html>", {})})
        verdict = hr.unwrap_modlist("https://modlist.in/?type=bollywood",
                                    fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no refresh target", json.dumps(verdict["notes"]))

    def test_a_non_modlist_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_modlist("https://example.com/?type=bollywood",
                                    fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a modlist hub", json.dumps(verdict["notes"]))
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("modlist"), hr.unwrap_modlist)
        self.assertTrue(any(
            pred("https://modlist.in/?type=bollywood")
            and fn is hr.unwrap_modlist
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# gdxfiles.com + multicloudlinks.com /view/ (2026-12-09, get-everything
# §2B items 10-11 / §6B item 21): Joya9tv mirror-list hosts, one link each
# traced live from the VM (Bagheera 2024 1080p). Fixtures follow the live
# shapes with invented tokens/hashes/signatures and dynamic expiries;
# no real token, no real file.
# ---------------------------------------------------------------------------

GDX_HASH = "0123456789abcdef0123456789abcdef"
GDX_FILE = "https://gdxfiles.com/file/5vaqxgro6pfr"
GDX_R2 = ("https://gdxfiles.com/file/r2/5vaqxgro6pfr?hash=" + GDX_HASH)
GDX_DL = ("https://gdxfiles.com/file/r2/5vaqxgro6pfr/download?hash=" + GDX_HASH)
GDX_EPOCH = int(time.time())
GDX_DATE = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(GDX_EPOCH))
GDX_FINAL = ("https://EXAMPLE1234567890abcdef.r2.cloudflarestorage.com/"
             "gdxfiles/2026/"
             "Joya9tv1.Com-Bagheera-%282024%29-Dual-Audio-Netflix-WEB-DL-"
             "H264-AAC-1080p.mkv"
             "?X-Amz-Date=" + GDX_DATE + "&X-Amz-Expires=86400"
             "&X-Amz-Signature=0123456789abcdef0123456789abcdef"
             "0123456789abcdef0123456789abcdef")
GDX_FILENAME = ("Joya9tv1.Com-Bagheera-(2024)-Dual-Audio-Netflix-WEB-DL-"
                "H264-AAC-1080p.mkv")
GDX_FILE_HTML = (
    "<html><head><title>Joya9tv1.Com-Bagheera (2024) Dual Audio Netflix "
    "WEB-DL H264 AAC 1080p.mkv | GDxFiles.Com</title></head><body>"
    f"<a href='{GDX_R2}'>Direct Download [Super Fast]</a>"
    f"<a href='https://gdxfiles.com/file/gofile/5vaqxgro6pfr?hash={GDX_HASH}'>"
    "GoFile DL [Fast]</a>"
    f"<a href='https://gdxfiles.com/file/pixeldrain/5vaqxgro6pfr?hash={GDX_HASH}'>"
    "PixelDrain DL [20MB/s]</a></body></html>")
GDX_R2_HTML = (
    "<html><body>"
    f"<a href='{GDX_DL}'>Direct Download [Super Fast]</a>"
    "<a href='https://gdxfiles.com/file/5vaqxgro6pfr'>Back to File Page</a>"
    "</body></html>")

MCL_EXP = int(time.time()) + 5 * 3600
MCL_VIEW = "https://new3.multicloudlinks.com/view/v956jl"
MCL_TURBO = ("https://dr1.multidownload.cyou/d/ace92063"
             f"?exp={MCL_EXP}&token=FAKETOKEN0123456789&eid=FAKEEID0123456789")
MCL_FINAL = MCL_TURBO + "&action=download"
MCL_PAGE_HTML = (
    "<html><head><title>Download Links - MultiCloud</title></head><body>"
    "<a href='https://new3.multicloudlinks.com/watch/v956jl'>Watch Online</a>"
    "<a href='https://reqinstant.multicloudlinks.com/?eid=FAKEEID0123456789"
    f"&exp={MCL_EXP}&token=FAKETOKEN0123456789'>Instant Download (10 Gbps)</a>"
    "<a href='" + MCL_TURBO.replace("&", "&amp;") + "'>Turbo Download (R2)</a>"
    "<a href='https://gdbazar.com/file/XTrJyXj4cpyIaCjmDZTp'>GDbazar Mirror</a>"
    "<a href='https://viking.multicloudlinks.com/?vid=8e0Gb5ApmEoYgrWDna6qMUFX'>"
    "VikingFile Mirror</a>"
    "<a href='https://pixeldra.multicloudlinks.com/?pid=AyfrNxTdbECio98GcghjUKFY'>"
    "Pixeldrain Mirror</a>"
    "<a href='https://filebee.live/file/0123456789abcdef01234567'>"
    "FilePress Mirror</a></body></html>")


class TestGdxfilesRecognition(unittest.TestCase):
    def test_file_page_recognised(self):
        self.assertTrue(hr.is_gdxfiles_file(GDX_FILE))
        self.assertTrue(hr.is_gdxfiles_file(GDX_FILE + "/"))
        self.assertFalse(hr.is_gdxfiles_file(GDX_R2))
        self.assertFalse(hr.is_gdxfiles_file(
            "https://gdxfiles.com/file/5vaqxgro6pfr/watch?hash=" + GDX_HASH))
        self.assertFalse(hr.is_gdxfiles_file("https://example.com/file/abc123"))

    def test_quality_reads_off_a_space_or_dash_separator(self):
        # The live file name carries " 1080p.mkv" (space), not "-1080p.".
        self.assertEqual(hr.GDXFILES_QUALITY_RE.search(
            "Joya9tv1.Com-Bagheera (2024) Dual Audio 1080p.mkv").group(1),
            "1080p")
        self.assertEqual(hr.GDXFILES_QUALITY_RE.search(
            "Bagheera-2024-720p.mkv").group(1), "720p")


class TestUnwrapGdxfiles(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "gdxfiles.com/file/5vaqxgro6pfr": (200, GDX_FILE_HTML,
                                               {"content-type": "text/html"}),
            "file/r2/5vaqxgro6pfr?hash=": (200, GDX_R2_HTML,
                                           {"content-type": "text/html"}),
            "file/r2/5vaqxgro6pfr/download?hash=": (
                302, b"", {"location": GDX_FINAL}),
            "r2.cloudflarestorage.com": (
                206, b"\x1a\x45\xdf\xa3" + b"\x00" * 508,
                {"content-type": "video/x-matroska",
                 "content-range": "bytes 0-511/5791284010"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_file_page(self):
        fetch = self.scripted()
        verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "gdxfiles")
        self.assertEqual(verdict["final_url"], GDX_FINAL)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["quality"], "1080p")
        self.assertEqual(verdict["sources"][0]["label"], GDX_FILENAME)
        self.assertEqual(verdict["size_bytes"], 5791284010)
        # R2 SigV4 names are not in SIGNED_QUERY_KEYS, same as hubcloud:
        # the expiry is read, the param names are not reported.
        self.assertEqual(verdict["signed_params"], [])
        self.assertAlmostEqual(verdict["expires_in"],
                               GDX_EPOCH + 86400 - int(time.time()), delta=5)

    def test_page_failure_shapes(self):
        for page_key, note in (
                ("gdxfiles.com/file/5vaqxgro6pfr", "file page HTTP"),
                ("file/r2/5vaqxgro6pfr?hash=", "direct-download page HTTP")):
            for status, expected in ((404, "dead"), (410, "dead"),
                                     (403, "blocked"), (429, "blocked"),
                                     (500, "unknown")):
                fetch = self.scripted(**{page_key: (status, b"", {})})
                verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch)
                self.assertEqual(verdict["status"], expected, status)
                self.assertIn(f"{note} {status}", json.dumps(verdict["notes"]))

    def test_a_file_page_with_no_direct_download_link_is_unknown(self):
        fetch = self.scripted(**{
            "gdxfiles.com/file/5vaqxgro6pfr": (
                200, "<html><body>no links</body></html>", {})})
        verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no direct-download link", json.dumps(verdict["notes"]))

    def test_an_r2_page_with_no_download_link_is_unknown(self):
        fetch = self.scripted(**{
            "file/r2/5vaqxgro6pfr?hash=": (
                200, "<html><body>no link</body></html>", {})})
        verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no download link", json.dumps(verdict["notes"]))

    def test_a_download_link_that_does_not_redirect_is_unknown(self):
        fetch = self.scripted(**{
            "file/r2/5vaqxgro6pfr/download?hash=": (404, b"", {})})
        verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("did not redirect", json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_redirect_chain(self):
        fetch = self.scripted()
        verdict = hr.unwrap_gdxfiles(GDX_FILE, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], GDX_FINAL)
        # File page + r2 page + download 302 + landing 206 confirm;
        # no probe call after that.
        self.assertEqual(len(fetch.calls), 4)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_gdxfiles_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_gdxfiles("https://example.com/file/abc123", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a gdxfiles file page URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("gdxfiles"), hr.unwrap_gdxfiles)
        self.assertTrue(any(
            pred(GDX_FILE) and fn is hr.unwrap_gdxfiles
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


class TestMulticloudlinksRecognition(unittest.TestCase):
    def test_view_page_recognised(self):
        self.assertTrue(hr.is_multicloudlinks_view(MCL_VIEW))
        self.assertTrue(hr.is_multicloudlinks_view(
            "https://new2.multicloudlinks.com/view/dbjnqs"))
        self.assertTrue(hr.is_multicloudlinks_view(
            "https://multicloudlinks.com/view/abc123"))

    def test_player_page_and_other_hosts_refused(self):
        # The /player.php/?v= shape belongs to fast_fetch's resolver,
        # not this one — it must not route here.
        self.assertFalse(hr.is_multicloudlinks_view(
            "https://new.multicloudlinks.com/player.php/?v=jfanw1"))
        self.assertFalse(hr.is_multicloudlinks_view(
            "https://new3.multicloudlinks.com/watch/v956jl"))
        self.assertFalse(hr.is_multicloudlinks_view(
            "https://example.com/view/v956jl"))


class TestUnwrapMulticloudlinksView(unittest.TestCase):
    def scripted(self, **over):
        # Order matters: the final URL also contains the turbo URL's
        # substring, so the action=download key must match first, or
        # the follow loop re-reads the 302 forever.
        script = {
            "action=download": (
                206, b"\x1a\x45\xdf\xa3" + b"\x00" * 508,
                {"content-type": "video/matroska",
                 "content-range": "bytes 0-511/5791284010"}),
            "multicloudlinks.com/view/v956jl": (200, MCL_PAGE_HTML,
                                                {"content-type": "text/html"}),
            "multidownload.cyou/d/ace92063": (
                302, b"", {"location": MCL_FINAL}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_active_from_the_view_page(self):
        fetch = self.scripted()
        verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "multicloudlinks")
        self.assertEqual(verdict["final_url"], MCL_FINAL)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 5791284010)
        self.assertEqual(verdict["signed_params"], ["exp", "token"])
        self.assertAlmostEqual(verdict["expires_in"], MCL_EXP - int(time.time()),
                               delta=5)

    def test_the_html_escaped_ampersands_are_unescaped(self):
        fetch = self.scripted()
        verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch)
        self.assertNotIn("amp;", verdict["final_url"])
        self.assertIn("exp=", verdict["final_url"])
        self.assertIn("token=", verdict["final_url"])

    def test_a_page_with_no_turbo_link_names_the_mirrors(self):
        page = MCL_PAGE_HTML.replace("multidownload.cyou", "example.invalid")
        fetch = self.scripted(**{
            "multicloudlinks.com/view/v956jl": (200, page,
                                                {"content-type": "text/html"})})
        verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        notes = json.dumps(verdict["notes"])
        self.assertIn("no turbo download link", notes)
        for name in ("filepress", "pixeldrain", "vikingfile", "gdbazar"):
            self.assertIn(name, notes)

    def test_a_turbo_link_that_does_not_redirect_is_unknown(self):
        fetch = self.scripted(**{
            "multidownload.cyou/d/ace92063": (404, b"", {})})
        verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("did not redirect", json.dumps(verdict["notes"]))

    def test_mirror_list_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(**{
                "multicloudlinks.com/view/v956jl": (status, b"", {})})
            verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"mirror-list page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_verify_off_stops_after_the_redirect_chain(self):
        fetch = self.scripted()
        verdict = hr.unwrap_multicloudlinks_view(MCL_VIEW, fetch=fetch,
                                                 verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], MCL_FINAL)
        # Mirror-list page + turbo 302 + landing 206 confirm; no probe.
        self.assertEqual(len(fetch.calls), 3)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_a_non_view_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_multicloudlinks_view(
            "https://new.multicloudlinks.com/player.php/?v=jfanw1", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a multicloudlinks /view/ URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("multicloudlinks"),
                         hr.unwrap_multicloudlinks_view)
        self.assertTrue(any(
            pred(MCL_VIEW) and fn is hr.unwrap_multicloudlinks_view
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))


# ---------------------------------------------------------------------------
# Direct media (Phase 5, 2026-11-29): the stored URL IS the media
#
# Fixtures follow the census shapes — an aryzap-vod HLS master and a
# signed bcdnxw MP4 — with invented ids (no real token, no real file).
# ---------------------------------------------------------------------------

ARYZAP_M3U8 = ("https://vod.aryzap.com/EXAMPLE0vodtranssgp1313565080/"
               "EXAMPLEe782505001834820049003228/adp.10.m3u8")
BCDNXW_MP4 = ("https://bcdnxw.hakunaymatata.com/resource/"
              "EXAMPLE52712882cb659a74998057c88ea2a.mp4"
              "?sign=deadbeefdeadbeefdeadbeefdeadbeef&t=1800000000")
HLS_MASTER_BODY = (b"#EXTM3U\n#EXT-X-VERSION:3\n"
                   b"#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n"
                   b"chunklist.m3u8\n")


class TestUnwrapDirectMedia(unittest.TestCase):
    def test_hls_master_is_active_after_the_range_probe(self):
        fetch = scripted_fetch({
            ".m3u8": (206, HLS_MASTER_BODY,
                      {"content-type": "application/vnd.apple.mpegurl",
                       "content-range": "bytes 0-511/1234"}),
        })
        verdict = hr.unwrap_direct_media(ARYZAP_M3U8, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], ARYZAP_M3U8)
        self.assertEqual(verdict["service"], "direct-media")
        self.assertEqual(verdict["content_type"],
                         "application/vnd.apple.mpegurl")
        self.assertEqual(verdict["size_bytes"], 1234)
        self.assertEqual(verdict["sources"][0]["mime"],
                         "application/vnd.apple.mpegurl")

    def test_signed_mp4_is_active_after_the_range_probe(self):
        fetch = scripted_fetch({
            ".mp4": (206, b"\x00\x00\x00 ftypisom",
                     {"content-type": "video/mp4",
                      "content-range": "bytes 0-511/999"}),
        })
        verdict = hr.unwrap_direct_media(BCDNXW_MP4, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], BCDNXW_MP4)
        self.assertEqual(verdict["size_bytes"], 999)
        self.assertEqual(verdict["sources"][0]["mime"], "video/mp4")

    def test_a_url_without_a_media_suffix_is_unknown_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_direct_media(
            "https://example.com/file/abc123", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no media suffix", json.dumps(verdict["notes"]))
        self.assertEqual(fetch.calls, [])

    def test_probe_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "error")):
            fetch = scripted_fetch({".m3u8": (status, b"", {})})
            verdict = hr.unwrap_direct_media(ARYZAP_M3U8, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)

    def test_verify_off_stops_after_the_identity_step(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_direct_media(ARYZAP_M3U8, fetch=fetch,
                                         verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], ARYZAP_M3U8)
        self.assertEqual(fetch.calls, [])
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_both_labels_route_through_resolve_service(self):
        self.assertIs(hr.resolver_for_service("aryzap-vod"),
                      hr.unwrap_direct_media)
        self.assertIs(hr.resolver_for_service("bcdnxw.hakunaymatata.com"),
                      hr.unwrap_direct_media)
        fetch = scripted_fetch({})
        verdict = hr.resolve_service("aryzap-vod", ARYZAP_M3U8,
                                     verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], ARYZAP_M3U8)
        verdict = hr.resolve_service("bcdnxw.hakunaymatata.com",
                                     BCDNXW_MP4, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], BCDNXW_MP4)


# ---------------------------------------------------------------------------
# Google Drive: recognition, the interstitial, the container header
# ---------------------------------------------------------------------------

class TestContainerMagic(unittest.TestCase):
    def test_ebml_is_a_matroska_container(self):
        self.assertEqual(hr.container_magic(GD_MKV_HEAD), "matroska")

    def test_ftyp_at_offset_four_is_the_iso_base_media_family(self):
        self.assertEqual(hr.container_magic(b"\x00\x00\x00 ftypisom"), "mp4")

    def test_a_page_or_a_short_slice_names_no_container(self):
        self.assertEqual(hr.container_magic(b"<html><body>"), "")
        self.assertEqual(hr.container_magic(b"\x1a\x45"), "")

    def test_a_text_body_is_judged_on_its_bytes(self):
        self.assertEqual(hr.container_magic("no video here"), "")


class TestGdriveRecognition(unittest.TestCase):
    def test_the_download_endpoint_query_names_the_file(self):
        self.assertEqual(hr.gdrive_file_id(GD_DOWNLOAD_PAGE), GD_FILE_ID)
        self.assertTrue(hr.is_gdrive_link(GD_DOWNLOAD_PAGE))

    def test_the_viewer_path_names_the_same_file(self):
        self.assertEqual(
            hr.gdrive_file_id(f"https://drive.google.com/file/d/{GD_FILE_ID}/view"),
            GD_FILE_ID)

    def test_a_protocol_relative_drive_url_is_read_the_same_way(self):
        self.assertEqual(
            hr.gdrive_file_id(f"//drive.google.com/uc?id={GD_FILE_ID}"), GD_FILE_ID)

    def test_another_host_is_not_a_drive_file(self):
        self.assertEqual(hr.gdrive_file_id(f"https://mxdrop.to/uc?id={GD_FILE_ID}"), "")
        self.assertEqual(hr.gdrive_file_id(""), "")

    def test_a_drive_page_without_an_id_names_no_file(self):
        self.assertEqual(hr.gdrive_file_id("https://drive.google.com/drive/folders/x"), "")

    def test_an_id_that_is_too_short_or_not_url_safe_is_refused(self):
        self.assertEqual(hr.gdrive_file_id("https://drive.google.com/uc?id=abc123"), "")
        self.assertEqual(
            hr.gdrive_file_id("https://drive.google.com/uc?id=" + "a" * 30 + "%2F.."), "")

    def test_the_stored_identifier_is_the_endpoint_and_the_id(self):
        self.assertEqual(hr.gdrive_download_url(GD_FILE_ID), GD_DOWNLOAD_PAGE)


class TestDriveConfirmForm(unittest.TestCase):
    def test_the_interstitial_replay_url_is_what_the_page_published(self):
        self.assertEqual(hr.drive_confirm_form(GD_INTERSTITIAL), GD_REPLAY)

    def test_a_form_on_somebody_else_s_host_is_not_replayed(self):
        # The action is the page's data, not an instruction about where the next
        # request goes; a forged interstitial must not become an outbound request
        # to an attacker's host.
        page = GD_INTERSTITIAL.replace("https://drive.usercontent.google.com/download",
                                       "https://evil.test/steal")
        self.assertEqual(hr.drive_confirm_form(page), "")

    def test_a_page_with_no_form_publishes_no_replay(self):
        self.assertEqual(hr.drive_confirm_form(GD_SIGNIN_WALL), "")
        self.assertEqual(hr.drive_confirm_form(""), "")

    def test_a_form_with_no_fields_is_not_turned_into_a_bare_url(self):
        self.assertEqual(hr.drive_confirm_form(
            '<form action="https://drive.usercontent.google.com/download"></form>'), "")

    def test_single_quotes_and_an_unnamed_input_are_both_survived(self):
        page = ("""<form action='https://drive.usercontent.google.com/download'>"""
                """<input type='hidden' name='id' value='%s'>"""
                """<input type='submit' value='go'></form>""" % GD_FILE_ID)
        self.assertEqual(hr.drive_confirm_form(page),
                         "https://drive.usercontent.google.com/download?"
                         f"id={GD_FILE_ID}")

    def test_a_relative_action_is_absolute_before_it_is_checked(self):
        page = ('<form action="//drive.usercontent.google.com/download">'
                '<input type="hidden" name="id" value="%s"></form>' % GD_FILE_ID)
        self.assertTrue(hr.drive_confirm_form(page).startswith("https://"))


class TestUnwrapGdrive(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "drive.google.com/uc": (200, GD_INTERSTITIAL, {"content-type": "text/html"}),
            "drive.usercontent.google.com/download": (
                206, GD_MKV_HEAD, {"content-type": "application/octet-stream",
                                   "content-range": "bytes 0-511/253161185"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_the_two_step_chain_reaches_a_real_matroska_stream(self):
        fetch = self.scripted()
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "gdrive")
        self.assertEqual(verdict["file_id"], GD_FILE_ID)
        self.assertEqual(verdict["embed_url"], GD_DOWNLOAD_PAGE)
        self.assertEqual(verdict["final_url"], GD_REPLAY)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 253161185)
        self.assertEqual([item["url"] for item in verdict["sources"]], [GD_REPLAY])
        self.assertEqual([url for url, _h, _m in fetch.calls],
                         [GD_DOWNLOAD_PAGE, GD_REPLAY])
        self.assertIn("confirmation page, replayed once", json.dumps(verdict["notes"]))

    def test_the_viewer_url_resolves_through_the_same_chain(self):
        verdict = hr.unwrap_gdrive(
            f"https://drive.google.com/file/d/{GD_FILE_ID}/view", fetch=self.scripted())
        self.assertEqual(verdict["embed_url"], GD_DOWNLOAD_PAGE)
        self.assertEqual(verdict["status"], "active", verdict["notes"])

    def test_the_verdict_is_signed_param_free_and_carries_no_token(self):
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=self.scripted())
        self.assertEqual(verdict["signed_params"], [])

    def test_no_request_this_resolver_makes_carries_a_referer(self):
        fetch = self.scripted()
        hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch, referer="https://animahd.com/x")
        for _url, headers, _method in fetch.calls:
            self.assertNotIn("Referer", headers)

    def test_a_forbidden_referer_is_recorded_as_withheld(self):
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=self.scripted(),
                                   referer="https://www.moviesmela.com/x")
        self.assertIn("referrer withheld", verdict["notes"][0])

    def test_verify_off_asks_drive_for_nothing_at_all(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch, verify=False)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], GD_DOWNLOAD_PAGE)
        self.assertFalse(verdict["is_temporary"])
        self.assertIn("without a request", json.dumps(verdict["notes"]))

    def test_a_non_drive_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_gdrive(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a Google Drive file URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_a_small_public_file_leads_straight_to_its_bytes(self):
        # The first answer is not a page: the endpoint redirects to the byte host
        # and serves the file, so the resolver must not go looking for a form that
        # was never published. The stand-in reports the redirect target as
        # `http_request` would, which is what the probe then has to be pointed at.
        byte_url = ("https://drive.usercontent.google.com/download?id="
                    + GD_FILE_ID + "&export=download&authuser=0")
        calls = []

        def fetch(url, headers=None, timeout=None, method="GET", follow=True):
            calls.append((url, headers or {}, method))
            if "usercontent" in url:
                return (206, GD_MKV_HEAD, {"content-type": "application/octet-stream",
                                           "content-range": "bytes 0-511/4096"}, url)
            return (200, GD_MKV_HEAD,
                    {"content-type": "application/octet-stream"}, byte_url)

        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["final_url"], byte_url)
        self.assertFalse(verdict["is_temporary"])
        self.assertIn("led straight to its bytes", json.dumps(verdict["notes"]))
        self.assertEqual(verdict["size_bytes"], 4096)
        self.assertEqual([url for url, _h, _m in calls], [GD_DOWNLOAD_PAGE, byte_url])

    def test_a_deleted_file_is_dead_and_says_which_one(self):
        for status in (404, 410):
            fetch = scripted_fetch({"drive.google.com/uc": (status, b"", {})})
            verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
            self.assertEqual(verdict["status"], "dead", status)
            self.assertIn(GD_FILE_ID, json.dumps(verdict["notes"]))

    def test_a_refused_or_broken_endpoint_is_unverified_not_dead(self):
        for status in (403, 429, 503, 0):
            fetch = scripted_fetch({"drive.google.com/uc": (status, b"quota", {})})
            verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
            self.assertEqual(verdict["status"], "unverified", status)
            self.assertEqual(len(fetch.calls), 1)
            self.assertIn("not a verdict about the file", json.dumps(verdict["notes"]))

    def test_a_probe_refused_by_the_quota_is_replayed_once_and_stops_unverified(self):
        # The interstitial parsed fine; only the byte endpoint throttled. One
        # attempt was spent and the file is left unverified rather than retried
        # or called dead.
        fetch = self.scripted(**{
            "drive.usercontent.google.com/download": (403, b"", {"content-type": "text/html"})})
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(len(fetch.calls), 2)
        self.assertIn("per-file download quota", json.dumps(verdict["notes"]))

    def test_a_page_that_offers_no_download_form_is_blocked_not_unverified(self):
        fetch = scripted_fetch({"drive.google.com/uc": (200, GD_SIGNIN_WALL,
                                                       {"content-type": "text/html"})})
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("the file is not public", json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 1)

    def test_an_html_answer_under_an_octet_stream_label_is_still_an_interstitial(self):
        # A mislabelled response must not be mistaken for the file's bytes: the
        # body, not the header alone, decides which branch runs.
        fetch = scripted_fetch({
            "drive.google.com/uc": (200, GD_INTERSTITIAL,
                                    {"content-type": "application/octet-stream"}),
            "drive.usercontent": (206, GD_MKV_HEAD,
                                  {"content-type": "application/octet-stream",
                                   "content-range": "bytes 0-511/10"}),
        })
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["final_url"], GD_REPLAY)
        self.assertEqual(verdict["status"], "active", verdict["notes"])

    def test_bytes_that_are_not_a_video_container_are_not_called_active(self):
        fetch = self.scripted(**{
            "drive.usercontent.google.com/download": (
                206, b"PK\x03\x04 zip data", {"content-type": "application/octet-stream"})})
        verdict = hr.unwrap_gdrive(GD_DOWNLOAD_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("octet-stream", json.dumps(verdict["notes"]))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

class TestAnimahdRecognition(unittest.TestCase):
    def test_the_player_url_is_recognised_in_its_published_shape(self):
        self.assertTrue(hr.is_animahd_player(AH_PLAYER_URL))
        self.assertTrue(hr.is_animahd_player("https://animahd.com/player"))
        self.assertTrue(hr.is_animahd_player("https://animahd.com/player/?file_id=abc123"))

    def test_a_page_that_is_not_the_player_is_not_the_player(self):
        for url in ("https://animahd.com/naruto-shippuden/",
                    "https://animahd.com/player-extra/",
                    "https://animahd.com", EMBED,
                    GD_DOWNLOAD_PAGE, AH_SECURE_URL, AH_WORKER_URL):
            self.assertFalse(hr.is_animahd_player(url), url)

    def test_a_look_alike_host_is_refused(self):
        self.assertFalse(hr.is_animahd_player(
            "https://animahd.com.evil.test/player/?file_id=" + AH_FILE_ID))
        self.assertFalse(hr.is_animahd_player("not a url"))

    def test_the_row_file_id_is_read_out_of_the_player_url(self):
        self.assertEqual(hr.animahd_player_file_id(AH_PLAYER_URL), AH_FILE_ID)

    def test_the_file_id_is_only_read_from_an_animahd_host(self):
        self.assertEqual(hr.animahd_player_file_id(
            "https://other.test/player/?file_id=" + AH_FILE_ID), "")
        self.assertEqual(hr.animahd_player_file_id(
            "https://animahd.com/player/?file_id=short"), "")
        self.assertEqual(hr.animahd_player_file_id("https://animahd.com/player/"), "")


class TestAnimahdPageReading(unittest.TestCase):
    def test_the_redirect_literal_is_taken_from_the_page_itself(self):
        self.assertEqual(hr.animahd_target(AH_PLAYER_PAGE), (AH_SECURE_URL, AH_FILE_ID))

    def test_a_player_page_with_no_target_reports_nothing(self):
        self.assertEqual(hr.animahd_target("<html><body>loading</body></html>"), ("", ""))
        self.assertEqual(hr.animahd_target(""), ("", ""))

    def test_the_second_host_is_read_the_same_way(self):
        # Measured: two files on this site redirect to two different secure hosts,
        # so the label is data, not a constant.
        page = AH_PLAYER_PAGE.replace("theultimateanimehub", "animeepisodesandmore")
        url, file_id = hr.animahd_target(page)
        self.assertEqual(url, f"https://animeepisodesandmore.animahd.fun/?id={AH_FILE_ID}")
        self.assertEqual(file_id, AH_FILE_ID)

    def test_the_tld_rotates_too_so_the_whole_host_is_copied(self):
        # Measured 2026-12-09: the same player URL answered .fun on one load
        # and .online on another, so the TLD is data too, not a constant.
        page = AH_PLAYER_PAGE.replace(
            "theultimateanimehub.animahd.fun",
            "animewatchinghubonline.animahd.online")
        url, file_id = hr.animahd_target(page)
        self.assertEqual(
            url,
            f"https://animewatchinghubonline.animahd.online/?id={AH_FILE_ID}")
        self.assertEqual(file_id, AH_FILE_ID)

    def test_the_source_tag_is_found_with_its_declared_type(self):
        renditions = hr.animahd_renditions(AH_SECURE_PAGE)
        self.assertEqual([item["url"] for item in renditions], [AH_WORKER_URL])
        self.assertEqual(renditions[0]["declared_mime"], "video/mp4")
        self.assertEqual(renditions[0]["mime"], "")

    def test_a_source_that_is_not_a_byte_endpoint_is_not_a_rendition(self):
        cases = {
            "no src attribute": '<video><source type="video/mp4"></video>',
            "plain http": f'<source src="http://a.workers.dev/?eid={AH_EID}&token=t">',
            "not the worker host": '<source src="https://ads.example.test/e.mp4">',
            "no signed query": '<source src="https://a.animahd011.workers.dev/x.mp4">',
            "eid without token": '<source src="https://a.workers.dev/?eid=x">',
            "protocol relative is upgraded": (
                f'<source src="//a.workers.dev/?eid={AH_EID}&token=t">'),
        }
        self.assertEqual(hr.animahd_renditions(cases["no src attribute"]), [])
        self.assertEqual(hr.animahd_renditions(cases["not the worker host"]), [])
        self.assertEqual(hr.animahd_renditions(cases["no signed query"]), [])
        self.assertEqual(hr.animahd_renditions(cases["plain http"]), [])
        self.assertEqual([item["url"] for item in
                          hr.animahd_renditions(cases["protocol relative is upgraded"])],
                         ["https://a.workers.dev/?" + f"eid={AH_EID}&token=t"])
        self.assertEqual(hr.animahd_renditions(""), [])


class TestUnwrapAnimahd(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "animahd.com/player": (200, AH_PLAYER_PAGE, {"content-type": "text/html"}),
            "animahd.fun/?id=": (200, AH_SECURE_PAGE, {"content-type": "text/html"}),
            "workers.dev": (206, AH_WORKER_HEAD,
                            {"content-type": "video/x-matroska",
                             "content-range": "bytes 0-511/253161185"}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_the_chain_ends_at_the_signed_worker_url(self):
        fetch = self.scripted()
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["service"], "animahd-player")
        self.assertEqual(verdict["embed_url"], AH_PLAYER_URL)
        self.assertEqual(verdict["file_id"], AH_FILE_ID)
        self.assertEqual(verdict["bridge_url"], AH_SECURE_URL)
        self.assertEqual(verdict["final_url"], AH_WORKER_URL)
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["size_bytes"], 253161185)
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["content_type"], "video/x-matroska")
        self.assertEqual([item["url"] for item in verdict["sources"]], [AH_WORKER_URL])
        self.assertEqual([item["mime"] for item in verdict["sources"]],
                         ["video/x-matroska"])
        self.assertEqual([url for url, _h, _m in fetch.calls],
                         [AH_PLAYER_URL, AH_SECURE_URL, AH_WORKER_URL])

    def test_three_requests_is_the_whole_bill(self):
        # Player page, secure page, one Range probe. Nothing is retried, because a
        # resolver that re-fetched on every refusal is how a host gets blocked.
        fetch = self.scripted(**{"workers.dev": (403, b"", {})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(len(fetch.calls), 3)
        self.assertEqual(verdict["status"], "unverified")

    def test_the_page_that_declares_mp4_while_serving_matroska_says_so(self):
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=self.scripted())
        self.assertIn("the page declares video/mp4", json.dumps(verdict["notes"]))

    def test_the_secure_page_fetch_carries_the_player_page_as_referer(self):
        # Measured 2026-11-13 on four live targets: the secure host answers
        # 403 with a browser UA alone and 200 with the player page as Referer.
        # The player-page fetch and the byte probe carry no Referer; only the
        # secure-page fetch carries one, and it is exactly the player URL.
        # (An earlier version of this test asserted no Referer anywhere and
        # blamed the 403 on a missing User-Agent; both were wrong — the UA was
        # always sent, and the missing header was the Referer.)
        # NOTE (2026-11-23, keep-alive): the first version of this test
        # patched hr._open and read the urllib Request headers. http_request
        # now delegates HTTP(S) to the keep-alive pool, so _open is no longer
        # on the path — the unwrapper is driven through its scripted fetch
        # instead, which records the headers the unwrapper itself passes.
        # The User-Agent itself is http_request's job (TestTransport covers
        # the urllib path; test_http_keepalive.py covers the pool).
        fetch = self.scripted()
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch,
                                    referer="https://animahd.com/x")
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(len(fetch.calls), 3)
        by_url = {url: headers for url, headers, _m in fetch.calls}
        self.assertNotIn("Referer", by_url[AH_PLAYER_URL])
        self.assertEqual(by_url[AH_SECURE_URL].get("Referer"), AH_PLAYER_URL)
        self.assertNotIn("Referer", by_url[AH_WORKER_URL])

    def test_the_signed_query_is_named_but_its_token_is_not_an_expiry(self):
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=self.scripted())
        self.assertEqual(verdict["signed_params"], ["token"])
        self.assertEqual(verdict["expires_in"], hr.ANIMAHD_TOKEN_SECONDS)
        self.assertIn("carries no expiry of its own", json.dumps(verdict["notes"]))

    def test_a_host_that_does_publish_an_expiry_is_believed_over_the_estimate(self):
        page = AH_SECURE_PAGE.replace(
            "&v=0&ext=.mp4", "&v=0&e=2000000000&ext=.mp4", 1)
        signed = AH_WORKER_URL.replace("&v=0&ext=.mp4", "&v=0&e=2000000000&ext=.mp4")
        fetch = self.scripted(**{"animahd.fun/?id=": (200, page, {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["final_url"], signed)
        self.assertEqual(verdict["expires_in"], 2000000000 - int(time.time()))
        self.assertNotIn("carries no expiry of its own", json.dumps(verdict["notes"]))

    def test_verify_off_spends_nothing(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch, verify=False)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], AH_PLAYER_URL)
        self.assertTrue(verdict["is_temporary"])
        self.assertIn("without a request", json.dumps(verdict["notes"]))

    def test_a_non_player_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_animahd(EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not an animahd player URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_a_player_page_that_refuses_is_reported_as_it_answered(self):
        for status, expected in ((403, "blocked"), (404, "dead"), (500, "unknown"),
                                 (429, "blocked"), (401, "blocked"), (410, "dead")):
            fetch = self.scripted(**{"animahd.com/player": (status, b"", {})})
            verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"player page HTTP {status}", verdict["notes"])
            self.assertEqual(len(fetch.calls), 1)

    def test_a_player_page_with_no_literal_resolves_to_nothing(self):
        fetch = self.scripted(**{
            "animahd.com/player": (200, "<html>loading</html>", {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no <host>.animahd.fun/?id= target", json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 1)

    def test_a_player_url_that_carries_no_file_id_still_resolves(self):
        fetch = self.scripted()
        verdict = hr.unwrap_animahd("https://animahd.com/player/?file_id=" + AH_FILE_ID
                                    + "&show_id=194", fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])

    def test_a_page_that_redirects_elsewhere_than_the_row_named_is_reported(self):
        page = AH_PLAYER_PAGE.replace(AH_FILE_ID, "9zOtherFileIdValue000000000000000")
        fetch = self.scripted(**{"animahd.com/player": (200, page, {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertIn("which is not the", json.dumps(verdict["notes"]))
        self.assertEqual(verdict["bridge_url"],
                         "https://theultimateanimehub.animahd.fun/?id=9zOtherFileIdValue000000000000000")
        self.assertEqual(verdict["status"], "active", verdict["notes"])

    def test_a_secure_page_that_refuses_names_the_referer_rule(self):
        for status, expected in ((403, "blocked"), (404, "dead"), (500, "unknown")):
            fetch = self.scripted(**{"animahd.fun/?id=": (status, b"", {})})
            verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertTrue(any(n.startswith(f"secure page HTTP {status}")
                                for n in verdict["notes"]),
                            f"no 'secure page HTTP {status}' note in {verdict['notes']}")
            self.assertEqual(("403" if expected == "blocked" else ""),
                             "403" if "player page as Referer" in json.dumps(verdict["notes"]) else "")

    def test_the_google_quota_page_is_a_blocked_file_not_a_missing_one(self):
        page = AH_SECURE_PAGE.replace(
            f'<source src="{AH_WORKER_URL}"', f'<p data-x="{AH_WORKER_URL}"')
        fetch = self.scripted(**{"animahd.fun/?id=": (200, page, {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("the Google quota lock", json.dumps(verdict["notes"]))

    def test_a_secure_page_with_no_endpoint_and_no_quota_words_is_unknown(self):
        fetch = self.scripted(**{
            "animahd.fun/?id=": (200, "<html><body>no player here</body></html>",
                                 {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no byte endpoint", json.dumps(verdict["notes"]))

    def test_a_refusal_from_the_byte_host_is_never_a_verdict_about_the_file(self):
        for status in (403, 429, 503, 0):
            fetch = self.scripted(**{"workers.dev": (status, b"", {})})
            verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
            self.assertEqual(verdict["status"], "unverified", status)
            self.assertIn("recorded unverified, not retried",
                          json.dumps(verdict["notes"]))
            self.assertEqual(len(fetch.calls), 3)

    def test_a_non_video_content_type_keeps_the_measured_mime_and_says_why(self):
        fetch = self.scripted(**{
            "workers.dev": (206, b"<html/>", {"content-type": "text/html"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        # `content_type` is the host's literal answer; the measured matroska is
        # what `sources[].mime` keeps. The name promises the second, the field
        # records the first — assert both so the pair cannot drift apart again.
        self.assertEqual(verdict["content_type"], "text/html")
        self.assertEqual([item["mime"] for item in verdict["sources"]],
                         [hr.ANIMAHD_MIME])
        self.assertIn("mime reported as the measured", json.dumps(verdict["notes"]))

    def test_a_plain_200_from_the_byte_host_is_active_and_full_body(self):
        fetch = self.scripted(**{
            "workers.dev": (200, AH_WORKER_HEAD, {"content-type": "video/x-matroska"})})
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertIn("full_body", json.dumps(verdict["notes"]))

    def test_a_dead_probe_that_leaves_no_content_type_is_still_labelled(self):
        fetch = self.scripted(**{"workers.dev": (410, b"", {})}),
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch[0])
        self.assertEqual(verdict["status"], "dead")
        self.assertEqual(verdict["sources"][0]["mime"], hr.ANIMAHD_MIME)

    def test_a_transport_failure_is_reported_not_raised(self):
        # A transport failure is `http_request`'s to absorb, not a scripted
        # fetch's: injecting a raising fetch would bypass the try/except that
        # turns the socket error into status 0. Inject at `hr._open` (the only
        # socket call) so the chain runs against the real transport.
        with mock.patch.object(hr, "_open", side_effect=OSError("dns down")):
            verdict = hr.unwrap_animahd(AH_PLAYER_URL)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("player page HTTP 0", verdict["notes"])


AH_TRACKS_URL = ("https://theultimateanimehub.animahd.fun/?action=gdrive_tracks"
                  f"&eid={AH_EID}&token={AH_TOKEN}"
                  "&burner=https%3A%2F%2Fanimetoonforyou.animahd004.workers.dev&v=0")
AH_SECURE_PAGE_WITH_TRACKS = AH_SECURE_PAGE.replace(
    "</body>",
    "<script>\n    const tracksManifestUrl = '%s';\n</script>\n</body>"
    % AH_TRACKS_URL)
# The live manifest shape, measured 2026-12-09 on one episode: both lists
# empty. The non-empty entries below are defensive-parse fixtures — the
# host's per-entry field names are unproven on a non-empty sample.
AH_TRACKS_EMPTY = '{"subtitles": [], "audio_tracks": []}'
AH_TRACKS_MANIFEST = json.dumps({
    "subtitles": [
        {"url": "https://example.test/subs/en.vtt", "label": "English",
         "lang": "en"},
        {"src": "https://example.test/subs/hi.vtt", "language": "Hindi"},
        {"file": "https://example.test/subs/es.vtt", "name": "Spanish",
         "code": "es"},
        {"label": "No URL here", "lang": "fr"},
    ],
    "audio_tracks": [
        {"url": "https://example.test/audio/jp.mka", "label": "Japanese",
         "lang": "ja"},
    ],
})


class TestAnimahdTracks(unittest.TestCase):
    def scripted(self, manifest_body, manifest_status=200):
        # Order matters: scripted_fetch matches by substring, and the
        # manifest URL carries a workers.dev burner, so "gdrive_tracks"
        # must be checked before "workers.dev".
        script = {
            "animahd.com/player": (200, AH_PLAYER_PAGE,
                                   {"content-type": "text/html"}),
            "animahd.fun/?id=": (200, AH_SECURE_PAGE_WITH_TRACKS,
                                 {"content-type": "text/html"}),
            "gdrive_tracks": (manifest_status, manifest_body,
                              {"content-type": "application/json"}),
            "workers.dev": (206, AH_WORKER_HEAD,
                            {"content-type": "video/x-matroska",
                             "content-range": "bytes 0-511/253161185"}),
        }
        return scripted_fetch(script)

    def test_the_manifest_url_is_read_from_the_secure_page(self):
        self.assertEqual(
            hr.animahd_tracks_manifest_url(AH_SECURE_PAGE_WITH_TRACKS),
            AH_TRACKS_URL)
        self.assertEqual(hr.animahd_tracks_manifest_url(AH_SECURE_PAGE), "")
        self.assertEqual(hr.animahd_tracks_manifest_url(""), "")

    def test_track_entries_are_read_defensively(self):
        manifest = json.loads(AH_TRACKS_MANIFEST)
        subs = hr.animahd_track_entries(manifest["subtitles"])
        self.assertEqual(
            [(s["url"], s["label"], s["lang"]) for s in subs],
            [("https://example.test/subs/en.vtt", "English", "en"),
             ("https://example.test/subs/hi.vtt", "Hindi", "Hindi"),
             ("https://example.test/subs/es.vtt", "Spanish", "es")])
        self.assertEqual(
            [(a["url"], a["label"], a["lang"]) for a in
             hr.animahd_track_entries(manifest["audio_tracks"])],
            [("https://example.test/audio/jp.mka", "Japanese", "ja")])
        self.assertEqual(hr.animahd_track_entries(
            json.loads(AH_TRACKS_EMPTY)["subtitles"]), [])
        self.assertEqual(hr.animahd_track_entries(None), [])
        self.assertEqual(hr.animahd_track_entries("not a list"), [])

    def test_subtitles_and_audio_land_on_the_verdict(self):
        fetch = self.scripted(AH_TRACKS_MANIFEST)
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(len(verdict["subtitles"]), 3)
        self.assertEqual(verdict["subtitles"][0]["lang"], "en")
        self.assertEqual(len(verdict["audio_tracks"]), 1)
        self.assertEqual(verdict["audio_tracks"][0]["lang"], "ja")
        self.assertIn("3 subtitle track(s), 1 audio track(s)",
                      json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 4)
        by_url = {url: headers for url, headers, _m in fetch.calls}
        self.assertEqual(by_url[AH_TRACKS_URL].get("Referer"), AH_SECURE_URL)

    def test_an_empty_manifest_is_a_real_answer_not_a_failure(self):
        fetch = self.scripted(AH_TRACKS_EMPTY)
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["subtitles"], [])
        self.assertEqual(verdict["audio_tracks"], [])
        self.assertIn("returned no subtitle or audio tracks",
                      json.dumps(verdict["notes"]))

    def test_an_unreadable_manifest_leaves_the_file_alone(self):
        fetch = self.scripted("not json", manifest_status=200)
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["subtitles"], [])
        self.assertIn("manifest unreadable", json.dumps(verdict["notes"]))
        fetch = self.scripted("", manifest_status=500)
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertIn("manifest unreadable (HTTP 500)",
                      json.dumps(verdict["notes"]))

    def test_a_secure_page_without_the_const_spends_no_extra_request(self):
        fetch = scripted_fetch({
            "animahd.com/player": (200, AH_PLAYER_PAGE,
                                   {"content-type": "text/html"}),
            "animahd.fun/?id=": (200, AH_SECURE_PAGE,
                                 {"content-type": "text/html"}),
            "workers.dev": (206, AH_WORKER_HEAD,
                            {"content-type": "video/x-matroska",
                             "content-range": "bytes 0-511/253161185"}),
        })
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(len(fetch.calls), 3)
        self.assertEqual(verdict["subtitles"], [])

    def test_the_online_tld_chain_resolves_end_to_end(self):
        # The .online secure host serves the same shape: a Workers <source>
        # and a tracksManifestUrl on its own host (measured 2026-12-09).
        secure_url = ("https://animewatchinghubonline.animahd.online/"
                      f"?id={AH_FILE_ID}")
        player_page = AH_PLAYER_PAGE.replace(
            "theultimateanimehub.animahd.fun",
            "animewatchinghubonline.animahd.online")
        secure_page = AH_SECURE_PAGE_WITH_TRACKS.replace(
            "theultimateanimehub.animahd.fun",
            "animewatchinghubonline.animahd.online")
        fetch = scripted_fetch({
            "animahd.com/player": (200, player_page,
                                   {"content-type": "text/html"}),
            "animahd.online/?id=": (200, secure_page,
                                    {"content-type": "text/html"}),
            "gdrive_tracks": (200, AH_TRACKS_MANIFEST,
                              {"content-type": "application/json"}),
            "workers.dev": (206, AH_WORKER_HEAD,
                            {"content-type": "video/x-matroska",
                             "content-range": "bytes 0-511/253161185"}),
        })
        verdict = hr.unwrap_animahd(AH_PLAYER_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict["notes"])
        self.assertEqual(verdict["bridge_url"], secure_url)
        self.assertEqual(verdict["final_url"], AH_WORKER_URL)
        self.assertEqual(len(verdict["subtitles"]), 3)
        self.assertEqual(len(fetch.calls), 4)


class TestMain(unittest.TestCase):
    def test_usage_without_arguments(self):
        with silenced() as buf:
            self.assertEqual(hr.main([]), 2)
        self.assertIn("usage:", buf.getvalue())

    def test_active_verdict_prints_json_and_exits_zero(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main([EMBED]), 0)
        self.assertEqual(json.loads(buf.getvalue())["status"], "active")

    def test_no_verify_flag_skips_the_byte_probe(self):
        fetch = scripted_fetch({EMBED: (200, PACKED_PAGE, {})})
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main([EMBED, "--no-verify"]), 0)
        self.assertEqual(json.loads(buf.getvalue())["status"], "unverified")

    def test_a_dead_verdict_exits_one(self):
        fetch = scripted_fetch({EMBED: (404, b"", {})})
        with mock.patch.object(hr, "http_request", fetch), silenced():
            self.assertEqual(hr.main([EMBED]), 1)

    def test_a_pkembed_url_dispatches_to_the_pkembed_resolver(self):
        fetch = scripted_fetch({PK_EMBED: (200, PK_PACKED_PAGE, {}),
                                ".mp4": (206, b"x", {"content-type": "video/mp4"})})
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main([PK_EMBED]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "pkembed")
        self.assertEqual(printed["status"], "active")

    def test_a_drive_url_dispatches_to_the_drive_resolver(self):
        fetch = scripted_fetch({
            "drive.google.com/uc": (200, GD_INTERSTITIAL, {"content-type": "text/html"}),
            "drive.usercontent": (206, GD_MKV_HEAD,
                                  {"content-type": "application/octet-stream",
                                   "content-range": "bytes 0-511/253161185"})})
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main([GD_DOWNLOAD_PAGE]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "gdrive")
        self.assertEqual(printed["status"], "active")

    def test_a_vidbolt_url_dispatches_to_the_vidbolt_resolver(self):
        vb_api_body = json.dumps({
            "stream": {
                "server": "orion",
                "sources": [
                    {"url": "https://cdn.example.com/stream.m3u8", "kind": "hls", "quality": "1080p"}
                ]
            }
        }).encode("utf-8")
        fetch = scripted_fetch({
            "api/resolve": (200, vb_api_body, {"content-type": "application/json"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://vidbolt.xyz/movie/550"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "vidbolt")
        self.assertEqual(printed["status"], "active")

    def test_a_vidout_url_dispatches_to_the_vidout_resolver(self):
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (200, VIDOUT_GITHUB_MOVIE,
                                 {"content-type": "text/plain"}),
            "urlset/master.txt": (200, VIDOUT_MASTER,
                                  {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://vidout.pages.dev/movie/tt12683756"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "vidout")
        self.assertEqual(printed["status"], "active")

    def test_a_vibuxer_url_dispatches_to_the_vibuxer_resolver(self):
        packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=123&e=456\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        html = f"<html><body><script>{packed}</script></body></html>"
        fetch = scripted_fetch({
            "vibuxer.com/e/": (200, html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-STREAM-INF\nv.m3u8", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://vibuxer.com/e/i4p45adamelv"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "vibuxer")
        self.assertEqual(printed["status"], "active")

    def test_a_vidrift_url_dispatches_to_the_vidrift_resolver(self):
        page_html = '<html><script>var embedMeta = {"orionStreams": [{"url": "https://cdn.example.com/stream.m3u8", "type": "hls"}]};</script></html>'
        fetch = scripted_fetch({
            "embed.vidrift.net/embed/movie/550": (200, page_html, {"content-type": "text/html"}),
            "stream.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://embed.vidrift.net/embed/movie/550"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "vidrift")
        self.assertEqual(printed["status"], "active")

    def test_an_iqsmart_url_dispatches_to_the_iqsmart_resolver(self):
        api_resp = json.dumps({"data": [{"fileslug": "slug123"}]}).encode("utf-8")
        mresult_raw = json.dumps({"smwh": "hanerix_hash"}).encode("utf-8")
        mresult_b64 = base64.b64encode(mresult_raw).decode("utf-8")
        helper_resp = json.dumps({"mresult": mresult_b64}).encode("utf-8")
        han_packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=123&e=456\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        han_html = f"<html><script>{han_packed}</script></html>"

        fetch = scripted_fetch({
            "mymovieapi": (200, api_resp, {"content-type": "application/json"}),
            "embedhelper2.php": (200, helper_resp, {"content-type": "application/json"}),
            "hanerix.com/e/": (200, han_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://streams.iqsmartgames.com/embed/movie/tt35786199?key=mykey"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "iqsmart")
        self.assertEqual(printed["status"], "active")

    def test_a_theneozen_url_dispatches_to_the_theneozen_resolver(self):
        fetch = _theneozen_fetch()
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://streams.theneozen.com/embed/movie/tt39139925?key=mykey"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "theneozen")
        self.assertEqual(printed["status"], "active")

    def test_a_filmu_url_dispatches_to_the_filmu_resolver(self):
        page_html = '<html>var stream = "https://dash-hls-bridge.workers.dev/?url=https%3A%2F%2Fexample.com%2Fmaster.m3u8";</html>'
        fetch = scripted_fetch({
            "vidly.pro/movie/550": (200, page_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://vidly.pro/movie/550"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "filmu")
        self.assertEqual(printed["status"], "active")

    def test_a_cineverse_url_dispatches_to_the_cineverse_resolver(self):
        proxy_html = '<html><script>var src="https:\\/\\/embed.vidrift.net\\/api\\/orion\\/abcdef123\\/master.m3u8";</script></html>'
        fetch = scripted_fetch({
            "proxy.php": (200, proxy_html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-VERSION:3", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch), silenced() as buf:
            self.assertEqual(hr.main(["https://rozgarlelo.modiplay.xyz/embed/tmdb/movie?id=550"]), 0)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["service"], "cineverse")
        self.assertEqual(printed["status"], "active")

    def test_the_module_runs_as_a_script(self):
        """
        `if __name__ == "__main__"` itself, with the no-network answer.

        runpy re-executes the module in a fresh namespace, so mocks on the
        imported `hr` are invisible to it; what it must prove is that a script
        run with no reachable host still produces a verdict and a non-zero
        exit instead of hanging or pretending success.
        """
        with mock.patch.object(sys, "argv", ["host_resolvers.py", EMBED]), silenced():
            with self.assertRaises(SystemExit) as stop:
                runpy.run_module("host_resolvers", run_name="__main__")
        self.assertEqual(stop.exception.code, 1)


# Phase C item 4: the central dispatcher (SERVICE_RESOLVERS +
# RESOLVER_BY_SERVICE). The routing table is the authority main() and the
# serve path both route through; these tests pin it, so a new unwrapper
# that is added to the table but never wired (or wired but never tabled)
# fails here instead of silently serving nothing.
class TestDispatcher(unittest.TestCase):
    def test_resolver_for_service_covers_every_unwrapper(self):
        expected = {
            "mxdrop": hr.unwrap_mxdrop,
            "pkembed": hr.unwrap_pkembed,
            "gdrive": hr.unwrap_gdrive,
            "animahd-player": hr.unwrap_animahd,
            "gofile": hr.unwrap_gofile,
            "streamtape": hr.unwrap_streamtape,
            "streamwish": hr.unwrap_streamwish,
            "voe": hr.unwrap_voe,
            "vidhide": hr.unwrap_vidhide,
            "uploadflix": hr.unwrap_uploadflix,
            "1xplayer": hr.unwrap_1xplayer,
            "moviebox": hr.unwrap_moviebox,
            "castle": hr.unwrap_castle,
            "hubcloud": hr.unwrap_hubcloud,
            "vidbolt": hr.unwrap_vidbolt,
            "vibuxer": hr.unwrap_vibuxer,
            "vidrift": hr.unwrap_vidrift,
            "iqsmart": hr.unwrap_iqsmart,
            "theneozen": hr.unwrap_theneozen,
            "filmu": hr.unwrap_filmu,
            "cineverse": hr.unwrap_cineverse,
            "vidout": hr.unwrap_vidout,
            "insertunit": hr.unwrap_insertunit,
            "doodstream": hr.unwrap_doodstream,
            "vsembed": hr.unwrap_vsembed,
            "megaup": hr.unwrap_megaup,
        }
        for service, fn in expected.items():
            self.assertIs(hr.resolver_for_service(service), fn, service)
        # The packer services share unwrap_packer_hls with the service
        # bound, so they are not the same object — they must still answer.
        for service in ("stream", "vidmoly"):
            fn = hr.resolver_for_service(service)
            self.assertIsNotNone(fn, service)
            self.assertEqual(hr.resolve_service(service, "https://example.com/x",
                                                verify=False)["status"],
                             "unknown")

    def test_resolver_for_service_returns_none_for_unknown(self):
        self.assertIsNone(hr.resolver_for_service("nope"))
        self.assertIsNone(hr.resolver_for_service(""))
        self.assertIsNone(hr.resolver_for_service(None))
        # Case and whitespace are not a service.
        self.assertIs(hr.resolver_for_service("  Vidout "), hr.unwrap_vidout)

    def test_resolve_service_unknown_is_unknown_never_dead(self):
        verdict = hr.resolve_service("nope", "https://example.com/x")
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["reason"], "no_unwrapper")
        self.assertNotEqual(verdict["status"], "dead")

    def test_resolve_url_routes_vidout(self):
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (200, VIDOUT_GITHUB_MOVIE,
                                 {"content-type": "text/plain"}),
            "urlset/master.txt": (200, VIDOUT_MASTER,
                                  {"content-type": "application/vnd.apple.mpegurl"}),
            "index-f3-v1-a1.txt": (200, VIDOUT_VARIANT,
                                   {"content-type": "application/vnd.apple.mpegurl"}),
            "seg-1-f3-v1-a1.woff2": (206, VIDOUT_TS_BYTES, {"content-type": "video/mp2t"}),
        })
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url("https://vidout.pages.dev/movie/tt12683756")
        self.assertEqual(verdict["service"], "vidout")
        self.assertEqual(verdict["status"], "active")

    def test_resolve_url_routes_streamwish(self):
        fetch = scripted_fetch({
            "hglink.to/g70gj3eith1c": (200, b"<html/>",
                                       {"content-type": "text/html"}),
            "vibuxer.com/g70gj3eith1c": (200, SW_PACKED_PAGE,
                                         {"content-type": "text/html"}),
            "master.m3u8": (200, SW_HLS,
                            {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url("https://hglink.to/g70gj3eith1c")
        self.assertEqual(verdict["service"], "streamwish")
        self.assertEqual(verdict["status"], "active")

    def test_resolve_url_routes_hubcloud(self):
        fetch = _hc_fetch(
            (206, HC_MKV_HEAD, HC_R2_HEADERS),
            (206, HC_MKV_HEAD, HC_R2_HEADERS))
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url(HC_DRIVE_URL)
        self.assertEqual(verdict["service"], "hubcloud")
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)

    def test_resolve_url_vibuxer_embed_beats_streamwish(self):
        # streamwish_vibuxer_url refuses /e/ URLs, so a vibuxer embed
        # must reach unwrap_vibuxer, not the streamwish chain — the two
        # share a host and only the path distinguishes them.
        packed = (
            "eval(function(p,a,c,k,e,d){e=function(c){return c};if(!''.replace(/^/,String)){w..."
            "}('1.2=\"https://cdn.example.com/hls/master.m3u8?s=123&e=456\";',10,3,"
            "'|var|links'.split('|'),0,{}))"
        )
        html = f"<html><body><script>{packed}</script></body></html>"
        fetch = scripted_fetch({
            "vibuxer.com/e/": (200, html, {"content-type": "text/html"}),
            "master.m3u8": (200, b"#EXTM3U\n#EXT-X-STREAM-INF\nv.m3u8", {"content-type": "application/vnd.apple.mpegurl"}),
        })
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url("https://vibuxer.com/e/i4p45adamelv")
        self.assertEqual(verdict["service"], "vibuxer")
        self.assertEqual(verdict["status"], "active")

    def test_resolve_url_verify_failure_is_unknown_never_dead(self):
        # A vidout title the GitHub API does not cover is unproven, not
        # dead: the dispatcher must not rewrite the unwrapper's "unknown".
        fetch = scripted_fetch({
            "3/find/tt12683756": (200, VIDOUT_WECOLLEGE_MOVIE,
                                  {"content-type": "application/json"}),
            "hls/movie/960875": (404, b"", {"content-type": "text/plain"}),
        })
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url("https://vidout.pages.dev/movie/tt12683756")
        self.assertEqual(verdict["status"], "unknown")
        self.assertNotEqual(verdict["status"], "dead")


# ---------------------------------------------------------------------------
# photojin — hidden /action JSON API (Phase 5 follow-up, 2026-11-30)
# ---------------------------------------------------------------------------
# Fixtures are reduced from the live pages fetched from the Oracle VM on
# 2026-11-30 (WARP egress): the landing form + access_token, the
# generate_url uid/token, and the /action JSON. The live chain 301s
# photojin.study -> photojin.garden, so the fake landing GET returns a
# garden final_url the way a redirect-following fetch would.

PHOTOJIN_LANDING = """<html><head>
<title>Dear.Hongrang.S01E01.[Bolly4u.pub] WEB-DL Dual Audio 720p.mkv</title>
</head><body>
<form method="POST" action="/download/zoDNxMTMwAjN5cTM:,,QR49VbDRUMZdkR">
<input type="hidden" name="access_token" value="==QMxAzM2MjL3MTNvkmchZWYTBCMuAjMx8SZt9mcoNEIp82ajV2RgU2apxGIswUTUh0SoAiNz4yNzUzL0l2SiV2VlxGcwFEIpQjN4ByO0YjbpdFI7AjLwEDIU5EIzd3bk5WaXhCIw4SNvEGbslmev10MzEWO2MWMhVDN5EWZ4kjMzMWYiRjN0gzN3EDO2QmY4QGN4MGO2kDOzIGZ0U2Y5EzM1QGNiJ2M1EGN5EGNjNmY" />
<button type="submit" id="continue_button" disabled>Continue</button>
</form></body></html>"""

PHOTOJIN_GENERATE = """<html><body>
<a id="generate_url" data-uid="zoDNzQTMwAjN5cTM:,,QR49VbDRUMZdkR"
data-token="==QMxAzM2MjL3MTNvkmchZWYTBCMuAjMx8SZt9mcoNEIp82ajV2RgU2apxGIswUTUh0SoAiNz4yNzUzL0l2SiV2VlxGcwFEIpQjN4ByO0YjbpdFI7AjLwEDIU5EIzd3bk5WaXhCIw4SNvEGbslmev10MzEWO2MWMhVDN5EWZ4kjMzMWYiRjN0gzN3EDO2QmY4QGN4MGO2kDOzIGZ0U2Y5EzM1QGNiJ2M1EGN5EGNjNmY">Download</a>
</body></html>"""

PHOTOJIN_ACTION_JSON = json.dumps({
    "status": True,
    "download_url": "https://lh3.googleusercontent.com/pw/AP1GczOZWVckpGbOavcssJWnSulkna_8Ewu60j5iOy3oNvGIRe99xi-DMWzI1kJEv3S5x0WOwj0rX3InfMXt0flkggXRuWtDsEX",
})

PHOTOJIN_GOOGLE_URL = json.loads(PHOTOJIN_ACTION_JSON)["download_url"]


def _photojin_fetch(landing=PHOTOJIN_LANDING, generate=PHOTOJIN_GENERATE,
                    action=PHOTOJIN_ACTION_JSON):
    """A fetch that plays the live photojin chain, redirects included."""
    calls = []

    def fetch(url, headers=None, timeout=None, method="GET", follow=True,
              data=None, transport_retries=None):
        calls.append((url, method))
        if url.startswith("https://photojin.study/download/") and method == "GET":
            return (200, landing.encode(), {"content-type": "text/html"},
                    "https://photojin.garden/download/zoDNxMTMwAjN5cTM:,,QR49VbDRUMZdkR")
        if url.startswith("https://photojin.garden/download/") and method == "POST":
            return (200, generate.encode(), {"content-type": "text/html"}, url)
        if url == "https://photojin.garden/action" and method == "POST":
            return (200, action.encode(),
                    {"content-type": "application/json"}, url)
        if url.startswith("https://lh3.googleusercontent.com/pw/"):
            return (200, b"\x1a\x45\xdf\xa3" + b"\x00" * 508,
                    {"content-type": "video/mkv"}, url)
        return (404, b"", {"content-type": "text/html"}, url)

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


class TestUnwrapPhotojin(unittest.TestCase):
    def test_full_chain_active(self):
        """Landing -> form POST -> /action JSON -> Google CDN, probed 200
        video/mkv — the exact chain measured live on 2026-11-30."""
        verdict = hr.unwrap_photojin(
            "https://photojin.study/download/3FGY1DCm_xE",
            fetch=_photojin_fetch())
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["service"], "photojin")
        self.assertEqual(verdict["final_url"], PHOTOJIN_GOOGLE_URL)
        self.assertEqual(verdict["http_status"], 200)
        self.assertEqual(verdict["content_type"], "video/mkv")

    def test_action_goes_to_final_origin_not_input_origin(self):
        """The regression: posting /action to the input origin 301s to
        photojin.buzz/action and 404s. The call must land on garden."""
        fetch = _photojin_fetch()
        hr.unwrap_photojin("https://photojin.study/download/3FGY1DCm_xE",
                           fetch=fetch)
        self.assertIn(("https://photojin.garden/action", "POST"), fetch.calls)
        self.assertFalse([u for u, _m in fetch.calls
                          if "photojin.study" in u and u.endswith("/action")])
        self.assertFalse([u for u, _m in fetch.calls
                          if "photojin.buzz" in u])

    def test_missing_form_is_unknown_never_dead(self):
        fetch = _photojin_fetch(landing="<html><body>no form</body></html>")
        verdict = hr.unwrap_photojin(
            "https://photojin.study/download/3FGY1DCm_xE", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertNotEqual(verdict["status"], "dead")

    def test_action_without_download_url_is_unknown(self):
        fetch = _photojin_fetch(action=json.dumps({"status": True}))
        verdict = hr.unwrap_photojin(
            "https://photojin.study/download/3FGY1DCm_xE", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertNotEqual(verdict["status"], "dead")

    def test_landing_404_is_dead(self):
        # The fake answers 404 for a URL it does not know; use one.
        fetch = _photojin_fetch()
        verdict = hr.unwrap_photojin(
            "https://photojin.study/other/gone", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_predicate_matches_any_photojin_tld(self):
        self.assertTrue(hr.is_photojin_url(
            "https://photojin.study/download/abc"))
        self.assertTrue(hr.is_photojin_url(
            "https://photojin.garden/download/abc"))
        self.assertTrue(hr.is_photojin_url("https://photojin.buzz/action"))
        self.assertFalse(hr.is_photojin_url("https://example.com/x"))
        self.assertFalse(hr.is_photojin_url("https://xphotojin.study/x"))
        self.assertFalse(hr.is_photojin_url("https://photojin.evil.com/x"))

    def test_resolver_for_service(self):
        self.assertIs(hr.resolver_for_service("photojin"),
                      hr.unwrap_photojin)

    def test_resolve_url_routes_photojin(self):
        fetch = _photojin_fetch()
        with mock.patch.object(hr, "_cookie_jar_fetch",
                               lambda: fetch), mock.patch.object(
                                   hr, "http_request", fetch):
            verdict = hr.resolve_url(
                "https://photojin.study/download/3FGY1DCm_xE")
        self.assertEqual(verdict["service"], "photojin")
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], PHOTOJIN_GOOGLE_URL)


# Session 104b: the pure helpers behind the three new unwrappers. The
# end-to-end chains (page -> API -> probe) live in test_database.py, next
# to the Session 103 unwrapper tests; these pin the parsing rules the
# chains depend on, against the exact shapes measured live on 2026-11-08.
class TestSession104bHelpers(unittest.TestCase):
    def test_uploadflix_dllink_prefers_a_video_anchor(self):
        page = """<a href='https://1uploadflix.net/f/abc'>file</a>
<a rel="nofollow" href='https://cloud.secure-storage.top:8080/d/tok1234567890abcdef1234/Some Film (2024) 480p x264 ESub.mkv'>dl</a>
<a href='https://cloud.secure-storage.top:8080/d/tok1234567890abcdef1234/readme.txt'>txt</a>"""
        link = hr._uploadflix_dllink(page, "1uploadflix.net")
        self.assertTrue(link.startswith(
            "https://cloud.secure-storage.top:8080/d/tok1234567890abcdef1234/"))
        self.assertIn("Some%20Film%20(2024)", link)
        self.assertTrue(link.endswith(".mkv"))

    def test_uploadflix_dllink_ignores_a_same_host_d_path(self):
        page = """<a href='https://1uploadflix.net/d/abc1234567890abcdef1234/file.mkv'>x</a>"""
        self.assertEqual(hr._uploadflix_dllink(page, "1uploadflix.net"), "")

    def test_uploadflix_form_fields_read_download1(self):
        body = """<form name="F1" method="POST" action="">
<input type="hidden" name="op" value="download1">
<input type="hidden" name="id" value="abc123">
<input type="hidden" name="method_premium" value="Premium Download">
</form>"""
        self.assertEqual(hr._xfs_form_fields(body),
                         {"op": "download1", "id": "abc123",
                          "method_premium": "Premium Download"})

    def test_uploadflix_form_fields_ignore_a_form_without_op(self):
        self.assertIsNone(hr._xfs_form_fields(
            "<form><input name='q' value='x'></form>"))

    def test_1xplayer_variants_pick_the_highest(self):
        master = ("#EXTM3U\n"
                  "#EXT-X-STREAM-INF:BANDWIDTH=400000,RESOLUTION=640x268\n"
                  "./360/index.m3u8\n"
                  "#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x804\n"
                  "./1080/index.m3u8\n")
        variants = hr._m3u8_variants(
            master, "https://i-arch-400.example/stream2/x/index.m3u8")
        self.assertEqual(len(variants), 2)
        self.assertEqual(max(variants, key=lambda item: item[0]),
                         (804, "https://i-arch-400.example/stream2/x/1080/index.m3u8"))

    def test_ts_segment_ok_needs_the_sync_bytes(self):
        good = b"\x47" + b"\x00" * 187 + b"\x47" + b"\x00" * 187 + b"\x47"
        self.assertTrue(hr._ts_segment_ok(good, "application/octet-stream"))
        self.assertTrue(hr._ts_segment_ok(b"x" * 512, "video/mp2t"))
        self.assertFalse(hr._ts_segment_ok(b"<html>error</html>", "text/html"))
        self.assertFalse(hr._ts_segment_ok(b"\x47" + b"\x00" * 100, "text/html"))

    def test_moviebox_pick_stream_skips_locked_and_empty(self):
        streams = [
            {"format": "MP4", "url": "", "resolutions": "1080",
             "vipLocked": True},
            {"format": "MP4", "url": "https://cdn.example/a.mp4",
             "resolutions": "480", "vipLocked": False},
            {"format": "MP4", "url": "https://cdn.example/b.mp4",
             "resolutions": "1080", "vipLocked": False},
            {"format": "DASH", "url": "https://cdn.example/c.mpd",
             "resolutions": "1080", "vipLocked": False},
        ]
        picked = hr._moviebox_pick_stream(streams)
        self.assertEqual(picked["url"], "https://cdn.example/b.mp4")
        self.assertIsNone(hr._moviebox_pick_stream(streams[:1]))

    def test_moviebox_resolution_reads_both_field_names(self):
        self.assertEqual(hr._moviebox_resolution({"resolution": 480}), 480)
        self.assertEqual(hr._moviebox_resolution({"resolutions": "1080"}), 1080)
        self.assertEqual(hr._moviebox_resolution({"resolution": "360",
                                                  "resolutions": "480"}), 360)
        self.assertEqual(hr._moviebox_resolution({}), 0)
        self.assertEqual(hr._moviebox_resolution({"resolutions": "x"}), 0)


# ---------------------------------------------------------------------------
# MovieBox — /subject/play client (netcap rollout 2026-12-09)
# ---------------------------------------------------------------------------

MOVIEBOX_DETAIL_BODY = json.dumps({
    "data": {"subject": {
        "subjectId": "1050173597374890184", "subjectType": 1,
        "title": "Street Fighter",
        "cover": {"url": "https://cover.example/s.jpg"},
        "trailer": {"videoAddress": {
            "url": "https://macdn.example/t.mp4", "duration": 90,
            "width": 640, "height": 360}},
    }},
}).encode("utf-8")

MOVIEBOX_DETAIL_TV_BODY = json.dumps({
    "data": {"subject": {
        "subjectId": "2040", "subjectType": 2, "title": "Show",
        "resource": {"seasons": [{"se": 1, "maxEp": 8}]},
    }},
}).encode("utf-8")


def _moviebox_play_body(streams):
    return json.dumps({"code": 0, "data": {
        "streams": streams, "freeNum": 999, "limited": False,
        "limitedCode": "", "dash": [], "hls": [], "hasResource": True,
        "vipLocked": True, "codecPriority": ["h264"], "playConfig": {},
        "shareUnlocked": False,
    }}).encode("utf-8")


def _moviebox_stream(res, locked, path):
    return {"codecName": "h264", "duration": 7458, "format": "MP4",
            "id": f"id-{res}", "resolutions": res,
            "signCookie": "", "signHeaderKey": "",
            "size": 1000 * res,
            "url": (f"https://cdn.example/{path}"
                    if not locked else ""),
            "vipLocked": locked}


MOVIEBOX_DOWNLOAD_BODY = json.dumps({"code": 0, "data": {
    "captions": [
        {"delay": 0, "id": "c1", "lan": "en", "lanName": "English",
         "size": 1234, "url": "https://cacdn.example/en.srt"},
        {"delay": 0, "id": "c2", "lan": "ar", "lanName": "Arabic",
         "size": 2345, "url": "https://cacdn.example/ar.srt"},
    ],
    "downloads": [
        {"codecName": "h264", "duration": 7458, "format": "MP4", "id": "d360",
         "resolution": 360, "size": 345080914,
         "url": "https://cdn.example/bt/360.mp4?sign=fake&t=1", "vipLocked": False},
        {"codecName": "h264", "duration": 7458, "format": "MP4", "id": "d480",
         "resolution": 480, "size": 538604346,
         "url": "https://cdn.example/bt/480.mp4?sign=fake&t=1", "vipLocked": False},
        {"codecName": "h264", "duration": 7458, "format": "MP4", "id": "d1080",
         "resolution": 1080, "size": 2205964602, "url": "",
         "vipLocked": True},
    ],
    "freeNum": 999, "hasResource": True, "limited": False,
    "limitedCode": "", "vipLocked": True,
}}).encode("utf-8")

MOVIEBOX_URL = ("https://themoviebox.xyz/movies/"
                "street-fighter-2DhSc6ZNzf1"
                "?id=1050173597374890184&type=/movie/detail&lang=en")
MOVIEBOX_REFERER = ("https://themoviebox.xyz/movies/"
                    "street-fighter-2DhSc6ZNzf1"
                    "?id=1050173597374890184&type=/movie/detail"
                    "&detailSe=&detailEp=&lang=en")


class TestUnwrapMovieboxSubjectPlay(unittest.TestCase):
    def _fetch(self, play_streams, download_body=MOVIEBOX_DOWNLOAD_BODY,
               detail_body=MOVIEBOX_DETAIL_BODY, probe_1080=206):
        script = {
            "wefeed-h5api-bff/detail": (200, detail_body, {}),
            "subject/play": (200, _moviebox_play_body(play_streams), {}),
            "subject/download": (200, download_body, {}),
            "bt/360.mp4": (206, b"\x00\x00\x00\x18ftyp",
                           {"content-type": "video/mp4",
                            "content-range": "bytes 0-511/345080914"}),
            "bt/480.mp4": (206, b"\x00\x00\x00\x18ftyp",
                           {"content-type": "video/mp4",
                            "content-range": "bytes 0-511/538604346"}),
            "cms/1080.mp4": (probe_1080, b"\x00\x00\x00\x18ftyp",
                             {"content-type": "video/mp4",
                              "content-range": "bytes 0-511/2205964602"}),
        }
        return scripted_fetch(script)

    def test_full_chain_picks_480_with_captions_downloads_trailer(self):
        streams = [_moviebox_stream(360, False, "bt/360.mp4?sign=fake&t=1"),
                   _moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1"),
                   _moviebox_stream(1080, True, "cms/1080.mp4?sign=fake&t=1")]
        verdict = hr.unwrap_moviebox(MOVIEBOX_URL, fetch=self._fetch(streams))
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "moviebox")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example/bt/480.mp4?sign=fake&t=1")
        self.assertEqual([s["label"] for s in verdict["sources"]],
                         ["360p", "480p"])
        self.assertEqual([(s["language"], s["url"]) for s in verdict["subtitles"]],
                         [("en", "https://cacdn.example/en.srt"),
                          ("ar", "https://cacdn.example/ar.srt")])
        self.assertEqual(verdict["subtitles"][0]["language_name"], "English")
        self.assertEqual([d["label"] for d in verdict["downloads"]],
                         ["480p", "360p"])
        self.assertEqual(verdict["downloads"][0]["size_bytes"], 538604346)
        self.assertEqual(verdict["trailer"]["url"],
                         "https://macdn.example/t.mp4")
        self.assertEqual(verdict["trailer"]["cover_url"],
                         "https://cover.example/s.jpg")
        fetch = self._fetch(streams)
        hr.unwrap_moviebox(MOVIEBOX_URL, fetch=fetch)
        play_calls = [c for c in fetch.calls if "subject/play" in c[0]]
        dl_calls = [c for c in fetch.calls if "subject/download" in c[0]]
        self.assertEqual(len(play_calls), 1)
        self.assertEqual(play_calls[0][1].get("Referer"), MOVIEBOX_REFERER)
        self.assertEqual(len(dl_calls), 1)
        self.assertEqual(dl_calls[0][1].get("Referer"), MOVIEBOX_REFERER)

    def test_play_1080_free_when_endpoint_says_so(self):
        streams = [_moviebox_stream(360, False, "bt/360.mp4?sign=fake&t=1"),
                   _moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1"),
                   _moviebox_stream(1080, False, "cms/1080.mp4?sign=fake&t=1")]
        verdict = hr.unwrap_moviebox(MOVIEBOX_URL, fetch=self._fetch(streams))
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example/cms/1080.mp4?sign=fake&t=1")

    def test_top_tier_refusal_falls_through_to_next_free_tier(self):
        streams = [_moviebox_stream(360, False, "bt/360.mp4?sign=fake&t=1"),
                   _moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1"),
                   _moviebox_stream(1080, False, "cms/1080.mp4?sign=fake&t=1")]
        verdict = hr.unwrap_moviebox(
            MOVIEBOX_URL, fetch=self._fetch(streams, probe_1080=403))
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example/bt/480.mp4?sign=fake&t=1")
        self.assertIn("1080p refused", json.dumps(verdict["notes"]))

    def test_all_tiers_refused_reports_top_tier_verdict(self):
        fetch = scripted_fetch({
            "wefeed-h5api-bff/detail": (200, MOVIEBOX_DETAIL_BODY, {}),
            "subject/play": (200, _moviebox_play_body(
                [_moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1")]), {}),
            "subject/download": (200, MOVIEBOX_DOWNLOAD_BODY, {}),
            "bt/480.mp4": (403, b"", {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_moviebox(MOVIEBOX_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["http_status"], 403)

    def test_tv_without_se_ep_defaults_to_s1e1(self):
        fetch = scripted_fetch({
            "wefeed-h5api-bff/detail": (200, MOVIEBOX_DETAIL_TV_BODY, {}),
            "subject/play": (200, _moviebox_play_body(
                [_moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1")]), {}),
            "subject/download": (200, MOVIEBOX_DOWNLOAD_BODY, {}),
            "bt/480.mp4": (206, b"\x00\x00\x00\x18ftyp",
                           {"content-type": "video/mp4",
                            "content-range": "bytes 0-511/538604346"}),
        })
        verdict = hr.unwrap_moviebox(
            "https://themoviebox.xyz/movies/show-abc?id=2040&type=/movie/detail",
            fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        play_calls = [c for c in fetch.calls if "subject/play" in c[0]]
        self.assertIn("se=1&ep=1", play_calls[0][0])

    def test_download_failure_costs_extras_only(self):
        fetch = scripted_fetch({
            "wefeed-h5api-bff/detail": (200, MOVIEBOX_DETAIL_BODY, {}),
            "subject/play": (200, _moviebox_play_body(
                [_moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1")]), {}),
            "subject/download": (500, b"", {"content-type": "text/html"}),
            "bt/480.mp4": (206, b"\x00\x00\x00\x18ftyp",
                           {"content-type": "video/mp4",
                            "content-range": "bytes 0-511/538604346"}),
        })
        verdict = hr.unwrap_moviebox(MOVIEBOX_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["subtitles"], [])
        self.assertEqual(verdict.get("downloads", []), [])
        self.assertIn("download API HTTP 500", json.dumps(verdict["notes"]))

    def test_verify_off_returns_unverified_without_probing(self):
        fetch = self._fetch([_moviebox_stream(480, False, "bt/480.mp4?sign=fake&t=1")])
        verdict = hr.unwrap_moviebox(MOVIEBOX_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"],
                         "https://cdn.example/bt/480.mp4?sign=fake&t=1")
        self.assertEqual(len(fetch.calls), 3)  # detail + play + download


# ---------------------------------------------------------------------------
# Castle (bulwik.com) — signed tlnob re-extraction
# ---------------------------------------------------------------------------

CASTLE_PAGE = "https://www.bulwik.com/movie/all-pass/10285268178004214"
CASTLE_PAGE_HTML = """<!DOCTYPE html><html><head>
<title>All Pass Full Movie Watch Online Free</title>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Movie","name":"All Pass","image":"https://img1.bhcxy.com/image/2daffdb21745b63ab6b4769d8052b350fa0d753c.jpg","description":"Three families in North Chennai share peaceful lives.","genre":["Drama"],"datePublished":"2026-10-09","duration":"PT123M","contentRating":"PG"}]}</script>
</head><body>
<video><source src="https://img01.tlnob.com/video/30a719e0b2063f6666445411191bb26c2be59d31/index_401.m3u8?auth_key=n2W309DOxzOumDaP%2FwlhF3eC9U%2FWdODY93ycfLmbH04%3D\\u0026expire=1893456000000"></video>
</body></html>"""
CASTLE_PLAYLIST = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:52\n"
CASTLE_SIGNED = ("https://img01.tlnob.com/video/30a719e0b2063f6666445411191bb26c2be59d31/"
                 "index_401.m3u8?auth_key=n2W309DOxzOumDaP%2FwlhF3eC9U%2FWdODY93ycfLmbH04%3D"
                 "&expire=1893456000000")
# Live 2026-11-10 (meesaya-murukku): the img1 form (index_365) serves
# ~30% of titles — same signing, different host.
CASTLE_PAGE_HTML_IMG1 = CASTLE_PAGE_HTML.replace(
    "https://img01.tlnob.com/video/30a719e0b2063f6666445411191bb26c2be59d31/"
    "index_401.m3u8",
    "https://img1.tlnob.com/video/c94c96ebab3cab74f0cd0ce20d732551/"
    "index_365.m3u8")
CASTLE_SIGNED_IMG1 = ("https://img1.tlnob.com/video/c94c96ebab3cab74f0cd0ce20d732551/"
                      "index_365.m3u8?auth_key=n2W309DOxzOumDaP%2FwlhF3eC9U%2FWdODY93ycfLmbH04%3D"
                      "&expire=1893456000000")


class TestUnwrapCastle(unittest.TestCase):
    def test_full_chain_active_and_unescaped(self):
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, CASTLE_PAGE_HTML, {}),
            "index_401.m3u8": (200, CASTLE_PLAYLIST,
                               {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "castle")
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["final_url"], CASTLE_SIGNED)
        self.assertIn("&expire=", verdict["final_url"])
        self.assertNotIn("\\u0026", verdict["final_url"])
        self.assertGreater(verdict["expires_in"], 0)

    def test_verify_off_returns_unverified_without_probing(self):
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, CASTLE_PAGE_HTML, {}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], CASTLE_SIGNED)
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_non_castle_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_castle("https://www.example.com/movie/x/1",
                                   fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_homepage_is_not_a_re_extract_target(self):
        self.assertFalse(hr.is_castle_page("https://www.bulwik.com/"))
        self.assertFalse(hr.is_castle_page("https://www.bulwik.com/movies"))
        self.assertTrue(hr.is_castle_page(CASTLE_PAGE))
        self.assertTrue(hr.is_castle_page(
            "https://www.bulwik.com/series/marshals-season-2/10290779789781498"))

    def test_page_without_a_signed_stream_is_unknown(self):
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, "<html>no player</html>", {}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no signed stream", json.dumps(verdict["notes"]))

    def test_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = scripted_fetch({
                "bulwik.com/movie/all-pass": (status, b"", {}),
            })
            verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertEqual(verdict["notes"], [f"Castle page HTTP {status}"])

    def test_expired_signature_probes_blocked(self):
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, CASTLE_PAGE_HTML, {}),
            "index_401.m3u8": (403, b"<html>403</html>",
                               {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("HTTP 403", json.dumps(verdict["notes"]))

    def test_img1_index_365_variant_resolves(self):
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, CASTLE_PAGE_HTML_IMG1, {}),
            "index_365.m3u8": (200, CASTLE_PLAYLIST,
                               {"content-type": "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], CASTLE_SIGNED_IMG1)
        self.assertIn("img1.tlnob.com", verdict["final_url"])
        self.assertGreater(verdict["expires_in"], 0)

    def test_truncated_url_without_expire_is_never_served(self):
        # A page that only carries the auth_key half (no &expire=) must not
        # yield a final_url: the CDN 403s it, and the unwrapper must say so
        # instead of handing out a URL that cannot play.
        html = CASTLE_PAGE_HTML.replace("\\u0026expire=1893456000000", "")
        fetch = scripted_fetch({
            "bulwik.com/movie/all-pass": (200, html, {}),
            "index_401.m3u8": (403, b"<html>403</html>",
                               {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_castle(CASTLE_PAGE, fetch=fetch)
        self.assertEqual(verdict["status"], "blocked")
        self.assertNotIn("expire=", verdict["final_url"])


LINKSHUB_URL = "https://linkshub.website/url.php?id=54595ed"
LINKSHUB_CONTINUE = "https://linkshub.website/continue.php?id=2324"
LINKSHUB_URL_HTML = (
    "<html><body>"
    '<a href="https://linkshub.website/continue.php?id=2324">Continue</a>'
    "</body></html>"
)
LINKSHUB_CONTINUE_HTML = (
    "<html><body>"
    '<a href="https://arapln.org/file/aaa">Arapln</a>'
    '<a href="https://frdl.io/f/bbb">Frdl</a>'
    '<a href="https://katfile.biz/ccc">Katfile</a>'
    '<a href="https://luluvdoo.com/e/ddd">Luluvdo</a>'
    '<a href="https://megaup.net/4lzF7r26HzM">Megaup</a>'
    '<a href="https://mixdrop.top/e/eee">MixDrop</a>'
    '<a href="https://send.now/fff">Send.now</a>'
    '<a href="https://vikingfile.com/f/ggg">VikingFile</a>'
    '<a href="https://vinovo.to/hhh">Vinovo</a>'
    '<a href="https://voe.sx/e/iii">Voe</a>'
    '<a href="https://linkshub.website/url.php?id=54595ed">back</a>'
    "</body></html>"
)


class TestUnwrapLinkshub(unittest.TestCase):
    def scripted(self, **over):
        script = {
            "linkshub.website/url.php": (200, LINKSHUB_URL_HTML, {}),
            "linkshub.website/continue.php": (200, LINKSHUB_CONTINUE_HTML, {}),
        }
        script.update(over)
        return scripted_fetch(script)

    def test_full_chain_returns_server_set(self):
        fetch = self.scripted()
        verdict = hr.unwrap_linkshub(LINKSHUB_URL, fetch=fetch)
        # Page-level set: unprobed, no single final_url — downstream
        # resolution follows each host's own unwrapper.
        self.assertEqual(verdict["status"], "unverified", verdict["notes"])
        self.assertEqual(verdict["service"], "linkshub")
        self.assertEqual(verdict["final_url"], "")
        hosts = [urllib.parse.urlsplit(s["url"]).hostname
                 for s in verdict["sources"]]
        for host in ("arapln.org", "frdl.io", "katfile.biz", "luluvdoo.com",
                     "megaup.net", "mixdrop.top", "send.now",
                     "vikingfile.com", "vinovo.to", "voe.sx"):
            self.assertIn(host, hosts, hosts)
        self.assertNotIn("linkshub.website", hosts)
        self.assertEqual(len(fetch.calls), 2)
        labels = [s["label"] for s in verdict["sources"]]
        self.assertIn("Megaup", labels)

    def test_continue_url_skips_first_fetch(self):
        fetch = self.scripted()
        verdict = hr.unwrap_linkshub(LINKSHUB_CONTINUE, fetch=fetch)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(len(verdict["sources"]), 10)
        self.assertEqual(len(fetch.calls), 1)
        self.assertFalse(any("url.php" in u for u, _h, _m in fetch.calls))

    def test_url_page_without_continue_is_unknown(self):
        fetch = self.scripted(**{
            "linkshub.website/url.php": (200, "<html><body>no link</body></html>", {})})
        verdict = hr.unwrap_linkshub(LINKSHUB_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no continue.php link", json.dumps(verdict["notes"]))

    def test_page_failure_shapes(self):
        for page_key, status, expected in (
                ("linkshub.website/url.php", 404, "dead"),
                ("linkshub.website/url.php", 403, "blocked"),
                ("linkshub.website/continue.php", 404, "dead"),
                ("linkshub.website/continue.php", 429, "blocked"),
                ("linkshub.website/continue.php", 500, "unknown")):
            fetch = self.scripted(**{page_key: (status, b"", {})})
            verdict = hr.unwrap_linkshub(LINKSHUB_URL, fetch=fetch)
            self.assertEqual(verdict["status"], expected, (page_key, status))

    def test_empty_server_list_is_unknown(self):
        fetch = self.scripted(**{
            "linkshub.website/continue.php": (200, "<html><body>empty</body></html>", {})})
        verdict = hr.unwrap_linkshub(LINKSHUB_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no server link", json.dumps(verdict["notes"]))

    def test_a_non_linkshub_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_linkshub("https://example.com/url.php?id=abc",
                                     fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a linkshub.website URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("linkshub"), hr.unwrap_linkshub)
        self.assertTrue(any(
            pred(LINKSHUB_URL) and fn is hr.unwrap_linkshub
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))
        self.assertTrue(hr.is_linkshub_url(LINKSHUB_CONTINUE))


# ---------------------------------------------------------------------------
# HubCloud
# ---------------------------------------------------------------------------

# A hubcloud drive page + gamerxyt page, reduced to what the resolver has
# to read but structurally faithful to the live pages (drive fetched from
# the Oracle VM 2026-11-13; gamerxyt page saved 2026-11-12 as
# /tmp/fslv2-gx-rx1co7nls9ct5zp.html). The R2 URLs carry the real account
# hashes and key shapes from that trace (readable filename for FSLv2, hex
# key for FSL) with a FAKE signature and credential — they are never
# fetched live here; scripted_fetch answers them. X-Amz-Date is minted at
# import time so expires_in stays positive while the test runs.
HC_DRIVE_ID = "rn_37lnqqexentk"
HC_DRIVE_URL = f"https://hubcloud.pw/drive/{HC_DRIVE_ID}"
HC_VIDEO_URL = f"https://hubcloud.pw/video/{HC_DRIVE_ID}"
HC_TOKEN = "A" * 60
HC_GAMERXYT_URL = ("https://gamerxyt.com/hubcloud.php?host=hubcloud"
                   f"&id={HC_DRIVE_ID}&token={HC_TOKEN}")


def _hc_r2_url(account, key, lifetime):
    now = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return (f"https://{account}.r2.cloudflarestorage.com/hub/{key}"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            "&X-Amz-Credential=FAKECRED%2F20261113%2Fauto%2Fs3%2Faws4_request"
            f"&X-Amz-Date={now}&X-Amz-Expires={lifetime}"
            "&X-Amz-SignedHeaders=host&X-Amz-Signature=" + "0" * 64)


HC_FSLV2_URL = _hc_r2_url("1c8e2ebb17c55ccc855414dc97ed1e80",
                          "Ramayana.2026.720p.mkv", 18000)
HC_FSL_URL = _hc_r2_url("b26be7ab2ca58cec9372503da5e7eb9a",
                        "79cc21f44d8f883216a4e509f53a3a7e", 28800)
HC_PIXEL_HREF = "https://pixeldrain.dev/u/negn6f"
HC_PIXEL_URL = "https://pixeldrain.dev/api/file/negn6f?download"
HC_10GBPS_URL = "https://pixel.hubcloud.pw/?id=deadbeef::cafef00d"
HC_ZIPDISK_URL = ("https://storage.googleapis.com/"
                  "photos-web-downloads-anonymous/20261122T154917.734Z/"
                  "4133399871716478688/50e02071-f7e0-4664-88e6-fa415ff087f5/1/"
                  "8db86a6b-996c-440f-a652-d9ffec7e2b8a")
HC_ZIP_HEAD = b"PK\x03\x04" + b"\x00" * 508
HC_ZIP_HEADERS = {"content-type": "application/x-zip",
                  "content-range": "bytes 0-511/10050698259"}
HC_ZIPDISK_PAGE = f"""<!DOCTYPE html><html><head><title>HubCloud</title></head><body>
<h2><div class="main" id="section2"><div class="card h6">
<div class="card-header text-white bg-primary mb-3"> Medusa.S01.1080p.WEB-DL.Hindi.5.1-English.5.1.ESub.x264-HDHub4US.com.zip </div>
<div class="card-body"><ul class="list-group">
<li class="list-group-item d-flex justify-content-between align-items-center">File Size<i id="size">9.36 GB</i></li>
<li class="list-group-item d-flex justify-content-between align-items-center">File Type<i>application/x-z</i></li>
</ul></div></div></div></h2>
<a href="{HC_ZIPDISK_URL}" rel="noreferrer nofollow noopener" target="_blank" class="btn btn-danger btn-lg h6">Download [ZipDisk Server]</a>
</body></html>"""
HC_BUZZ_HREF = "https://buzz.example.com/9f8e7d"
HC_BUZZ_URL = "https://buzzcdn.example.com/file.mkv?token=abc"
HC_WATCH_URL = "https://hbplay.pages.dev/?u=aHR0cHM6Ly9leGFtcGxlLmNvbS9maWxlLm1rdg=="

HC_DRIVE_PAGE = f"""<!DOCTYPE html><html><head><title>Maari.2015.1080p.WEB.DL.HIN.TAM.2.0.ESub.x264.moviesdrives.com.mkv - HubCloud</title></head><body>
<div class="vd" style="display:none">
<a id="download" href="{HC_GAMERXYT_URL}">Download</a>
</div>
</body></html>"""

HC_GAMERXYT_PAGE = f"""<!DOCTYPE html><html><head><title>HubCloud</title></head><body>
<h2><div class="main" id="section2"><div class="card h6">
<div class="card-header text-white bg-primary mb-3"> Maari.2015.1080p.WEB.DL.HIN.TAM.2.0.ESub.x264.moviesdrives.com.mkv </div>
<div class="card-body"><ul class="list-group">
<li class="list-group-item d-flex justify-content-between align-items-center">File Size<i id="size">1.59 GB</i></li>
<li class="list-group-item d-flex justify-content-between align-items-center">File Type<i>video/x-matroska</i></li>
</ul></div></div></div></h2>
<a href="{HC_FSLV2_URL}" id="s3" rel="noreferrer nofollow noopener" target="_blank" class="btn btn-success btn-lg h6">Download [FSLv2 Server]</a>
<a href="{HC_PIXEL_HREF}" id="pxl-1" rel="noreferrer nofollow noopener" target="_blank" class="btn btn-success btn-lg h6">Download [PixelServer : 2]</a>
<a href="{HC_FSL_URL}" id="fsl" rel="noreferrer nofollow noopener" target="_blank" class="btn btn-success btn-lg h6">Download [FSL Server]</a>
<a href="{HC_10GBPS_URL}" rel="noreferrer nofollow noopener" target="_blank" class="btn btn-danger btn-lg h6">Download [Server : 10Gbps]</a>
<a href="{HC_WATCH_URL}" target="_blank" rel="noopener noreferrer nofollow" class="btn btn-primary btn-lg h6" id="tgbtn">Watch Online</a>
<script>
var size = document.getElementById("size").innerHTML
if(size == 'NAN '){{swal({{
    title: "Token Expired!",
    text: "Token Link has been expired Please Click on Ok Button To Generate New Link!",
    type: "success"
}}).then(function() {{
    window.location = document.location.href = sharelink;
}})}}
</script>
</body></html>"""

HC_MKV_HEAD = GD_MKV_HEAD
HC_R2_HEADERS = {"content-type": "application/octet-stream",
                 "content-range": "bytes 0-511/1705388883"}
HC_NOT_ENTITLED = (b'<?xml version="1.0" encoding="UTF-8"?><Error>'
                   b'<Code>NotEntitled</Code><Message>Please enable R2 through '
                   b'the Cloudflare Dashboard.</Message></Error>')


def _hc_fetch(fslv2_probe, fsl_probe, pixel_probe=None, gbps_probe=None,
              gx_page=HC_GAMERXYT_PAGE):
    script = {
        "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
        "gamerxyt.com/hubcloud.php": (200, gx_page, {}),
        "1c8e2ebb17c55ccc855414dc97ed1e80": fslv2_probe,
        "b26be7ab2ca58cec9372503da5e7eb9a": fsl_probe,
    }
    if pixel_probe is not None:
        script["pixeldrain.dev/api/file/negn6f"] = pixel_probe
    if gbps_probe is not None:
        script["pixel.hubcloud.pw"] = gbps_probe
    return scripted_fetch(script)


class TestUnwrapHubcloud(unittest.TestCase):
    def test_recognition(self):
        self.assertTrue(hr.is_hubcloud_drive(HC_DRIVE_URL))
        self.assertTrue(hr.is_hubcloud_drive(
            "https://hubcloud.ist/drive/abc123_-XYZ"))
        self.assertEqual(hr.hubcloud_drive_id(HC_DRIVE_URL), HC_DRIVE_ID)
        self.assertFalse(hr.is_hubcloud_drive("https://hubcloud.pw/"))
        self.assertFalse(hr.is_hubcloud_drive("https://hubcloud.pw/drive/"))
        self.assertFalse(hr.is_hubcloud_drive("https://example.com/drive/abc"))
        self.assertFalse(hr.is_hubcloud_drive(HC_GAMERXYT_URL))
        self.assertTrue(hr.is_hubcloud_drive(HC_VIDEO_URL))
        self.assertEqual(hr.hubcloud_drive_id(HC_VIDEO_URL), HC_DRIVE_ID)
        self.assertTrue(hr._is_hubcloud_page(HC_VIDEO_URL))
        self.assertFalse(hr.is_hubcloud_drive("https://hubcloud.pw/video/"))
        self.assertFalse(hr.is_hubcloud_drive("https://example.com/video/abc"))
        self.assertTrue(hr.is_hubcloud_bridge(HC_GAMERXYT_URL))
        self.assertFalse(hr.is_hubcloud_bridge("https://gamerxyt.com/"))
        self.assertFalse(hr.is_hubcloud_bridge(
            "https://gamerxyt.com/hubcloud.php?host=hubcloud"))
        self.assertFalse(hr.is_hubcloud_bridge(HC_DRIVE_URL))

    def test_video_page_unwraps_like_drive_page(self):
        # A /video/<id> URL is the release's own HubCloud page: the unwrap
        # fetches it and follows its gamerxyt download link exactly as it
        # does a /drive/<id> page. The first call proves the /video/ page
        # itself was fetched, not a rewritten drive URL.
        fetch = scripted_fetch({
            "hubcloud.pw/video/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, HC_GAMERXYT_PAGE, {}),
            "1c8e2ebb17c55ccc855414dc97ed1e80":
                (206, HC_MKV_HEAD, HC_R2_HEADERS),
            "b26be7ab2ca58cec9372503da5e7eb9a":
                (206, HC_MKV_HEAD, HC_R2_HEADERS),
        })
        verdict = hr.unwrap_hubcloud(HC_VIDEO_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)
        self.assertEqual(fetch.calls[0][0], HC_VIDEO_URL)

    def test_video_page_without_download_link_is_unknown(self):
        # Guard: a /video/ page with no gamerxyt download link answers
        # "unknown" after exactly one fetch — the same as a drive page
        # with no link, and the same as before this change.
        fetch = scripted_fetch({
            "hubcloud.pw/video/rn_37lnqqexentk":
                (200, "<html><body>no download link here</body></html>", {}),
        })
        verdict = hr.unwrap_hubcloud(HC_VIDEO_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["notes"],
                         ["hubcloud drive page carries no download link"])
        self.assertEqual(len(fetch.calls), 1)

    def test_r2_presigned_expiry(self):
        _at, fslv2_in = hr.r2_presigned_expiry(HC_FSLV2_URL)
        self.assertGreater(fslv2_in, 17000)
        self.assertLessEqual(fslv2_in, 18000)
        _at, fsl_in = hr.r2_presigned_expiry(HC_FSL_URL)
        self.assertGreater(fsl_in, 27000)
        self.assertLessEqual(fsl_in, 28800)
        self.assertEqual(hr.r2_presigned_expiry(
            "https://x.r2.cloudflarestorage.com/hub/f?X-Amz-Expires=18000"),
            (None, None))
        self.assertEqual(hr.r2_presigned_expiry(
            "https://x.r2.cloudflarestorage.com/hub/f?X-Amz-Date=20261113T080000Z"),
            (None, None))
        self.assertEqual(hr.r2_presigned_expiry(
            "https://x.r2.cloudflarestorage.com/hub/f?X-Amz-Date=not-a-date"
            "&X-Amz-Expires=18000"), (None, None))
        self.assertEqual(hr.r2_presigned_expiry("https://example.com/f.mp4"),
                         (None, None))

    def test_full_chain_active_via_fslv2(self):
        fetch = _hc_fetch(
            (206, HC_MKV_HEAD, HC_R2_HEADERS),
            (206, HC_MKV_HEAD, HC_R2_HEADERS))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "hubcloud")
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)
        self.assertEqual([s["label"] for s in verdict["sources"]],
                         ["FSLv2", "FSL", "PixelServer"])
        self.assertEqual(verdict["quality"], "1080p")
        self.assertGreater(verdict["expires_in"], 17000)
        self.assertLessEqual(verdict["expires_in"], 18000)
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["size_bytes"], 1705388883)
        self.assertIn("Watch Online", json.dumps(verdict["notes"]))
        # Exactly three requests: drive, gamerxyt, one probe. The fixture
        # gamerxyt page carries the static "Token Expired!" swal script on
        # every page, live or dead — it must never trigger a retry.
        self.assertEqual(len(fetch.calls), 3)
        gx_call = [c for c in fetch.calls if "gamerxyt.com" in c[0]][0]
        self.assertEqual(gx_call[1].get("Referer"), HC_DRIVE_URL)
        self.assertEqual(gx_call[1].get("Cookie"), "xla=s4t")

    def test_fslv2_blocked_falls_back_to_fsl(self):
        fetch = _hc_fetch(
            (403, HC_NOT_ENTITLED, {"content-type": "application/xml"}),
            (206, HC_MKV_HEAD, HC_R2_HEADERS))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSL_URL)
        self.assertGreater(verdict["expires_in"], 27000)
        self.assertLessEqual(verdict["expires_in"], 28800)
        self.assertIn("FSLv2", json.dumps(verdict["notes"]))
        self.assertIn("HTTP 403", json.dumps(verdict["notes"]))

    def test_both_r2_blocked_falls_back_to_pixel(self):
        fetch = _hc_fetch(
            (403, HC_NOT_ENTITLED, {"content-type": "application/xml"}),
            (403, HC_NOT_ENTITLED, {"content-type": "application/xml"}),
            pixel_probe=(206, HC_MKV_HEAD, HC_R2_HEADERS))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_PIXEL_URL)
        probed = [c[0] for c in fetch.calls]
        self.assertTrue(any("pixeldrain.dev/api/file/negn6f?download" in u
                            for u in probed))

    def test_verify_off_returns_first_candidate_unverified(self):
        fetch = _hc_fetch(
            (206, HC_MKV_HEAD, HC_R2_HEADERS),
            (206, HC_MKV_HEAD, HC_R2_HEADERS))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)
        self.assertEqual(len(fetch.calls), 2)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_non_hubcloud_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_hubcloud("https://www.example.com/drive/abc",
                                     fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_drive_page_failure_shapes(self):
        for status, expected in ((404, "dead"), (410, "dead"), (403, "blocked"),
                                 (429, "blocked"), (500, "unknown")):
            fetch = scripted_fetch({
                "hubcloud.pw/drive/rn_37lnqqexentk": (status, b"", {}),
            })
            verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertEqual(verdict["notes"],
                             [f"hubcloud drive page HTTP {status}"])

    def test_drive_page_without_download_link_is_unknown(self):
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk":
                (200, "<html><body>no download here</body></html>", {}),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no download link", json.dumps(verdict["notes"]))

    def test_gamerxyt_page_without_buttons_retries_once_then_unknown(self):
        empty_page = ("<html><body><div class=\"card-header\">x 720p</div>"
                      "no buttons</body></html>")
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, empty_page, {}),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no server buttons", json.dumps(verdict["notes"]))
        drive_calls = [c for c in fetch.calls if "hubcloud.pw/drive" in c[0]]
        gx_calls = [c for c in fetch.calls if "gamerxyt.com" in c[0]]
        self.assertEqual(len(drive_calls), 2)
        self.assertEqual(len(gx_calls), 2)

    def test_dead_token_first_page_then_fresh_token_succeeds(self):
        empty_page = "<html><body>no buttons</body></html>"
        calls = {"gx": 0}

        def fetch(url, headers=None, timeout=None, method="GET",
                  follow=True, data=None):
            if "hubcloud.pw/drive" in url:
                return 200, HC_DRIVE_PAGE, {"content-type": "text/html"}, url
            if "gamerxyt.com" in url:
                calls["gx"] += 1
                page = empty_page if calls["gx"] == 1 else HC_GAMERXYT_PAGE
                return 200, page, {"content-type": "text/html"}, url
            if "1c8e2ebb17c55ccc855414dc97ed1e80" in url:
                return 206, HC_MKV_HEAD, dict(HC_R2_HEADERS), url
            return 404, b"", {"content-type": "text/html"}, url

        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)
        self.assertEqual(calls["gx"], 2)

    def test_all_candidates_dead_is_dead(self):
        fetch = _hc_fetch(
            (404, b"", {"content-type": "text/html"}),
            (404, b"", {"content-type": "text/html"}),
            pixel_probe=(404, b"", {"content-type": "text/html"}),
            gbps_probe=(404, b"", {"content-type": "text/html"}))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_all_candidates_blocked_is_unknown_not_dead(self):
        fetch = _hc_fetch(
            (403, HC_NOT_ENTITLED, {"content-type": "application/xml"}),
            (403, HC_NOT_ENTITLED, {"content-type": "application/xml"}),
            pixel_probe=(403, b"", {"content-type": "text/html"}),
            gbps_probe=(200, b"<html>download page</html>",
                        {"content-type": "text/html"}))
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)

    def test_10gbps_only_page_is_not_served(self):
        # Dropped 2026-11-24: the 10Gbps button dispatches to no kind,
        # so a page carrying ONLY it publishes no server buttons at all
        # — status "unknown", no candidate, no final URL — instead of
        # the old shape (10Gbps as the lone candidate, never served).
        gx_page = ("<html><body><div class=\"card-header\">x 720p</div>"
                   f"<a href=\"{HC_10GBPS_URL}\" class=\"btn btn-danger\">"
                   "Download [Server : 10Gbps]</a></body></html>")
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, gx_page, {}),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["sources"], [])
        self.assertEqual(verdict["final_url"], "")

    def test_zipdisk_dispatch(self):
        self.assertEqual(
            hr._hubcloud_dispatch({}, "Download [ZipDisk Server]"), "zipdisk")
        self.assertEqual(hr._hubcloud_dispatch(
            {"href": HC_ZIPDISK_URL}, "Download"), "zipdisk")
        self.assertEqual(
            hr._hubcloud_dispatch({}, "Download [FSL Server]"), "fsl")

    def test_zipdisk_only_page_is_served_as_download(self):
        # Live 2026-11-23 (Oracle VM): the Medusa S01 zip's gamerxyt page
        # carries ONLY the ZipDisk button. Before this fix the resolver
        # ignored it ("no server buttons") and fell back to the drive URL.
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, HC_ZIPDISK_PAGE, {}),
            "storage.googleapis.com": (206, HC_ZIP_HEAD, HC_ZIP_HEADERS),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_ZIPDISK_URL)
        self.assertEqual([s["label"] for s in verdict["sources"]],
                         ["ZipDisk"])
        self.assertEqual(verdict["http_status"], 206)
        self.assertEqual(verdict["content_type"], "application/x-zip")
        self.assertEqual(verdict["size_bytes"], 10050698259)
        self.assertEqual(verdict["quality"], "1080p")
        self.assertTrue(verdict["is_temporary"])
        self.assertIn("zip archive", json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 3)

    def test_fsl_beats_zipdisk_when_both_present(self):
        gx_page = HC_ZIPDISK_PAGE.replace(
            "</body>",
            f'<a href="{HC_FSL_URL}" id="fsl" class="btn btn-success">'
            "Download [FSL Server]</a></body>")
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, gx_page, {}),
            "b26be7ab2ca58cec9372503da5e7eb9a":
                (206, HC_MKV_HEAD, HC_R2_HEADERS),
            "storage.googleapis.com": (206, HC_ZIP_HEAD, HC_ZIP_HEADERS),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSL_URL)

    def test_buzz_hx_redirect_is_followed(self):
        gx_page = ("<html><body><div class=\"card-header\">x 720p</div>"
                   f"<a href=\"{HC_BUZZ_HREF}\" class=\"btn btn-success\">"
                   "BuzzServer</a></body></html>")
        seen = []

        def fetch(url, headers=None, timeout=None, method="GET",
                  follow=True, data=None):
            seen.append((url, dict(headers or {}), method, follow))
            if "hubcloud.pw/drive" in url:
                return 200, HC_DRIVE_PAGE, {"content-type": "text/html"}, url
            if "gamerxyt.com" in url:
                return 200, gx_page, {"content-type": "text/html"}, url
            if "buzz.example.com/9f8e7d/download" in url:
                return 200, b"", {"content-type": "text/html",
                                  "hx-redirect": HC_BUZZ_URL}, url
            if "buzzcdn.example.com" in url:
                return 206, HC_MKV_HEAD, dict(HC_R2_HEADERS), url
            return 404, b"", {"content-type": "text/html"}, url

        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_BUZZ_URL)
        hop = [s for s in seen if "buzz.example.com/9f8e7d/download" in s[0]]
        self.assertEqual(len(hop), 1)
        self.assertFalse(hop[0][3])

    def test_buzz_without_hx_redirect_is_skipped(self):
        gx_page = ("<html><body><div class=\"card-header\">x 720p</div>"
                   f"<a href=\"{HC_BUZZ_HREF}\" class=\"btn btn-success\">"
                   "BuzzServer</a></body></html>")
        fetch = scripted_fetch({
            "hubcloud.pw/drive/rn_37lnqqexentk": (200, HC_DRIVE_PAGE, {}),
            "gamerxyt.com/hubcloud.php": (200, gx_page, {}),
            "buzz.example.com/9f8e7d/download": (200, b"", {}),
        })
        verdict = hr.unwrap_hubcloud(HC_DRIVE_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("BuzzServer", json.dumps(verdict["notes"]))

    def test_bridge_url_starts_at_gamerxyt(self):
        fetch = _hc_fetch(
            (206, HC_MKV_HEAD, HC_R2_HEADERS),
            (206, HC_MKV_HEAD, HC_R2_HEADERS))
        verdict = hr.unwrap_hubcloud(HC_GAMERXYT_URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], HC_FSLV2_URL)
        self.assertEqual([c for c in fetch.calls if "hubcloud.pw/drive" in c[0]],
                         [])
        gx_call = [c for c in fetch.calls if "gamerxyt.com" in c[0]][0]
        self.assertEqual(gx_call[1].get("Referer"),
                         f"https://hubcloud.ist/drive/{HC_DRIVE_ID}")

    def test_pixel_url_rule(self):
        self.assertEqual(
            hr._hubcloud_pixel_url("https://pixeldrain.dev/u/negn6f"),
            "https://pixeldrain.dev/api/file/negn6f?download")
        self.assertEqual(
            hr._hubcloud_pixel_url(
                "https://pixel.example.com/api/file/abc?download"),
            "https://pixel.example.com/api/file/abc?download")

    def test_dispatch_prefers_id_over_text(self):
        self.assertEqual(hr._hubcloud_dispatch({"id": "s3"}, "Something else"),
                         "fslv2")
        self.assertEqual(hr._hubcloud_dispatch({"id": "pxl-1"}, "Download"),
                         "pixel")
        self.assertEqual(hr._hubcloud_dispatch({}, "Download [FSL Server]"),
                         "fsl")
        self.assertEqual(hr._hubcloud_dispatch({}, "Download [FSLv2 Server]"),
                         "fslv2")
        self.assertEqual(hr._hubcloud_dispatch({}, "Watch Online"), "")
class TestMegaVerify(unittest.TestCase):
    """Client-side decrypt (mega): the server only verifies liveness.

    The g API answers a live node with the ciphertext URL, the encrypted
    attributes and the size. The server keeps NONE of the URL — the app
    mints it itself — and passes `at` + `s` through opaquely. Every
    request here goes through an injected fetch: no live socket.
    """

    def _fetch(self, answer, status=200):
        seen = {}

        def fetch(url, **kwargs):
            seen["url"] = url
            seen["kwargs"] = kwargs
            body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            return (status, body, {}, url)

        return fetch, seen

    def test_parse_file_url_splits_node_and_key(self):
        parsed = hr.mega_parse_url(
            "https://mega.nz/file/78QnEaBK#abcDEF123_-xyz")
        self.assertEqual(parsed, {"node_id": "78QnEaBK",
                                  "key": "abcDEF123_-xyz"})

    def test_parse_rejects_folder_and_bare_domain(self):
        self.assertIsNone(hr.mega_parse_url("https://mega.nz/folder/abc#key"))
        self.assertIsNone(hr.mega_parse_url("https://mega.nz/"))
        self.assertIsNone(hr.mega_parse_url("https://example.test/file/abc#key"))
        self.assertIsNone(hr.mega_parse_url(""))
        self.assertIsNone(hr.mega_parse_url(None))

    def test_verify_live_returns_size_and_attrs_but_never_the_url(self):
        fetch, seen = self._fetch(
            {"g": "https://gfs206n481.userstorage.mega.co.nz/dl/TOKEN",
             "at": "ENCRYPTED-ATTRS", "s": 944948612})
        result = hr.verify_mega_live("78QnEaBK", fetch=fetch)
        self.assertEqual(result, {"ok": True, "size": 944948612,
                                  "attrs": "ENCRYPTED-ATTRS"})
        self.assertEqual(seen["url"], "https://g.api.mega.co.nz/cs")
        self.assertEqual(seen["kwargs"].get("method"), "POST")
        self.assertIn(b"78QnEaBK", seen["kwargs"]["data"])
        # The ciphertext URL never leaves this function in any shape.
        self.assertNotIn("gfs", json.dumps(result))

    def test_verify_dead_on_api_errors(self):
        for answer in (-9, -11, -16):
            result = hr.verify_mega_live("x", fetch=self._fetch(answer)[0])
            self.assertEqual(result, {"ok": False, "reason": "dead"}, answer)
        result = hr.verify_mega_live("x", fetch=self._fetch({}, status=404)[0])
        self.assertEqual(result, {"ok": False, "reason": "dead"})
        result = hr.verify_mega_live("x", fetch=self._fetch({"s": 1})[0])
        self.assertEqual(result, {"ok": False, "reason": "dead"},
                         "no g URL in the answer is not a live file")
        result = hr.verify_mega_live("x", fetch=self._fetch(b"not json")[0])
        self.assertEqual(result, {"ok": False, "reason": "dead"})

    def test_verify_quota_on_minus_18_and_509(self):
        result = hr.verify_mega_live("x", fetch=self._fetch(-18)[0])
        self.assertEqual(result, {"ok": False, "reason": "quota"})
        result = hr.verify_mega_live("x", fetch=self._fetch({}, status=509)[0])
        self.assertEqual(result, {"ok": False, "reason": "quota"})

    def test_verify_network_on_transport_failure(self):
        def failing(url, **kwargs):
            return (0, "dns fail", {}, url)
        self.assertEqual(hr.verify_mega_live("x", fetch=failing),
                         {"ok": False, "reason": "network"})

        def raising(url, **kwargs):
            raise ConnectionError("reset")
        self.assertEqual(hr.verify_mega_live("x", fetch=raising),
                         {"ok": False, "reason": "network"})



# ---------------------------------------------------------------------------
# argon — _juicycodes decoder (re-verify 2026-12-09, Lanes B + C)
# ---------------------------------------------------------------------------

#: The live Wistoria S01E01 payload exactly as served on the argon embed
#: page 2026-12-09 (7,811 chars; salt tail "hgj" -> 436). It decodes to
#: the 1,464-char player script whose config carries the groovy.monster
#: master URL below. The second live payload (S01E11, 8,267 chars, salt
#: 115) was verified against the shipped decoder during development and
#: is recorded in the session log, not duplicated here.
ARGON_PAYLOAD_SAMPLE = (
    "PSQkKiokKyskJCRgKyohXl8kKyRfJCpfKiQqIV8kK14hJColPSQrPSoqIV4tKj1fJSohXi0kJD0qKl9gISQkJCUkKiUrJCshPSQk"
    "LSUkKmAhKl9gXyo9KioqX2AhKl4kLSpeKl4qXio9Kl8rKipfYF4qXmAlKl9gXyQqJSskKiQqJCsrLSQrPSskK18rKl9gXyo9Ki0q"
    "X2AhJCpgXiQkLV8kJC1eJCpeXiQkJV8qPSolJC1eKypeKy0kLV5eKl4rLSQrKyEkJGBfJCs9JCQqXyokKiElKl4tLSQkYC0kKysl"
    "JCReXiQqXz0kJGAhJCQlKyQqYCskK18lJCoqKiQqKiQqXi0hJCQlKiQqXl8kKyslJCskKiQrXyokLV5fKl4rJCQrISskK18hJCte"
    "JSQrKyskJCstJCoqXyQkLSEkKyVfJCQtISQqYD0kJCskJCokISQrKi0qXi1eJCpeJCQqIT0kKz0qKl9gXipeYCUqX2ArJCpeKiQq"
    "JSokKl5fJGA9LSQrJF8kKl8rJCohLSpfYCUqPSotJC1fISpfYCUkK189JCohXiQrKyskKyorJCoqXyQrXyUkKyFfKl9gJCpeYF4q"
    "X2AtJCshISQqJSskJCUtJCsrXyQrKl8kKipeJCtfKyQrIT0qX2BeJC09XypeYC0qX2A9JCsrXyQkJV4kKl4hJCtfLSQrJCQkJC1f"
    "JCRgJCQrKz0kJC0kJColLSQqXyQqX2AkKj0qPSpfYCUqXiQ9Kj1gISo9KiEqPSshKl9gKipeYD0qX2AqJCsrPSQkKz0kJC1fJCpf"
    "KyQkJSskJC0lJCsrISQkYCQkJC0hKl9gXyo9KiUkJC0hJCRgISQkKyokK18hKl5gLSpfYCQkJC09JColKiQkLS0kKipfJCtfXipf"
    "YD0qPSolKl9gJSQtKyokKiUrJCQlLSQkLSokKl9eJCRgISQqJSQkKyslKiFeLSohXl4kLSskJCsrLSQqIV8kKyEkKiFeISQrK14k"
    "KiEhJCshJCohXl4kJT09JCQkLSQqXy0kJGAtJCshXyohXl4kJT0kKl4qKipeJF8kYCQkKl4qLSpeJCEqIV5fJC1fXyQlXj0kKysq"
    "JCRgJCQrXyEkLWBfJCpfXyQqX18kKiEkJCQlKiRgPV4kKiElJCshKyQqJSskKyteJC09XipfYCoqXmAlKl9gKyQrISEkKiUkJCQl"
    "KyQqXiQkKiolJCsrISQkXyEkJC1fJColKyQkLSUkKiotJCtfXypfYF4qPSpfJCQtKyQkYCskJCskJCtfJSpeYCsqX2AqJCQtPSQk"
    "YCskKysrJCskKyQqKz0kJCUlKl9gISo9Kl8kLV8rJCQ9KypfYCUkKisrJColJCQqIS0kKyErKl9gPSo9KiEqX2AtJCQtJCQqYF4k"
    "JCs9JCokPSQrKl8kKiEkJCsrKyQqJV8kKioqJCQlXipfYCoqXmAlKl9gISQrXiQkKiUkJCoqPSQrXyUqX2AhKj0qKypfYF4kKmA9"
    "JCQtKiQkLT0kKl4lJCQlISo9KiQkLV5fKl4rJCQtXiUqXitfJCQkPSQrXiEkKyorJCRgPSQrJCskKl4hJCs9PSQrJD0kKz0kJCsk"
    "JCQkJCUkKi0qJCRgKiQqPS0kKmAlKl4tJCQrPSskJGBfJCpfLSQqXyskJColJCRfXipeLSQkKiQkJCpfLSQqIT0kJCVeJCQtLSQr"
    "XyskJGAqJC1eLSpeKyQkKiUtJCokJCQrKyEkKz1fJCtfXyQkJT0kLV4lKl4rLSRgJT0kJWAtJCVeISQqLT0kJSsrJCQkLSRgXi0k"
    "KiQ9JC0hXyQkXiskYF49Kl4kKiQlLSEkJWAlJC0hPSpeKj0kJSs9JCQkLSQkIS0qXl4rJCUrXyQlXyskYF4hKl4kLSQlK14kJF5e"
    "JCUtKypePV4kLSFeJCVfKyQlKiUqXiQ9JCUtISQlYD0kLSE9Kl5fKyRgJT0kLWA9JGAlXiQkX14kYCU9JGBfKiQlJD0kJCpfJC0h"
    "PSQlYD0kJS0hKl5eJSRgJSskKiReJCUtLSpeX18kJS09JCReKyRgKiEkKi1eJC0hISQkXi0kLSFfKl4kLSQlKyQkJWAtJGBeXiQq"
    "JF8kYCUlJCReXyRgXi0qXj0hJGAlXyQlXy0kKl49JCotKiQtISEkJWBeJC0tKiQqJCUkJS1fJCRePSQlXiQkKipeJGAlKyQtYCok"
    "YCoqKl4hLSRgJSUkJSEqKl49XyQlX18kYCUtKl4qJSQrJCEkYCQrJC0hJSQkXyEkYCUhJC0rXyRgXl8kLWBfKj0rISQrXiQkYF4q"
    "JGBfLSRgPSoqXiQhJGAqJSQlYC0qXiQhJGAlXiRgXiEkJWAhJCUrPSRgLSQkJWBeJCVeXiQtKyEkJSQ9JC0kXyQrK14kKj0lJC1g"
    "LSQtJC0kYD1eJCRfPSQqKiUkYD0kJCU9LSQlJF4kJCQhJCo9KiQkISskYCUlJCUhXiRgX18kJSUrJCUtISpeXl8kYC0lJC1gKyQq"
    "KyEqXiErJCpfLSQkISskYCQqJCoqPSRgLV8kJWArJC0hXiQrPSokJWArJGA9KiRgJCUkKiteJCo9JSQkXiUkJCtfJCUhXyQlKyEk"
    "LSUlJGAlJSQtJCUkLSEqKl5fLSQkXyEqXiQqJGBeXipeKi0kKz0qJCQrJSRgXyQkJV49JCQhXypeJF4kYCQlJCRfKyQlPSQqXiok"
    "JCpfJSRgXiUkK14kKl4kXiRgIV4kJF8rKj0rKiQqLSQkYF4lKl4qJSpePSUkJCshJGAkJSQtJV8kKl4tJCoqXyRgJCUkJT09JCpe"
    "XypeISokYF4kJCU9XiRgPV8kYF5fJCpeKiRgXiUkKi0rJC1eXypeKyEkYC0qJCVgLSRgJSokJCRfJGAlXyRgXyQkKl4lKl49XyQt"
    "IT0kJCQtJCQhISpeIS0kYCUhJCVfKyQqPSEkJF5fJGAlISQlX14kJC09JCokJSRgJSskJF5fJC0hXyQqKz0kJSstJGBfKiQqXj0k"
    "Ki0hJGAtKyQlYCokJS09JCokLSQlK14kLWArJC0hKipeJCEkYCUkJCVfLSQlLT0kKiorJCUtKyQqJCEkKl5fJCoqXyRgLSskJWAh"
    "JCUrKyQkXi0kLSEhJCokJSQtLSUqXiElJGAlISQkJCskJSQ9JCQqISRgJT0kKiQqJCUqISQqLSQkYCUlJCQkKyQlPSQkJCo9JCUr"
    "XiRgX18kJCErJCotLSRgLSokYF8lJCQtXipeXyUkJS1eJCokPSQtKy0kJCslJCUrXyQlYCEkJS0tKl49KiQlLSEkKiQtJCVeJCpe"
    "X14kYCU9JCUhXypeXisqXiE9JGAkJSQqJD0kJT0tJCteXiRgXiQkKyteJGAkXyQqYCQkYCUhJC1gLSQtISEqXl8hJGA9PSQkXyQk"
    "YCUrKl5fKyQtISskJCEkJGAkXyQlXz0kLSEkJCU9ISRgJSUkYC0lJGAtISQlXyskJCslKl5fJSQtJCQkKystJCQrKiQkJF8kKl89"
    "JCRfPSQlJCskK19fJGBeXyQlYF8kLSs9JCVfKyQtISokJV4lKl49JSQrISokYCErJGBeKyRgPV4kLSsqJCpfKyQkIV8qXiQ9JC0q"
    "JSRgXyUkYF9fJGA9ISQlXl8kYCQlJCsrXiQlPSUkJT1eJGBeISpeXz0kJSteKl5eXiRgPSskJCFeJCUrJCQlYC0kJSUhJCokJSQk"
    "K18kJCFeJCUrXyQtYCokYD0lJCohJCRgJD0kJV4qJCRfPSQtKyUkYCFfJC1gKiQlKyEkJCoqJGA9JCQlJSUkJSokKl4hXiQlLSEk"
    "JSUqJCUrXyQlPSokJS0hJCQhLSo9KyUkKiElJCo9JCQlXy0kYD1eJCskKyQqISUkJV4hJGAkJSQlJCUkJGBeJC1gKiQkISQkKio9"
    "JCpfLSQqJCUkJSQhJCQrISQqXyQkJF9fJCVePSQtXiQqXis9JCQlKiQqXiskJGA9JColXiQkLSUkK19eKl4tXyQkKiEkJC1fJCQt"
    "ISpfYC0kISU9JC09KipeYC0qX2ArJCQlXyQqXyskJCslJCRgISQrJCQkK18kJCQlKipfYCsqPSpfJCQ9KipfYC0kKl8kJCRgJSQr"
    "ISUkK18rJCRgXypfYF4qPSokKl9gPSQrKyEkJCVfJCskJCpfYCUqXmAhKl9gXiQqKl4kKyslJCsqKyQrXy0kKiotJCQlKipfYC0q"
    "PSotJCQ9KypfYCsqXiQtKl4qLSo9LV8qXiorKl9gKyo9KisqX2ArKl4kJSpeKiUqPS0rKl4qXiQlIT0qIV5fJGAhKyRgXl8kYCo9"
    "Kl9gLSpeYCoqX2BfKj0lISpeISUqXioqKl9gJSo9KisqX2AtKj0lLSpeISEqXiohJCUhKiohXi0kYF5fJGAqXipfYCoqXmA9Kl9g"
    "KipeXyEqPWAhKl4qXipfYCoqPSorKl9gXypeXysqPWArKl4qKyQlIV8qIV5fJCU9JSRgKl8qX2AtJCElXipeYC0qX2AqJCQtXiQk"
    "Xz0kKl49JCtfKypfYC0qPSotKl9gLSQrK18kKl4hJCpeKyQqKj0kKiUrJCskKiQrKz0kJC0kJColLSQqXyskKiEhJC1eISpeKz0k"
    "JCEhKl4lXyQqJF8kKl5eJCtfLSQrPSskLSUkJCVeJCQlLV8qX2BeKl5gXipfYCQkK14rJColISQqKj0kK19fKl9gKio9Kj0qX2A9"
    "JCpgJCQkLSEkJC0hJCpeLSQkJSUqPSo9JC1eKypeKyQkLV4lKl4rLSQkJF4kK15eJCsqKyQkYF4kKyQlJCpeJSQrPSokKyQtJCs9"
    "JCQrJCskJCQrJCotLSQkYCUkKj0hJCpgXipeLV8kKz0rJCRgXyQqXyQkKl89JCQqJCQkXyUqXi1eJCokPSQqXyEkKiEhJCQlISQk"
    "LSskK19fJCRgXiQtXioqXishJCQlKiQkLV4kJGBeJCtfJCQrK18kKiRfJC1eXypeKyUkYCUqJGBfKiQlLSskKiQrJGAtXyQtYC0k"
    "YCorJCokKyQlKyQkYF8rJGAlJSQkK14kYCUkJGBfJCQkLSUqXl4qJC0hKyQkJCokLSEkKl5fKiQtISUkJV8rJCUkXyQkXz0kJSsq"
    "JCReJCQtLSsqXiErJCUtKyRgXyskJF8tJCRfLSQlKyUkJF49JC0tLSpeXyQkJS0kJCReKiRgJF4kJF5eJC0hPSRgXyUkYCpeKl4h"
    "PSQtISokKiQkJGBeLSQqKj0kYCU9JCReXyQtISskKiRfJC0hKyQtYCskLS09JCoqPSQlK14kYF8qJCUkLSQkKz0kLSElJGBfKyQl"
    "KyEkJF8rJGAtISQlYF8kJV4qKl5eXiQlLSskJWAhJCUrKyQkJCUkYCUqJCokKiQlKi0kKisrJGAtXiQtYCokLS0hJCoqKyQtISUk"
    "JV89JCpeXypeXyskYC0qJCUhXypePSokYC0qJGAlKypeISEkJS09Kl49LSRgLSskJSEqKl4qPSQrPS0kYCU9JCokJSQlKyEkJF9f"
    "JGAhJCQlPSskKj1fJCoqJCQqISQkJT0hJCUkKyRgJC0kKl8rJGBeISQlKyUkYCorJGAtXiQlXyQkLSskKl5fJCQtJF8kJCElKl49"
    "LSQqKiQkJS0kJCQhKiQlPT0kLSQhJCo9JCQlPSskJT0rJCVfXyQkYCQkLWBfJCskJCRgXyokYD09JCVgISQtKyUkJWArJCo9JSQl"
    "Xz0kJCFfKl4qKyQlYCEkJF9eJGAlISQtJS0kJSsqJCQhKyRgPSQkJCEhJCVgJSQkIV8kKz0lJCs9KiQlLV4kYD0tJCUkXyQkX18k"
    "YF9eJC1gXyRgPSEkJF8qJGAhISpeX14kYD0hKl49JCQqXyEqXiorKj0rJSQtKyEkYD0hJC0lPSQqPSskYCQhJCpfJSQqJF4kKj0t"
    "Kl5eJSRgIT0kJF9eJCQrXiQlJCskKl8lJGBeXyQkKyQkK149JCo9XipeJF8kYCQhJCotPSQqXiokJCEqKl49ISRgLSskYCUlJGBe"
    "XyQlPSokKiskJGBeXyQtJSEkKj0qJCVeKyRgXyUkYD0lJCpeJCQtXj0qXislJCUtPSQqJCUkKj09JCReXiRgJSQkJCQqJCUqXype"
    "IT0kLSEqJCQkXyQlKl4qXj1eJC0hKiQkJCUkJSolJCorJCQtISskYF8rJC0tLSQqLV4kYCUkJGBfPSQlKyskJF8lJGAtPSQtYCsk"
    "JT0hJCQqLSQlLSQkJF49JGBeLSpePV8kYC0hJCVgKyQtKyQkJCo9JCUrJSQkXiskJS09Kl49ISRgLV8kJV8qJCUkJSQkXyQkYC0r"
    "JCVgKyQlKyokJF4lJCUtJCQqJCokLSE9Kl4qISRgJSEkJWArJGAlXiQkK14kYCVfJCVfLSQtKyskJCsqJGAtKiQlXz0kJF8lJCQr"
    "JCRgJSEkLWAlJGAkKyQkK18kLSEqJGBfLSRgJCEkJCstJCUrPSQlXyQkJCshJCRfJCRgJSEkJV8lJCRfISQkISEkJSteJGBfXiQk"
    "KyokJF8tJCUtKyQqKiUqXj0tKj1gXiQlYCUkJV89JCRfLSQlYCQkYCpeJGA9JCQrJCskYCRfJGAhXyQlYCEkKj0lJCskPSQtISQk"
    "KiReJCUkJSQkXl4kKj0qKl4hPSQrJCQkKmA9JCUtLSpeISEqXj0kKj1gLSRgJCskJCohKl4kKiQrKz0kLSQlJCReJSQqK14kK19e"
    "JGAtPSRgXl4kJT1eJCUlKyQtIT0kJSUlJC0tJCQqKiEkYCElJGBfJSQqPSUkK18qJCUrPSQkISskYD0rKl5eKyQqXiskLSVfJCRf"
    "KipePSQkYF9eJCU9KiQrKi0kKi0tJCohJCQrKyokJCsqKl49XiQtISUkYF8tJC0rLSQlXiEkJSskJCoqXypeKiokKisrJCpeXyQl"
    "YF4qXiQhKl4qJCRgJCEkJT0lJCo9KyQrK18kYCoqJCReXiQqKyskJV4rJGA9JCQlPSQkKyQlJGA9JCQqXyokJF4qJCs9JSRgLS0k"
    "JGAlJCQhISQrJCEkYCU9JCUlXipeJCEkYCUlJCskKyRgXiskLWAqJCs9KiQtLSEkKl4kJC1gKiQlK14kJSEhJGBePSpeISEkKisq"
    "JC0hLSRgPV8kJSVfJCskJCpePV8kKj0tKl5fLSRgXi0qXi0hJCokJCpeX14kJCs9Kj0tKipfYCQkISUlJCElXyo9JCUkKi0rJCQk"
    "PSQqXl8kKio9JCsrJSQkX18kK18lJCRgLSpeLV8kKitfJCtfXyQkXyUqIV4rKj1fJSohXl8qXyQrKl5fISQlPV8kLSReJCUtLSQr"
    "Kl4kJV49JCpfJSo9YCUkJSshJCUqJCpePS0kKyQrJGAtPSRgKi0kJCEtJCQkLSQqXiEkLSEtJCpgXipeXyokKyFeJCoqJCpeJCQk"
    "Kz0hJCsqLSpeKl8kKipfJCUrJSQtYCUkLSUkJCUkJCQqXyokJCVfKl5fXypeJCokJSteKl49PSQqYCokKl8rJGAlISQqKl4kK14t"
    "Kl5eJCo9XyUqXyReKj0kXyQkKiEkKys9JCRgLSohXiskKl4lJCoqJSQrKyskJF9eJCtfJCQkYD0qIV4rKj1fKyohXiQkJWAhJCQr"
    "LSQqJSokKyQtJCRfKiRgKz0kKl8lJCshLSQrXz0kJCU9Kl4tJSQlYF8kLStfJCUhKiQqKl4kKyslJCRfKiQrX14kJGAhKl8hJSpf"
    "JCUkKi0hJCskXypeJS0kKl4hJCoqXiQrKyskJF8hJCtfXyQkYD0qXyQhKl5gJSohXiEkKyQqJCpfISQqIT0kK149JColPSQrPSoq"
    "X18qKj0khgj"
)

ARGON_DECODED_TITLE = "Wistoria  Wand and Sword S01E01 [RareToonsIndia]"
ARGON_MASTER_URL = "https://wfbrcpgcgcwjrqh.groovy.monster/stream/AGLmBTDmMGAuAGt4ZwZ3ZQOyMzV2LGyyMzV3LzEzZGD2ZmHlAzZmZTVlMGOuZGMyBJR4LJMwAmNkBTVlZQp3BP5BA2L5BP0gAmMyFSqlnSOEoHMDBQW3Yx5lLxSYqSSQrTcGIJWJqQx0JyAUMxIxJxggLIOyGTIyF3I5o09WIUqEomq4FyuOoHufq1Ejpx5BAHSkHUqRGIp/LmqzAwN2ZwN5ZwNkZGVjAGMyBTSvLzH5BJWvMzL5BQOyBJMzLmZ0AJAuAQWuBQyuATEuZGEuMQuyAQyxMGuyLl56JQyJDIcEFJqcZmOzq2chL256Ev1aYzkeBHSKZKVlFGqeMxI4pUy5GSbjnau5ZGWRMl0kpJ10ESqaDzkRIScIozgBrxcAK1AcHTgVpTMPH2kZIKc5q3H.m3u8"
ARGON_EMBED = "https://argon.razorshell.space/embed/A0ycGpEsyHLKsrj"


def _argon_encode(js_text, salt_chars="hgj"):
    """The inverse of `decode_juicycodes`, for small synthetic fixtures.

    Salt chars must have code points above 100 (so each contributes a
    positive decimal piece) and the salt must keep every char code +
    salt below 1000, or the 4-digit groups wrap — the same bound the
    live encoder obeys (salt 436, largest config char well under 564).
    """
    salt = int("".join(str(ord(c) - 100) for c in salt_chars))
    digits = ""
    for ch in js_text:
        code = ord(ch) + salt
        assert code < 1000, "fixture char too large for the salt"
        digits += f"{code:04d}"
    symbols = "".join(hr.JUICYCODE_SYMBOLS[int(d)] for d in digits)
    b64 = base64.urlsafe_b64encode(symbols.encode("latin-1")).decode("ascii")
    return b64.rstrip("=") + salt_chars


def _argon_page(payload, wrapped=True):
    """An embed page carrying one `_juicycodes` call."""
    if wrapped:
        mid = len(payload) // 2
        arg = f'"{payload[:mid]}" + "{payload[mid:]}"'
    else:
        arg = f'"{payload}"'
    return ("<html><head><title>argon</title></head><body>"
            f"<script>window._juicycodes({arg});</script></body></html>")


def _argon_config_js(title="Test Title", file_url=None, labels=None):
    config = {"title": title,
              "sources": {"type": "application/x-mpegURL",
                          "labels": labels or {"360": "360P SD",
                                               "720": "720P HD"},
                          "file": file_url or ARGON_MASTER_URL}}
    return "var config = " + json.dumps(config) + ";"


ARGON_MASTER_PLAYLIST = ("#EXTM3U\n"
                         "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n"
                         "index-v1-a1.m3u8\n")


class TestDecodeJuicycodes(unittest.TestCase):
    def test_round_trip_on_a_small_synthetic_payload(self):
        js = _argon_config_js()
        self.assertEqual(hr.decode_juicycodes(_argon_encode(js)), js)

    def test_real_live_payload_decodes_to_the_known_player_script(self):
        decoded = hr.decode_juicycodes(ARGON_PAYLOAD_SAMPLE)
        self.assertEqual(len(decoded), 1464)
        self.assertTrue(decoded.startswith('var config = {"width":"100%"'),
                        decoded[:80])
        self.assertTrue(decoded.endswith(
            "JuicyCodes.JWPlayer('jc-player', config);"), decoded[-80:])
        self.assertIn(ARGON_DECODED_TITLE, decoded)
        # The raw script escapes slashes (`\/`); the parsed config below
        # asserts the plain URL.
        self.assertIn(ARGON_MASTER_URL.replace("/", "\\/"), decoded)
        config = hr._parse_juicycodes_config(decoded)
        self.assertEqual(config["title"], ARGON_DECODED_TITLE)
        self.assertEqual(config["sources"]["file"], ARGON_MASTER_URL)
        self.assertEqual(config["sources"]["labels"],
                         {"1080": "1080P FHD", "720": "720P HD",
                          "360": "360P SD"})
        self.assertEqual(config["sources"]["type"], "application/x-mpegURL")

    def test_extractor_joins_concatenated_chunks(self):
        js = _argon_config_js()
        payload = _argon_encode(js)
        page = _argon_page(payload, wrapped=True)
        self.assertEqual(hr._extract_juicycodes_payload(page), payload)
        page = _argon_page(payload, wrapped=False)
        self.assertEqual(hr._extract_juicycodes_payload(page), payload)

    def test_extractor_returns_empty_without_a_call(self):
        self.assertEqual(hr._extract_juicycodes_payload(
            "<html><body>no player here</body></html>"), "")
        self.assertEqual(hr._extract_juicycodes_payload(
            "<script>_juicycodes(someVar);</script>"), "")

    def test_short_payload_raises(self):
        for bad in ("", "ab", "hgj", 123, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                hr.decode_juicycodes(bad)

    def test_non_base64_payload_raises(self):
        with self.assertRaises(ValueError):
            hr.decode_juicycodes("!!!not-base64!!!hgj")

    def test_decoded_text_outside_the_symbol_map_raises(self):
        # "ABC" base64-decodes to letters, which are not symbols.
        raw = base64.urlsafe_b64encode(b"ABC").decode("ascii").rstrip("=")
        with self.assertRaises(ValueError):
            hr.decode_juicycodes(raw + "hgj")

    def test_digit_count_not_a_multiple_of_four_raises(self):
        # Five symbols -> five digits -> no whole groups of four.
        raw = base64.urlsafe_b64encode(b"$$$$$").decode("ascii").rstrip("=")
        with self.assertRaises(ValueError):
            hr.decode_juicycodes(raw + "hgj")

    def test_config_parse_rejects_unbalanced_or_non_json(self):
        with self.assertRaises(ValueError):
            hr._parse_juicycodes_config("var config = {\"title\": \"x\";")
        with self.assertRaises(ValueError):
            hr._parse_juicycodes_config("var config = {not json};")
        with self.assertRaises(ValueError):
            hr._parse_juicycodes_config("no config here at all")

    def test_config_parse_survives_braces_inside_strings(self):
        js = 'var config = {"title": "A {B} C", "sources": {"file": "x.m3u8"}};'
        self.assertEqual(hr._parse_juicycodes_config(js)["title"], "A {B} C")


class TestUnwrapArgon(unittest.TestCase):
    def scripted(self, page=None, master_status=200, master_body=None,
                 page_status=200):
        page = page if page is not None else _argon_page(
            _argon_encode(_argon_config_js()))
        master_body = (ARGON_MASTER_PLAYLIST if master_body is None
                       else master_body)
        master_bytes = (master_body if isinstance(master_body, bytes)
                        else master_body.encode())
        script = {
            "argon.razorshell.space/embed/": (
                page_status, page.encode() if isinstance(page, str) else page,
                {"content-type": "text/html"}),
            "groovy.monster": (
                master_status, master_bytes,
                {"content-type": "application/vnd.apple.mpegurl"}),
        }
        return scripted_fetch(script)

    def test_full_chain_active(self):
        fetch = self.scripted()
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["service"], "argon")
        self.assertEqual(verdict["final_url"], ARGON_MASTER_URL)
        self.assertEqual(verdict["http_status"], 200)
        self.assertTrue(verdict["is_temporary"])
        self.assertIn("Test Title", json.dumps(verdict["notes"]))
        self.assertIn("360P SD / 720P HD", json.dumps(verdict["notes"]))
        self.assertEqual(verdict["sources"],
                         [{"url": ARGON_MASTER_URL,
                           "mime": "application/x-mpegURL", "label": "hls"}])

    def test_master_probe_carries_the_embed_page_as_referer(self):
        fetch = self.scripted()
        hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        master_calls = [c for c in fetch.calls if "groovy.monster" in c[0]]
        self.assertEqual(len(master_calls), 1)
        self.assertEqual(master_calls[0][1].get("Referer"), ARGON_EMBED)

    def test_verify_off_decodes_only(self):
        fetch = self.scripted()
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], ARGON_MASTER_URL)
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_page_failures_shape(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(page_status=status)
            verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"embed page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_no_payload_is_unknown_never_dead(self):
        fetch = self.scripted(page="<html><body>no player</body></html>")
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no _juicycodes payload", json.dumps(verdict["notes"]))

    def test_undecodable_payload_is_unknown_never_dead(self):
        fetch = self.scripted(page=_argon_page("!!!not-base64!!!hgj"))
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("undecodable", json.dumps(verdict["notes"]))

    def test_config_without_an_m3u8_is_unknown(self):
        js = _argon_config_js(file_url="https://example.com/video.mp4")
        fetch = self.scripted(page=_argon_page(_argon_encode(js)))
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no .m3u8 file", json.dumps(verdict["notes"]))

    def test_master_probe_failure_is_not_active(self):
        # The live master 000/502s from every headless egress (play proof
        # owed): the decode still stands, the verdict says so honestly.
        fetch = self.scripted(master_status=502, master_body=b"")
        verdict = hr.unwrap_argon(ARGON_EMBED, fetch=fetch)
        self.assertNotEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], ARGON_MASTER_URL)

    def test_non_argon_url_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_argon("https://example.com/embed/x", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not an argon embed URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_predicate(self):
        self.assertTrue(hr.is_argon_embed(ARGON_EMBED))
        self.assertTrue(hr.is_argon_embed(
            "https://argon.razorshell.space/embed/udMdw8iEEQGnWlw"))
        self.assertFalse(hr.is_argon_embed(
            "https://argon.razorshell.space/player/x"))
        self.assertFalse(hr.is_argon_embed(
            "https://eviltargon.razorshell.space/embed/x"))
        self.assertFalse(hr.is_argon_embed("https://example.com/embed/x"))

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertIs(hr.resolver_for_service("argon"), hr.unwrap_argon)
        self.assertTrue(any(
            pred(ARGON_EMBED) and fn is hr.unwrap_argon
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))

    def test_resolve_url_routes_argon(self):
        fetch = self.scripted()
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url(ARGON_EMBED)
        self.assertEqual(verdict["service"], "argon")
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], ARGON_MASTER_URL)

# ---------------------------------------------------------------------------
# vsembed: tiers -> get 302 -> bare-IP mp4 (Multimovies §2.6)
#
# Fixtures are the live answers measured 2026-12-09 from the VM: the tiers
# JSON for movie code zl1it (1080p 2,338,305,997 B) and episode code skugn
# (1080p 676,609,880 B), and a get 302 whose Location is the minted
# bare-IP file URL (epoch = now + 5 h, built at test time so the expiry
# assertion stays time-stable).
# ---------------------------------------------------------------------------

VSEMBED_TIERS_ZL1IT = json.dumps({
    "data": {
        "allow_adblock": True,
        "tiers": [
            {"file": "1080p", "label": "1080p", "size_bytes": 2338305997},
            {"file": "720p", "label": "720p", "size_bytes": 1334370420},
            {"file": "540p", "label": "540p", "size_bytes": 904320188},
        ],
        "title": "How.to.Rob.a.Bank.2026.1080p.AMZN.WEB-DL.Hindi-English.DDP5.1.H.265",
    },
})

VSEMBED_TIERS_SKUGN = json.dumps({
    "data": {
        "allow_adblock": True,
        "tiers": [
            {"file": "1080p", "label": "1080p", "size_bytes": 676609880},
            {"file": "720p", "label": "720p", "size_bytes": 433139064},
            {"file": "540p", "label": "540p", "size_bytes": 350463506},
        ],
        "title": "The.Substitute.S01E01.Episode.1.1080p.AMZN.WEB-DL.MULTi.DDP.2.0.H265-Multimovies",
    },
})


def _vsembed_file_url(epoch):
    return (
        "https://217.147.172.109/e/%d/Z-6pG5fOpmw129L3YG4pRA/t5nokut6/dl/wbbd4/1080p"
        "?n=How.to.Rob.a.Bank.2026.1080p.AMZN.WEB-DL.Hindi-English.DDP5.1.H.265%%20-%%201080p.mp4"
        % epoch
    )


class TestVsembedRecognition(unittest.TestCase):
    def test_bare_page_parses(self):
        self.assertEqual(hr.vsembed_parse_url("https://vsembed.com/zl1it"),
                         {"code": "zl1it"})

    def test_proxy_hop_parses(self):
        self.assertEqual(
            hr.vsembed_parse_url(
                "https://rozgarlelo.modiplay.xyz/proxy.php?p=vsembed&c=zl1it"
                "&title=How+to+Rob+a+Bank&site_ref=&noredirect=1"),
            {"code": "zl1it"})

    def test_other_hosts_and_paths_rejected(self):
        self.assertIsNone(hr.vsembed_parse_url("https://vsembed.ru/embed/movie/tt1234567"))
        self.assertIsNone(hr.vsembed_parse_url("https://vsembed.com/"))
        self.assertIsNone(hr.vsembed_parse_url("https://vsembed.com/a/b"))
        self.assertIsNone(hr.vsembed_parse_url(
            "https://example.com/proxy.php?p=vidrift&c=1%3Amovie%3A0%3A0"))
        self.assertFalse(hr.is_vsembed_embed("https://example.com/zl1it"))
        self.assertTrue(hr.is_vsembed_embed("https://vsembed.com/skugn"))

    def test_expiry_reads_path_epoch(self):
        epoch = int(time.time()) + 5 * 3600
        expires_at, expires_in = hr._vsembed_expiry_from_url(_vsembed_file_url(epoch))
        self.assertEqual(expires_at, epoch)
        self.assertLessEqual(expires_in, 5 * 3600)
        self.assertGreater(expires_in, 4 * 3600)
        self.assertEqual(hr._vsembed_expiry_from_url(
            "https://vsembed.com/api/download/get?s=zl1it&t=1080p"), (None, None))


class TestUnwrapVsembed(unittest.TestCase):
    def _fetch(self, tiers_body, epoch=None):
        if epoch is None:
            epoch = int(time.time()) + 5 * 3600
        return scripted_fetch({
            "api/download/tiers": (200, tiers_body, {"content-type": "application/json"}),
            "api/download/get": (302, b"", {
                "content-type": "text/html",
                "location": _vsembed_file_url(epoch),
            }),
            "217.147.172.109": (206, b"", {
                "content-type": "video/mp4",
                "content-range": "bytes 0-1023/2338305997",
            }),
        })

    def test_movie_1080p_active(self):
        epoch = int(time.time()) + 5 * 3600
        fetch = self._fetch(VSEMBED_TIERS_ZL1IT, epoch)
        verdict = hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "vsembed")
        self.assertEqual(verdict["final_url"], _vsembed_file_url(epoch))
        self.assertEqual(verdict["quality"], "1080p")
        self.assertEqual(verdict["size_bytes"], 2338305997)
        self.assertLessEqual(verdict["expires_in"], 5 * 3600)
        self.assertGreater(verdict["expires_in"], 4 * 3600)
        self.assertIn("re-mint per play", json.dumps(verdict["notes"]))
        self.assertIn("720p", json.dumps(verdict["notes"]))
        tiers_call = [c for c in fetch.calls if "tiers" in c[0]][0]
        self.assertEqual(tiers_call[1].get("Referer"), "https://vsembed.com/zl1it")

    def test_episode_code_resolves(self):
        epoch = int(time.time()) + 5 * 3600
        fetch = scripted_fetch({
            "api/download/tiers": (200, VSEMBED_TIERS_SKUGN, {"content-type": "application/json"}),
            "api/download/get": (302, b"", {
                "content-type": "text/html",
                "location": _vsembed_file_url(epoch),
            }),
            "217.147.172.109": (206, b"", {
                "content-type": "video/mp4",
                "content-range": "bytes 0-1023/676609880",
            }),
        })
        verdict = hr.unwrap_vsembed("https://vsembed.com/skugn", fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["quality"], "1080p")

    def test_proxy_hop_shape_resolves_the_same_code(self):
        epoch = int(time.time()) + 5 * 3600
        fetch = self._fetch(VSEMBED_TIERS_ZL1IT, epoch)
        verdict = hr.unwrap_vsembed(
            "https://rozgarlelo.modiplay.xyz/proxy.php?p=vsembed&c=zl1it",
            fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], _vsembed_file_url(epoch))

    def test_verify_false_returns_unverified_with_final_url(self):
        epoch = int(time.time()) + 5 * 3600
        fetch = self._fetch(VSEMBED_TIERS_ZL1IT, epoch)
        verdict = hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch,
                                    verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], _vsembed_file_url(epoch))
        self.assertEqual(verdict["quality"], "1080p")

    def test_tiers_404_is_dead_and_403_is_blocked(self):
        fetch = scripted_fetch({
            "api/download/tiers": (404, b"not found", {"content-type": "text/html"}),
        })
        self.assertEqual(
            hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch)["status"],
            "dead")
        fetch = scripted_fetch({
            "api/download/tiers": (403, b"forbidden", {"content-type": "text/html"}),
        })
        self.assertEqual(
            hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch)["status"],
            "blocked")

    def test_empty_tiers_is_dead(self):
        fetch = scripted_fetch({
            "api/download/tiers": (200, json.dumps({"data": {"tiers": []}}),
                                   {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch)
        self.assertEqual(verdict["status"], "dead")
        self.assertIn("no file for this code", json.dumps(verdict["notes"]))

    def test_get_without_redirect_is_unknown(self):
        fetch = scripted_fetch({
            "api/download/tiers": (200, VSEMBED_TIERS_ZL1IT,
                                   {"content-type": "application/json"}),
            "api/download/get": (200, b"{}", {"content-type": "application/json"}),
        })
        verdict = hr.unwrap_vsembed("https://vsembed.com/zl1it", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_not_a_vsembed_url_is_unknown(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_vsembed("https://example.com/zl1it", fetch=fetch)
# ---------------------------------------------------------------------------
# insertunit: embed page -> interkh.com HLS master (Multimovies §2.3.2)
#
# Fixtures preserve the SHAPE of the live answers measured 2026-12-09 from
# the VM (embed page 17,077 B; master 4,422 B: 2 video variants 1258x680
# @1.47 Mbps + 666x360 @651 kbps, audio rus0 DEFAULT + ukr1 + ukr2, x-bc
# failover mirrors) with placeholder hosts/params — the signed params are
# re-minted per load and never appear in the repo. The English-audio
# master is synthetic (Sinners shape per the double-verify: eng8 among
# 9 tracks, different rungs): the resolver must read languages + rungs
# from the manifest per title, never assume them.
# ---------------------------------------------------------------------------

def _insertunit_embed_page(epoch):
    return (
        "<html><head><title>InsertUnit</title></head><body>"
        "<script>var player = {file: \"https://primary.interkh.com/"
        "11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/master.m3u8"
        "?fckz2=PLACEHOLDER&ha=PLACEHOLDER&t=%d\"};</script>"
        "</body></html>" % epoch
    )


INSERTUNIT_MASTER = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="rus0",DEFAULT=YES,AUTOSELECT=YES,LANGUAGE="ru",URI="https://primary.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a1.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="ukr1",DEFAULT=NO,AUTOSELECT=NO,LANGUAGE="uk",URI="https://primary.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a2.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="ukr2",DEFAULT=NO,AUTOSELECT=NO,LANGUAGE="uk",URI="https://primary.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a3.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="failover-audio-0",NAME="rus0",DEFAULT=YES,AUTOSELECT=YES,LANGUAGE="ru",URI="https://x-bc.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a1.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="failover-audio-0",NAME="ukr1",DEFAULT=NO,AUTOSELECT=NO,LANGUAGE="uk",URI="https://x-bc.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a2.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="failover-audio-0",NAME="ukr2",DEFAULT=NO,AUTOSELECT=NO,LANGUAGE="uk",URI="https://x-bc.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-a3.m3u8?t=PLACEHOLDER"
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1469585,CODECS="avc1.64001f,mp4a.40.2",RESOLUTION=1258x680,AUDIO="audio0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://primary.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-v1.m3u8?t=PLACEHOLDER
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1469585,CODECS="avc1.64001f,mp4a.40.2",RESOLUTION=1258x680,AUDIO="failover-audio-0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://x-bc.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-v1.m3u8?t=PLACEHOLDER
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=651196,CODECS="avc1.64001e,mp4a.40.2",RESOLUTION=666x360,AUDIO="audio0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://primary.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-v2.m3u8?t=PLACEHOLDER
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=651196,CODECS="avc1.64001e,mp4a.40.2",RESOLUTION=666x360,AUDIO="failover-audio-0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://x-bc.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/index-v2.m3u8?t=PLACEHOLDER
"""

# Synthetic Sinners-shape master (double-verify): English audio present
# (eng8) with different rungs — 1280x720 top, not 1258x680.
INSERTUNIT_MASTER_EN = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="rus0",DEFAULT=YES,AUTOSELECT=YES,LANGUAGE="ru",URI="https://primary.interkh.com/x/index-a1.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="ukr1",DEFAULT=NO,AUTOSELECT=NO,LANGUAGE="uk",URI="https://primary.interkh.com/x/index-a2.m3u8?t=PLACEHOLDER"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio0",NAME="eng8",DEFAULT=NO,AUTOSELECT=YES,LANGUAGE="en",URI="https://primary.interkh.com/x/index-a8.m3u8?t=PLACEHOLDER"
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=733000,CODECS="avc1.64001f,mp4a.40.2",RESOLUTION=1280x720,AUDIO="audio0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://primary.interkh.com/x/index-v1.m3u8?t=PLACEHOLDER
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=322000,CODECS="avc1.64001e,mp4a.40.2",RESOLUTION=640x360,AUDIO="audio0",FRAME-RATE=24.000,VIDEO-RANGE=SDR
https://primary.interkh.com/x/index-v2.m3u8?t=PLACEHOLDER
"""

INSERTUNIT_VARIANT_680 = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
seg_680_000.ts
#EXTINF:6.0,
seg_680_001.ts
"""

INSERTUNIT_SEGMENT = b"\x47" + b"\x00" * 187 + b"\x47" + b"\x00" * 187


class TestInsertunitRecognition(unittest.TestCase):
    def test_movie_embed_parses(self):
        parsed = hr.insertunit_parse_url(
            "https://api.insertunit.ws/embed/imdb/tt35866986")
        self.assertEqual(parsed, {"imdb_id": "tt35866986"})
        self.assertTrue(hr.is_insertunit_embed(
            "https://api.insertunit.ws/embed/imdb/tt35866986"))

    def test_rejections(self):
        for url in (
            "https://api.insertunit.ws/embed/imdb/123",
            "https://api.insertunit.ws/embed/tmdb/1437511",
            "https://api.insertunit.ws/watch/tt35866986",
            "https://insertunit.ws/embed/imdb/tt35866986",
            "https://example.com/embed/imdb/tt35866986",
            "",
            None,
        ):
            self.assertFalse(hr.is_insertunit_embed(url), url)


class TestUnwrapInsertunit(unittest.TestCase):
    _URL = "https://api.insertunit.ws/embed/imdb/tt35866986"

    def _fetch(self, master=INSERTUNIT_MASTER, epoch=None):
        if epoch is None:
            epoch = int(time.time()) + 10 * 24 * 3600
        return scripted_fetch({
            "embed/imdb/tt35866986": (200, _insertunit_embed_page(epoch),
                                      {"content-type": "text/html"}),
            "master.m3u8": (200, master,
                            {"content-type": "application/vnd.apple.mpegurl"}),
            "index-v1.m3u8": (200, INSERTUNIT_VARIANT_680,
                              {"content-type": "application/vnd.apple.mpegurl"}),
            "seg_680_000": (206, INSERTUNIT_SEGMENT,
                            {"content-type": "video/mp2t"}),
        }), epoch

    def test_active_680p_with_audio_languages(self):
        fetch, epoch = self._fetch()
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "insertunit")
        self.assertEqual(verdict["quality"], "680p")
        self.assertEqual(verdict["audio_languages"], ["ru", "uk"])
        self.assertIn("audio: ru, uk (default ru)", verdict["notes"])
        self.assertTrue(verdict["is_temporary"])
        self.assertEqual(verdict["expires_at"], epoch)
        self.assertLess(abs(verdict["expires_in"] - 10 * 24 * 3600), 120)
        self.assertIn("master.m3u8", verdict["final_url"])
        self.assertNotIn("x-bc.interkh.com", verdict["final_url"])

    def test_english_audio_master_reads_its_own_languages(self):
        # Double-verify correction: English audio exists on some titles
        # (Sinners: eng8 among 9 tracks) — the languages and the top rung
        # must come from this title's manifest, never from the sampled one.
        fetch, _epoch = self._fetch(master=INSERTUNIT_MASTER_EN)
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["quality"], "720p")
        self.assertEqual(verdict["audio_languages"], ["ru", "uk", "en"])

    def test_verify_false_returns_unverified_with_master(self):
        fetch, epoch = self._fetch()
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertIn("master.m3u8", verdict["final_url"])
        self.assertEqual(verdict["expires_at"], epoch)

    def test_failover_listed_first_still_prefers_primary(self):
        epoch = int(time.time()) + 10 * 24 * 3600
        page = (
            "<html><body><script>var a = \"https://x-bc.interkh.com/x/"
            "master.m3u8?t=%d\"; var b = \"https://primary.interkh.com/x/"
            "master.m3u8?t=%d\";</script></body></html>" % (epoch, epoch)
        )
        fetch = scripted_fetch({
            "embed/imdb/tt35866986": (200, page,
                                      {"content-type": "text/html"}),
            "master.m3u8": (200, INSERTUNIT_MASTER,
                            {"content-type": "application/vnd.apple.mpegurl"}),
            "index-v1.m3u8": (200, INSERTUNIT_VARIANT_680,
                              {"content-type": "application/vnd.apple.mpegurl"}),
            "seg_680_000": (206, INSERTUNIT_SEGMENT,
                            {"content-type": "video/mp2t"}),
        })
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertIn("primary.interkh.com", verdict["final_url"])

    def test_embed_404_is_dead(self):
        fetch = scripted_fetch({
            "embed/imdb/tt35866986": (404, b"not found",
                                      {"content-type": "text/plain"}),
        })
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "dead")

    def test_embed_without_master_is_unknown(self):
        fetch = scripted_fetch({
            "embed/imdb/tt35866986": (200, "<html><body>no player here</body></html>",
                                      {"content-type": "text/html"}),
        })
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_master_not_a_playlist_is_unknown(self):
        fetch, _epoch = self._fetch(master="<html>not a playlist</html>")
        verdict = hr.unwrap_insertunit(self._URL, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")

    def test_non_insertunit_url_is_unknown_with_zero_fetches(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_insertunit("https://example.com/x", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])


# lplaygo — P.A.C.K.E.R. unpack -> Lulustream HLS (re-verify 2026-12-09, Lane C)
# ---------------------------------------------------------------------------

#: The packed `<script>` block exactly as served on lplaygo.com/4v27fnuzdulk
#: 2026-12-09 (payload ~4,814 chars). The repo's own unpacker opens it to
#: the jwplayer setup whose bare `file:` key names the Lulustream master.
LP_PACKED_BLOCK = """eval(function(p,a,c,k,e,d){while(c--)if(k[c])p=p.replace(new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}('l("36").82({81:[{28:"z://80.7z.1w/7y/7x/7w/7v/7u.7t?t=7s&s=3o&e=7r&f=3p&i=0.3&7q=0"}],7p:"z://7o.1h.7n/7m.7l",1z:"y%",1y:"y%",7k:{1x:"/b/1i/1i-3v.20",13:"1i-3v"},7j:"7i",7h:"7g.38",7f:\\'7e\\',7d:"1b",g:[{28:"/3u/3j.3u",7c:"7b 1c",7a:"1c"}],1c:{79:1,77:\\'#76\\',75:\\'#74\\',73:"71",70:30,6z:\\'y\\',},\\'6y\\':{"6x":"6w"},6v:"6u",6t:"z://1h.27",3t:{28:"z://1h.27/b/1i/b-3t.n",6s:"z://1h.27",1f:"6r-6q",3c:"5"}});m 25,26;m 6p=0,6o=0;m b=l();m 3s=0,6n=0,6m=0,6l=0;$.6k({6j:{\\'6i-6h\\':\\'3a-6g\\'}});b.o(\\'2h\\',c(x){h(5>0&&x.1f>=5&&26!=1){26=1;$(\\'q.6f\\').6e(\\'6d\\')}});b.o(\\'1u\\',c(x){3s=x.1f});b.o(\\'39\\',c(x){3r(x)});b.o(\\'6b\\',c(){$(\\'q.3q\\').6a()});b.o(\\'3i\\',c(x){});c 3r(x){$(\\'q.3q\\').1s();$(\\'#69\\').1s();h(25)1k;25=1;1g=0;h(68.67===66){1g=1}$.65(\\'/64?3h=63&3g=3f&62=3p-61-4-3o-5z&5y=&5x=&1g=\\'+1g,c(3n){$(\\'#5w\\').5v(3n)})}c 5u(){m g=b.1l(3m);3l.3k(g);h(g.v>1){2b(i=0;i<g.v;i++){h(g[i].13==3m){3l.3k(\\'!!=\\'+i);b.29(i)}}}}b.o(\\'5t\\',c(){b.o(\\'5s\\',c(21){h(5r(\\'3j\\').5q(21.g[21.5p].5o)){l().3i(1b);l().5n(0);3e(\\'/?3h=5m&3g=3f\\')}});c 3e(1x){m $1e=$("<q />").20({1f:"5l",1z:"y%",1y:"y%",5k:0,3b:0,3d:5j,5i:"5h(10%, 10%, 10%, 0.4)","2g-5g":"5f"});$("<5e />").20({1z:"60%",1y:"60%",3d:5d,"3c-3b":"5c"}).5b({\\'5a\\':1x,\\'59\\':\\'0\\',\\'58\\':\\'3a\\'}).37($1e);$1e.57(c(){$(56).55();l().39()});$1e.37($(\\'#36\\'))}l().1r(\\'<n 33="31://2z.2y.1w/2x/n" 2w="a-n-w" 2v="0 0 2u 2t"><2s d="54.5 2r.6c-9.5 7.9-22.8 9.7-34.1 4.53 52.4 0 51 50.6 7.2 72.3 18.4 4z.5-3.6 34.1 4.4y 4x 2q-17.7 14.3-32 32-2p 14.3 32 4w 17.7-14.3 32-32 4v-32-14.3-32-4u-11.5 9.6-1v 2o"/></n>\\',"4t 10 2n",c(){l().1u(l().2m()+10)},"35");$("q[2l=35]").2j().2i(\\'.a-w-1t\\');l().1r(\\'<n 33="31://2z.2y.1w/2x/n" 2w="a-n-w" 2v="0 0 2u 2t"><2s d="4s.5 2r.4r.5 7.9 22.8 9.7 34.1 4.4q.4-16.6 18.4-4p-12.4-7.2-23.7-18.4-4o-24.5-3.6-34.1 4.4l-1v 4n 2q-17.7-14.3-32-32-4m 78.3 0 4k 17.7 14.3 32 32 2p-14.3 32-4j.5 9.6 1v 2o"/></n>\\',"4i 10 2n",c(){m 1d=l().2m()-10;h(1d<0)1d=0;l().1u(1d)},"2k");$("q[2l=2k]").2j().2i(\\'.a-w-1t\\');$("q.a-w-1t").1s();$(\\'.a-4h-2h\\').4g($(\\'.a-2g-4f\\'))});b.o("p",c(15){m g=b.1l();h(g.v<2)1k;$(\\'.a-k-4e-4d\\').4c(c(){$(\\'#a-k-j-p\\').1o(\\'a-k-j-19\\');$(\\'.a-j-p\\').u(\\'r-1p\\',\\'1a\\')});b.1r("/4b/4a.n","49 48",c(){$(\\'.a-2f\\').47(\\'a-k-2e\\');$(\\'.a-k-1c, .a-k-46\\').u(\\'r-1q\\',\\'1a\\');h($(\\'.a-2f\\').45(\\'a-k-2e\\')){$(\\'.a-j-p\\').u(\\'r-1q\\',\\'1b\\');$(\\'.a-j-p\\').u(\\'r-1p\\',\\'1b\\');$(\\'.a-k-j-44\\').1o(\\'a-k-j-19\\');$(\\'.a-k-j-p\\').43(\\'a-k-j-19\\')}42{$(\\'.a-j-p\\').u(\\'r-1q\\',\\'1a\\');$(\\'.a-j-p\\').u(\\'r-1p\\',\\'1a\\');$(\\'.a-k-j-p\\').1o(\\'a-k-j-19\\')}},"41");b.o("40",c(15){1n.3z(\\'1m\\',15.g[15.3y].13)});h(1n.2d(\\'1m\\')){3x("2c(1n.2d(\\'1m\\'));",3w)}});m 1j;c 2c(2a){m g=b.1l();h(g.v>1){2b(i=0;i<g.v;i++){h(g[i].13==2a){h(i==1j){1k}1j=i;b.29(i)}}}}',36,291,'||||||||||jw|player|function||||tracks|if||submenu|settings|jwplayer|var|svg|on|audioTracks|div|aria|||attr|length|icon||100|https||||name||event||||active|false|true|captions|tt|dd|position|adb|lulustream|jw8|current_audio|return|getAudioTracks|default_audio|localStorage|removeClass|expanded|checked|addButton|hide|rewind|seek|192|org|url|height|width|css|tr||||vvplay|vvad|com|file|setCurrentAudioTrack|audio_name|for|audio_set|getItem|open|controls|text|time|insertAfter|detach|ff00|button|getPosition|sec|160z|32s32|241V96c0|440|path|512|320|viewBox|class|2000|w3|www||http||xmlns||ff11|vplayer|appendTo||play|no|top|margin|zIndex|openIframeOverlay|4v27fnuzdulk|file_code|op|pause|empty|log|console|track_name|data|1796777195|24505213|video_ad|doPlay|prevt|logo|srt|theme|300|setTimeout|currentTrack|setItem|audioTrackChanged|dualSound|else|addClass|quality|hasClass|playbackRates|toggleClass|Track|Audio|dualy|images|mousedown|buttons|topbar|countdown|append|slider|Rewind|32V271l11|96V416c0||32S0|160L64|29s|29V96c0|4s18|6c9|M267|Forward|32V271l|32s|32V416c0|160L256|4l192|67s24|83|416V96C0|428|4S0|M52|remove|this|click|scrolling|frameborder|src|prop|50px|1000001|iframe|center|align|rgba|background|1000000|left|absolute|upload_srt|setCurrentCaptions|id|track|test|RegExp|captionsChanged|ready|set_audio_track|html|fviews|referer|embed|e02f9c9a7ff277c755c667d7c72b3784||92|hash|view|dl|get|undefined|cRAds|window|over_player_msg|show|complete||slow|fadeIn|video_ad_fadein|cache|Cache|Content|headers|ajaxSetup|lastt|v2done|tott|vastdone2|vastdone1|bar|control|link|aboutlink|LuluStream|abouttext|HD|1356|qualityLabels|fontOpacity|backgroundOpacity|Tahoma||fontFamily|303030|backgroundColor|FFFFFF|color||userFontScale|kind|Upload|label|androidhls|none|preload|2070|duration|uniform|stretching|skin|jpg|4v27fnuzdulk_xt|co|img|image|sp|28800|9n8HTf8PmYdCislomJKcNoiNB3TtcPsfv1WRkY3RY1o|m3u8|master|4v27fnuzdulk_h|04901|02|hls2|tnmr|2tyhftyutxn1|sources|setup'.split('|')))"""

LP_PACKED_PAGE = ("<html><head><title>[18+] The It Girl Effect - Lulustream.mp4"
                  "</title></head><body><div id=\"vplayer\"></div><script>"
                  + LP_PACKED_BLOCK + "</script></body></html>")

LP_MASTER_URL = "https://2tyhftyutxn1.tnmr.org/hls2/02/04901/4v27fnuzdulk_h/master.m3u8?t=9n8HTf8PmYdCislomJKcNoiNB3TtcPsfv1WRkY3RY1o&s=1796777195&e=28800&f=24505213&i=0.3&sp=0"
LP_EMBED = "https://lplaygo.com/4v27fnuzdulk"

#: The unpacked setup's first source, as the unpacker produces it (bare
#: `file:` key — the quoted-only `PACKER_FILE_RE` missed this entirely).
LP_UNPACKED_CONFIG = (
    'jwplayer("vplayer").setup({sources:[{file:"' + LP_MASTER_URL + '"}],'
    'image:"https://img.lulustream.co/4v27fnuzdulk_xt.jpg",width:"100%",'
    'height:"100%",stretching:"uniform",duration:"2070.38"});')

LP_MASTER_PLAYLIST = ("#EXTM3U\n"
                      "#EXT-X-STREAM-INF:BANDWIDTH=1356527,RESOLUTION=1280x720\n"
                      "index-v1-a1.m3u8\n")


class TestUnwrapLplaygo(unittest.TestCase):
    def scripted(self, page=None, master_status=200, master_body=None,
                 page_status=200):
        page = LP_PACKED_PAGE if page is None else page
        master_body = (LP_MASTER_PLAYLIST if master_body is None
                       else master_body)
        master_bytes = (master_body if isinstance(master_body, bytes)
                        else master_body.encode())
        script = {
            "lplaygo.com/4v27fnuzdulk": (
                page_status, page.encode() if isinstance(page, str) else page,
                {"content-type": "text/html"}),
            "tnmr.org": (
                master_status, master_bytes,
                {"content-type": "application/vnd.apple.mpegurl"}),
        }
        return scripted_fetch(script)

    def test_real_packed_page_unpacks_to_the_live_master(self):
        fetch = self.scripted()
        verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["service"], "lplaygo")
        self.assertEqual(verdict["final_url"], LP_MASTER_URL)
        self.assertEqual(verdict["http_status"], 200)
        self.assertTrue(verdict["is_temporary"])
        self.assertIn("HLS master playlist", json.dumps(verdict["notes"]))
        self.assertIn("Lulustream", json.dumps(verdict["notes"]))
        # s + e - now: the exact remaining window, not the lifetime.
        self.assertAlmostEqual(
            verdict["expires_in"], 1796777195 + 28800 - int(time.time()),
            delta=5)

    def test_bare_file_key_is_read(self):
        # The regression: the quoted-only PACKER_FILE_RE returned
        # "no hls2 / hls4 / file URL" on this exact config.
        self.assertEqual(
            hr.PACKER_FILE_RE.search(LP_UNPACKED_CONFIG).group(1),
            LP_MASTER_URL)
        fetch = self.scripted(page="<html></html>")
        with mock.patch.object(hr, "find_packed_config",
                               lambda _html: LP_UNPACKED_CONFIG):
            verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["final_url"], LP_MASTER_URL)

    def test_file_regex_does_not_match_a_longer_key(self):
        self.assertEqual(
            hr.PACKER_FILE_RE.search(
                '{"profile":"x","file":"y.m3u8"}').group(1), "y.m3u8")
        self.assertIsNone(hr.PACKER_FILE_RE.search('{"profile":"x"}'))

    def test_page_failures_shape(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(page_status=status)
            verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"embed page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_a_page_with_no_packer_is_unknown_never_dead(self):
        fetch = self.scripted(page="<html><body>no script</body></html>")
        verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no recognisable packed config",
                      json.dumps(verdict["notes"]))

    def test_a_config_with_no_media_url_is_unknown(self):
        fetch = self.scripted(page="<html></html>")
        with mock.patch.object(
                hr, "find_packed_config",
                lambda _html: "jwplayer(\"vplayer\").setup({});"):
            verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(verdict["final_url"], "")

    def test_verify_off_stops_after_the_unpack(self):
        fetch = self.scripted()
        verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], LP_MASTER_URL)
        self.assertEqual(len(fetch.calls), 1)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_master_probe_failure_is_not_active(self):
        fetch = self.scripted(master_status=502, master_body=b"")
        verdict = hr.unwrap_lplaygo(LP_EMBED, fetch=fetch)
        self.assertNotEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], LP_MASTER_URL)

    def test_non_lplaygo_url_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_lplaygo("https://example.com/4v27fnuzdulk",
                                    fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not an lplaygo.com URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_predicate(self):
        self.assertTrue(hr.is_lplaygo_url(LP_EMBED))
        self.assertTrue(hr.is_lplaygo_url("https://www.lplaygo.com/abc123"))
        self.assertFalse(hr.is_lplaygo_url("https://lplaygo.com/"))
        self.assertFalse(hr.is_lplaygo_url("https://lplaygo.com/a/b"))
        self.assertFalse(hr.is_lplaygo_url("https://evil-lplaygo.com/abc"))
        self.assertFalse(hr.is_lplaygo_url("https://lplaygo.evil.com/abc"))

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertIs(hr.resolver_for_service("lplaygo"), hr.unwrap_lplaygo)
        self.assertTrue(any(
            pred(LP_EMBED) and fn is hr.unwrap_lplaygo
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))

    def test_resolve_url_routes_lplaygo(self):
        fetch = self.scripted()
        with mock.patch.object(hr, "http_request", fetch):
            verdict = hr.resolve_url(LP_EMBED)
        self.assertEqual(verdict["service"], "lplaygo")
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], LP_MASTER_URL)

# photolinx — /action envelope -> Workers direct file (re-verify 2026-12-09,
# Lane B §S2). The file is 4.4 GB behind a Workers URL that ignores Range
# and streams the whole body on a GET, so every probe here is HEAD-only;
# the tests assert the resolver never issues a GET against the file.
# ---------------------------------------------------------------------------

#: The `generate_url` element exactly as the importer test carries it.
PL_PAGE = ('<section id="generate_url" data-uid="Dc2bYdZzkrC" '
           'data-token="a-token"></section>')
PL_EMBED = "https://photolinx.beauty/download/Dc2bYdZzkrC"
PL_WORKERS_URL = "https://test.workers.dev/download/Dc2bYdZzkrC"
PL_ACTION_ANSWER = json.dumps(
    {"status": True, "download_url": PL_WORKERS_URL}).encode()
PL_HEAD_HEADERS = {"content-type": "video/mkv",
                   "content-length": "4439109321"}


class TestProbeHead(unittest.TestCase):
    def test_video_head_is_active_with_the_length(self):
        verdict = hr.probe_head(
            "https://x.workers.dev/f",
            fetch=scripted_fetch({
                "workers.dev": (200, b"", PL_HEAD_HEADERS)}))
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["size_bytes"], 4439109321)
        self.assertEqual(verdict["content_type"], "video/mkv")

    def test_non_video_head_is_blocked(self):
        verdict = hr.probe_head(
            "https://x.workers.dev/f",
            fetch=scripted_fetch({
                "workers.dev": (200, b"", {"content-type": "text/html"})}))
        self.assertEqual(verdict["status"], "blocked")

    def test_head_refused_is_named_not_guessed(self):
        for status in (405, 501):
            verdict = hr.probe_head(
                "https://x.workers.dev/f",
                fetch=scripted_fetch({"workers.dev": (status, b"", {})}))
            self.assertEqual(verdict["status"], "head_refused", status)

    def test_head_failures_shape(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "error")):
            verdict = hr.probe_head(
                "https://x.workers.dev/f",
                fetch=scripted_fetch({"workers.dev": (status, b"", {})}))
            self.assertEqual(verdict["status"], expected, status)


class TestUnwrapPhotolinx(unittest.TestCase):
    def scripted(self, page_status=200, page=None, action_status=200,
                 action_body=None, head_status=200, head_headers=None):
        page = PL_PAGE if page is None else page
        action_body = PL_ACTION_ANSWER if action_body is None else action_body
        head_headers = PL_HEAD_HEADERS if head_headers is None else head_headers
        script = {
            "photolinx.beauty/download": (
                page_status, page.encode() if isinstance(page, str) else page,
                {"content-type": "text/html"}),
            "photolinx.beauty/action": (
                action_status, action_body, {"content-type": "application/json"}),
            "workers.dev": (head_status, b"", head_headers),
        }
        return scripted_fetch(script)

    def test_full_chain_head_probe_is_active(self):
        seen = []

        def capturing(url, headers=None, timeout=None, method="GET",
                      follow=True, data=None, transport_retries=None):
            seen.append((url, method, data))
            return self.scripted()(url, headers=headers, timeout=timeout,
                                   method=method, follow=follow, data=data,
                                   transport_retries=transport_retries)

        verdict = hr.unwrap_photolinx(PL_EMBED, fetch=capturing)
        self.assertEqual(verdict["status"], "active", verdict)
        self.assertEqual(verdict["service"], "photolinx")
        self.assertEqual(verdict["final_url"], PL_WORKERS_URL)
        self.assertEqual(verdict["http_status"], 200)
        self.assertEqual(verdict["content_type"], "video/mkv")
        self.assertEqual(verdict["size_bytes"], 4439109321)
        self.assertTrue(verdict["is_temporary"])
        # The /action POST carries the DOWNLOAD_GENERATE envelope, and
        # the file itself was only ever HEADed — no GET on workers.dev.
        action_calls = [c for c in seen if c[0].endswith("/action")]
        self.assertEqual(len(action_calls), 1)
        self.assertEqual(action_calls[0][1], "POST")
        payload = json.loads(action_calls[0][2].decode())
        self.assertEqual(payload["type"], "DOWNLOAD_GENERATE")
        self.assertEqual(payload["payload"]["uid"], "Dc2bYdZzkrC")
        self.assertEqual(payload["payload"]["access_token"], "a-token")
        file_calls = [c for c in seen if "workers.dev" in c[0]]
        self.assertEqual([c[1] for c in file_calls], ["HEAD"])

    def test_head_refused_falls_back_to_a_capped_range_probe(self):
        for head_status in (405, 500):
            calls = []

            def stateful(url, headers=None, timeout=None, method="GET",
                         follow=True, data=None, transport_retries=None,
                         _head_status=head_status):
                calls.append((url, method))
                if "workers.dev" in url and method == "HEAD":
                    return _head_status, b"", {}, url
                if "workers.dev" in url:
                    return 206, b"\x00\x00\x00\x18ftyp", {
                        "content-type": "video/mkv",
                        "content-range": "bytes 0-511/4439109321"}, url
                return self.scripted()(url, headers=headers, timeout=timeout,
                                       method=method, follow=follow, data=data,
                                       transport_retries=transport_retries)

            verdict = hr.unwrap_photolinx(PL_EMBED, fetch=stateful)
            self.assertEqual(verdict["status"], "active", head_status)
            self.assertEqual(verdict["final_url"], PL_WORKERS_URL)
            self.assertIn("fell back to a capped Range probe",
                          json.dumps(verdict["notes"]))
            self.assertEqual([c[1] for c in calls if "workers.dev" in c[0]],
                             ["HEAD", "GET"])

    def test_page_failures_shape(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(page_status=status)
            verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"file page HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_a_page_without_the_generate_token_is_unknown(self):
        fetch = self.scripted(page="<html><body>no button</body></html>")
        verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no generate_url token", json.dumps(verdict["notes"]))

    def test_action_failures_shape(self):
        for status, expected in ((404, "dead"), (410, "dead"),
                                 (403, "blocked"), (429, "blocked"),
                                 (500, "unknown")):
            fetch = self.scripted(action_status=status, action_body=b"")
            verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], expected, status)
            self.assertIn(f"generate API HTTP {status}",
                          json.dumps(verdict["notes"]))

    def test_action_answer_not_json_is_unknown(self):
        fetch = self.scripted(action_body=b"not json")
        verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not JSON", json.dumps(verdict["notes"]))

    def test_action_answer_without_an_accepted_url_is_unknown(self):
        for body in (
                json.dumps({"download_url": "https://other.example/f.mkv"}),
                json.dumps({"status": True}),
                json.dumps({"download_url": ""})):
            fetch = self.scripted(action_body=body.encode())
            verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch)
            self.assertEqual(verdict["status"], "unknown", body)
            self.assertEqual(verdict["final_url"], "")

    def test_verify_off_stops_after_the_action(self):
        fetch = self.scripted()
        verdict = hr.unwrap_photolinx(PL_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], PL_WORKERS_URL)
        self.assertEqual(len(fetch.calls), 2)
        self.assertIn("not probed", json.dumps(verdict["notes"]))

    def test_non_photolinx_url_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_photolinx(
            "https://example.com/download/Dc2bYdZzkrC", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("not a photolinx.com download URL", verdict["notes"])
        self.assertEqual(fetch.calls, [])

    def test_predicate(self):
        self.assertTrue(hr.is_photolinx_url(PL_EMBED))
        self.assertTrue(hr.is_photolinx_url(
            "https://photolinx.xyz/download/abc123"))
        self.assertFalse(hr.is_photolinx_url("https://photolinx.beauty/"))
        self.assertFalse(hr.is_photolinx_url(
            "https://photolinx.beauty/watch/abc"))
        self.assertFalse(hr.is_photolinx_url(
            "https://evil-photolinx.com/download/abc"))
        self.assertFalse(hr.is_photolinx_url(
            "https://photolinx.evil.com/download/abc"))

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertIs(hr.resolver_for_service("photolinx"),
                      hr.unwrap_photolinx)
        self.assertTrue(any(
            pred(PL_EMBED) and fn is hr.unwrap_photolinx
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))

    def test_resolve_url_routes_photolinx(self):
        fetch = self.scripted()
        with mock.patch.object(hr, "_cookie_jar_fetch",
                               lambda: fetch), mock.patch.object(
                                   hr, "http_request", fetch):
            verdict = hr.resolve_url(PL_EMBED)
        self.assertEqual(verdict["service"], "photolinx")
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["final_url"], PL_WORKERS_URL)

# ---------------------------------------------------------------------------
# upbolt (re-verify §5.12, 2026-12-09): desiserials episode player.
#
# Fixtures model the live Anupamaa 9 Dec 2026 episode: the embed page
# (200, 170,747 B) prints the signed HLS master in plain JS — no packed
# script — and the master (200, 1,692 B) carries 640x360 + 852x480
# renditions. The embed code below is the live one; it names a real
# episode's player, not a file. The signed token is invented (TESTTOKEN)
# and the issue epoch is synthetic — no live credential is reproduced.
# ---------------------------------------------------------------------------

UPBOLT_EMBED = "https://upbolt.to/emb-2s7yda5rl3ol"
UPBOLT_MASTER = ("https://s019.upbolt.to/hls2/01/00049/,0mo8tn4s0p3h_l,"
                 "0mo8tn4s0p3h_n,0mo8tn4s0p3h_h,.urlset/master.m3u8"
                 "?t=TESTTOKEN&s=1796780000&e=86400&v=51155854&i=0.3&sp=1000")
UPBOLT_VARIANT_360 = ("https://s019.upbolt.to/hls2/01/00049/0mo8tn4s0p3h_l/"
                      "index-v1-a1.m3u8?t=TESTTOKEN&s=1796780000&e=86400"
                      "&v=51155854&i=0.3&sp=1000")
UPBOLT_VARIANT_480 = ("https://s019.upbolt.to/hls2/01/00049/0mo8tn4s0p3h_n/"
                      "index-v1-a1.m3u8?t=TESTTOKEN&s=1796780000&e=86400"
                      "&v=51155854&i=0.3&sp=1000")
UPBOLT_EMBED_PAGE = (
    """<html><head><title>UpBolt</title></head><body>\n"""
    """<script>jwplayer("player").setup({sources: [{file:"""
    f'''"{UPBOLT_MASTER}"'''
    """}], tracks: [{file: "https://i.upbolt.to/2s7yda5rl3ol_sli.vtt", """
    """kind: "captions"}]});</script>\n"""
    """</body></html>""")
UPBOLT_MASTER_TEXT = (
    "#EXTM3U\n"
    "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=413282,RESOLUTION=640x360,"
    "FRAME-RATE=25.000,CODECS=\"avc1.64001e,mp4a.40.2\",VIDEO-RANGE=SDR\n"
    f"{UPBOLT_VARIANT_360}\n"
    "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=685023,RESOLUTION=852x480,"
    "FRAME-RATE=25.000,CODECS=\"avc1.64001e,mp4a.40.2\",VIDEO-RANGE=SDR\n"
    f"{UPBOLT_VARIANT_480}\n")


class TestUnwrapUpbolt(unittest.TestCase):
    def test_embed_shape_recognition(self):
        self.assertTrue(hr.is_upbolt_embed(UPBOLT_EMBED))
        self.assertTrue(hr.is_upbolt_embed(
            "https://www.upbolt.to/emb-0rcbfxpczw4c"))
        self.assertFalse(hr.is_upbolt_embed(
            "https://vkspeed.com/embed-szie0zx4uvis.html"))
        self.assertFalse(hr.is_upbolt_embed(UPBOLT_MASTER))
        self.assertFalse(hr.is_upbolt_embed(
            "https://upbolt.to/download/abc123"))

    def test_master_is_read_off_the_embed_page(self):
        self.assertEqual(hr.upbolt_master_url(UPBOLT_EMBED_PAGE),
                         UPBOLT_MASTER)
        self.assertEqual(hr.upbolt_master_url("<html></html>"), "")

    def test_subtitle_is_read_off_the_embed_page(self):
        self.assertEqual(hr.upbolt_subtitle_url(UPBOLT_EMBED_PAGE),
                         "https://i.upbolt.to/2s7yda5rl3ol_sli.vtt")
        self.assertEqual(hr.upbolt_subtitle_url("<html></html>"), "")

    def test_renditions_are_parsed_from_the_master(self):
        renditions = hr.upbolt_renditions(UPBOLT_MASTER_TEXT, UPBOLT_MASTER)
        self.assertEqual([r["label"] for r in renditions], ["360p", "480p"])
        self.assertEqual([r["url"] for r in renditions],
                         [UPBOLT_VARIANT_360, UPBOLT_VARIANT_480])
        self.assertTrue(all(
            r["mime"] == "application/vnd.apple.mpegurl" for r in renditions))

    def test_relative_variant_urls_resolve_against_the_master(self):
        text = ("#EXTM3U\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=413282,RESOLUTION=640x360\n"
                "0mo8tn4s0p3h_l/index-v1-a1.m3u8\n")
        renditions = hr.upbolt_renditions(text, UPBOLT_MASTER)
        self.assertEqual(len(renditions), 1)
        self.assertTrue(renditions[0]["url"].startswith(
            "https://s019.upbolt.to/hls2/01/00049/"))
        self.assertTrue(renditions[0]["url"].endswith(
            "0mo8tn4s0p3h_l/index-v1-a1.m3u8"))

    def test_full_chain_is_active(self):
        fetch = scripted_fetch({
            "upbolt.to/emb-2s7yda5rl3ol": (200, UPBOLT_EMBED_PAGE, {}),
            "s019.upbolt.to": (200, UPBOLT_MASTER_TEXT,
                               {"content-type":
                                "application/vnd.apple.mpegurl"}),
        })
        verdict = hr.unwrap_upbolt(UPBOLT_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(verdict["service"], "upbolt")
        self.assertEqual(verdict["final_url"], UPBOLT_MASTER)
        self.assertEqual(verdict["quality"], "480p")
        self.assertEqual([r["label"] for r in verdict["sources"]],
                         ["360p", "480p"])
        self.assertEqual(verdict["subtitles"],
                         [{"language": "subtitle",
                           "url": "https://i.upbolt.to/2s7yda5rl3ol_sli.vtt"}])
        self.assertAlmostEqual(verdict["expires_in"],
                               1796780000 + 86400 - time.time(), delta=5)
        self.assertEqual(verdict["signed_params"], ["e", "s", "t"])
        self.assertEqual(verdict["size_bytes"],
                         len(UPBOLT_MASTER_TEXT.encode("utf-8")))
        self.assertEqual(len(fetch.calls), 3)
        self.assertEqual(fetch.calls[1][1].get("Referer"), UPBOLT_EMBED)

    def test_embed_page_failure_shapes(self):
        for status, want in ((404, "dead"), (403, "blocked"), (500, "unknown")):
            with self.subTest(status=status):
                fetch = scripted_fetch(
                    {"upbolt.to/emb-": (status, b"", {})})
                verdict = hr.unwrap_upbolt(UPBOLT_EMBED, fetch=fetch)
                self.assertEqual(verdict["status"], want)

    def test_embed_page_without_a_master_is_unknown(self):
        fetch = scripted_fetch(
            {"upbolt.to/emb-": (200, "<html></html>", {})})
        verdict = hr.unwrap_upbolt(UPBOLT_EMBED, fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn("no HLS master", json.dumps(verdict["notes"]))
        self.assertEqual(len(fetch.calls), 1)

    def test_verify_off_extracts_without_probing(self):
        fetch = scripted_fetch(
            {"upbolt.to/emb-": (200, UPBOLT_EMBED_PAGE, {})})
        verdict = hr.unwrap_upbolt(UPBOLT_EMBED, fetch=fetch, verify=False)
        self.assertEqual(verdict["status"], "unverified")
        self.assertEqual(verdict["final_url"], UPBOLT_MASTER)
        self.assertEqual(len(fetch.calls), 1)

    def test_non_upbolt_url_is_refused_before_any_request(self):
        fetch = scripted_fetch({})
        verdict = hr.unwrap_upbolt(
            "https://vkspeed.com/embed-szie0zx4uvis.html", fetch=fetch)
        self.assertEqual(verdict["status"], "unknown")
        self.assertEqual(fetch.calls, [])

    def test_master_probe_failure_shapes(self):
        for status, want in ((404, "dead"), (403, "blocked")):
            with self.subTest(status=status):
                fetch = scripted_fetch({
                    "upbolt.to/emb-": (200, UPBOLT_EMBED_PAGE, {}),
                    "s019.upbolt.to": (status, b"", {}),
                })
                verdict = hr.unwrap_upbolt(UPBOLT_EMBED, fetch=fetch)
                self.assertEqual(verdict["status"], want)

    def test_dispatch_routes_by_shape_and_service(self):
        self.assertEqual(hr.resolver_for_service("upbolt"),
                         hr.unwrap_upbolt)
        self.assertTrue(any(
            pred(UPBOLT_EMBED) and fn is hr.unwrap_upbolt
            for _svc, pred, fn in hr.SERVICE_RESOLVERS))

    def test_alpn_openers_use_the_alpn_context(self):
        follow, _no_follow = hr._build_openers(hr._ALPN_CONTEXT)
        self.assertIs(hr._build_openers(hr._ALPN_CONTEXT)[0], follow)
        https = next(h for h in follow.handlers
                     if isinstance(h, urllib.request.HTTPSHandler))
        self.assertIs(https._context, hr._ALPN_CONTEXT)

    def test_default_fetch_goes_through_the_alpn_context(self):
        seen = []

        def recorder(url, headers=None, timeout=None, method="GET",
                     follow=True, data=None, transport_retries=None,
                     context=None):
            seen.append(context)
            if "upbolt.to/emb-" in url:
                return (200, UPBOLT_EMBED_PAGE,
                        {"content-type": "text/html"}, url)
            return (200, UPBOLT_MASTER_TEXT,
                    {"content-type": "application/vnd.apple.mpegurl"}, url)

        with mock.patch.object(hr, "_http_request_urllib",
                               side_effect=recorder):
            verdict = hr.unwrap_upbolt(UPBOLT_EMBED)
        self.assertEqual(verdict["status"], "active")
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(c is hr._ALPN_CONTEXT for c in seen))


if __name__ == "__main__":
    unittest.main()
