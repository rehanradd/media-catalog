#!/usr/bin/env python3
"""
unwrap_mfdl.py — resolve a stored moviesflix mfdl.store link (or a
moviesflix post URL) to a direct Pixeldrain file.

The site's own model (verified live 2026-12-09, exhaustive site trace
§1.1.6 / lane-H §4, VM curl, no browser):

    post (moviesflix11.com) -> per-quality / per-episode links
        https://mfdl.store/download/<slug>?v=<N>        (movie variant)
        https://mfdl.store/download/<slug>?ep=S01E01    (series episode)
      -> mfdl.store download page (Next.js RSC) lists quality buttons
         (?v=0..4 -> 480P / 720P / 720P HEVC / 1080P / 1080P) and, per
         variant, "PixelServer" links /go/<base64>.<signature>
      -> /go/<token> --302--> https://pixeldrain.dev/u/<id>
      -> https://pixeldrain.dev/api/file/<id>  (public Pixeldrain API
         pattern, no key) -> Range 206 video/x-matroska

The /go/ token decodes (base64url, before the first ".") to
``<slug>:<variant>:0`` — the variant index is the ?v= value, so a stored
``?v=<N>`` URL resolves exactly its own variant. The mfdl page lists every
variant's tokens, so a ``?ep=`` URL (no v) resolves all of them, one row
per quality that Range-probes.

Measured 2026-12-09 (Kurukshetra S1 E01, fresh probes from the VM):
    /go/a3VydWtzaGV0cmEtc2Vhc29uLTEtMjAyNTowOjA.X2y3C4EQsDRi
        --302--> https://pixeldrain.dev/u/xYeokmT3
    Range bytes=0-1023 on pixeldrain.dev/api/file/xYeokmT3
        -> 206 video/x-matroska, bytes 0-1023/501339093,
           Content-Disposition: inline; filename="EP.1.2.3.4.5.
           Kurukshetra.S01.480p.HD.DesireMovies.MY 1.mkv"
    The /go/ token is the minting step — follow it live each time; no
    expiry was seen on the Pixeldrain URL itself.

"Not added yet" posts (verified live: A Talent for Murder 2026, Zebra
2024, Lord Curzon Ki Haveli 2025, Squad 36 2025, Wil 2024): the post
page carries "Download links for <title> are not added yet" and ZERO
mfdl.store anchors. The resolver honours that by returning [] — never a
dead link, never a request button dressed up as media. A post URL is
resolved by parsing its mfdl anchors (one row per anchor, first probed
variant only, capped at 12 anchors); a post with no anchors is [].

Rules baked in here, each measured, not assumed:

1. The final host is NEVER hardcoded. The Pixeldrain host comes from the
   /go/ hop's Location header (pixeldrain.dev today; the vCloud fix proved
   the project already had to move .com -> .dev), and the api/file URL is
   derived from that Location's own host — never rewritten to .com.
2. The /go/ token is followed, never constructed: the token is minted by
   the mfdl page per load. (Its base64 is only *decoded* to read the
   variant index, which the page itself also publishes as ?v= buttons.)
3. The resolved URL is a result of this call, never stored durably:
   rows are ``is_temporary = 1`` and the dispatch layer should resolve
   at play time.
4. The uplcm pop-under (data-dl click opens uplcm.com first) and the
   abscloud script on list pages are skipped entirely — the hrefs are
   clean, so a resolver never follows them.
5. A failure (dead slug, dead token, non-media final, network error)
   returns an empty list — never a gateway URL dressed up as media.

Stdlib only. No database access, no writes, no download: the final
response is Range-probed for exactly one byte.
"""

from __future__ import annotations

import base64
import binascii
import re
import time
import urllib.error
import urllib.parse
import urllib.request

#: Hosts a stored mfdl.store URL may live on.
MFDL_HOSTS = frozenset({
    "mfdl.store",
    "www.mfdl.store",
})

#: Hosts a moviesflix post URL may live on. The live host is
#: ``moviesflix11.com`` (2026-12-09 trace); ``moviesflix.casa`` 301s to
#: it and ``filmyflix.pro`` serves the same template as an unverified
#: mirror. Any other host is refused.
POST_HOSTS = frozenset({
    "moviesflix11.com",
    "www.moviesflix11.com",
    "moviesflix.casa",
    "www.moviesflix.casa",
    "filmyflix.pro",
    "www.filmyflix.pro",
})

