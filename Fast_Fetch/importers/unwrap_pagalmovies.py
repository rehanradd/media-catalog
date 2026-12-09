#!/usr/bin/env python3
"""
unwrap_pagalmovies.py — resolve a stored pagalmovies /file/ or /download/
link to direct media, via either of the site's two live routes.

The site's own model (verified live 2026-12-09, exhaustive site trace
§1.1.4–5 / lane-H §3, VM curl + urllib, no browser):

    post -> /file/<id>/<slug>.mp4.html      one printable file (a quality
                                            tier, an episode, a disc part)
         -> /server/<id>/<slug>.html       the download page (mirrors)
         -> /download/<id>                 --302--> flash.pmfiles.vip
                                            (route A, pmfiles)
         -> /download/<id>/vidcloud       --302--> one.vidcloud.casa/s/<code>
                                            (route B, VidCloud)
              /d/<code>/watch_online
                --302--> __vega_bridge/link/<token>?provider=watch_online
                --302--> w1.md2stream.site/online.php?file=<name>
                --302--> w1.md2stream.site/nf/index.php?videoUrl=<R2 URL>
                         the videoUrl param IS the file (public R2)

Route A, measured 2026-12-09 (file 22351, Cylender BTS 480p):
    GET /download/22351 with Referer: <server page> (+ session cookies)
        --302--> https://flash.pmfiles.vip/files/22351/Cylender%20BTS%202026
                  %20MoodX%20Original%20Hindi%20Short%20Film%20480p%20HDRip.mp4
        Range bytes=0-1023 -> 206 video/mp4, bytes 0-1023/188636572
    Without an on-site Referer the endpoint 302s back to the homepage —
    the gate is the Referer (a homepage fetch seeds the cookie jar, but
    the homepage itself set no cookies in the probe).

Route B, measured 2026-12-09 (same file):
    /download/22351/vidcloud --302--> one.vidcloud.casa/s/tC2gKD3o (200)
    /d/tC2gKD3o/watch_online --302--> __vega_bridge -> md2stream
    -> nf/index.php?videoUrl=https://pub-e651a564e3dd4b40aeafd3333ec48767
       .r2.dev/Cylender.BTS.2026.MoodX.Original.Hindi.Short.Film.480p.HDRip.mp4
    Range bytes=0-1023 -> 206 video/mp4, bytes 0-1023/188638239
    The two routes serve slightly different encodes of the same title
    (188,636,572 B vs 188,638,239 B) — both are kept and ranked by
    measured resolve speed.

Rules baked in here, each measured, not assumed:

1. The final host is NEVER hardcoded. The pmfiles host comes from the
   /download/ Location header, the VidCloud host from the /vidcloud
   Location, the md2stream host from the bridge redirect, and the R2
   pub host from the videoUrl param — every one of those rotates
   (the R2 pub host differs per file), so a resolver that pins any of
   them breaks on the next title.
2. The signed/minted URL is a result of this call, never stored durably:
   both rows are ``is_temporary = 1`` and the dispatch layer should
   resolve at play time.
3. A failure (dead id, bounced to the homepage, non-media final, network
   error) returns an empty list — never a bridge URL dressed up as media.
   A /download/ hop that lands on the site homepage is the gate refusing
   us (no/bad Referer), not a dead file, but the answer is the same: [].

Stdlib only. No database access, no writes, no download: the final
response is Range-probed for exactly one byte.
"""

from __future__ import annotations

import http.cookiejar
import re
import time
import urllib.error
import urllib.parse
import urllib.request

#: Hosts a stored pagalmovies URL may live on. The live host is
#: ``pagalmovies.garden`` (2026-12-09 trace); ``.fit`` 301s to it and
#: ``.casa`` / ``.com.co`` (PAGALWORLD) are known mirrors. Any other host
#: is refused — a /file/ or /download/ URL on an unrelated domain is not
#: this site's endpoint.
SITE_HOSTS = frozenset({
    "pagalmovies.garden",
    "www.pagalmovies.garden",
    "pagalmovies.fit",
    "www.pagalmovies.fit",
    "pagalmovies.casa",
    "www.pagalmovies.casa",
    "pagalmovies.com.co",
    "www.pagalmovies.com.co",
})

_MEDIA_SUFFIXES = (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".m3u8")
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

