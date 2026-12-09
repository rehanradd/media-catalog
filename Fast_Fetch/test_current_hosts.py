#!/usr/bin/env python3
"""Fast_Fetch/test_current_hosts.py — offline tests for the modiplay unwrap.

Covers ``current_hosts._unwrap_modiplay`` after the 2026-11-21 fix: the
embed page lists 2-3 servers and every listed server is tried in
preference order (streamhg, vidrift/bingr, vidara). The fixtures are the
measured live shapes (Oracle VM probes, 2026-11-21):

- streamhg proxy page carries ``/stream_proxy.php?url=...master.m3u8``
  (vibuxer master, 200 application/vnd.apple.mpegurl, 480p + 720p).
- vidrift/bingr proxy page is a ~5 KB iframe wrapper
  (``<iframe src="https://embed.vidrift.net/embed/movie/11667">``) — the
  old direct-orion regex never matched it, so the branch always ended
  "shell_unverified". The iframe chain is what unwrap_cineverse uses.
- vidara: ``POST https://vidara.to/api/stream`` with a JSON body
  ``{"filecode": code}`` answers 200 with a signed HLS master in
  ``streaming_url``; a form-encoded body answers 400.
- vidrift TV embeds answer ``"orionStreams":null`` — no_streams, honest.

Hubdrive + megaup (2026-11-21, port of nurlresolver hubdrive.ts /
megaup.ts, MIT) — fixtures are the measured live shapes (Oracle VM
probes, 2026-11-21):

- hubdrive: GET ``/file/<id>`` answers 200 (real title, ajax.php in the
  page) after a .pics -> .blog redirect and sets NO cookies; POST
  ``/ajax.php?ajax=direct-download`` form ``id`` with
  ``X-Requested-With`` answers 200 JSON ``{"code": 408, "title":
  "Direct Download Unavailable", ...}`` without the login
  HUBDRIVE_CRYPT cookie — the cookie is a browser-login credential, so
  the resolver reads it from RADD_HUBDRIVE_CRYPT and fails
  "hubdrive_needs_cookie" without it, never dead. The happy path
  (code "200" + file page -> .btn-primary href) is fixture-only.
- megaup: the file page carries ``class='btn btn-default' href='...'``;
  after a 6 s wait the button is followed without redirects and the
  Location header is the file; a page landing on error.html is a
  removed file ("dead_file"). megaup.net resets the connection from
  Oracle egress (megaup.mobi fails TLS), so the chain is unproven live.

HubCDN (2026-11-23, hdhubs4u.pro gateway) — fixtures are the measured live
shapes (Oracle VM probes, 2026-11-23, The Raid 2026 720p-HEVC):

- the cloud page renders 8 /l.php buttons (4 routes x 2 labels); five
  share the SAME Google href, so 8 buttons are 4 unique hops.
- each hop GETs /l.php?file=...&token=...&id=... and 302s immediately
  to the real host — no wait, no dl_token (the click dance is browser
  UX only). One pointer fans out to four mirrors: public R2
  (pub-*.r2.dev, unsigned, permanent on a proven bucket only — DOC-01
  2026-11-24: per-bucket, fresh buckets 403), Google direct (token rotates,
  short-lived), Gofile, Telegram.
- hubcdn.io rate-limits (~25 rapid requests trip "Too Many Requests"),
  so the unwrap paces its requests; the pacing test freezes the clock
  instead of waiting.

No network, stdlib only.

VidBolt (2026-11-23, WARP crack): GET
``https://vidbolt.xyz/api/resolve?type=movie&id=<tmdb>&hevc=0`` (TV:
``type=tv&id=<tmdb>&season=<s>&episode=<e>&hevc=0``) with Referer the
movie/TV page answers 200 with live stream JSON — ``{"stream":
{"server": "quasar", "sources": [{"url": ".../index_287.m3u8?Expires=...
&Signature=...", "kind": "hls", "quality": "1080p", "language":
"Hindi"}, ...]}}``. The query shape is read live off the page JS
(``var q="type=movie&id=11667"`` / ``var q="type=tv&id=133064&season=1
&episode=1"``), so the resolver builds the resolve URL straight from
the saved link with no page fetch; an unknown shape falls back to the
page-fetch + ``var q`` path. The URLs are signed (Expires + Signature),
so every resolve fetches fresh. Fixture signatures are redacted
placeholders — the shape (hosts, kinds, qualities, server) is the
measured live capture (/tmp/warp-vb-resolve2.json, Oracle VM).

fastdl hop-skip (2026-12-09, netcap rollout §5): the embed page mints
the direct file address as ``dl.php?link=<googleusercontent URL>`` —
as a 3xx Location in a browser session, or as ``var reurl`` in the embed
page itself (server-side probe, 2026-12-09: the embed answers 200 with
the reurl and no redirect). Either way the dl.php landing page is never
fetched. Fixture googleusercontent addresses are obvious fakes, not live
mints; the minted URL itself is never fetched in any test (the host
ignores Range and answers 200 with the whole file).
movieshub session-bound resolve (2026-12-09, netcap rollout §6): the
page JS calls ``GET /api/public/resolve?file1=<hash>&host=<host>`` with
``X-Forwarded-Host`` + the page as Referer, after a page load in the
same session. A bare curl of the same endpoint 404s — the hash is NOT
stale, the call is session-bound. The resolve lands on a turboembed
player page, not media, so no probe ever runs on it: resolve_copy
reports "embed_only" with the address preserved. Fixture hashes and
turboembed codes are obvious fakes, never live values.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import current_hosts
from current_hosts import FetchResult

ORIGIN = "https://rozgarlelo.modiplay.xyz"
EMBED_MOVIE = f"{ORIGIN}/embed/tmdb/movie?id=11667"
EMBED_TV = f"{ORIGIN}/embed/tmdb/tv?id=133064&s=1&e=1"

EMBED_BOTH = (
    '<div class="servers">'
    '<a href="/proxy.php?p=streamhg&c=mt1vad6ck0ad&title=x">StreamHG</a>'
    '<a href="/proxy.php?p=vidrift&c=11667%3Amovie%3A0%3A0">Vidrift</a>'
    "</div>"
)
EMBED_VIDRIFT_ONLY = (
    '<div class="servers">'
    '<a href="/proxy.php?p=vidrift&c=11667%3Amovie%3A0%3A0">Vidrift</a>'
    "</div>"
)
EMBED_BINGR_ONLY = (
    '<div class="servers">'
    '<a href="/proxy.php?p=bingr&c=11667%3Amovie%3A0%3A0">Bingr</a>'
    "</div>"
)
EMBED_VIDARA_FIRST = (
    '<div class="servers">'
    '<a href="/proxy.php?p=vidara&c=g7qSga8egu3vZ">Vidara</a>'
    '<a href="/proxy.php?p=vidrift&c=133064%3Atv%3A1%3A1">Vidrift</a>'
    "</div>"
)
EMBED_UNKNOWN = (
    '<div class="servers">'
    '<a href="/proxy.php?p=zzq&c=abc123">Unknown</a>'
    "</div>"
)
EMBED_NO_SERVERS = "<html><body>No servers listed here.</body></html>"

STREAMHG_PROXY = (
    '<script>var player="x";</script>'
    '<a href="/stream_proxy.php?url=https%3A%2F%2Fvibuxer.com%2Fstream%2F'
    '1b2SjdrPgimpA7TT9Zzddw%2Fkjhhiuahiuhgihdf%2F1795243059%2F76192645%2F'
    'master.m3u8&ref=https%3A%2F%2Fvibuxer.com%2Fe%2Fmt1vad6ck0ad'
    '&tok=2386d64a">play</a>'
)
VIDRIFT_WRAPPER = (
    '<html><body><iframe src="https://embed.vidrift.net/embed/movie/11667" '
    'width="100%" height="100%"></iframe></body></html>'
)
VIDRIFT_EMBED = (
    '<html><head><script>var cfg = {"orionStreams":['
    '{"url":"/api/orion/abc123/master.m3u8","quality":"1080p"},'
    '{"url":"/api/orion/def456/master.m3u8","quality":"720p"}]};</script>'
    "</head></html>"
)
VIDRIFT_TV_EMPTY = (
    '<html><head><script>var cfg = {"orionStreams":null};</script></head></html>'
)
VIDARA_API = json.dumps({
    "default_sub_lang": "English",
    "filecode": "g7qSga8egu3vZ",
    "streaming_url": ("https://s10-5042yyg.s1q2105.com/hls/"
                      "hus4QuNjZmFPGlcTlVntWFU9Q2y9IIsV/master.m3u8?token=T"),
    "subtitles": [],
})

STREAMHG_PROXY_URL = (f"{ORIGIN}/proxy.php?p=streamhg&c=mt1vad6ck0ad"
                      f"&title=x&site_ref=&noredirect=1")
VIDRIFT_PROXY_URL = (f"{ORIGIN}/proxy.php?p=vidrift&c=11667%3Amovie%3A0%3A0"
                     f"&title=x&noredirect=1")
BINGR_PROXY_URL = (f"{ORIGIN}/proxy.php?p=bingr&c=11667%3Amovie%3A0%3A0"
                   f"&title=x&noredirect=1")
VIDRIFT_EMBED_URL = "https://embed.vidrift.net/embed/movie/11667"
VIDARA_API_URL = "https://vidara.to/api/stream"

VIDBOLT_MOVIE_URL = "https://vidbolt.xyz/movie/11667"
VIDBOLT_MOVIE_RESOLVE = ("https://vidbolt.xyz/api/resolve?type=movie"
                         "&id=11667&hevc=0")
VIDBOLT_TV_URL = "https://vidbolt.xyz/tv/1396/1/1"
VIDBOLT_TV_RESOLVE = ("https://vidbolt.xyz/api/resolve?type=tv&id=1396"
                      "&season=1&episode=1&hevc=0")
VIDBOLT_EMBED_URL = "https://vidbolt.xyz/embed/11667"
VIDBOLT_EMBED_Q_RESOLVE = "https://vidbolt.xyz/api/resolve?type=movie&id=11667"
# Stream JSON shape from the live WARP capture /tmp/warp-vb-resolve2.json
# (movie 11667, server quasar: 2 HLS + 2 mp4). Signature values are
# redacted placeholders; the live URLs are signed and expire.
VIDBOLT_STREAM = json.dumps({
    "stream": {
        "server": "quasar",
        "sources": [
            {"url": ("https://img1.hscow.com/hls_mps/272726923fa4a6c5949f7a0aeefcd"
                     "8e5d6dab598/720/index_287.m3u8?Expires=1795402837"
                     "&KeyName=Signature&Signature=SIGNATURE"),
             "kind": "hls", "quality": "1080p", "language": "Hindi"},
            {"url": ("https://img1.fcxmb.com/hls_mps/272726923fa4a6c5949f7a0aeefcd"
                     "8e5d6dab598/480/index_266.m3u8?Expires=1795402837"
                     "&KeyName=Signature&Signature=SIGNATURE"),
             "kind": "hls", "quality": "1080p", "language": "Hindi"},
            {"url": ("https://scraper.vidbolt.xyz/proxy/segment/"
                     "aHR0cHM6Ly9leGFtcGxlLmNvbS92aWRlby0xMDgwcC5tcDQ="),
             "kind": "mp4", "quality": "1080p", "language": None},
            {"url": ("https://scraper.vidbolt.xyz/proxy/segment/"
                     "aHR0cHM6Ly9leGFtcGxlLmNvbS92aWRlby03MjBwLm1wNA=="),
             "kind": "mp4", "quality": "720p", "language": None},
        ],
    },
})
VIDBOLT_TV_STREAM = json.dumps({
    "stream": {
        "server": "orion",
        "sources": [
            {"url": ("https://img1.hscow.com/hls_mps/272726923fa4a6c5949f7a0aeefcd"
                     "8e5d6dab598/720/index_287.m3u8?Expires=1795402837"
                     "&KeyName=Signature&Signature=SIGNATURE"),
             "kind": "hls", "quality": "1080p", "language": "Hindi"},
        ],
    },
})
VIDBOLT_EMBED_PAGE = ('<html><head><script>var q="type=movie&id=11667";'
                      "</script></head></html>")


def _json(body: str, status: int = 200) -> FetchResult:
    return FetchResult(status=status, content_type="application/json",
                       body=body.encode())


def _html(body: str, status: int = 200, final_url: str = "",
          set_cookies: list | None = None) -> FetchResult:
    return FetchResult(status=status, content_type="text/html",
                       body=body.encode(), final_url=final_url,
                       set_cookies=set_cookies)


def _ok_probe(url, referer, kind):
    return {"ok": True, "kind": kind or "playlist",
            "mime": "application/vnd.apple.mpegurl", "size": None,
            "resumable": False, "renditions": [(1280, 720)],
            "failure": None}


def _ok_file_probe(url, referer, kind):
    return {"ok": True, "kind": "file",
            "mime": "video/x-matroska", "size": 123456,
            "resumable": True, "renditions": [], "failure": None}


# --- VidHide family (EarnVids + StreamHG, H3 2026-12-09) -------------------
# All values are FAKE — the shape is the measured live shape, the tokens
# are not. The packer below builds the packed block the player ships.
EV_EMBED_URL = "https://callistanise.com/embed/fakecode01"
EV_ENTRY_URL = "https://minochinos.com/embed/fakecode01"
SHG_EMBED_URL = "https://hanerix.com/e/fakecode02"

_VIDHIDE_HLS2 = ("https://TOKENFAKE01.cdn-example.com/hls2/01/08855/"
                 "CODEFAKE01_,l,n,h,.urlset/master.m3u8?t=SIGFAKE02"
                 "&start=1796783100&end=129600&f=44276834&srv=SRVFAKE01")
_VIDHIDE_HLS3 = "https://example.com/hls3/master.m3u8"
_VIDHIDE_HLS4 = "/stream/SIGFAKE01/HASHFAKE01/1796826300/44276834/master.m3u8"
_VIDHIDE_PLAIN = (
    'var links={"hls4":"' + _VIDHIDE_HLS4 + '",'
    '"hls3":"' + _VIDHIDE_HLS3 + '",'
    '"hls2":"' + _VIDHIDE_HLS2 + '"};'
)
_VIDHIDE_WORDS = ["links", "hls4", "hls3", "hls2", "stream", "master", "m3u8",
                  "https", "cdn", "example", "com", "urlset", "var"]


def _pack_vidhide_page(hls2=_VIDHIDE_HLS2):
    """Pack ``_VIDHIDE_PLAIN`` the way the player ships it (Dean Edwards
    p,a,c,k packer, base 36). ``hls2=None`` drops the hls2 tier."""
    source = _VIDHIDE_PLAIN
    if hls2 is None:
        source = source.replace(',"hls2":"' + _VIDHIDE_HLS2 + '"', "")
    payload = source
    for i, word in enumerate(_VIDHIDE_WORDS):
        payload = payload.replace(word, "\x00%d\x00" % i)
    for i in range(len(_VIDHIDE_WORDS)):
        payload = payload.replace("\x00%d\x00" % i,
                                  current_hosts._b36(i, 36))
    return ("eval(function(p,a,c,k,e,d){while(c--)if(k[c])p=p.replace("
            "new RegExp('\\\\b'+c.toString(a)+'\\\\b','g'),k[c]);return p}"
            "('%s',36,%d,'%s'.split('|'))"
            % (payload, len(_VIDHIDE_WORDS), "|".join(_VIDHIDE_WORDS)))


class StubFetch:
    """URL -> FetchResult map; records every call (url, kwargs)."""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def __call__(self, url, referer=None, method="GET", range_bytes=None,
                 data=None, json_data=None, timeout=None, cookies=None,
                 headers=None, follow_redirects=True):
        self.calls.append((url, {"referer": referer, "method": method,
                                 "data": data, "json_data": json_data,
                                 "cookies": cookies, "headers": headers,
                                 "follow_redirects": follow_redirects}))
        return self.mapping.get(url, FetchResult(status=404))


class ModiplayUnwrapTests(unittest.TestCase):
    def test_streamhg_chain(self):
        fetch = StubFetch({EMBED_MOVIE: _html(EMBED_BOTH),
                           STREAMHG_PROXY_URL: _html(STREAMHG_PROXY)})
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "streamhg")
        self.assertEqual(len(cands), 1)
        self.assertIn("/stream_proxy.php?url=", cands[0]["url"])
        self.assertIn("master.m3u8", cands[0]["url"])

    def test_streamhg_preferred_over_vidrift(self):
        # Both servers listed; the preferred one wins and the vidrift
        # proxy is never fetched.
        fetch = StubFetch({EMBED_MOVIE: _html(EMBED_BOTH),
                           STREAMHG_PROXY_URL: _html(STREAMHG_PROXY)})
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertIsNone(failure)
        self.assertEqual(backend, "streamhg")
        self.assertNotIn(VIDRIFT_PROXY_URL,
                         [c[0] for c in fetch.calls])

    def test_streamhg_failure_falls_through_to_vidrift(self):
        # streamhg proxy 403s; the vidrift sibling still resolves.
        fetch = StubFetch({
            EMBED_MOVIE: _html(EMBED_BOTH),
            STREAMHG_PROXY_URL: _html("", status=403),
            VIDRIFT_PROXY_URL: _html(VIDRIFT_WRAPPER),
            VIDRIFT_EMBED_URL: _html(VIDRIFT_EMBED),
        })
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "vidrift")
        self.assertEqual(cands[0]["url"],
                         "https://embed.vidrift.net/api/orion/abc123/master.m3u8")

    def test_vidrift_iframe_chain(self):
        fetch = StubFetch({
            EMBED_MOVIE: _html(EMBED_VIDRIFT_ONLY),
            VIDRIFT_PROXY_URL: _html(VIDRIFT_WRAPPER),
            VIDRIFT_EMBED_URL: _html(VIDRIFT_EMBED),
        })
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "vidrift")
        self.assertEqual(len(cands), 2)
        self.assertTrue(cands[0]["url"].endswith("/master.m3u8"))

    def test_bingr_wrapper_is_the_same_vidrift_chain(self):
        fetch = StubFetch({
            EMBED_MOVIE: _html(EMBED_BINGR_ONLY),
            BINGR_PROXY_URL: _html(VIDRIFT_WRAPPER),
            VIDRIFT_EMBED_URL: _html(VIDRIFT_EMBED),
        })
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "vidrift")
        self.assertTrue(cands[0]["url"].endswith("/master.m3u8"))

    def test_vidrift_tv_embed_has_no_streams(self):
        # The TV wrapper iframe points at the tv embed, not the movie one.
        fetch = StubFetch({
            EMBED_TV: _html(EMBED_VIDRIFT_ONLY),
            VIDRIFT_PROXY_URL: _html(
                '<iframe src="https://embed.vidrift.net/embed/tv/133064/1/1">'),
            "https://embed.vidrift.net/embed/tv/133064/1/1":
                _html(VIDRIFT_TV_EMPTY),
        })
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_TV, fetch)
        self.assertEqual(cands, [])
        self.assertEqual(failure, "no_streams")

    def test_vidara_chain_posts_json(self):
        fetch = StubFetch({
            EMBED_TV: _html(EMBED_VIDARA_FIRST),
            VIDARA_API_URL: _html(VIDARA_API),
        })
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_TV, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "vidara")
        self.assertEqual(len(cands), 1)
        self.assertIn("s1q2105.com/hls/", cands[0]["url"])
        self.assertIn("master.m3u8", cands[0]["url"])
        api_calls = [c for c in fetch.calls if c[0] == VIDARA_API_URL]
        self.assertEqual(len(api_calls), 1)
        self.assertEqual(api_calls[0][1]["method"], "POST")
        self.assertEqual(api_calls[0][1]["json_data"],
                         {"filecode": "g7qSga8egu3vZ"})
        self.assertIsNone(api_calls[0][1]["data"])

    def test_vidara_failure_falls_through_to_vidrift(self):
        fetch = StubFetch({
            EMBED_TV: _html(EMBED_VIDARA_FIRST),
            VIDARA_API_URL: _html(
                '{"error":"Missing or invalid filecode"}', status=400),
        })
        # vidrift sibling fails too (tv embed, no streams) — the reported
        # failure is the preferred server's (vidrift's, tried first),
        # not the fallback's.
        fetch.mapping[
            f"{ORIGIN}/proxy.php?p=vidrift&c=133064%3Atv%3A1%3A1"
            f"&title=x&noredirect=1"] = _html(
            '<iframe src="https://embed.vidrift.net/embed/tv/133064/1/1">')
        fetch.mapping["https://embed.vidrift.net/embed/tv/133064/1/1"] = (
            _html(VIDRIFT_TV_EMPTY))
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_TV, fetch)
        self.assertEqual(cands, [])
        self.assertEqual((backend, failure), ("vidrift", "no_streams"))

    def test_unknown_server_is_unsupported_not_dead(self):
        fetch = StubFetch({EMBED_MOVIE: _html(EMBED_UNKNOWN)})
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("modiplay", [], "unsupported_server"))

    def test_no_proxy_links_is_unverified(self):
        fetch = StubFetch({EMBED_MOVIE: _html(EMBED_NO_SERVERS)})
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("modiplay", [], "unverified"))

    def test_embed_403_is_blocked(self):
        fetch = StubFetch({EMBED_MOVIE: _html("", status=403)})
        backend, cands, failure = current_hosts._unwrap_modiplay(
            EMBED_MOVIE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("modiplay", [], "blocked"))


class ModiplayResolveCopyTests(unittest.TestCase):
    def test_resolve_copy_vidrift_only_movie(self):
        fetch = StubFetch({
            EMBED_MOVIE: _html(EMBED_VIDRIFT_ONLY),
            VIDRIFT_PROXY_URL: _html(VIDRIFT_WRAPPER),
            VIDRIFT_EMBED_URL: _html(VIDRIFT_EMBED),
        })
        res = current_hosts.resolve_copy(EMBED_MOVIE, fetch=fetch,
                                         probe=_ok_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "vidrift")
        self.assertIn("/api/orion/abc123/master.m3u8", res["url"])

    def test_resolve_copy_vidara_tv(self):
        fetch = StubFetch({
            EMBED_TV: _html(EMBED_VIDARA_FIRST),
            VIDARA_API_URL: _html(VIDARA_API),
        })
        res = current_hosts.resolve_copy(EMBED_TV, fetch=fetch,
                                         probe=_ok_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "vidara")
        self.assertIn("s1q2105.com/hls/", res["url"])


class VidaraBackendRegistryTests(unittest.TestCase):
    def test_vidara_is_a_stage1_backend(self):
        self.assertIn("vidara", current_hosts.STAGE1_BACKENDS)
        self.assertEqual(current_hosts.INDEPENDENCE_GROUP["vidara"],
                         "vidara")
        self.assertIn("vidara", current_hosts.WATCH_PREFERENCE)


# ── hubdrive + megaup (2026-11-21) ───────────────────────────────────────────

HD_SAVED = "https://hubdrive.pics/file/2194260094"
HD_FINAL = "https://hubdrive.blog/file/2194260094"
HD_AJAX = "https://hubdrive.blog/ajax.php?ajax=direct-download"
HD_FILE_PAGE_URL = "https://hubdrive.blog/download/2194260094"
HD_CDN = "https://cdn.example.com/Kingsman.mkv"
HD_PAGE = (
    "<html><head><title>HubDrive | Kingsman.The.Secret.Service.2014.480p"
    ".BluRay.Hindi.English.DD2.0.x264.ESubs.mkv</title></head><body>"
    '<form action="/ajax.php?ajax=direct-download">direct-download</form>'
    "</body></html>"
)
HD_AJAX_OK = json.dumps({"code": "200", "file": HD_FILE_PAGE_URL})
# Verbatim measured answer without the login cookie (Oracle VM, 2026-11-21).
HD_AJAX_408 = json.dumps({
    "code": 408, "title": "Direct Download Unavailable",
    "file": ("We couldn't generate a direct download link. "
             "Please try another download method."),
})
HD_FILE_PAGE = (
    '<div class="card-body"><a class="card-body btn-primary" '
    f'href="{HD_CDN}">Download</a></div>'
)
HD_FILE_PAGE_REVERSED = (
    '<div class="card-body"><a href="'
    f'{HD_CDN}" class="btn btn-primary">Download</a></div>'
)

MU_SAVED = ("https://megaup.net/34cd8461f0137ef599d99e1843705c88/"
            "Girl_Interrupted_(1999).mkv")
MU_BUTTON = "https://megaup.net/dl/abc123"
MU_CDN = "https://cdn.example.com/Girl_Interrupted.mkv"
MU_PAGE = (
    "<html><body><a class='btn btn-default' "
    f"href='{MU_BUTTON}'>Download</a></body></html>"
)


class HubdriveUnwrapTests(unittest.TestCase):
    def setUp(self):
        # The env cookie must not leak between tests.
        self._saved_env = os.environ.pop("RADD_HUBDRIVE_CRYPT", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._saved_env is None:
            os.environ.pop("RADD_HUBDRIVE_CRYPT", None)
        else:
            os.environ["RADD_HUBDRIVE_CRYPT"] = self._saved_env

    def _happy_fetch(self):
        return StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_OK),
            HD_FILE_PAGE_URL: _html(HD_FILE_PAGE,
                                   final_url=HD_FILE_PAGE_URL),
        })

    def test_happy_path_with_explicit_cookie(self):
        fetch = self._happy_fetch()
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch, cookies={"HUBDRIVE_CRYPT": "test-cookie"})
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "hubdrive")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["url"], HD_CDN)
        self.assertEqual(cands[0]["kind_hint"], "file")
        self.assertEqual(cands[0]["referer"], HD_FILE_PAGE_URL)
        ajax_calls = [c for c in fetch.calls if c[0] == HD_AJAX]
        self.assertEqual(len(ajax_calls), 1)
        self.assertEqual(ajax_calls[0][1]["method"], "POST")
        self.assertEqual(ajax_calls[0][1]["data"], {"id": "2194260094"})
        self.assertEqual(ajax_calls[0][1]["headers"]["X-Requested-With"],
                         "XMLHttpRequest")
        self.assertEqual(ajax_calls[0][1]["cookies"]["HUBDRIVE_CRYPT"],
                         "test-cookie")

    def test_env_cookie_is_read_when_no_cookie_arg(self):
        os.environ["RADD_HUBDRIVE_CRYPT"] = "env-crypt-value"
        fetch = self._happy_fetch()
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch)
        self.assertIsNone(failure, (backend, failure))
        ajax_calls = [c for c in fetch.calls if c[0] == HD_AJAX]
        self.assertEqual(ajax_calls[0][1]["cookies"]["HUBDRIVE_CRYPT"],
                         "env-crypt-value")

    def test_ajax_408_without_cookie_is_needs_cookie(self):
        # Measured live shape: no login cookie -> 408, and the copy is
        # an unmet requirement, never a dead file. The file page is
        # never fetched.
        fetch = StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_408),
        })
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("hubdrive", [], "hubdrive_needs_cookie"))
        self.assertEqual(len(fetch.calls), 2)

    def test_ajax_408_with_cookie_is_unverified(self):
        fetch = StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_408),
        })
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch, cookies={"HUBDRIVE_CRYPT": "stale-cookie"})
        self.assertEqual((backend, cands, failure),
                         ("hubdrive", [], "hubdrive_unverified"))

    def test_non_numeric_file_id_is_unverified(self):
        fetch = StubFetch({
            "https://hubdrive.blog/file/abc": _html(
                HD_PAGE, final_url="https://hubdrive.blog/file/abc"),
        })
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            "https://hubdrive.blog/file/abc", fetch)
        self.assertEqual((backend, cands, failure),
                         ("hubdrive", [], "unverified"))
        self.assertEqual(len(fetch.calls), 1)

    def test_page_403_is_blocked(self):
        fetch = StubFetch({HD_SAVED: _html("", status=403)})
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("hubdrive", [], "blocked"))

    def test_file_page_without_button_is_unverified(self):
        fetch = StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_OK),
            HD_FILE_PAGE_URL: _html("<html><body>No link here.</body></html>",
                                   final_url=HD_FILE_PAGE_URL),
        })
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch, cookies={"HUBDRIVE_CRYPT": "test-cookie"})
        self.assertEqual((backend, cands, failure),
                         ("hubdrive", [], "hubdrive_unverified"))

    def test_btn_primary_attribute_order(self):
        fetch = StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_OK),
            HD_FILE_PAGE_URL: _html(HD_FILE_PAGE_REVERSED,
                                   final_url=HD_FILE_PAGE_URL),
        })
        backend, cands, failure = current_hosts._unwrap_hubdrive(
            HD_SAVED, fetch, cookies={"HUBDRIVE_CRYPT": "test-cookie"})
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], HD_CDN)


class MegaupUnwrapTests(unittest.TestCase):
    def test_happy_path(self):
        slept = []

        def fake_sleep(seconds):
            slept.append(seconds)

        fetch = StubFetch({
            MU_SAVED: _html(MU_PAGE, final_url=MU_SAVED),
            MU_BUTTON: FetchResult(status=302,
                                   headers={"location": MU_CDN}),
        })
        backend, cands, failure = current_hosts._unwrap_megaup(
            MU_SAVED, fetch, sleep=fake_sleep)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "megaup")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["url"], MU_CDN)
        self.assertEqual(cands[0]["kind_hint"], "file")
        self.assertEqual(cands[0]["referer"], MU_SAVED)
        self.assertEqual(slept, [6.0])
        button_calls = [c for c in fetch.calls if c[0] == MU_BUTTON]
        self.assertEqual(len(button_calls), 1)
        self.assertFalse(button_calls[0][1]["follow_redirects"])

    def test_error_html_is_dead_file(self):
        fetch = StubFetch({
            MU_SAVED: _html("<html><body>File has been removed due to "
                            "inactivity.</body></html>",
                            final_url="https://megaup.net/error.html"),
        })
        backend, cands, failure = current_hosts._unwrap_megaup(
            MU_SAVED, fetch, sleep=lambda s: None)
        self.assertEqual((backend, cands, failure),
                         ("megaup", [], "dead_file"))
        self.assertEqual(len(fetch.calls), 1)

    def test_no_button_is_unverified(self):
        fetch = StubFetch({
            MU_SAVED: _html("<html><body>No download button.</body></html>",
                            final_url=MU_SAVED),
        })
        backend, cands, failure = current_hosts._unwrap_megaup(
            MU_SAVED, fetch, sleep=lambda s: None)
        self.assertEqual((backend, cands, failure),
                         ("megaup", [], "unverified"))

    def test_button_without_location_is_unverified(self):
        fetch = StubFetch({
            MU_SAVED: _html(MU_PAGE, final_url=MU_SAVED),
            MU_BUTTON: _html("<html><body>wait...</body></html>"),
        })
        backend, cands, failure = current_hosts._unwrap_megaup(
            MU_SAVED, fetch, sleep=lambda s: None)
        self.assertEqual((backend, cands, failure),
                         ("megaup", [], "unverified"))

    def test_page_403_is_blocked(self):
        fetch = StubFetch({MU_SAVED: _html("", status=403)})
        backend, cands, failure = current_hosts._unwrap_megaup(
            MU_SAVED, fetch, sleep=lambda s: None)
        self.assertEqual((backend, cands, failure),
                         ("megaup", [], "blocked"))


class FastdlHopskipTests(unittest.TestCase):
    """fastdl hop-skip (netcap rollout §5, 2026-12-09).

    The embed page mints the direct file address as
    ``dl.php?link=<googleusercontent URL>`` — as a 3xx Location in a
    browser session, or as ``var reurl`` in the embed page itself
    (server-side probe, 2026-12-09: the embed answers 200 with the
    reurl and no redirect). Either way the dl.php landing page is never
    fetched. Fixture googleusercontent addresses are obvious fakes, not
    live mints; the minted URL itself is never fetched in any test (the
    host ignores Range and answers 200 with the whole file)."""

    EMBED = "https://fastdl.beer/embed.php?download=hopskip1"
    EMBED_OLD = "https://fastdl.beer/embed?download=hopskip2"
    DL_PAGE = "https://fastdl.beer/dl.php"
    GU = "https://video-downloads.googleusercontent.com/TESTFIXTURE-hopskip"
    DL_LINK = ("https://fastdl.beer/dl.php?link=" + GU)

    def _page(self, body):
        return ('<html><head><title>redirecting ...</title></head><body>'
                '<script>var reurl = "' + self.DL_LINK + '";</script>'
                '</body></html>') if body == "reurl" else body

    def test_embed_302_location_skips_dlphp_page(self):
        fetch = StubFetch({
            self.EMBED: FetchResult(status=302,
                                    headers={"location": self.DL_LINK}),
        })
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "fastdl-beer")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(cands[0]["kind_hint"], "file")
        # One fetch, no-redirect, and the landing page was never asked for.
        self.assertEqual(len(fetch.calls), 1)
        self.assertFalse(fetch.calls[0][1]["follow_redirects"])
        self.assertNotIn("dl.php", fetch.calls[0][0])

    def test_embed_200_reurl_uses_fetched_page_once(self):
        fetch = StubFetch({self.EMBED: _html(self._page("reurl"))})
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(len(fetch.calls), 1)
        self.assertFalse(fetch.calls[0][1]["follow_redirects"])

    def test_embed_302_without_link_falls_back_to_followed_fetch(self):
        seen = []

        def fetch(url, referer=None, follow_redirects=True, **_kw):
            seen.append((url, follow_redirects))
            if not follow_redirects:
                return FetchResult(status=302,
                                   headers={"location": self.DL_PAGE})
            return _html(self._page("reurl"))

        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(seen, [(self.EMBED, False), (self.EMBED, True)])

    def test_embed_200_bare_google_url_resolves(self):
        page = ('<html><body><a href="' + self.GU + '">Download</a>'
                '</body></html>')
        fetch = StubFetch({self.EMBED: _html(page)})
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(len(fetch.calls), 1)

    def test_embed_200_without_reurl_is_unverified(self):
        fetch = StubFetch({self.EMBED: _html("<html><body>empty</body></html>")})
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("fastdl-beer", [], "unverified"))
        self.assertEqual(len(fetch.calls), 1)

    def test_embed_403_is_blocked(self):
        fetch = StubFetch({self.EMBED: _html("", status=403)})
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("fastdl-beer", [], "blocked"))

    def test_dlphp_saved_url_uses_followed_fetch(self):
        # A saved dl.php page is not an embed URL: the old followed
        # fetch + var-reurl parse still applies, unchanged.
        fetch = StubFetch({self.DL_PAGE: _html(self._page("reurl"))})
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.DL_PAGE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(len(fetch.calls), 1)
        self.assertTrue(fetch.calls[0][1]["follow_redirects"])

    def test_old_embed_form_hopskip(self):
        fetch = StubFetch({
            self.EMBED_OLD: FetchResult(
                status=302, headers={"location": self.DL_LINK}),
        })
        backend, cands, failure = current_hosts._unwrap_fastdl(
            self.EMBED_OLD, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], self.GU)
        self.assertEqual(len(fetch.calls), 1)

    def test_resolve_copy_probes_only_the_minted_url(self):
        probed = []

        def probe(url, referer, kind):
            probed.append((url, kind))
            return {"ok": True, "kind": "file", "mime": "video/mp4",
                    "size": 1234, "resumable": False, "renditions": [],
                    "failure": None}

        fetch = StubFetch({
            self.EMBED: FetchResult(status=302,
                                    headers={"location": self.DL_LINK}),
        })
        result = current_hosts.resolve_copy(self.EMBED, fetch=fetch,
                                            probe=probe)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("url"), self.GU)
        self.assertEqual(probed, [(self.GU, "file")])
        self.assertEqual(len(fetch.calls), 1)
class MovieshubSessionResolveTests(unittest.TestCase):
    """movieshub session-bound resolve (netcap rollout §6, 2026-12-09).

    The page JS calls ``GET /api/public/resolve?file1=<hash>&host=<host>``
    with ``X-Forwarded-Host`` + the page as Referer, after a page load
    in the same session. A bare curl of the same endpoint 404s — the
    hash is NOT stale, the call is session-bound. The resolve lands on
    a turboembed player page, not media, so no probe ever runs on it:
    resolve_copy reports "embed_only" with the address preserved.
    Fixture hashes and turboembed codes are obvious fakes, never live
    values."""

    PAGE = "https://movieshub.rpmplay.xyz/#f4k3h4sh9"
    RESOLVE = ("https://movieshub.rpmplay.xyz/api/public/resolve"
               "?file1=f4k3h4sh9&host=movieshub.rpmplay.xyz")
    TURBO = "https://turboembed.com/t3stc0de"

    def _resolve_json(self, url=TURBO):
        return json.dumps({"ok": True, "url": url, "host1": "rpm",
                           "file1": "f4k3h4sh9", "host2": "turbovio",
                           "file2": "t3stc0de"})

    def _fetch(self, resolve_body=None, resolve_status=200,
               page_status=200, page_cookies=None):
        mapping = {
            self.PAGE: _html("", status=page_status,
                            set_cookies=page_cookies),
            self.RESOLVE: _html(resolve_body if resolve_body is not None
                                else self._resolve_json(),
                                status=resolve_status),
        }
        return StubFetch(mapping)

    def test_happy_path_carries_session_and_headers(self):
        fetch = self._fetch(page_cookies=["sess=abc123; Path=/"])
        backend, cands, failure = current_hosts._unwrap_movieshub(
            self.PAGE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "movieshub")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["url"], self.TURBO)
        self.assertEqual(cands[0]["kind_hint"], "embed")
        self.assertEqual(cands[0]["referer"], self.PAGE)
        self.assertEqual(cands[0]["host2"], "turbovio")
        self.assertEqual(cands[0]["file2"], "t3stc0de")
        # Page load first, then the resolve — the session is the point.
        self.assertEqual([c[0] for c in fetch.calls],
                         [self.PAGE, self.RESOLVE])
        resolve_call = fetch.calls[1][1]
        self.assertEqual(resolve_call["cookies"], {"sess": "abc123"})
        self.assertEqual(resolve_call["headers"],
                         {"X-Forwarded-Host": "movieshub.rpmplay.xyz"})
        self.assertEqual(resolve_call["referer"], self.PAGE)

    def test_resolve_ok_false_is_unverified(self):
        fetch = self._fetch(resolve_body=json.dumps({"ok": False}))
        backend, cands, failure = current_hosts._unwrap_movieshub(
            self.PAGE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("movieshub", [], "movieshub_unverified"))

    def test_bare_curl_shape_404_is_unverified_not_dead(self):
        # The bare-curl 404 is a session issue, never a dead file.
        fetch = self._fetch(resolve_status=404, resolve_body="Not Found")
        backend, cands, failure = current_hosts._unwrap_movieshub(
            self.PAGE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("movieshub", [], "movieshub_unverified"))

    def test_page_403_is_blocked(self):
        fetch = self._fetch(page_status=403)
        backend, cands, failure = current_hosts._unwrap_movieshub(
            self.PAGE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("movieshub", [], "blocked"))

    def test_page_transport_failure(self):
        fetch = StubFetch({self.PAGE: FetchResult(status=0)})
        backend, cands, failure = current_hosts._unwrap_movieshub(
            self.PAGE, fetch)
        self.assertEqual((backend, cands, failure),
                         ("movieshub", [], "transport"))

    def test_missing_fragment_is_unverified_without_fetch(self):
        fetch = self._fetch()
        backend, cands, failure = current_hosts._unwrap_movieshub(
            "https://movieshub.rpmplay.xyz/", fetch)
        self.assertEqual((backend, cands, failure),
                         ("movieshub", [], "movieshub_unverified"))
        self.assertEqual(fetch.calls, [])

    def test_host_classification(self):
        self.assertEqual(
            current_hosts.classify_backend(self.PAGE), "movieshub")
        self.assertEqual(
            current_hosts.classify_backend(
                "https://www.movieshub.rpmplay.xyz/#f4k3h4sh9"),
            "movieshub")
        self.assertEqual(
            current_hosts.classify_backend(
                "https://notmovieshub.rpmplay.xyz/#f4k3h4sh9"),
            "unknown")
        self.assertEqual(
            current_hosts.classify_backend(
                "https://movieshub.rpmplay.xyz.evil.com/#f4k3h4sh9"),
            "unknown")

    def test_resolve_movieshub_page_wrapper(self):
        result = current_hosts.resolve_movieshub_page(
            self.PAGE, fetch=self._fetch())
        self.assertEqual(result, {"ok": True, "backend": "movieshub",
                                  "url": self.TURBO, "host2": "turbovio",
                                  "file2": "t3stc0de", "failure": None,
                                  "temporary": True})
        failed = current_hosts.resolve_movieshub_page(
            self.PAGE, fetch=self._fetch(resolve_status=404,
                                         resolve_body="Not Found"))
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["failure"], "movieshub_unverified")
        self.assertIsNone(failed["url"])

    def test_resolve_copy_reports_embed_only_without_probing(self):
        def probe(url, referer, kind):
            raise AssertionError("an embed page must never be probed")

        result = current_hosts.resolve_copy(self.PAGE,
                                            fetch=self._fetch(), probe=probe)
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result.get("failure"), "embed_only")
        self.assertEqual(result.get("kind"), "embed")
        self.assertEqual(result.get("embed_url"), self.TURBO)
        self.assertIsNone(result.get("url"))
        self.assertTrue(result.get("temporary"))


class HubdriveMegaupRegistryTests(unittest.TestCase):
    def test_both_are_stage1_backends(self):
        for backend in ("hubdrive", "megaup"):
            self.assertIn(backend, current_hosts.STAGE1_BACKENDS)
            self.assertEqual(current_hosts.INDEPENDENCE_GROUP[backend],
                             backend)
            self.assertIn(backend, current_hosts.WATCH_PREFERENCE)
            self.assertIn(backend, current_hosts.DOWNLOAD_PREFERENCE)

    def test_classify_hubdrive_tlds(self):
        for host in ("hubdrive.pics", "hubdrive.blog", "hubdrive.bar",
                     "hubdrive.in", "www.hubdrive.blog"):
            self.assertEqual(
                current_hosts.classify_backend(f"https://{host}/file/1"),
                "hubdrive", host)

    def test_classify_megaup_hosts(self):
        for host in ("megaup.net", "megaup.mobi", "www.megaup.net"):
            self.assertEqual(
                current_hosts.classify_backend(f"https://{host}/abc/file.mkv"),
                "megaup", host)

    def test_classify_lookalikes_are_unknown(self):
        self.assertEqual(current_hosts.classify_backend(
            "https://megaup.com/abc/file.mkv"), "unknown")
        self.assertEqual(current_hosts.classify_backend(
            "https://hubdrivecdn.com/file/1"), "unknown")

    def test_resolve_copy_hubdrive_end_to_end(self):
        os.environ["RADD_HUBDRIVE_CRYPT"] = "env-crypt-value"
        self.addCleanup(os.environ.pop, "RADD_HUBDRIVE_CRYPT")
        fetch = StubFetch({
            HD_SAVED: _html(HD_PAGE, final_url=HD_FINAL),
            HD_AJAX: _html(HD_AJAX_OK),
            HD_FILE_PAGE_URL: _html(HD_FILE_PAGE,
                                   final_url=HD_FILE_PAGE_URL),
        })
        res = current_hosts.resolve_copy(HD_SAVED, fetch=fetch,
                                         probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "hubdrive")
        self.assertEqual(res["group"], "hubdrive")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], HD_CDN)

    def test_resolve_copy_megaup_end_to_end(self):
        fetch = StubFetch({
            MU_SAVED: _html(MU_PAGE, final_url=MU_SAVED),
            MU_BUTTON: FetchResult(status=302,
                                   headers={"location": MU_CDN}),
        })
        with mock.patch("time.sleep"):
            res = current_hosts.resolve_copy(MU_SAVED, fetch=fetch,
                                             probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "megaup")
        self.assertEqual(res["group"], "megaup")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], MU_CDN)


# ── bbupload (2026-11-21) ───────────────────────────────────────────────────

BB_SAVED = "https://download.bbupload.to/download?v=BG863REX"
BB_AJAX = ("https://download.bbupload.to/ajax.php"
           "?action=getdownload&data=BG863REX")
BB_FILE = "https://superduperload.site/get/9f8e7d6c5b4a"
# Verbatim measured answers (Oracle VM egress, 2026-11-21): the live file
# is Fall.2.Deadpoint.2026.1080p (4,212,416,206 bytes); a bogus slug
# still answers status ok, with null name/size — the dead signal.
BB_AJAX_OK = json.dumps({
    "status": "ok",
    "data": {"FileName": "Fall.2.Deadpoint.2026.1080p.CAMRip.HIN.ENG"
                         ".1XBET.mkv",
             "filesize": 4212416206, "downloadUrl": BB_FILE},
})
BB_AJAX_DEAD = json.dumps({
    "status": "ok",
    "data": {"FileName": None, "filesize": None,
             "downloadUrl": "https://superduperload.site/get/deadbeef"},
})
BB_PAGE_WITH_SLUG = (
    '<html><head><script>var slug = "1UPSHVRN";</script></head><body>'
    "</body></html>"
)
BB_AJAX_1UP = ("https://download.bbupload.to/ajax.php"
               "?action=getdownload&data=1UPSHVRN")
BB_AJAX_1UP_OK = json.dumps({
    "status": "ok",
    "data": {"FileName": "Fall.2.Deadpoint.2026.720p.mkv",
             "filesize": 610331802,
             "downloadUrl": "https://superduperload.site/get/1uptoken"},
})


def _json(body: str, status: int = 200) -> FetchResult:
    return FetchResult(status=status, content_type="application/json",
                       body=body.encode())


class BbuploadUnwrapTests(unittest.TestCase):
    def test_happy_path_uses_v_param_without_page_fetch(self):
        fetch = StubFetch({BB_AJAX: _json(BB_AJAX_OK)})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "bbupload")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["url"], BB_FILE)
        self.assertEqual(cands[0]["kind_hint"], "file")
        self.assertEqual(cands[0]["referer"], BB_SAVED)
        # The file page itself is never fetched: the slug is in the URL.
        self.assertEqual(len(fetch.calls), 1)
        self.assertEqual(fetch.calls[0][0], BB_AJAX)
        self.assertEqual(fetch.calls[0][1]["method"], "GET")
        self.assertEqual(fetch.calls[0][1]["referer"], BB_SAVED)
        self.assertEqual(fetch.calls[0][1]["headers"]["X-Requested-With"],
                         "XMLHttpRequest")
        self.assertEqual(fetch.calls[0][1]["headers"]["Accept"],
                         "application/json")

    def test_protocol_relative_url_is_normalized(self):
        fetch = StubFetch({BB_AJAX: _json(BB_AJAX_OK)})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            "//download.bbupload.to/download?v=BG863REX", fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], BB_FILE)

    def test_string_filesize_is_accepted(self):
        # Live variance (Oracle VM, 2026-11-21): the 1080p ajax answers
        # filesize as an int, the 720p one as the string "610331802".
        # The unwrapper checks truthiness, never the type.
        fetch = StubFetch({BB_AJAX: _json(json.dumps({
            "status": "ok",
            "data": {"FileName": "film.mkv", "filesize": "610331802",
                     "downloadUrl": BB_FILE}}))})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"], BB_FILE)

    def test_missing_v_param_reads_slug_from_page(self):
        fetch = StubFetch({
            "https://download.bbupload.to/download":
                _html(BB_PAGE_WITH_SLUG),
            BB_AJAX_1UP: _json(BB_AJAX_1UP_OK),
        })
        backend, cands, failure = current_hosts._unwrap_bbupload(
            "https://download.bbupload.to/download", fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(cands[0]["url"],
                         "https://superduperload.site/get/1uptoken")
        self.assertEqual(len(fetch.calls), 2)

    def test_page_without_slug_is_unverified(self):
        fetch = StubFetch({
            "https://download.bbupload.to/download":
                _html("<html><body>No slug here.</body></html>"),
        })
        backend, cands, failure = current_hosts._unwrap_bbupload(
            "https://download.bbupload.to/download", fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "unverified"))
        self.assertEqual(len(fetch.calls), 1)

    def test_null_filename_is_dead_file(self):
        # The site's own removed-file signal: status ok, null name/size
        # — even though a downloadUrl is present, it serves an empty
        # HTML body, so the copy is dead, never unverified.
        fetch = StubFetch({BB_AJAX: _json(BB_AJAX_DEAD)})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "dead_file"))

    def test_ajax_403_is_blocked(self):
        fetch = StubFetch({BB_AJAX: _json("", status=403)})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "blocked"))

    def test_ajax_transport_is_transport(self):
        fetch = StubFetch({BB_AJAX: FetchResult(status=0)})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "transport"))

    def test_bad_json_is_bbupload_unverified(self):
        fetch = StubFetch({BB_AJAX: _json("not json at all")})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "bbupload_unverified"))

    def test_status_not_ok_is_bbupload_unverified(self):
        fetch = StubFetch({BB_AJAX: _json(
            json.dumps({"status": "error", "data": None}))})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "bbupload_unverified"))

    def test_missing_download_url_is_bbupload_unverified(self):
        fetch = StubFetch({BB_AJAX: _json(json.dumps({
            "status": "ok",
            "data": {"FileName": "film.mkv", "filesize": 123,
                     "downloadUrl": ""}}))})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_SAVED, fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "bbupload_unverified"))

    def test_superduperload_url_passes_through(self):
        # Already resolved (the importer banks these as final_url): no
        # fetch at all, the file URL is the candidate.
        fetch = StubFetch({})
        backend, cands, failure = current_hosts._unwrap_bbupload(
            BB_FILE, fetch)
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "bbupload")
        self.assertEqual(cands, [{"url": BB_FILE, "referer": BB_FILE,
                                  "kind_hint": "file"}])
        self.assertEqual(fetch.calls, [])

    def test_page_403_on_slug_fallback_is_blocked(self):
        fetch = StubFetch({
            "https://download.bbupload.to/download":
                _html("", status=403),
        })
        backend, cands, failure = current_hosts._unwrap_bbupload(
            "https://download.bbupload.to/download", fetch)
        self.assertEqual((backend, cands, failure),
                         ("bbupload", [], "blocked"))


class BbuploadRegistryTests(unittest.TestCase):
    def test_bbupload_is_a_stage1_backend(self):
        self.assertIn("bbupload", current_hosts.STAGE1_BACKENDS)
        self.assertEqual(current_hosts.INDEPENDENCE_GROUP["bbupload"],
                         "bbupload")
        self.assertIn("bbupload", current_hosts.WATCH_PREFERENCE)
        self.assertIn("bbupload", current_hosts.DOWNLOAD_PREFERENCE)

    def test_classify_bridge_and_file_hosts(self):
        self.assertEqual(
            current_hosts.classify_backend(BB_SAVED), "bbupload")
        self.assertEqual(
            current_hosts.classify_backend(
                "https://download.bbupload.to/watch?v=1UPSHVRN"),
            "bbupload")
        self.assertEqual(
            current_hosts.classify_backend(BB_FILE), "bbupload")

    def test_classify_lookalikes_are_unknown(self):
        self.assertEqual(current_hosts.classify_backend(
            "https://download.bbupload.to.evil.com/download?v=X"), "unknown")
        self.assertEqual(current_hosts.classify_backend(
            "https://notbbupload.to/download?v=X"), "unknown")
        self.assertEqual(current_hosts.classify_backend(
            "https://superduperload.example/get/x"), "unknown")

    def test_resolve_copy_bbupload_end_to_end(self):
        fetch = StubFetch({BB_AJAX: _json(BB_AJAX_OK)})
        res = current_hosts.resolve_copy(BB_SAVED, fetch=fetch,
                                         probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "bbupload")
        self.assertEqual(res["group"], "bbupload")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], BB_FILE)

    def test_resolve_copy_superduperload_end_to_end(self):
        fetch = StubFetch({})
        res = current_hosts.resolve_copy(BB_FILE, fetch=fetch,
                                         probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "bbupload")
        self.assertEqual(res["url"], BB_FILE)


T1F_SAVED = "https://1fichier.com/?a1b2c3d4e5f6g7h8"
T1F_DIRECT = ("https://o-1.1fichier.com/a1b2c3d4e5f6g7h8/"
              "My.Movie.2024.mkv")

# Fixture shapes mirror test_truelink_1fichier.py (built from the
# reference selectors, never probed live — the Oracle IP is LOCKED,
# error #350): the file page carries the premium title table plus the
# first form's hidden fields; the POST answer carries the btn-general link.
T1F_PAGE_OK = (
    '<html><head><title>My.Movie.2024.mkv - 1fichier.com</title></head>'
    '<body><table class="premium">'
    '<tr><td class="normal">2.1 Go</td>'
    '<td class="normal">My.Movie.2024.mkv</td></tr>'
    '<tr><td class="normal">Added 2026-11-20</td></tr>'
    "</table>"
    '<form action="/other-path" method="post">'
    '<input type="hidden" name="a" value="1" />'
    '<input type="submit" class="btn-general" value="Download" />'
    "</form></body></html>"
)

T1F_POST_OK = (
    "<html><body><p>Your download is ready.</p>"
    '<a class="ok btn-general btn-orange" href="'
    + T1F_DIRECT + '">Download My.Movie.2024.mkv</a>'
    "</body></html>"
)


class _OneFichierFetch:
    """GET returns the file page, POST returns the ready page.

    1fichier GETs and POSTs the same URL, so the URL-keyed StubFetch
    cannot serve both bodies; this stub switches on the method instead.
    """

    def __init__(self, page, post):
        self.page = page
        self.post = post
        self.calls = []

    def __call__(self, url, referer=None, method="GET", data=None,
                 **kwargs):
        self.calls.append((url, method, data))
        return self.post if method == "POST" else self.page


class FichierRegistryTests(unittest.TestCase):
    def test_1fichier_is_a_stage1_backend(self):
        self.assertIn("1fichier", current_hosts.STAGE1_BACKENDS)
        self.assertEqual(current_hosts.INDEPENDENCE_GROUP["1fichier"],
                         "1fichier")
        self.assertIn("1fichier", current_hosts.WATCH_PREFERENCE)
        self.assertIn("1fichier", current_hosts.DOWNLOAD_PREFERENCE)

    def test_classify_exact_and_subdomain(self):
        self.assertEqual(
            current_hosts.classify_backend(T1F_SAVED), "1fichier")
        self.assertEqual(
            current_hosts.classify_backend(
                "https://www.1fichier.com/?a1b2c3d4e5f6g7h8"),
            "1fichier")

    def test_classify_lookalikes_are_unknown(self):
        self.assertEqual(current_hosts.classify_backend(
            "https://1fichier.com.evil.com/?a1b2c3d4e5f6g7h8"), "unknown")
        self.assertEqual(current_hosts.classify_backend(
            "https://not1fichier.com/?a1b2c3d4e5f6g7h8"), "unknown")

    def test_resolve_copy_1fichier_end_to_end(self):
        fetch = _OneFichierFetch(_html(T1F_PAGE_OK), _html(T1F_POST_OK))
        res = current_hosts.resolve_copy(T1F_SAVED, fetch=fetch,
                                         probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "1fichier")
        self.assertEqual(res["group"], "1fichier")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], T1F_DIRECT)
        posts = [c for c in fetch.calls if c[1] == "POST"]
        self.assertEqual(len(posts), 1)
        # The hidden form fields are posted, and no password plumbing
        # exists anywhere, so no "pass" field is ever sent.
        self.assertEqual(posts[0][2], {"a": "1"})

    def test_resolve_copy_1fichier_404_is_dead(self):
        fetch = StubFetch({})
        res = current_hosts.resolve_copy(T1F_SAVED, fetch=fetch,
                                         probe=_ok_file_probe)
        self.assertFalse(res["ok"])
        self.assertEqual(res["backend"], "1fichier")
        self.assertEqual(res["failure"], "dead_file")
        self.assertTrue(res["failure_dead"])
class VidboltUnwrapTests(unittest.TestCase):
    def test_movie_builds_direct_resolve_with_referer(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE: _json(VIDBOLT_STREAM)})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual(backend, "vidbolt")
        self.assertIsNone(failure)
        # One call only: the resolve itself — the movie page is never fetched.
        self.assertEqual(len(fetch.calls), 1)
        self.assertEqual(fetch.calls[0][0], VIDBOLT_MOVIE_RESOLVE)
        self.assertEqual(fetch.calls[0][1]["referer"], VIDBOLT_MOVIE_URL)
        self.assertEqual(len(candidates), 4)
        self.assertEqual([c["kind_hint"] for c in candidates],
                         ["playlist", "playlist", "file", "file"])
        self.assertEqual(candidates[0]["quality"], "1080p")
        self.assertEqual(candidates[0]["server"], "quasar")
        self.assertEqual(candidates[0]["language"], "Hindi")
        self.assertEqual(candidates[3]["quality"], "720p")
        self.assertTrue(candidates[0]["url"].endswith(".m3u8?Expires=1795402837"
                                                      "&KeyName=Signature"
                                                      "&Signature=SIGNATURE"))

    def test_tv_builds_direct_resolve_with_season_episode(self):
        fetch = StubFetch({VIDBOLT_TV_RESOLVE: _json(VIDBOLT_TV_STREAM)})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_TV_URL, fetch)
        self.assertEqual(backend, "vidbolt")
        self.assertIsNone(failure)
        self.assertEqual(len(fetch.calls), 1)
        self.assertEqual(fetch.calls[0][0], VIDBOLT_TV_RESOLVE)
        self.assertEqual(fetch.calls[0][1]["referer"], VIDBOLT_TV_URL)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["kind_hint"], "playlist")
        self.assertEqual(candidates[0]["server"], "orion")

    def test_each_call_fetches_fresh(self):
        # Signed URLs expire: every resolve re-fetches /api/resolve, never
        # a stored answer. Two unwraps of the same link are two fetches.
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE: _json(VIDBOLT_STREAM)})
        for _ in range(2):
            backend, candidates, failure = current_hosts._unwrap_vidbolt(
                VIDBOLT_MOVIE_URL, fetch)
            self.assertIsNone(failure)
            self.assertEqual(len(candidates), 4)
        self.assertEqual(len(fetch.calls), 2)
        self.assertTrue(all(call[0] == VIDBOLT_MOVIE_RESOLVE
                            for call in fetch.calls))

    def test_resolve_403_is_blocked(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE:
                           FetchResult(status=403)})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "blocked"))

    def test_resolve_404_is_dead_file(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE:
                           FetchResult(status=404)})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "dead_file"))

    def test_resolve_transport_is_transport(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE:
                           FetchResult(status=0)})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "transport"))

    def test_non_json_is_unverified(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE: _json("not json")})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "unverified"))

    def test_null_stream_is_no_streams_not_dead(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE:
                           _json('{"stream": null}')})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "no_streams"))

    def test_empty_sources_is_no_streams(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE: _json(
            '{"stream": {"server": "quasar", "sources": []}}')})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_MOVIE_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "no_streams"))

    def test_unknown_shape_falls_back_to_page_q(self):
        fetch = StubFetch({
            VIDBOLT_EMBED_URL: _html(VIDBOLT_EMBED_PAGE),
            VIDBOLT_EMBED_Q_RESOLVE: _json(VIDBOLT_STREAM),
        })
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_EMBED_URL, fetch)
        self.assertEqual(backend, "vidbolt")
        self.assertIsNone(failure)
        self.assertEqual([call[0] for call in fetch.calls],
                         [VIDBOLT_EMBED_URL, VIDBOLT_EMBED_Q_RESOLVE])
        self.assertEqual(len(candidates), 4)

    def test_fallback_page_without_q_is_unverified(self):
        fetch = StubFetch({VIDBOLT_EMBED_URL: _html("<html>no q here</html>")})
        backend, candidates, failure = current_hosts._unwrap_vidbolt(
            VIDBOLT_EMBED_URL, fetch)
        self.assertEqual((backend, candidates, failure),
                         ("vidbolt", [], "unverified"))

    def test_classify_vidbolt_movie_and_tv(self):
        self.assertEqual(current_hosts.classify_backend(VIDBOLT_MOVIE_URL),
                         "vidbolt")
        self.assertEqual(current_hosts.classify_backend(VIDBOLT_TV_URL),
                         "vidbolt")

    def test_resolve_copy_movie_end_to_end(self):
        fetch = StubFetch({VIDBOLT_MOVIE_RESOLVE: _json(VIDBOLT_STREAM)})
        res = current_hosts.resolve_copy(VIDBOLT_MOVIE_URL, fetch=fetch,
                                         probe=_ok_probe)
        self.assertTrue(res["ok"])
        self.assertEqual(res["backend"], "vidbolt")
        self.assertIsNone(res["failure"])
        self.assertTrue(res["url"].endswith(".m3u8?Expires=1795402837"
                                            "&KeyName=Signature"
                                            "&Signature=SIGNATURE"))

    def test_resolve_copy_404_is_dead(self):
        fetch = StubFetch({})
        res = current_hosts.resolve_copy(VIDBOLT_MOVIE_URL, fetch=fetch,
                                         probe=_ok_probe)
        self.assertFalse(res["ok"])
        self.assertEqual(res["backend"], "vidbolt")
        self.assertEqual(res["failure"], "dead_file")
        self.assertTrue(res["failure_dead"])




# ── hubcdn (2026-11-23) ─────────────────────────────────────────────────────

HC_CLOUD = "https://hubcdn.io/cloud/fixture-token-720p"
# Fake-but-shape-valid destinations (never fetched: every probe is fake).
HC_R2 = ("https://pub-0123456789abcdef0123456789abcdef.r2.dev/"
         "0123456789abcdef0123456789abcdef")
HC_GOOGLE = "https://video-downloads.googleusercontent.com/FAKEGOOGLETOKEN123"
HC_GOFILE = "https://gofile.io/d/FAKEGOFILE"
HC_TG = "https://t.me/filesdll_bot"

HC_HREF_R2 = "/l.php?file=AAA&amp;cf_route=1"
HC_HREF_GOOGLE = "/l.php?file=BBB"
HC_HREF_GO = "/l.php?file=CCC&go_route=1"
HC_HREF_TG = "/l.php?file=DDD&tg_route=1"


def _hc_button(href, label):
    return f'<a class="btn dl-trigger" href="{href}">{label}</a>'


# The measured 8-button page: 4 routes, Google under 5 different labels.
HC_PAGE = (
    "<html><head><title>The Raid 2026 720p-HEVC - HubCDN</title></head><body>"
    + _hc_button(HC_HREF_R2, "Cloud Direct")
    + _hc_button(HC_HREF_GOOGLE, "Direct Download (10Gbps)")
    + _hc_button(HC_HREF_GOOGLE, "Download Pixeldrain -1")
    + _hc_button(HC_HREF_GOOGLE, "Download - HubCloud")
    + _hc_button(HC_HREF_GOOGLE, "Login To Download - GDFLIX")
    + _hc_button(HC_HREF_GOOGLE, "Buzz Download")
    + _hc_button(HC_HREF_GO, "Download - GoFile.io")
    + _hc_button(HC_HREF_TG, "Telegram File")
    + "</body></html>"
)

HC_PREPARING = (
    '<html><head><title>Preparing Download - HubCDN</title></head>'
    '<body><script>var targetUrl="https://new1.filesdl.in/'
    'drive/nm27vVUjJT";</script></body></html>'
)


def _hc_hop(location):
    return FetchResult(status=302, headers={"location": location})


HC_HOPS = {
    "https://hubcdn.io/l.php?file=AAA&cf_route=1": _hc_hop(HC_R2),
    "https://hubcdn.io/l.php?file=BBB": _hc_hop(HC_GOOGLE),
    "https://hubcdn.io/l.php?file=CCC&go_route=1": _hc_hop(HC_GOFILE),
    "https://hubcdn.io/l.php?file=DDD&tg_route=1": _hc_hop(HC_TG),
}


def _hc_fetch(hops=None, page=HC_PAGE, status=200):
    mapping = {HC_CLOUD: _html(page, status=status)}
    mapping.update(hops if hops is not None else HC_HOPS)
    return StubFetch(mapping)


HC_FILE = "https://hubcdn.club/file/fixture-token-480p"


def _hc_file_shell(link_url):
    """A hubcdn.wiki redirect shell, built the way the live page is:
    ``?r=<seg1>/<seg2>``, URL-safe base64, padding stripped — the first
    segment decodes to the ``/dl/`` base, the second to ``link=<file>``.
    Synthetic values only."""
    def _seg(text):
        return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")

    r_value = f"{_seg('https://hubcdn.club/dl/')}/{_seg('link=' + link_url)}"
    return ('<html><head><title>Redirecting ..</title></head><body>'
            f'<a href="https://inventoryidea.com/?r={r_value}">x</a>'
            '</body></html>')


def _hc_unwrap(fetch, cloud=HC_CLOUD):
    return current_hosts._unwrap_hubcdn(cloud, fetch, sleep=lambda s: None)


class HubcdnUnwrapTests(unittest.TestCase):
    def test_happy_path_banks_four_mirrors_r2_first(self):
        backend, candidates, failure = _hc_unwrap(_hc_fetch())
        self.assertEqual(backend, "hubcdn")
        self.assertIsNone(failure)
        self.assertEqual([c["url"] for c in candidates], [HC_R2, HC_GOOGLE])
        self.assertEqual([c["kind_hint"] for c in candidates],
                         ["file", "file"])
        mirrors = candidates[0]["mirrors"]
        self.assertEqual(mirrors, {"r2": HC_R2, "google": HC_GOOGLE,
                                   "gofile": HC_GOFILE, "telegram": HC_TG})
        self.assertEqual(candidates[1]["mirrors"], mirrors)

    def test_eight_buttons_make_four_hops(self):
        fetch = _hc_fetch()
        _hc_unwrap(fetch)
        hop_calls = [c for c in fetch.calls if "/l.php" in c[0]]
        self.assertEqual(len(hop_calls), 4)
        self.assertEqual(len({c[0] for c in hop_calls}), 4)
        for _url, kwargs in fetch.calls:
            self.assertEqual(kwargs["referer"], HC_CLOUD)
        for _url, kwargs in hop_calls:
            self.assertFalse(kwargs["follow_redirects"])
        self.assertEqual(fetch.calls[0][0], HC_CLOUD)

    def test_r2_first_even_when_google_button_leads(self):
        page = (
            "<html><body>"
            + _hc_button(HC_HREF_GOOGLE, "Direct Download (10Gbps)")
            + _hc_button(HC_HREF_R2, "Cloud Direct")
            + _hc_button(HC_HREF_GO, "Download - GoFile.io")
            + _hc_button(HC_HREF_TG, "Telegram File")
            + "</body></html>"
        )
        _backend, candidates, failure = _hc_unwrap(_hc_fetch(page=page))
        self.assertIsNone(failure)
        self.assertEqual([c["url"] for c in candidates], [HC_R2, HC_GOOGLE])

    def test_google_only_when_r2_hop_fails(self):
        hops = {url: hop for url, hop in HC_HOPS.items()
                if "cf_route" not in url}
        _backend, candidates, failure = _hc_unwrap(_hc_fetch(hops=hops))
        self.assertIsNone(failure)
        self.assertEqual([c["url"] for c in candidates], [HC_GOOGLE])
        self.assertEqual(candidates[0]["mirrors"],
                         {"google": HC_GOOGLE, "gofile": HC_GOFILE,
                          "telegram": HC_TG})

    def test_gofile_and_telegram_alone_are_unverified(self):
        hops = {url: hop for url, hop in HC_HOPS.items()
                if "go_route" in url or "tg_route" in url}
        backend, candidates, failure = _hc_unwrap(_hc_fetch(hops=hops))
        self.assertEqual(backend, "hubcdn")
        self.assertEqual(candidates, [])
        self.assertEqual(failure, "unverified")

    def test_hostile_locations_buy_no_asset(self):
        hops = {
            "https://hubcdn.io/l.php?file=AAA&cf_route=1":
                _hc_hop("https://r2.dev.attacker.tld/x.mkv"),
            "https://hubcdn.io/l.php?file=BBB":
                _hc_hop("https://pub-abc.r2.dev.evil.cn/y.mkv"),
            "https://hubcdn.io/l.php?file=CCC&go_route=1":
                _hc_hop("https://gofile.io.evil.com/d/x"),
            "https://hubcdn.io/l.php?file=DDD&tg_route=1":
                _hc_hop("https://t.me.evil.com/filesdll_bot"),
        }
        backend, candidates, failure = _hc_unwrap(_hc_fetch(hops=hops))
        self.assertEqual(backend, "hubcdn")
        self.assertEqual(candidates, [])
        self.assertEqual(failure, "unverified")

    def test_non_cloud_url_refused_before_any_fetch(self):
        fetch = StubFetch({})
        for url in ("https://hubcdn.io/file/abc",
                    "https://example.com/cloud/abc",
                    "https://hubcdn.io/l.php?file=AAA"):
            backend, candidates, failure = _hc_unwrap(fetch, cloud=url)
            self.assertEqual(backend, "hubcdn", url)
            self.assertEqual(candidates, [], url)
            self.assertEqual(failure, "unverified", url)
        self.assertEqual(fetch.calls, [])

    def test_file_page_decodes_to_r2_candidate(self):
        # The hdhub4u front (measured live 2026-12-09): the club/file
        # page 302s to wiki and its ?r= decodes to the public R2 file —
        # no l.php hop, so the only fetch is the page itself.
        fetch = StubFetch({HC_FILE: _html(_hc_file_shell(HC_R2))})
        backend, candidates, failure = _hc_unwrap(fetch, cloud=HC_FILE)
        self.assertEqual(backend, "hubcdn")
        self.assertIsNone(failure)
        self.assertEqual([c["url"] for c in candidates], [HC_R2])
        self.assertEqual(candidates[0]["kind_hint"], "file")
        self.assertEqual(candidates[0]["referer"], HC_FILE)
        self.assertEqual(candidates[0]["mirrors"], {"r2": HC_R2})
        self.assertEqual([c[0] for c in fetch.calls], [HC_FILE])

    def test_file_page_with_hostile_mint_is_unverified(self):
        fetch = StubFetch(
            {HC_FILE: _html(_hc_file_shell("https://example.com/x.mkv"))})
        backend, candidates, failure = _hc_unwrap(fetch, cloud=HC_FILE)
        self.assertEqual(backend, "hubcdn")
        self.assertEqual(candidates, [])
        self.assertEqual(failure, "unverified")

    def test_cloud_page_403_is_blocked(self):
        _b, _c, failure = _hc_unwrap(_hc_fetch(status=403))
        self.assertEqual(failure, "blocked")

    def test_cloud_page_429_is_rate_limited(self):
        _b, _c, failure = _hc_unwrap(_hc_fetch(status=429))
        self.assertEqual(failure, "rate_limited")

    def test_cloud_page_transport_is_transport(self):
        _b, _c, failure = _hc_unwrap(_hc_fetch(status=0))
        self.assertEqual(failure, "transport")

    def test_buttonless_page_is_unverified(self):
        _b, _c, failure = _hc_unwrap(
            _hc_fetch(page="<html><body>No buttons here</body></html>"))
        self.assertEqual(failure, "unverified")

    def test_preparing_page_is_preparing_download(self):
        _b, _c, failure = _hc_unwrap(_hc_fetch(page=HC_PREPARING))
        self.assertEqual(failure, "preparing_download")

    def test_all_hops_rate_limited_is_rate_limited(self):
        hops = {url: FetchResult(status=429) for url in HC_HOPS}
        _b, _c, failure = _hc_unwrap(_hc_fetch(hops=hops))
        self.assertEqual(failure, "rate_limited")

    def test_pacing_spaces_hubcdn_requests(self):
        # Frozen clock: every pace after the first sees no time pass, so
        # each one waits the full interval. One unwrap paces 5 requests
        # (page + 4 hops); the first pace of the first unwrap is free.
        current_hosts._hubcdn_last_request = 0.0
        self.addCleanup(setattr, current_hosts, "_hubcdn_last_request", 0.0)
        sleeps = []
        fetch = _hc_fetch()
        with mock.patch("time.monotonic", return_value=1000.0):
            current_hosts._unwrap_hubcdn(HC_CLOUD, fetch, sleep=sleeps.append)
            current_hosts._unwrap_hubcdn(HC_CLOUD, fetch, sleep=sleeps.append)
        self.assertEqual(sleeps, [0.2] * 9)


class HubcdnRegistryTests(unittest.TestCase):
    def test_hubcdn_is_a_stage1_backend(self):
        self.assertIn("hubcdn", current_hosts.STAGE1_BACKENDS)
        self.assertEqual(current_hosts.INDEPENDENCE_GROUP["hubcdn"], "hubcdn")
        self.assertIn("hubcdn", current_hosts.WATCH_PREFERENCE)
        self.assertIn("hubcdn", current_hosts.DOWNLOAD_PREFERENCE)
        order = current_hosts.DOWNLOAD_PREFERENCE
        self.assertLess(order.index("pixeldrain"), order.index("hubcdn"))
        self.assertLess(order.index("hubcdn"), order.index("fastdl-beer"))

    def test_classify_cloud_page(self):
        self.assertEqual(current_hosts.classify_backend(HC_CLOUD), "hubcdn")
        self.assertEqual(current_hosts.classify_backend(
            "https://www.hubcdn.io/cloud/abc123"), "hubcdn")

    def test_classify_file_pages(self):
        for url in ("https://hubcdn.club/file/hrlJxEiYfHSeA43BmcPbN46LZ",
                    "https://hubcdn.wiki/file/hrlJxEiYfHSeA43BmcPbN46LZ",
                    "https://www.hubcdn.club/file/abc"):
            self.assertEqual(current_hosts.classify_backend(url), "hubcdn",
                             url)
        for url in ("https://hubcdn.club/dl/?link=https://pub-abc.r2.dev/x",
                    "https://hubcdn.club/",
                    "https://hubcdn.club.evil.cn/file/abc"):
            self.assertEqual(current_hosts.classify_backend(url), "unknown",
                             url)

    def test_classify_lookalikes_are_unknown(self):
        for url in ("https://hubcdn.io.evil.com/cloud/abc",
                    "https://hubcdnio.attacker.tld/cloud/abc",
                    "https://example.com/cloud/abc",
                    "https://hubcdn.io/file/abc",
                    "https://hubcdn.io/l.php?file=AAA",
                    "https://hubcdn.io/"):
            self.assertEqual(current_hosts.classify_backend(url), "unknown",
                             url)

    def test_resolve_copy_end_to_end(self):
        fetch = _hc_fetch()
        with mock.patch("time.sleep"):
            res = current_hosts.resolve_copy(HC_CLOUD, fetch=fetch,
                                             probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "hubcdn")
        self.assertEqual(res["group"], "hubcdn")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], HC_R2)
        self.assertTrue(res["resumable"])
        # The R2 win is treated as permanent here: no re-resolve timer,
        # unlike HubCloud FSL (5 h). NOTE 2026-11-24 (DOC-01): measured
        # truth is per-bucket — only the proven old bucket pub-5703… is
        # permanent; this fixture uses a synthetic bucket, so the
        # assertFalse below encodes the pre-per-bucket rule. The bucket
        # check is an owed API-lane follow-up (API-11 fixed
        # resolved_cache/backfill, not this flag) — not changed here.
        self.assertFalse(res["temporary"])
        self.assertEqual(res["mirrors"], {"r2": HC_R2, "google": HC_GOOGLE,
                                          "gofile": HC_GOFILE,
                                          "telegram": HC_TG})

    def test_resolve_copy_google_win_is_temporary(self):
        hops = {url: hop for url, hop in HC_HOPS.items()
                if "cf_route" not in url}
        fetch = _hc_fetch(hops=hops)
        with mock.patch("time.sleep"):
            res = current_hosts.resolve_copy(HC_CLOUD, fetch=fetch,
                                             probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["url"], HC_GOOGLE)
        # Google links are minted per request: the win stays temporary.
        self.assertTrue(res["temporary"])

    def test_resolve_copy_file_page_decodes_to_r2(self):
        # The prober routes a stored hubcdn.club/file row to the same
        # unwrap — the decode is the whole resolve, no l.php hop.
        fetch = StubFetch({HC_FILE: _html(_hc_file_shell(HC_R2))})
        with mock.patch("time.sleep"):
            res = current_hosts.resolve_copy(HC_FILE, fetch=fetch,
                                             probe=_ok_file_probe)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backend"], "hubcdn")
        self.assertEqual(res["group"], "hubcdn")
        self.assertEqual(res["kind"], "file")
        self.assertEqual(res["url"], HC_R2)
        self.assertEqual(res["mirrors"], {"r2": HC_R2})

    def test_resolve_copy_cloud_429_is_rate_limited(self):
        fetch = _hc_fetch(status=429)
        with mock.patch("time.sleep"):
            res = current_hosts.resolve_copy(HC_CLOUD, fetch=fetch,
                                             probe=_ok_file_probe)
        self.assertFalse(res["ok"])
        self.assertEqual(res["backend"], "hubcdn")
        self.assertEqual(res["failure"], "rate_limited")

    def test_select_download_prefers_hubcdn_over_fastdl(self):
        hubcdn_copy = {"ok": True, "kind": "file", "backend": "hubcdn",
                       "group": "hubcdn", "resumable": True,
                       "renditions": []}
        fastdl_copy = {"ok": True, "kind": "file", "backend": "fastdl-beer",
                       "group": "fastdl-beer", "resumable": False,
                       "renditions": []}
        winner, _backups = current_hosts.select_download(
            [fastdl_copy, hubcdn_copy])
        self.assertEqual(winner["backend"], "hubcdn")


class DefaultFetchDeadlineTests(unittest.TestCase):
    """default_fetch honours the per-candidate resolve bound (Phase 2,
    2026-12-08): when the prepare job sets a deadline on this thread,
    a Stage-1 unwrap or probe caps its socket timeout at the
    remaining time instead of the 15 s default. No deadline set means
    unchanged behaviour."""

    def test_fetch_caps_timeout_inside_a_deadline_scope(self):
        import time
        import urllib.request
        import fast_fetch

        hr = fast_fetch._embed_resolvers()
        self.assertIsNotNone(hr, "host_resolvers must load")
        seen = {}

        class _Resp:
            status = 200
            headers = {}
            def read(self, _n=-1):
                return b""
            def geturl(self):
                return "https://example.com/x"
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        class _Opener:
            def open(self, req, timeout=None):
                seen["timeout"] = timeout
                return _Resp()

        with mock.patch.object(urllib.request, "build_opener",
                               return_value=_Opener()):
            current_hosts.default_fetch("https://example.com/x")
            self.assertEqual(seen.get("timeout"),
                             current_hosts.DEFAULT_TIMEOUT)
            with hr.resolve_deadline_scope(time.monotonic() + 2.0):
                current_hosts.default_fetch("https://example.com/x")
                self.assertLessEqual(seen.get("timeout"), 2.0)
                self.assertGreater(seen.get("timeout"), 1.0)


class VidhideFamilyTests(unittest.TestCase):
    """EarnVids + StreamHG packed-table decode (H3, 2026-12-09, P0).

    One decoder serves both hosts: the embed page carries a Dean Edwards
    packed block whose ``links`` object already holds the assembled file
    URLs. Fixtures are SYNTHETIC — a tiny packer in the test builds the
    packed block from fake tokens, so no live token/epoch/hash/sig is ever
    banked in the repo. The shapes (packed block, ``links`` keys, hls2
    CDN URL with ``_,l,n,h,.urlset`` path, relative hls4 ``/stream/``
    URL) are the measured live shapes from the 2026-12-09 VM probes:

    - EarnVids: minochinos.com/embed/<code> 301s to
      callistanise.com/embed/<code>; StreamHG: hanerix.com/e/<code>.
    - hls2 is preferred over hls4: the hls4 master answers 200 but its
      variant playlists serve ad-pixel PNG segments (755/755 on
      tiktokcdn); hls2 serves real MPEG-TS segments. The browser player
      itself falls back hls4 -> hls3 -> hls2 on error.
    - ``t``/``s``/epoch rotate on every page load, so the decoder always
      parses the live page fresh — nothing here is a banked URL.
    """

    def test_unpacker_decodes_synthetic_packed_links(self):
        page = "<html><head><script>" + _pack_vidhide_page() + "</script></head></html>"
        unpacked = current_hosts.unpack_packer(page)
        self.assertEqual(unpacked, _VIDHIDE_PLAIN)
        links = current_hosts.extract_hls_links(unpacked)
        self.assertEqual(links["hls2"], _VIDHIDE_HLS2)
        self.assertEqual(links["hls4"], _VIDHIDE_HLS4)

    def test_vidhide_prefers_hls2_over_hls4(self):
        fetch = StubFetch({EV_EMBED_URL: _html(
            "<html><head><script>" + _pack_vidhide_page() + "</script></head></html>",
            final_url=EV_EMBED_URL)})
        backend, cands, failure = current_hosts._unwrap_vidhide_page(
            EV_EMBED_URL, fetch, "earnvids")
        self.assertIsNone(failure, (backend, failure))
        self.assertEqual(backend, "earnvids")
        self.assertEqual(cands[0]["url"], _VIDHIDE_HLS2)
        self.assertEqual(cands[0]["kind_hint"], "playlist")
        self.assertEqual(cands[-1]["url"],
                         "https://callistanise.com" + _VIDHIDE_HLS4)

    def test_vidhide_resolves_relative_links_against_final_url(self):
        # Entry domain 301s to the player host: the fetch's final_url is
        # the player page, so a relative hls4 resolves against it, not
        # against the entry domain.
        fetch = StubFetch({EV_ENTRY_URL: _html(
            "<html><head><script>" + _pack_vidhide_page(hls2=None) + "</script></head></html>",
            final_url=EV_EMBED_URL)})
        _backend, cands, failure = current_hosts._unwrap_vidhide_page(
            EV_ENTRY_URL, fetch, "earnvids")
        self.assertIsNone(failure)
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[-1]["url"],
                         "https://callistanise.com" + _VIDHIDE_HLS4)

    def test_vidhide_page_without_links_is_unverified(self):
        fetch = StubFetch({SHG_EMBED_URL: _html("<html><body>No player here.</body></html>")})
        backend, cands, failure = current_hosts._unwrap_vidhide_page(
            SHG_EMBED_URL, fetch, "streamhg")
        self.assertEqual((backend, cands, failure),
                         ("streamhg", [], "unverified"))

    def test_vidhide_403_is_blocked(self):
        fetch = StubFetch({EV_EMBED_URL: _html("", status=403)})
        backend, cands, failure = current_hosts._unwrap_vidhide_page(
            EV_EMBED_URL, fetch, "earnvids")
        self.assertEqual((backend, cands, failure),
                         ("earnvids", [], "blocked"))

    def test_hanerix_wrapper_keeps_two_tuple_shape(self):
        fetch = StubFetch({SHG_EMBED_URL: _html(
            "<html><head><script>" + _pack_vidhide_page() + "</script></head></html>",
            final_url=SHG_EMBED_URL)})
        cands, failure = current_hosts._unwrap_hanerix_page(SHG_EMBED_URL, fetch)
        self.assertIsNone(failure)
        self.assertEqual(cands[0]["url"], _VIDHIDE_HLS2)

    def test_classify_vidhide_family(self):
        cases = (
            ("https://callistanise.com/embed/abc123", "earnvids"),
            ("https://minochinos.com/embed/abc123", "earnvids"),
            ("https://morencius.com/embed/abc123", "earnvids"),
            ("https://hanerix.com/e/abc123", "streamhg"),
            ("https://multimoviesshg.com/e/abc123", "streamhg"),
            ("https://ww547.multimoviesshg.com/?tkn=abc123", "streamhg"),
            ("https://streams.iqsmartgames.com/embed/movie/123", "streamhg"),
        )
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(current_hosts.classify_backend(url), expected)

    def test_classify_lookalikes_stay_unknown(self):
        for url in (
            "https://notcallistanise.com/embed/abc123",
            "https://callistanise.com.evil.example/embed/abc123",
            "https://hanerix.example.com/e/abc123",
        ):
            with self.subTest(url=url):
                self.assertEqual(current_hosts.classify_backend(url), "unknown")

    def test_streamhg_dispatch_direct_page_vs_iqsmart_chain(self):
        with mock.patch.object(current_hosts, "_unwrap_vidhide_page",
                               return_value=("streamhg", [], None)) as vidhide, \
                mock.patch.object(current_hosts, "_unwrap_iqsmart",
                                  return_value=("streamhg", [], None)) as iqsmart:
            current_hosts._unwrap_streamhg(SHG_EMBED_URL, StubFetch({}))
            vidhide.assert_called_once()
            self.assertFalse(iqsmart.called)
            vidhide.reset_mock()
            current_hosts._unwrap_streamhg(
                "https://streams.iqsmartgames.com/embed/movie/123", StubFetch({}))
            iqsmart.assert_called_once()
            self.assertFalse(vidhide.called)

    def test_resolve_copy_earnvid_end_to_end(self):
        fetch = StubFetch({EV_EMBED_URL: _html(
            "<html><head><script>" + _pack_vidhide_page() + "</script></head></html>",
            final_url=EV_EMBED_URL)})

        def probe(url, referer, kind):
            # Only the real-media tier passes: the hls4 decoy fails.
            if url == _VIDHIDE_HLS2:
                return _ok_probe(url, referer, kind)
            return {"ok": False, "kind": kind or "playlist", "mime": None,
                    "size": None, "resumable": False, "renditions": [],
                    "failure": "unverified"}

        result = current_hosts.resolve_copy(EV_EMBED_URL, fetch=fetch, probe=probe)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["backend"], "earnvids")
        self.assertEqual(result["url"], _VIDHIDE_HLS2)
        self.assertTrue(result["temporary"])

    def test_resolve_copy_direct_hanerix_end_to_end(self):
        fetch = StubFetch({SHG_EMBED_URL: _html(
            "<html><head><script>" + _pack_vidhide_page() + "</script></head></html>",
            final_url=SHG_EMBED_URL)})
        result = current_hosts.resolve_copy(SHG_EMBED_URL, fetch=fetch,
                                            probe=_ok_probe)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["backend"], "streamhg")
        self.assertEqual(result["url"], _VIDHIDE_HLS2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
