#!/usr/bin/env python3
"""
unwrap_fzsdl.py — resolve a filmyzilla (mfilmyzilla template) fzsdl.xyz
cloud link — or a post URL carrying them — to direct media, via either
of the cloud page's two headless routes.

The site's own model (verified live 2026-12-09, exhaustive site trace
§1.1.7–8 / lane-F §1.3, VM curl, no browser):

    mfilmyzilla.in post -> per-quality links
        https://fzsdl.xyz/cloud/<id>     e.g. 480p-HEVC 440 MB (7OMzuVp1qE),
                                          720p-HEVC, 720p-HD, 1080p-HD
      -> cloud page fans out to 8 mirrors; TWO are headless:
      (a) "Cloud Direct" -> https://pub-<id>.r2.dev/<path>/<file>.mkv
              ?expired=...&userid=...&vaid=...
              (public Cloudflare R2, Range 206 video/x-matroska)
      (b) "Direct Download (10Gbps)" ->
              https://fffast.filesdl.in/zdownload.php?id=...&token=...
              --301--> https://video-downloads.googleusercontent.com/...
              (Google Drive direct file; the 301 IS the file)

Measured 2026-12-09 (How to Rob a Bank 2026, 480p-HEVC, fresh probes
from the VM):
    Cloud Direct R2: Range bytes=0-1023 -> 206 video/x-matroska,
        bytes 0-1023/463874399.
    fffast: 301 -> video-downloads.googleusercontent.com; Range bytes=
        0-1023 on the target -> 200 video/mkv, content-length 463874399
        (googleusercontent ignores Range and answers 200 with the full
        length; the probe reads exactly one byte either way), same file.

NOT built here, on purpose: the filmyzilla95 /verified/ route (trace
§1.1.7, lane-F §1.2) now needs a JS-rendered fetch — plain curl 403s
on the /dl/ hop — so it needs a browser and is out of scope for this
headless resolver. The other six cloud mirrors (HubCloud, GDFlix,
Drivenext, GoFile, Buzz, Telegram bot) are also skipped: HubCloud and
GDFlix already have project resolvers, Drivenext is a gated file page,
and the rest were not traced to a file.

Rules baked in here, each measured, not assumed:

1. The R2 pub host is NEVER hardcoded. It comes from the cloud page's
   own "Cloud Direct" href, live, per file — the current host
   (pub-35244532857443728bcd0ba8811fde5e.r2.dev) rotates, and the
   HubCDN trace already proved R2 pub hosts differ per file. The
   googleusercontent host likewise comes from the fffast 301, never
   from a constant.
2. The R2 URL carries ?expired= — re-mint per play. Both rows are
   ``is_temporary = 1`` and the dispatch layer should resolve at play
   time.
3. Both routes serve the same file (identical 463,874,399 B) — both
   rows are returned from a cloud URL, fastest first, like the
   pagalmovies twin routes. From a post URL each cloud anchor yields
   its faster route only, so one post yields one row per quality.
4. A failure (dead cloud id, dead mirror, non-media final, network
   error) returns an empty list — never a cloud-page URL dressed up
   as media.

Stdlib only. No database access, no writes, no download: the final
response is Range-probed for exactly one byte.
"""

from __future__ import annotations

import html as html_lib
import re
import time
import urllib.error
import urllib.parse
import urllib.request

#: Hosts a stored fzsdl cloud URL may live on.
FZSDL_HOSTS = frozenset({
    "fzsdl.xyz",
    "www.fzsdl.xyz",
})

#: Hosts a filmyzilla post URL may live on. The mfilmyzilla template
#: (the one that serves fzsdl links) lives on ``mfilmyzilla.in``; the
#: filmyzilla95 template serves /verified/ links instead and is out of
#: scope here. ``thefilmyzilla.in`` 301s to mfilmyzilla.in.
POST_HOSTS = frozenset({
    "mfilmyzilla.in",
    "www.mfilmyzilla.in",
    "thefilmyzilla.in",
    "www.thefilmyzilla.in",
    "filmyzilla95.com",
    "www.filmyzilla95.com",
})

