#!/usr/bin/env python3
"""bollyflix3_download.py — Bollyflix3 download route to the bfdl bridge.

Robots re-check §2 F8 / §4 Q6 (lane-A §2 F3), live-verified from the VM
2026-12-09 on a fresh title (``Scene`` 2026 Tamil HD):

    detail page  /movie/watch-<slug>
      -> download page /download/watch-<slug>          (200, ~88 KB)
      -> bfdl.link/download/<slug>?v=0  and  ?v=1     (both variants)

The bfdl bridge itself (``/go/`` tokens -> moviesdl file) already has a
resolver, ``importers.host_resolvers.unwrap_bfdl`` — this module is only
the handoff: find the site's own per-title download page, read its two
bfdl variant URLs out of it, and hand each variant to that resolver,
v0 first, v1 as the fallback (v0/v1 are likely quality/server variants).

100% Python standard library only. No live network in the tests: the
HTTP fetch and the bfdl unwrap are both injected.
"""

from __future__ import annotations

import re
import urllib.parse

#: Live base for bollyflix3 (robots re-check: thebollyflix.io.in is
#: CF-blocked headlessly; bollyflix3.asia is the live base).
BOLLYFLIX3_BASE_URL = "https://bollyflix3.asia"

#: bfdl variant links as they appear on a /download/ page:
#: ``bfdl.link/download/<slug>?v=0`` / ``?v=1``. The scheme may be
#: https:// or protocol-relative; the slug is the watch-slug.
BFDL_VARIANT_RE = re.compile(
    r"""(?:https?:)?//bfdl\.link/download/(?P<slug>[A-Za-z0-9_.-]+)\?v=(?P<variant>[01])"""
)


def normalize_watch_slug(slug: str) -> str:
    """Normalizes any slug form to the bare ``watch-<slug>`` form.

    Accepts ``scene-2026-tamil-hd``, ``watch-scene-2026-tamil-hd``,
    ``/movie/watch-scene-2026-tamil-hd``, ``/download/watch-...`` and a
    full ``https://bollyflix3.asia/movie/watch-...`` URL.
    """
    text = (slug or "").strip()
    if "://" in text:
        text = urllib.parse.urlsplit(text).path
    text = text.strip("/")
    for prefix in ("movie/", "download/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    if not text.startswith("watch-"):
        text = "watch-" + text
    return text


def download_page_url(base_url: str, slug: str) -> str:
    """The site's per-title download page: ``<base>/download/watch-<slug>``."""
    return f"{(base_url or BOLLYFLIX3_BASE_URL).rstrip('/')}/download/{normalize_watch_slug(slug)}"


def extract_bfdl_variant_urls(html: str) -> list[str]:
    """Reads the bfdl variant URLs out of a /download/ page, in page order.

    Returns ``https://bfdl.link/download/<slug>?v=0`` then ``?v=1``
    (the live order on 2/2 traced titles plus the fresh Scene probe),
    deduped. Any other ``?v=`` value or host is ignored.
    """
    urls: list[str] = []
    seen: set[str] = set()
    for m in BFDL_VARIANT_RE.finditer(html or ""):
        url = f"https://bfdl.link/download/{m.group('slug')}?v={m.group('variant')}"
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def fetch_bfdl_variants(slug: str, fetch, base_url: str = BOLLYFLIX3_BASE_URL) -> list[str]:
    """Fetches the /download/ page for ``slug`` and returns its bfdl variants.

    ``fetch`` is an injected callable taking a URL and returning
    ``(status, body_text)``. A non-200 page yields no variants.
    """
    url = download_page_url(base_url, slug)
    try:
        status, body = fetch(url)
    except Exception:
        return []
    if status != 200 or not body:
        return []
    return extract_bfdl_variant_urls(body)


def unwrap_bollyflix3_download(slug: str, fetch, unwrap=None,
                               base_url: str = BOLLYFLIX3_BASE_URL) -> dict:
    """Resolves a bollyflix3 title to a playable file via the bfdl bridge.

    Fetches ``/download/watch-<slug>``, reads the bfdl ``?v=0`` / ``?v=1``
    variants, and hands each to the bfdl resolver (``unwrap`` — defaults
    to ``importers.host_resolvers.unwrap_bfdl``, imported lazily so this
    module stays importable standalone). The first variant whose result
    has ``status == "active"`` wins; if neither is active, the last
    variant's result is returned so the caller sees the real failure.
    With no variants on the page, returns an ``unknown`` result naming
    the download page.
    """
    if unwrap is None:
        from importers.host_resolvers import unwrap_bfdl as unwrap

    page_url = download_page_url(base_url, slug)
    variants = fetch_bfdl_variants(slug, fetch, base_url=base_url)
    if not variants:
        return {
            "service": "bfdl",
            "status": "unknown",
            "notes": [f"download page {page_url} carries no bfdl variant link"],
            "final_url": None,
            "embed_url": page_url,
            "is_temporary": 1,
            "expires_in": None,
        }
    last = None
    for variant in variants:
        last = unwrap(variant)
        if isinstance(last, dict) and last.get("status") == "active":
            return last
    return last
