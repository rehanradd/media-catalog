#!/usr/bin/env python3
"""Per-URL request headers for the play/download bundle (app fix #1, server half).

The app (branch ``fix/per-url-headers-cookie-session``) parses ``http_headers``
on every play candidate into ``PlaybackInfo.httpHeaders`` and sends those
headers verbatim on every request path — player, keeps, ahead buffer,
downloads, subtitle fetches. The server sent none, so a header-gated host
could never play: this module is the server half. It is the one place that
decides which headers a link's file request needs, and it is pure: no I/O,
no database, no network, stdlib only, so the bundle builders and the unit
tests can call it without a fixture.

The mechanism, in one sentence: each resolver already knows which headers
its file endpoint demands — the media probe it runs carries exactly them —
so the table below mirrors the resolvers' own probe headers, keyed by the
service that produced the file (or, when the service names no rule, by the
embed URL's host), and the bundle attaches the result as ``http_headers``
on the link view that already carries the stream handle.

Deliberate publication (same pattern as the ``decrypt: "aes-ctr"`` marker in
``catalog_api._link_view``): a ``Referer`` value names the embed page, and
an ``Origin`` names the embed origin — both are upstream addresses, which
the provenance edge otherwise never lets through. They are published
anyway, because they are not navigation: no client is sent to that page,
the value is only ever attached as a request header on the file the
resolver already proved, and without it the file 403s. ``redact.PROVENANCE``
deliberately does NOT list ``http_headers`` (the key survives
``scrub_public``), and ``sweep_public_edge.assert_clean`` strips
``http_headers`` values before its upstream-host scan, so the sweep keeps
flagging every other upstream host while tolerating exactly this one
deliberate publication.

What is NEVER served:

* ``Cookie`` — a cookie is a live session value, minted by a resolver
  during a resolve, and it is served only when the caller hands this
  module a value it holds right now (``live_cookie``). No resolver
  verdict carries one today, so no bundle carries one today, and the
  helper's default is to omit it. A stale, stored, hardcoded or
  placeholder cookie is never served: the callers pass nothing, and
  the parameter is the seam a future resolve-time caller uses when a
  verdict first carries a live session cookie.
* ``User-Agent`` and the rest of a resolver's browser fingerprint — the
  player sends its own; only the gating headers (``Referer`` /
  ``Origin`` / ``Cookie``) travel.
* Hop-by-hop and framing headers (``Host``, ``Range``, ``Content-Length``,
  ``Connection``, ...) — the transport owns them, and the app's
  ``HttpHeaders.sanitize`` drops them too. ``sanitize_headers`` here is
  the server-side mirror, so a future table entry cannot smuggle one in.
* A ``Referer`` naming the file itself. The value is the embed *page*;
  when the stored URL IS the file (a direct link whose ``url`` equals
  its ``final_url``, or whose URL ends in a media suffix), there is no
  page to name, so the embed-derived value is omitted rather than
  invented. Static values (a fixed origin the resolver measured) are
  unaffected — they name no per-link page.

Matching: a rule fires when the link's ``service`` names it OR when the
embed URL's host or the final URL's host matches its host pattern, so a
chained resolve (cineverse serving a vidrift stream) and an import whose
service is a bare hostname (kisskh) both resolve. First matching rule
wins; a rule that matches but cannot build its value (no embed page to
name) answers ``{}`` instead of falling through to a lesser rule.
"""
from __future__ import annotations

import re
import urllib.parse

#: Header names a per-link map must never carry, even if a future table
#: entry names one: hop-by-hop framing the transport owns, and ``Host``,
#: which names the wrong machine after our redirector's 302. Mirrors the
#: app's ``HttpHeaders.FORBIDDEN_NAMES`` (which also drops ``Range``: the
#: resume offset belongs to the downloader / Media3, never to this map).
FORBIDDEN_NAMES = frozenset({
    "host", "content-length", "connection", "transfer-encoding",
    "keep-alive", "upgrade", "proxy-authorization", "proxy-connection",
    "te", "trailer", "range",
})

#: The only header names this module ever emits. Anything else is a bug,
#: caught by ``sanitize_headers`` rather than trusted to the table.
ALLOWED_NAMES = frozenset({"referer", "origin", "cookie"})

#: A stored URL that IS the file, not a page: the media suffixes the
#: direct-media unwrapper recognises (``host_resolvers.DIRECT_MEDIA_SUFFIX_RE``).
_MEDIA_SUFFIX_RE = re.compile(r"\.(?:m3u8|mp4|mkv|webm|mov)$", re.I)