#: Hosts an fffast zdownload URL may live on.
FFFAST_HOSTS = frozenset({
    "fffast.filesdl.in",
    "www.fffast.filesdl.in",
})

#: Hosts a "Direct Download" hop may land on. googleusercontent is the
#: live one; the check is a suffix so the host's own subdomains still
#: match, and nothing else is accepted as a file. ``FFFAST_TARGET_HOSTS``
#: is empty in production — tests union their loopback netloc into it so
#: the hop logic is exercised end to end on one host.
GOOGLEUSERCONTENT_SUFFIX = ".googleusercontent.com"
FFFAST_TARGET_HOSTS = frozenset()

_MEDIA_SUFFIXES = (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".m3u8")
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

_CLOUD_RE = re.compile(r"^/cloud/(?P<id>[A-Za-z0-9_-]+)/?$", re.I)
_FFFAST_RE = re.compile(r"^/zdownload\.php$", re.I)
_POST_RE = re.compile(
    r"^/(?P<slug>[^/?#]+?)(?:\.html?)?/?$", re.I)
#: Anchors on the cloud page: href + link text. The text names the
#: mirror ("Cloud Direct", "Direct Download (10Gbps)", "Download -
#: HubCloud", ...); only the two verified headless ones are followed.
_ANCHOR_RE = re.compile(
    r"""<a\s[^>]*?href\s*=\s*["'](?P<href>[^"']+)["'][^>]*?>(?P<label>.*?)</a>""",
    re.I | re.S)
#: Anchors on a post page: the label sits inside the anchor
#: (<div class="dll">Download 440Mb {480p-HEVC}</div>).
_POST_ANCHOR_RE = re.compile(
    r"""<a\s[^>]*?href\s*=\s*["'](?P<href>https?://[^"']*?/cloud/[A-Za-z0-9_-]+)["'][^>]*?>(?P<label>.*?)</a>""",
    re.I | re.S)
_LABEL_TEXT_RE = re.compile(r"<[^>]+>")
_QUALITY_RE = re.compile(r"\{\s*(?P<q>[^}]+?)\s*\}", re.I)

#: A post URL resolves at most this many cloud anchors — a post lists
#: one anchor per quality (4 on the traced post).
_MAX_POST_ANCHORS = 8


def _clean_label(raw: str) -> str:
    """Strip tags + collapse whitespace from an anchor's inner HTML."""
    text = _LABEL_TEXT_RE.sub(" ", raw or "")
    return re.sub(r"\s+", " ", text).strip()


def _quality_from_label(label: str) -> str | None:
    """The {480p-HEVC} tag inside a post anchor's label, or None."""
    match = _QUALITY_RE.search(label or "")
    return match.group("q").strip() if match else None


