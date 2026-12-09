#!/usr/bin/env python3
"""MultiMovies ``/download/`` page parser.

The ``/download/<slug>-<id>`` route serves one page per title with the
title's fast-download mirror buttons (one package card per quality/print,
each holding a grid of ``<a class="dl-mirror-btn">`` anchors to external
hosts). Mirrors are title-dependent: some titles carry a full list, others
serve the empty state "No download mirrors found for this selection" with
zero buttons. That empty state is a normal result (zero mirrors), not an
error, and it must never be confused with a missing route: the bare
``/download/`` route and the ``/movie/<slug>/download`` /
``/series/<slug>/season/<n>/episode/<n>/download`` forms genuinely 404,
while ``/download/<slug>-<id>`` (and the slug-only form it canonicalizes
to) returns 200.

Measured live 2026-12-09 (Mumbai VM, curl): Dhurandhar
``/download/dhurandhar-the-revenge-152000`` -> 200, 137,939 B, 23 mirror
buttons across one package; fresh movie ``/download/mookuthi-amman-2`` ->
200, 124,010 B, empty state; fresh series ``/download/the-substitute`` ->
200, 124,112 B, "Season 1 Complete Batch Zip", empty state.

This module only parses the page and, optionally, HEAD/Range-probes each
mirror (no file is ever downloaded). Every mirror carries the canonical
``service`` / ``backend`` / ``category`` from :mod:`host_classifier`, so the
parsed list hands straight to the existing resolvers via
:func:`resolver_jobs`. It does not resolve mirrors itself.
"""

from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

try:  # Same-directory helper; the parser stays usable without it.
    from host_classifier import backend_of, classify
except ImportError:  # pragma: no cover - exercised only outside the repo
    backend_of = None  # type: ignore[assignment]
    classify = None  # type: ignore[assignment]


# Live base measured 2026-12-09. The domain rotates; callers that resolve
# the base themselves should pass it in instead of relying on this default.
DEFAULT_BASE_URL = "https://m1.multimovies.bar"

EMPTY_STATE_TEXT = "No download mirrors found for this selection"
_TITLE_SUFFIX = " | MultiMovies"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
_MAX_PAGE_BYTES = 4 * 1024 * 1024
# A HEAD that the host refuses (method not allowed / not implemented) is
# retried once as a one-byte Range GET, which is the cheapest live check.
_HEAD_RETRY_STATUSES = {405, 501}
_ALIVE_STATUSES = {200, 206}


def download_page_url(base_url: str, slug: str, title_id: int | None = None) -> str:
    """Build the ``/download/`` URL for a title.

    ``title_id`` appends the ``-<id>`` suffix (``/download/<slug>-<id>``);
    without it the slug-only form (``/download/<slug>``) is used, which is
    also where the server canonicalizes the suffixed form for series batch
    pages (301).
    """
    clean_slug = str(slug or "").strip().strip("/")
    if not clean_slug:
        raise ValueError("A download page needs a non-empty slug.")
    if title_id is not None:
        clean_slug = f"{clean_slug}-{int(title_id)}"
    return urllib.parse.urljoin(
        str(base_url or DEFAULT_BASE_URL).rstrip("/") + "/",
        f"download/{clean_slug}",
    )


def _clean_text(value: str) -> str:
    """Collapse a scrap of page text to one readable line.

    The page source carries literal ``\\n`` escape sequences between tags,
    so they are stripped before whitespace is collapsed.
    """
    text = html.unescape(value or "")
    text = text.replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
    return re.sub(r"\s+", " ", text).strip()


def _mirror_service(url: str) -> tuple[str, str, str]:
    """Return ``(service, backend, category)`` for a mirror URL.

    ``service`` is the hostname slug (the same stamp
    ``import_multimovies.parse_download_mirrors`` uses); ``backend`` and
    ``category`` come from the host classifier when it is available.
    """
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    service = re.sub(r"[^a-z0-9]+", "-", host).strip("-") or "unknown"
    if classify is not None:
        found = classify(url)
        return service, found.backend, found.category
    if backend_of is not None:
        return service, backend_of(url), "unknown"
    return service, "unknown", "unknown"