#: The /download/ hop answers with its Location; a hop that lands back on
#: the site root is the gate, not a file.
_HOMEPAGE_PATHS = ("", "/")
#: Query params that carry the file itself on a bridge redirect. The
#: md2stream hop names it ``videoUrl``; the others are accepted so a
#: future bridge that renames the param still resolves instead of 404ing.
_FILE_PARAM_NAMES = ("videoUrl", "video", "url", "file", "link")

_FILE_RE = re.compile(r"^/file/(?P<id>\d{1,9})/(?P<slug>[^/?#]+?)"
                      r"(?:(?:\.mp4)?\.html?)?$", re.I)
_SERVER_RE = re.compile(r"^/server/(?P<id>\d{1,9})/(?P<slug>[^/?#]+?)(?:\.html?)?$",
                        re.I)
_DOWNLOAD_RE = re.compile(
    r"^/download/(?P<id>\d{1,9})(?:/(?P<route>vidcloud|server_2))?/?$",
    re.I)
_SERVER_HREF_RE = re.compile(
    r"""href\s*=\s*["'](?P<href>/server/\d{1,9}/[^"'\s<>]+)["']""", re.I)
_WATCH_ONLINE_HREF_RE = re.compile(
    r"""href\s*=\s*["'](?P<href>[^"'\s<>]*?/d/[A-Za-z0-9_-]+/watch_online[^"'\s<>]*)["']""",
    re.I)


def parse_pagalmovies_url(url: str | None) -> dict | None:
    """Split a stored pagalmovies URL into its parts, or None when not one.

    Returns ``{"id", "kind", "route", "slug", "host", "scheme"}`` where
    ``kind`` is ``"file"`` / ``"server"`` / ``"download"`` and ``route`` is
    ``"vidcloud"`` for a ``/download/<id>/vidcloud`` URL, else None.
    ``slug`` is empty for a bare ``/download/<id>`` URL. ``scheme`` is the
    input URL's own scheme — rebuilt hop URLs keep it (the canned chain
    runs on plain http; the live site is https).
    """
    if not url or not isinstance(url, str):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = parts.netloc.lower()
    if host not in SITE_HOSTS:
        return None
    path = parts.path
    match = _FILE_RE.match(path)
    if match:
        return {"id": match.group("id"), "kind": "file", "route": None,
                "slug": match.group("slug"), "host": host,
                "scheme": parts.scheme}
    match = _SERVER_RE.match(path)
    if match:
        return {"id": match.group("id"), "kind": "server", "route": None,
                "slug": match.group("slug"), "host": host,
                "scheme": parts.scheme}
    match = _DOWNLOAD_RE.match(path)
    if match:
        return {"id": match.group("id"), "kind": "download",
                "route": match.group("route"), "slug": "", "host": host,
                "scheme": parts.scheme}
    return None