def parse_fzsdl_url(url: str | None) -> dict | None:
    """Split a stored fzsdl / filmyzilla URL into its parts.

    Returns ``{"kind", "cloud_id", "slug", "host", "scheme"}`` where
    ``kind`` is ``"cloud"`` / ``"fffast"`` / ``"r2"`` / ``"post"``.
    A bare public-R2 file URL (``*.r2.dev`` with a media suffix) is
    kind ``"r2"``; an fffast zdownload URL is kind ``"fffast"``.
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
    if host in FZSDL_HOSTS:
        match = _CLOUD_RE.match(parts.path)
        if match:
            return {"kind": "cloud", "cloud_id": match.group("id"),
                    "slug": None, "host": host, "scheme": parts.scheme}
    if host in FFFAST_HOSTS:
        if _FFFAST_RE.match(parts.path):
            return {"kind": "fffast", "cloud_id": None, "slug": None,
                    "host": host, "scheme": parts.scheme}
    if host.endswith(".r2.dev"):
        path = parts.path.lower()
        if path.endswith(_MEDIA_SUFFIXES):
            return {"kind": "r2", "cloud_id": None, "slug": None,
                    "host": host, "scheme": parts.scheme}
    if host in POST_HOSTS:
        match = _POST_RE.match(parts.path)
        if match and match.group("slug"):
            return {"kind": "post", "cloud_id": None,
                    "slug": match.group("slug"), "host": host,
                    "scheme": parts.scheme}
    return None


def is_fzsdl_url(url: str | None) -> bool:
    """True when ``url`` is an fzsdl / fffast / R2 / filmyzilla URL."""
    return parse_fzsdl_url(url) is not None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect handler that never follows: the Location header IS the
    answer on the fffast hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class _Session:
    """One opener pair (follow / no-follow) for one resolve."""

    def __init__(self):
        self.follow = urllib.request.build_opener()
        self.follow.addheaders = [("User-Agent", _USER_AGENT),
                                  ("Accept", "text/html,application/xhtml+xml,"
                                   "application/xml;q=0.9,*/*;q=0.8")]
        self.no_follow = urllib.request.build_opener(_NoRedirect())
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


def _is_media(final_url: str, content_type: str | None) -> bool:
    if content_type and content_type.split(";")[0].strip().lower().startswith(
            ("video/", "audio/")):
        return True
    path = urllib.parse.urlsplit(final_url).path.lower()
    return path.endswith(_MEDIA_SUFFIXES)


def _range_probe(session: _Session, url: str, timeout: float = 15.0):
    """Range-probe one byte of ``url``: the media proof, never a download.

    Returns ``{"content_type", "content_length"}`` on a 206 (or a 200
    that answers with media bytes, as Google usercontent does) with a
    media content type or suffix, else None.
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


def _cloud_mirrors(body: str, page_url: str) -> dict:
    """The cloud page's two headless mirror hrefs: {"r2": url, "fffast": url}.

    Matched on the anchor's own label text ("Cloud Direct", "Direct
    Download"), never on URL shape alone — the R2 pub host rotates, so
    a shape match would pin yesterday's host. Hrefs are HTML-unescaped
    (the page writes ``&amp;`` in query strings) and resolved against
    the cloud page URL when relative.
    """
    mirrors = {}
    for match in _ANCHOR_RE.finditer(body or ""):
        label = _clean_label(match.group("label")).lower()
        href = html_lib.unescape(match.group("href")).strip()
        href = urllib.parse.urljoin(page_url, href)
        if not href.startswith(("http://", "https://")):
            continue
        if "cloud direct" in label:
            mirrors.setdefault("r2", href)
        elif "direct download" in label:
            mirrors.setdefault("fffast", href)
    return mirrors


def _resolve_r2(session: _Session, url: str, timeout: float = 15.0):
    """Range-probe a Cloud Direct R2 URL: the media proof, or None."""
    started = time.monotonic()
    probed = _range_probe(session, url, timeout=timeout)
    if probed is None:
        return None
    return {"final_url": url, "content_type": probed["content_type"],
            "content_length": probed["content_length"],
            "ms": round((time.monotonic() - started) * 1000, 1)}


def _resolve_fffast(session: _Session, url: str, referer: str,
                    timeout: float = 15.0):
    """Follow an fffast zdownload URL one hop to Google Drive and probe it.

    Returns the resolved dict or None. The googleusercontent host comes
    from the 301 Location; anything else is refused.
    """
    started = time.monotonic()
    status, location, _body = session.get_one_hop(
        url, referer=referer, timeout=timeout)
    if status not in (301, 302, 303, 307, 308) or not location:
        return None
    target = urllib.parse.urljoin(url, location)
    try:
        parts = urllib.parse.urlsplit(target)
    except ValueError:
        return None
    host = parts.netloc.lower()
    if not (host.endswith(GOOGLEUSERCONTENT_SUFFIX)
            or host in FFFAST_TARGET_HOSTS):
        return None
    probed = _range_probe(session, target, timeout=timeout)
    if probed is None:
        return None
    return {"final_url": target, "content_type": probed["content_type"],
            "content_length": probed["content_length"],
            "ms": round((time.monotonic() - started) * 1000, 1)}