#: Hosts a /go/ hop may land on. pixeldrain.dev is the live one (the
#: vCloud fix, 2026-12-09, proved the project already moved .com -> .dev
#: for PixelServer links); .com is kept because the file API answers on
#: both and older stored rows may still point at it.
PIXELDRAIN_HOSTS = frozenset({
    "pixeldrain.dev",
    "www.pixeldrain.dev",
    "pixeldrain.com",
    "www.pixeldrain.com",
})

_MEDIA_SUFFIXES = (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".m3u8")
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

#: The mfdl page is Next.js RSC: quality buttons (?v=N -> label) sit in
#: the buttons section BEFORE the first /go/ token, in variant order.
#: Pairing is best-effort — a page without readable labels still resolves,
#: with quality None.
_QUALITY_LABELS = ("720P HEVC", "2160P", "1080P", "720P", "480P", "300MB")
_QUALITY_RE = re.compile(
    r'"(%s)"' % "|".join(re.escape(label) for label in _QUALITY_LABELS))
_GO_HREF_RE = re.compile(r"""/go/(?P<token>[A-Za-z0-9_.\-]+)""")
#: Anchors on a moviesflix post page that point at an mfdl download
#: page. The host is NOT pinned here — ``parse_mfdl_url`` validates each
#: href, so a same-host test double and an unrelated /download/ link are
#: both handled by the parser, not by this pattern.
_MFDL_HREF_RE = re.compile(
    r"""href\s*=\s*["'](?P<href>https?://[^"'\s<>]*?/download/[^"'\s<>]+)["']""",
    re.I)
#: The marker a post carries while its links are still being added.
_NOT_ADDED_RE = re.compile(r"not added yet", re.I)

_DOWNLOAD_RE = re.compile(r"^/download/(?P<slug>[^/?#]+)/?$", re.I)
_GO_RE = re.compile(r"^/go/(?P<token>[A-Za-z0-9_.\-]+)/?$", re.I)
_PIXELDRAIN_RE = re.compile(
    r"^/(?:u|d|api/file)/(?P<id>[A-Za-z0-9_-]+)/?$", re.I)
_POST_RE = re.compile(
    r"^/(?:movie|series|tv)/(?P<slug>[^/?#]+?)(?:\.html?)?/?$", re.I)

#: A post URL resolves at most this many mfdl anchors — a series post
#: lists one anchor per episode/range, and each anchor is one resolve.
_MAX_POST_ANCHORS = 12


def _decode_go_token(token: str) -> tuple[str, int] | None:
    """Decode a /go/ token's base64 part to (slug, variant), or None.

    The token is ``<base64url(<slug>:<variant>:0)>.<signature>``; only
    the payload is decoded, to read the variant index the page itself
    also publishes as its ?v= buttons. The signature is never validated
    or constructed — the token is followed as minted.
    """
    payload = token.split(".")[0]
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    except (binascii.Error, ValueError):
        return None
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return None
    parts = text.split(":")
    if len(parts) != 3:
        return None
    try:
        variant = int(parts[1])
    except ValueError:
        return None
    return parts[0], variant