def is_pagalmovies_url(url: str | None) -> bool:
    """True when ``url`` is a stored pagalmovies /file/, /server/ or
    /download/ URL."""
    return parse_pagalmovies_url(url) is not None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect handler that never follows: the Location header IS the
    answer on the /download/ and bridge hops."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class _Session:
    """One cookie jar + two openers (follow / no-follow) for one resolve,
    so the /server/ page's session carries onto the /download/ hop."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.follow = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.follow.addheaders = [("User-Agent", _USER_AGENT),
                                  ("Accept", "text/html,application/xhtml+xml,"
                                   "application/xml;q=0.9,*/*;q=0.8")]
        self.no_follow = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), _NoRedirect())
        self.no_follow.addheaders = [("User-Agent", _USER_AGENT)]

    def get(self, url, referer=None, timeout=15.0):
        """One GET following redirects: (status, final_url, body_text)."""
        headers = {}
        if referer:
            headers["Referer"] = referer
        try:
            with self.follow.open(urllib.request.Request(url, headers=headers),
                                  timeout=timeout) as response:
                body = response.read().decode("utf-8", "replace")
                return getattr(response, "status", 200) or 200, \
                    response.geturl(), body
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - a dead body is not a verdict
                body = ""
            return exc.code, url, body
        except (urllib.error.URLError, OSError, ValueError):
            return 0, url, ""

    def get_one_hop(self, url, referer=None, timeout=15.0):
        """One GET without following redirects: (status, location, body)."""
        headers = {}
        if referer:
            headers["Referer"] = referer
        try:
            with self.no_follow.open(
                    urllib.request.Request(url, headers=headers),
                    timeout=timeout) as response:
                body = response.read().decode("utf-8", "replace")
                location = response.headers.get("Location")
                return getattr(response, "status", 200) or 200, location, body
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            return exc.code, exc.headers.get("Location"), body
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None, ""


def _is_homepage(url: str, host: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.netloc.lower() == host and parts.path.rstrip("/") in _HOMEPAGE_PATHS


def _is_media(final_url: str, content_type: str | None) -> bool:
    if content_type and content_type.split(";")[0].strip().lower().startswith(
            ("video/", "audio/")):
        return True
    path = urllib.parse.urlsplit(final_url).path.lower()
    return path.endswith(_MEDIA_SUFFIXES)


def _range_probe(session: _Session, url: str, timeout: float = 15.0):
    """Range-probe one byte of ``url``: the media proof, never a download.

    Returns ``{"content_type", "content_length"}`` on a 206 (or a 200 that
    answers with media bytes, as Google usercontent does) with a media
    content type or suffix, else None.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Range": "bytes=0-0",
                      "Accept": "video/*,*/*;q=0.8"})
    try:
        with session.follow.open(request, timeout=timeout) as response:
            response.read(1)
            status = getattr(response, "status", 200) or 200
            content_type = response.headers.get("Content-Type")
            content_length = response.headers.get("Content-Length")
            content_range = response.headers.get("Content-Range")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError,
            ValueError):
        return None
    if status not in (200, 206):
        return None
    if not _is_media(url, content_type):
        return None
    length = content_range.split("/")[-1] if content_range else content_length
    return {"content_type": content_type, "content_length": length}


def _server_referer(session: _Session, parsed: dict, url: str,
                    timeout: float) -> str | None:
    """Find a server-page URL to send as Referer for the /download/ hop.

    From a /file/ or /server/ URL: fetch that page as stored (its slug
    spelling is the site's own — never rebuilt), read the /file/ page's
    /server/ href when present, fetch the server page (seeds the session
    cookie). From a bare /download/ URL: try the slug-less
    ``/server/<id>/`` page and use its final URL. Returns None when no
    server page could be reached — the /download/ hop without an on-site
    Referer bounces to the homepage.
    """
    host = parsed["host"]
    file_id = parsed["id"]
    if parsed["kind"] == "file":
        status, _url, body = session.get(url, timeout=timeout)
        if status != 200 or not body:
            return None
        match = _SERVER_HREF_RE.search(body)
        if not match:
            return None
        server_url = urllib.parse.urljoin(url, match.group("href"))
    elif parsed["kind"] == "server":
        server_url = url
    else:
        server_url = "%s://%s/server/%s/" % (parsed["scheme"], host, file_id)
    status, final_url, _body = session.get(server_url, timeout=timeout)
    if status != 200:
        return None
    return final_url or server_url


def _resolve_pmfiles(parsed: dict, url: str, timeout: float = 15.0) -> dict | None:
    """Route A: /download/<id> (Referer-gated) -> flash.pmfiles.vip file.

    Returns ``{"final_url", "content_type", "content_length", "ms"}`` or
    None. The pmfiles host comes from the hop's Location header, never
    from a constant.
    """
    session = _Session()
    referer = _server_referer(session, parsed, url, timeout)
    if referer is None:
        return None
    started = time.monotonic()
    download_url = "%s://%s/download/%s" % (parsed["scheme"], parsed["host"],
                                            parsed["id"])
    status, location, _body = session.get_one_hop(
        download_url, referer=referer, timeout=timeout)
    if status not in (301, 302, 303, 307, 308) or not location:
        return None
    final_url = urllib.parse.urljoin(download_url, location)
    if _is_homepage(final_url, parsed["host"]):
        return None
    probed = _range_probe(session, final_url, timeout=timeout)
    if probed is None:
        return None
    return {"final_url": final_url,
            "content_type": probed["content_type"],
            "content_length": probed["content_length"],
            "ms": round((time.monotonic() - started) * 1000, 1)}