def _row(service: str, source_name: str, resource_id: str,
         resolved: dict, source_url: str) -> dict:
    return {
        "source_name": source_name,
        "service": service,
        "resource_id": resource_id,
        "source_url": source_url,
        "final_url": resolved["final_url"],
        "is_temporary": 1,
    }


def _label(quality: str | None) -> str:
    return "filmyzilla fzsdl%s download" % (
        " %s" % quality if quality else "")


def _resolve_cloud(session: _Session, cloud_url: str, cloud_id: str,
                   quality: str | None, timeout: float = 15.0) -> list[dict]:
    """Resolve one fzsdl cloud page: both routes, fastest first."""
    status, _url, body = session.get(cloud_url, timeout=timeout)
    if status != 200 or not body:
        return []
    mirrors = _cloud_mirrors(body, cloud_url)
    scored = []
    if mirrors.get("r2"):
        hit = _resolve_r2(session, mirrors["r2"], timeout=timeout)
        if hit is not None:
            scored.append((hit["ms"], _row(
                "fzsdl", _label(quality), cloud_id, hit, cloud_url)))
    if mirrors.get("fffast"):
        hit = _resolve_fffast(session, mirrors["fffast"], cloud_url,
                              timeout=timeout)
        if hit is not None:
            scored.append((hit["ms"], _row(
                "gdrive", _label(quality) + " (google drive)", cloud_id,
                hit, cloud_url)))
    scored.sort(key=lambda item: item[0])
    return [row for _ms, row in scored]


def _resolve_post(parsed: dict, url: str, session: _Session,
                  timeout: float = 15.0) -> list[dict]:
    """Resolve a filmyzilla post URL via its fzsdl cloud anchors.

    One row per anchor — the faster of its two routes — capped at 8
    anchors, so one post yields one row per quality. A post with no
    fzsdl anchors is [].
    """
    status, _url, body = session.get(url, timeout=timeout)
    if status != 200 or not body:
        return []
    anchors = []
    seen = set()
    for match in _POST_ANCHOR_RE.finditer(body):
        href = html_lib.unescape(match.group("href")).strip()
        if href in seen:
            continue
        seen.add(href)
        anchors.append((href, _quality_from_label(
            _clean_label(match.group("label")))))
    rows = []
    for href, quality in anchors[:_MAX_POST_ANCHORS]:
        anchor = parse_fzsdl_url(href)
        if anchor is None or anchor["kind"] != "cloud":
            continue
        resolved = _resolve_cloud(session, href, anchor["cloud_id"],
                                  quality, timeout=timeout)
        if resolved:
            rows.append(resolved[0])
    return rows


def unwrap_fzsdl(url: str, timeout: float = 15.0) -> list[dict]:
    """Resolve an fzsdl / fffast / R2 / filmyzilla URL to direct media.

    Accepts an fzsdl cloud URL (both routes, fastest first), an fffast
    zdownload URL, a bare public-R2 file URL, or a filmyzilla post URL
    (one row per cloud anchor). Returns one row per probed file in the
    ``unwrap_mobilejsr`` shape, or ``[]`` when nothing resolves.
    """
    parsed = parse_fzsdl_url(url)
    if parsed is None:
        return []
    session = _Session()
    if parsed["kind"] == "cloud":
        return _resolve_cloud(session, url, parsed["cloud_id"], None,
                              timeout=timeout)
    if parsed["kind"] == "fffast":
        hit = _resolve_fffast(session, url, url, timeout=timeout)
        if hit is None:
            return []
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        file_id = (query.get("id", [""])[0]
                   or urllib.parse.urlsplit(hit["final_url"]).path)
        return [_row("gdrive", "filmyzilla fzsdl direct download"
                     " (google drive)", file_id, hit, url)]
    if parsed["kind"] == "r2":
        hit = _resolve_r2(session, url, timeout=timeout)
        if hit is None:
            return []
        file_id = urllib.parse.unquote(
            urllib.parse.urlsplit(url).path.rstrip("/").split("/")[-1])
        return [_row("fzsdl", "filmyzilla fzsdl cloud direct", file_id,
                     hit, url)]
    return _resolve_post(parsed, url, session, timeout=timeout)