def _host_of(url):
    """Lowercased hostname of a URL, or "" when it has none."""
    try:
        return (urllib.parse.urlsplit(str(url or "").strip()).hostname or "").lower()
    except (ValueError, AttributeError):
        return ""


def _is_http_url(url) -> bool:
    """True for an absolute http(s) URL with a host — the only shape a
    Referer/Origin value may take."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _origin_of(url):
    """``scheme://host[:port]`` of a URL, or "" when it has no usable origin."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def _page_url(embed_url, final_url):
    """The embed page to name as Referer, or "" when there is none.

    The stored URL is a page only when it is not the file itself: a
    direct link stores the file URL as ``url`` (equal to ``final_url``,
    or ending in a media suffix), and naming the file as its own
    Referer would fail the very gate the header exists to pass.
    """
    embed = str(embed_url or "").strip()
    if not _is_http_url(embed):
        return ""
    final = str(final_url or "").strip()
    if final:
        try:
            same = (urllib.parse.urlsplit(embed)._replace(fragment="").geturl()
                    == urllib.parse.urlsplit(final)._replace(fragment="").geturl())
        except ValueError:
            same = embed == final
        if same:
            return ""
    if _MEDIA_SUFFIX_RE.search(urllib.parse.urlsplit(embed).path or ""):
        return ""
    return urllib.parse.urlsplit(embed)._replace(fragment="").geturl()


def sanitize_headers(headers) -> dict:
    """The headers that may actually go out: trimmed, blank names/values
    dropped, forbidden and unknown names dropped, control characters
    refused (a CR/LF in a value is header injection, never a header).
    Case is preserved as sent. A non-dict input is {} — a caller fault
    must never break the bundle."""
    if not isinstance(headers, dict):
        return {}
    out = {}
    for name, value in headers.items():
        clean_name = str(name or "").strip()
        clean_value = str(value or "").strip()
        if not clean_name or not clean_value:
            continue
        lowered = clean_name.lower()
        if lowered in FORBIDDEN_NAMES or lowered not in ALLOWED_NAMES:
            continue
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean_value):
            continue
        if lowered == "referer" and not _is_http_url(clean_value):
            continue
        if lowered == "origin" and not _origin_of(clean_value):
            continue
        out[clean_name] = clean_value
    return out


class _Rule:
    """One header-gated host family: how it is recognised, what it needs.

    ``services`` are the resolver's own ``SERVICE_*`` names (or the bare
    name an importer stores); ``host_res`` mirror the resolvers' own host
    matchers, so a rotated brand host still matches when the resolver
    still claims it. ``kind`` is ``"referer_embed"`` (Referer is the
    embed page), ``"referer_static"`` (Referer is a fixed origin the
    resolver measured) or ``"origin_embed"`` (Origin is the embed
    origin). ``value`` is the static value for the static kind.
    """

    __slots__ = ("services", "host_res", "kind", "value", "grounding")

    def __init__(self, *, services, host_res, kind, value="", grounding=""):
        self.services = frozenset(services)
        self.host_res = tuple(host_res)
        self.kind = kind
        self.value = value
        self.grounding = grounding

    def matches(self, service: str, hosts) -> bool:
        if service and service in self.services:
            return True
        return any(host and any(rx.search(host) for rx in self.host_res)
                   for host in hosts)