class _DownloadPageParser(HTMLParser):
    """Pull package cards and mirror buttons out of a /download/ page."""

    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.title = ""
        self._in_title = False
        self._title_parts: list[str] = []
        # Stack of class-sets for open <div>s; a package card or quality
        # block only ends when its own <div> closes, not when any nested
        # <div> (header, grid) closes.
        self._div_stack: list[set[str]] = []
        self._package_depth = 0  # >0 while inside div.dl-package-card
        self._quality_depth = 0  # >0 while inside div.dl-package-quality
        self._label_parts: list[str] = []
        self._current_label = ""
        self._in_anchor = False
        self._anchor_href = ""
        self._anchor_parts: list[str] = []
        self.packages: list[dict] = []
        self._seen_urls: set[str] = set()

    # -- HTMLParser callbacks ------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        classes = set((attrs_map.get("class") or "").lower().split())
        if tag == "title":
            self._in_title = True
            return
        if tag == "div":
            self._div_stack.append(classes)
            if "dl-package-card" in classes:
                self._package_depth += 1
                self._current_label = ""
                self.packages.append({"label": "", "mirrors": []})
            elif "dl-package-quality" in classes and self._package_depth:
                self._quality_depth += 1
                self._label_parts = []
        elif tag == "a" and "dl-mirror-btn" in classes:
            href = (attrs_map.get("href") or "").strip()
            if href:
                self._in_anchor = True
                self._anchor_href = urllib.parse.urljoin(self.page_url, href)
                self._anchor_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = _clean_text("".join(self._title_parts))
            if self.title.endswith(_TITLE_SUFFIX):
                self.title = self.title[: -len(_TITLE_SUFFIX)]
        elif tag == "div" and self._div_stack:
            classes = self._div_stack.pop()
            if "dl-package-quality" in classes and self._quality_depth:
                self._quality_depth -= 1
                if self._quality_depth == 0 and self.packages:
                    self._current_label = _clean_text("".join(self._label_parts))
                    self.packages[-1]["label"] = self._current_label
            if "dl-package-card" in classes and self._package_depth:
                self._package_depth -= 1
        elif tag == "a" and self._in_anchor:
            self._in_anchor = False
            self._record_mirror()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._quality_depth:
            self._label_parts.append(data)
        if self._in_anchor:
            self._anchor_parts.append(data)

    # -- helpers ---------------------------------------------------------------
    def _record_mirror(self) -> None:
        href = self._anchor_href
        parsed = urllib.parse.urlsplit(href)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return
        if href in self._seen_urls:
            return
        self._seen_urls.add(href)
        label = _clean_text("".join(self._anchor_parts)) or parsed.hostname
        service, backend, category = _mirror_service(href)
        mirror = {
            "host": parsed.hostname.lower(),
            "url": href,
            "label": label[:240],
            "service": service,
            "backend": backend,
            "category": category,
            "package": self._current_label,
            "liveness": None,
        }
        if self._package_depth and self.packages:
            self.packages[-1]["mirrors"].append(mirror)
        else:
            # A mirror button outside any package card still counts; it
            # belongs to an unlabeled package.
            if not self.packages or self.packages[-1]["label"]:
                self.packages.append({"label": "", "mirrors": []})
            self.packages[-1]["mirrors"].append(mirror)


def parse_download_page(page_html: str, page_url: str) -> dict:
    """Parse a fetched ``/download/`` page into packages and mirrors.

    Returns ``{"page_url", "title", "empty", "packages", "mirrors"}``.
    ``empty`` is True only when the page carries the site's own empty
    state; a page with no mirrors and no empty state is ``empty=False``
    with zero mirrors, so a caller can tell "no mirrors listed" apart
    from "the site says this title has none".
    """
    parser = _DownloadPageParser(page_url)
    parser.feed(page_html or "")
    parser.close()
    packages = [pkg for pkg in parser.packages if pkg["mirrors"] or pkg["label"]]
    mirrors = [mirror for pkg in packages for mirror in pkg["mirrors"]]
    return {
        "page_url": page_url,
        "title": parser.title,
        "empty": EMPTY_STATE_TEXT in (page_html or ""),
        "packages": packages,
        "mirrors": mirrors,
    }


def probe_mirror(url: str, timeout: float = 10.0, opener=None) -> dict:
    """Cheap liveness check for one mirror URL. No file is downloaded.

    HEAD first; hosts that refuse HEAD get one retry as a one-byte Range
    GET. Redirects are followed and the final URL is reported. ``alive``
    is True only for a final 200/206; 404/410 (and any transport error)
    is dead. The response body is never read beyond a single byte.
    """
    opener = opener or urllib.request.build_opener()
    headers = {"User-Agent": _USER_AGENT}
    result = {
        "url": url,
        "final_url": url,
        "status": None,
        "alive": False,
        "content_type": "",
        "content_length": "",
        "error": "",
    }
    try:
        response = _open_probe(opener, url, headers, timeout, head=True)
    except urllib.error.HTTPError as exc:
        if exc.code in _HEAD_RETRY_STATUSES:
            try:
                response = _open_probe(opener, url, headers, timeout, head=False)
            except urllib.error.HTTPError as retry_exc:
                result.update(status=retry_exc.code, error=f"HTTP {retry_exc.code}")
                return result
            except (urllib.error.URLError, OSError, ValueError) as retry_exc:
                result.update(error=str(retry_exc))
                return result
        else:
            result.update(status=exc.code, error=f"HTTP {exc.code}")
            return result
    except (urllib.error.URLError, OSError, ValueError) as exc:
        result.update(error=str(exc))
        return result
    with response as resp:
        status = getattr(resp, "status", None) or 200
        try:
            final_url = resp.geturl()
        except AttributeError:
            final_url = url
        headers_map = getattr(resp, "headers", None)
        content_type = ""
        content_length = ""
        if headers_map is not None:
            content_type = headers_map.get("Content-Type", "") or ""
            content_length = headers_map.get("Content-Length", "") or ""
        result.update(
            final_url=final_url or url,
            status=status,
            alive=status in _ALIVE_STATUSES,
            content_type=content_type,
            content_length=content_length,
        )
    return result