def parse_mfdl_url(url: str | None) -> dict | None:
    """Split a stored moviesflix / mfdl.store / Pixeldrain URL into parts.

    Returns ``{"kind", "slug", "variant", "episode", "token", "file_id",
    "host", "scheme"}`` where ``kind`` is ``"download"`` / ``"go"`` /
    ``"pixeldrain"`` / ``"post"``. ``variant`` is the ?v= value (int) when
    present, else None; ``episode`` is the ?ep= value when present.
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
    query = urllib.parse.parse_qs(parts.query)
    variant = None
    raw_variant = query.get("v", [None])[0]
    if raw_variant is not None:
        try:
            variant = int(raw_variant)
        except ValueError:
            variant = None
    episode = query.get("ep", [None])[0]
    if host in MFDL_HOSTS:
        match = _DOWNLOAD_RE.match(parts.path)
        if match:
            return {"kind": "download", "slug": match.group("slug"),
                    "variant": variant, "episode": episode, "token": None,
                    "file_id": None, "host": host, "scheme": parts.scheme}
        match = _GO_RE.match(parts.path)
        if match:
            return {"kind": "go", "slug": None, "variant": None,
                    "episode": None, "token": match.group("token"),
                    "file_id": None, "host": host, "scheme": parts.scheme}
    if host in PIXELDRAIN_HOSTS:
        match = _PIXELDRAIN_RE.match(parts.path)
        if match:
            return {"kind": "pixeldrain", "slug": None, "variant": None,
                    "episode": None, "token": None,
                    "file_id": match.group("id"), "host": host,
                    "scheme": parts.scheme}
    if host in POST_HOSTS:
        match = _POST_RE.match(parts.path)
        if match:
            return {"kind": "post", "slug": match.group("slug"),
                    "variant": variant, "episode": episode, "token": None,
                    "file_id": None, "host": host, "scheme": parts.scheme}
    return None


def is_mfdl_url(url: str | None) -> bool:
    """True when ``url`` is a moviesflix / mfdl.store / Pixeldrain URL."""
    return parse_mfdl_url(url) is not None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect handler that never follows: the Location header IS the
    answer on the /go/ hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class _Session:
    """One cookie jar + two openers (follow / no-follow) for one resolve."""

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

    Returns ``{"content_type", "content_length"}`` on a 206 (or a 200 that
    answers with media bytes) with a media content type or suffix, else
    None.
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


def _quality_labels(body: str) -> list[str]:
    """Quality-button labels in variant order, best-effort.

    The buttons section sits before the first /go/ token; labels there
    read 480P / 720P / 720P HEVC / 1080P in variant order. A page without
    readable labels yields [] and variants resolve with quality None.
    """
    first_go = body.find("/go/")
    section = body if first_go < 0 else body[:first_go]
    return [match.group(1) for match in _QUALITY_RE.finditer(section)]


def _page_tokens(body: str) -> list[str]:
    """Deduped /go/ tokens in page order."""
    seen = set()
    tokens = []
    for match in _GO_HREF_RE.finditer(body):
        token = match.group("token")
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


def _resolve_go_token(session: _Session, token: str, referer: str,
                      go_base: str, timeout: float = 15.0) -> dict | None:
    """Follow one /go/ token to its Pixeldrain file.

    Returns ``{"final_url", "file_id", "content_type", "content_length",
    "ms"}`` or None. The Pixeldrain host comes from the hop's Location
    header; the api/file URL is built on that host, never rewritten.
    ``go_base`` is the mfdl origin the token was read from (page URL or
    stored URL) — the token is followed there, never on a pinned host.
    """
    started = time.monotonic()
    go_url = "%s/go/%s" % (go_base.rstrip("/"), token)
    status, location, _body = session.get_one_hop(
        go_url, referer=referer, timeout=timeout)
    if status not in (301, 302, 303, 307, 308) or not location:
        return None
    target = urllib.parse.urljoin(go_url, location)
    try:
        parts = urllib.parse.urlsplit(target)
    except ValueError:
        return None
    if parts.netloc.lower() not in PIXELDRAIN_HOSTS:
        return None
    match = _PIXELDRAIN_RE.match(parts.path)
    if not match:
        return None
    file_id = match.group("id")
    api_url = "%s://%s/api/file/%s" % (parts.scheme, parts.netloc, file_id)
    probed = _range_probe(session, api_url, timeout=timeout)
    if probed is None:
        return None
    return {"final_url": api_url, "file_id": file_id,
            "content_type": probed["content_type"],
            "content_length": probed["content_length"],
            "ms": round((time.monotonic() - started) * 1000, 1)}


def _resolve_mfdl_page(session: _Session, page_url: str,
                       want_variant: int | None,
                       timeout: float = 15.0) -> list[dict]:
    """Resolve one mfdl download page: one row per probed variant.

    ``want_variant`` (the stored ?v=) restricts to that variant; None
    resolves every variant on the page. Returns ``[(variant, quality,
    resolved)]`` for the variants that Range-probed, in page order.
    """
    status, _url, body = session.get(page_url, timeout=timeout)
    if status != 200 or not body:
        return []
    tokens = _page_tokens(body)
    if not tokens:
        return []
    labels = _quality_labels(body)
    by_variant: dict[int, list[str]] = {}
    order: list[int] = []
    for token in tokens:
        decoded = _decode_go_token(token)
        if decoded is None:
            continue
        _slug, variant = decoded
        if variant not in by_variant:
            by_variant[variant] = []
            order.append(variant)
        by_variant[variant].append(token)
    if want_variant is not None:
        order = [want_variant] if want_variant in by_variant else []
    resolved = []
    try:
        page_parts = urllib.parse.urlsplit(page_url)
    except ValueError:
        return []
    go_base = "%s://%s" % (page_parts.scheme, page_parts.netloc)
    for variant in order:
        quality = labels[variant] if variant < len(labels) else None
        for token in by_variant[variant]:
            hit = _resolve_go_token(session, token, page_url, go_base,
                                    timeout=timeout)
            if hit is not None:
                resolved.append((variant, quality, hit))
                break
    return resolved


def _row(parsed: dict, variant: int | None, quality: str | None,
         resolved: dict, source_url: str) -> dict:
    label = "moviesflix"
    if parsed.get("episode"):
        label += " %s" % parsed["episode"]
    if quality:
        label += " %s" % quality
    elif variant is not None:
        label += " v%s" % variant
    return {
        "source_name": "%s download" % label,
        "service": "pixeldrain",
        "resource_id": resolved["file_id"],
        "source_url": source_url,
        "final_url": resolved["final_url"],
        "is_temporary": 1,
    }


def _resolve_download(parsed: dict, url: str, session: _Session,
                      timeout: float = 15.0) -> list[dict]:
    rows = []
    for variant, quality, hit in _resolve_mfdl_page(
            session, url, parsed["variant"], timeout=timeout):
        rows.append(_row(parsed, variant, quality, hit, url))
    return rows


def _resolve_go(parsed: dict, url: str, session: _Session,
                timeout: float = 15.0) -> list[dict]:
    go_base = "%s://%s" % (parsed["scheme"], parsed["host"])
    hit = _resolve_go_token(session, parsed["token"], url, go_base,
                            timeout=timeout)
    if hit is None:
        return []
    return [_row(parsed, None, None, hit, url)]


def _resolve_pixeldrain(parsed: dict, url: str, session: _Session,
                       timeout: float = 15.0) -> list[dict]:
    api_url = "%s://%s/api/file/%s" % (parsed["scheme"], parsed["host"],
                                       parsed["file_id"])
    probed = _range_probe(session, api_url, timeout=timeout)
    if probed is None:
        return []
    hit = {"final_url": api_url, "file_id": parsed["file_id"],
           "content_type": probed["content_type"],
           "content_length": probed["content_length"], "ms": 0.0}
    return [_row(parsed, None, None, hit, url)]


def _resolve_post(parsed: dict, url: str, session: _Session,
                  timeout: float = 15.0) -> list[dict]:
    """Resolve a moviesflix post URL via its mfdl anchors.

    "Not added yet" (or no mfdl anchors at all) returns [] — the post
    has no link to serve, and the resolver says so instead of inventing
    one. Each anchor resolves to its first probed variant only (the
    anchor's ?v= when present, else variant 0's group), capped at 12
    anchors, so one series post yields one row per episode/range.
    """
    status, _url, body = session.get(url, timeout=timeout)
    if status != 200 or not body:
        return []
    if _NOT_ADDED_RE.search(body):
        return []
    anchors = []
    seen = set()
    for match in _MFDL_HREF_RE.finditer(body):
        href = match.group("href")
        if href not in seen:
            seen.add(href)
            anchors.append(href)
    rows = []
    for href in anchors[:_MAX_POST_ANCHORS]:
        anchor = parse_mfdl_url(href)
        if anchor is None or anchor["kind"] != "download":
            continue
        want = anchor["variant"] if anchor["variant"] is not None else 0
        for variant, quality, hit in _resolve_mfdl_page(
                session, href, want, timeout=timeout):
            rows.append(_row(anchor, variant, quality, hit, href))
    return rows


def unwrap_mfdl(url: str, timeout: float = 15.0) -> list[dict]:
    """Resolve a moviesflix / mfdl.store / Pixeldrain URL to direct media.

    Accepts an mfdl download URL (``?v=<N>`` resolves that variant, ``?ep=``
    or bare resolves every variant), a ``/go/<token>`` URL, a Pixeldrain
    ``/u/<id>`` URL, or a moviesflix post URL (mfdl anchors only; "not
    added yet" posts return []). Returns one row per probed file in the
    ``unwrap_mobilejsr`` shape, or ``[]`` when nothing resolves.
    """
    parsed = parse_mfdl_url(url)
    if parsed is None:
        return []
    session = _Session()
    if parsed["kind"] == "download":
        return _resolve_download(parsed, url, session, timeout=timeout)
    if parsed["kind"] == "go":
        return _resolve_go(parsed, url, session, timeout=timeout)
    if parsed["kind"] == "pixeldrain":
        return _resolve_pixeldrain(parsed, url, session, timeout=timeout)
    return _resolve_post(parsed, url, session, timeout=timeout)