def _resolve_vidcloud(parsed: dict, url: str, timeout: float = 15.0) -> dict | None:
    """Route B: /download/<id>/vidcloud -> VidCloud -> md2stream videoUrl.

    Returns ``{"final_url", "content_type", "content_length", "ms"}`` or
    None. Every hop's host comes from the previous hop's Location or the
    page's own href — the VidCloud host, the md2stream host and the R2
    pub host are all read live, never pinned.
    """
    session = _Session()
    referer = _server_referer(session, parsed, url, timeout)
    if referer is None:
        return None
    started = time.monotonic()
    download_url = "%s://%s/download/%s/vidcloud" % (
        parsed["scheme"], parsed["host"], parsed["id"])
    status, location, _body = session.get_one_hop(
        download_url, referer=referer, timeout=timeout)
    if status not in (301, 302, 303, 307, 308) or not location:
        return None
    vidcloud_url = urllib.parse.urljoin(download_url, location)
    if _is_homepage(vidcloud_url, parsed["host"]):
        return None
    status, _url, body = session.get(vidcloud_url, referer=referer,
                                     timeout=timeout)
    if status != 200 or not body:
        return None
    match = _WATCH_ONLINE_HREF_RE.search(body)
    if not match:
        return None
    watch_url = urllib.parse.urljoin(vidcloud_url, match.group("href"))
    current = watch_url
    for _ in range(6):
        status, location, _body = session.get_one_hop(
            current, referer=vidcloud_url, timeout=timeout)
        if status not in (301, 302, 303, 307, 308) or not location:
            return None
        current = urllib.parse.urljoin(current, location)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(current).query)
        for param in _FILE_PARAM_NAMES:
            value = query.get(param)
            if value and value[0].startswith(("http://", "https://")):
                final_url = value[0]
                probed = _range_probe(session, final_url, timeout=timeout)
                if probed is None:
                    return None
                return {"final_url": final_url,
                        "content_type": probed["content_type"],
                        "content_length": probed["content_length"],
                        "ms": round((time.monotonic() - started) * 1000, 1)}
    return None


def _row(parsed: dict, service: str, source_name: str,
         resolved: dict, source_url: str) -> dict:
    return {
        "source_name": source_name,
        "service": service,
        "resource_id": parsed["id"],
        "source_url": source_url,
        "final_url": resolved["final_url"],
        "is_temporary": 1,
    }


def unwrap_pmfiles(url: str, timeout: float = 15.0) -> list[dict]:
    """Resolve a pagalmovies URL via route A (/download/ -> pmfiles file).

    Returns a one-element list in the ``unwrap_mobilejsr`` shape, or ``[]``
    when the link is dead, gated, non-media or unreachable.
    """
    parsed = parse_pagalmovies_url(url)
    if parsed is None:
        return []
    resolved = _resolve_pmfiles(parsed, url, timeout=timeout)
    if resolved is None:
        return []
    return [_row(parsed, "pmfiles", "pagalmovies pmfiles download",
                 resolved, url)]


def unwrap_vidcloud(url: str, timeout: float = 15.0) -> list[dict]:
    """Resolve a pagalmovies URL via route B (VidCloud -> md2stream R2).

    Returns a one-element list in the ``unwrap_mobilejsr`` shape, or ``[]``
    when the link is dead, gated, non-media or unreachable.
    """
    parsed = parse_pagalmovies_url(url)
    if parsed is None:
        return []
    resolved = _resolve_vidcloud(parsed, url, timeout=timeout)
    if resolved is None:
        return []
    return [_row(parsed, "vidcloud", "pagalmovies vidcloud download",
                 resolved, url)]


def unwrap_pagalmovies(url: str, timeout: float = 15.0) -> list[dict]:
    """Resolve a pagalmovies URL via both routes, fastest first.

    Both routes serve the same title in slightly different encodes, so
    both rows are returned (pmfiles first only when it resolved faster).
    ``[]`` when neither route yields a file.
    """
    parsed = parse_pagalmovies_url(url)
    if parsed is None:
        return []
    rows = []
    resolved_a = _resolve_pmfiles(parsed, url, timeout=timeout)
    if resolved_a is not None:
        rows.append((resolved_a["ms"], _row(
            parsed, "pmfiles", "pagalmovies pmfiles download",
            resolved_a, url)))
    resolved_b = _resolve_vidcloud(parsed, url, timeout=timeout)
    if resolved_b is not None:
        rows.append((resolved_b["ms"], _row(
            parsed, "vidcloud", "pagalmovies vidcloud download",
            resolved_b, url)))
    rows.sort(key=lambda item: item[0])
    return [row for _ms, row in rows]