# The table. Every entry cites the measurement it rests on; an entry
# without a resolver measurement says so (app G1 contract) instead of
# borrowing another host's evidence.
_RULES = (
    _Rule(
        services={"vidrift"},
        host_res=[re.compile(r"(?:^|\.)vidrift\.net$", re.I)],
        kind="referer_static", value="https://embed.vidrift.net/",
        grounding="host_resolvers.unwrap_vidrift: the media probe carries "
                  "Referer: VIDRIFT_EMBED_REFERER (Cloudflare-gated host).",
    ),
    _Rule(
        services={"cineverse"},
        host_res=[re.compile(r"(?:^|\.)(?:modiplay\.xyz|cineverse\.[a-z]+)$", re.I),
                  re.compile(r"(?:^|\.)vidrift\.net$", re.I)],
        kind="referer_static", value="https://embed.vidrift.net/",
        grounding="host_resolvers.unwrap_cineverse: the direct-vidrift path "
                  "probes with the vidrift Referer — the file IS a vidrift "
                  "stream; the vidrift final host matches too.",
    ),
    _Rule(
        services={"doodstream"},
        host_res=[re.compile(
            r"(?:^|\.)(?:doodstream\.com|dood\.(?:watch|pm|to|la|so|li|sh|yt|wf|ws)"
            r"|playmogo\.com|dooood\.com)$", re.I)],
        kind="referer_embed",
        grounding="host_resolvers.unwrap_doodstream: the media probe carries "
                  "Referer: <landed embed URL>; the stored URL may name the "
                  "pre-redirect brand host, so this is the best page known.",
    ),
    _Rule(
        services={"vidout"},
        host_res=[re.compile(r"(?:^|\.)vidout\.pages\.dev$", re.I)],
        kind="referer_embed",
        grounding="host_resolvers.unwrap_vidout: master, variant and segment "
                  "fetches all carry Referer: <vidout page URL> — a bare GET "
                  "404s on the CDN.",
    ),
    _Rule(
        services={"iqsmart"},
        host_res=[re.compile(r"(?:^|\.)iqsmartgames\.com$", re.I)],
        kind="referer_static", value="https://hanerix.com/",
        grounding="host_resolvers.unwrap_iqsmart: the media probe carries "
                  "Referer: https://hanerix.com/.",
    ),
    _Rule(
        services={"filmu"},
        host_res=[re.compile(r"(?:^|\.)(?:filmu\.in|vidly\.pro)$", re.I)],
        kind="referer_static", value="https://vidly.pro/",
        grounding="host_resolvers.unwrap_filmu: the media probe carries "
                  "Referer: https://vidly.pro/.",
    ),
    _Rule(
        services={"transferit"},
        host_res=[re.compile(r"(?:^|\.)transfer\.it$", re.I)],
        kind="referer_static", value="https://transfer.it/",
        grounding="host_resolvers.unwrap_transferit: the media probe "
                  "carries Referer: https://transfer.it/ — the minted "
                  "MEGA address 403s a bare request.",
    ),
    _Rule(
        services={"kisskh"},
        host_res=[re.compile(r"(?:^|\.)kisskh\.[a-z]{2,}$", re.I)],
        kind="referer_embed",
        grounding="App G1 contract only (V2CatalogWireTest: 'a header-gated "
                  "link (KissKH Referer, vidrock Origin)'): no server-side "
                  "KissKH resolver exists to measure against, so this entry "
                  "is the app contract's claim, not a probe. The importer "
                  "stores service = the source host, so the host rule is "
                  "what fires.",
    ),
    _Rule(
        services={"vidrock"},
        host_res=[re.compile(r"(?:^|\.)vidrock\.[a-z]{2,}$", re.I)],
        kind="origin_embed",
        grounding="App G1 contract only (same test comment): no vidrock "
                  "presence anywhere server-side, so this entry is the app "
                  "contract's claim, not a probe.",
    ),
)


def headers_for_link(*, service=None, embed_url=None, final_url=None,
                     live_cookie=None) -> dict:
    """The ``http_headers`` map for one link, or ``{}`` when it needs none.

    ``service`` is the link's stored service string, ``embed_url`` its
    stored source URL (the embed page for a resolve link, the file
    itself for a direct link) and ``final_url`` its stored resolved file
    URL when known. ``live_cookie`` is a session cookie value the caller
    holds right now from a live resolve — never a stored, hardcoded or
    placeholder value; no caller passes one today, so no bundle carries
    a Cookie today. A fresh dict is returned every call: callers may
    mutate it without touching the table.
    """
    service_norm = str(service or "").strip().lower()
    hosts = [_host_of(embed_url), _host_of(final_url)]
    headers: dict = {}
    for rule in _RULES:
        if not rule.matches(service_norm, hosts):
            continue
        if rule.kind == "referer_static":
            headers = {"Referer": rule.value}
        elif rule.kind == "referer_embed":
            page = _page_url(embed_url, final_url)
            headers = {"Referer": page} if page else {}
        elif rule.kind == "origin_embed":
            origin = _origin_of(embed_url) if _page_url(embed_url, final_url) else ""
            headers = {"Origin": origin} if origin else {}
        break
    cookie = str(live_cookie or "").strip()
    if cookie:
        headers = dict(headers)
        headers["Cookie"] = cookie
    return sanitize_headers(headers)