def _open_probe(opener, url: str, headers: dict, timeout: float, *, head: bool):
    method = "HEAD" if head else "GET"
    request_headers = dict(headers)
    if not head:
        request_headers["Range"] = "bytes=0-0"
    request = urllib.request.Request(url, headers=request_headers, method=method)
    return opener.open(request, timeout=timeout)


def fetch_download_page(
    base_url: str,
    slug: str,
    title_id: int | None = None,
    timeout: float = 20.0,
    opener=None,
) -> dict:
    """Fetch one ``/download/`` page. Never raises for an HTTP status.

    Returns ``{"url", "status", "final_url", "html", "error"}``. A non-200
    status (404 for a wrong form, 301 canonicalization already followed
    by the opener) is data, not an exception; only a transport failure
    (``URLError``/``OSError``) propagates. The body is capped so a bad
    response cannot fill memory.
    """
    url = download_page_url(base_url, slug, title_id)
    opener = opener or urllib.request.build_opener()
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": "text/html"}, method="GET"
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or 200
            try:
                final_url = response.geturl()
            except AttributeError:
                final_url = url
            raw = response.read(_MAX_PAGE_BYTES + 1)[: _MAX_PAGE_BYTES]
    except urllib.error.HTTPError as exc:
        return {
            "url": url,
            "status": exc.code,
            "final_url": url,
            "html": "",
            "error": f"HTTP {exc.code}",
        }
    return {
        "url": url,
        "status": status,
        "final_url": final_url or url,
        "html": raw.decode("utf-8", errors="replace"),
        "error": "",
    }


def collect_download_mirrors(
    base_url: str,
    slug: str,
    title_id: int | None = None,
    *,
    probe: bool = False,
    timeout: float = 20.0,
    probe_timeout: float = 10.0,
    opener=None,
) -> dict:
    """Fetch a title's ``/download/`` page and parse its mirror list.

    One call for the common path: ``{"url", "status", "final_url",
    "title", "empty", "packages", "mirrors", "error"}``. A 200 page with
    the empty state returns zero mirrors with ``empty=True``; a non-200
    fetch returns zero mirrors with ``status``/``error`` set. With
    ``probe=True`` each mirror also carries its HEAD/Range ``liveness``.
    """
    fetched = fetch_download_page(
        base_url, slug, title_id, timeout=timeout, opener=opener
    )
    if fetched["status"] != 200:
        return {
            "url": fetched["url"],
            "status": fetched["status"],
            "final_url": fetched["final_url"],
            "title": "",
            "empty": False,
            "packages": [],
            "mirrors": [],
            "error": fetched["error"],
        }
    parsed = parse_download_page(fetched["html"], fetched["final_url"])
    if probe:
        for mirror in parsed["mirrors"]:
            mirror["liveness"] = probe_mirror(
                mirror["url"], timeout=probe_timeout, opener=opener
            )
    return {
        "url": fetched["url"],
        "status": fetched["status"],
        "final_url": fetched["final_url"],
        "title": parsed["title"],
        "empty": parsed["empty"],
        "packages": parsed["packages"],
        "mirrors": parsed["mirrors"],
        "error": "",
    }


def resolver_jobs(parsed: dict) -> list[dict]:
    """Hand a parsed mirror list to the existing resolvers.

    One job per mirror: the canonical ``service``/``backend`` the
    resolver dispatch keys on, plus the host, URL, button label and
    package it came from. Mirrors with a recorded ``liveness`` keep it,
    so a caller can skip dead ones before resolving.
    """
    jobs = []
    for mirror in parsed.get("mirrors", []):
        jobs.append(
            {
                "service": mirror.get("service", "unknown"),
                "backend": mirror.get("backend", "unknown"),
                "category": mirror.get("category", "unknown"),
                "url": mirror["url"],
                "host": mirror.get("host", ""),
                "label": mirror.get("label", ""),
                "package": mirror.get("package", ""),
                "liveness": mirror.get("liveness"),
            }
        )
    return jobs
