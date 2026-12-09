#!/usr/bin/env python3
"""
import_xprimehub.py — Dedicated staging importer and scraper for XprimeHub (https://xprimehub.pics).

ADULT CONTENT — SCRAPE ONLY, NEVER PUBLISH.
XprimeHub's whole catalog is 18+ adult movies and web series (site title:
"XprimeHub - Download 18+ Indian OTT Web Series & Adult Movies Free", verified
live by the owner 2026-11-08). Every row this importer writes carries
is_18_plus = 1, asserted here AND by site authority (fast_fetch.ADULT_SOURCE_SITES
contains "xprimehub"), so no title parsing is needed and none is trusted to do
the job alone. Flagged rows must never appear on any public surface (no listing,
no play — the operator panel is the only exception, NULL = PUBLIC). Do not add a
publish path for this site; do not merge its staging DB into the public catalog
without the adult-flag hiding proof in the Session 104 checkpoint.

Key Features:
  1. Dedicated staging SQLite database: xprimehub.db (isolated from production fast_fetch.db).
  2. Full sitemap sync across the post-sitemap1..5 sub-sitemaps.
  2a. WP REST seed (``/wp-json/wp/v2/posts``, X-WP-Total 7,296 proven
      live 2026-11-23) into the same sitemap_cache queue the scraper
      reads. The site's edge cache serves random stale page bodies for
      the REST route, so the seed validates every page (full count +
      strictly-decreasing post ids) and skips pages it cannot verify —
      in practice only the newest ~200 posts (pages 1-2) are reachable
      this way; the sitemap seed is the full enumeration.
  3. Nexdrive bridge extraction (one per post, "Download Now") with mirror
     resolution (fastdl / vcloud / vegadrive / filepress via fast_fetch unwrappers,
     everything else stored as-is with the domain as the service; vglist.cv is
     recorded as a redirect, never resolved to a file — Lane B retry §1.3).
  4. TV Series: episode blocks (-:Episodes: N:-) become one release per episode.
  5. Resumable via sitemap_cache table.
  6. 100% Python Standard Library. Zero external pip packages.

Usage:
    python Fast_Fetch/import_xprimehub.py --sync-sitemap              # Ingest all sitemap URLs
    python Fast_Fetch/import_xprimehub.py --sync-rest                 # Seed queue from WP REST posts
    python Fast_Fetch/import_xprimehub.py --limit 10                  # Scrape 10 pending titles
    python Fast_Fetch/import_xprimehub.py --workers 5 --delay 0.3    # Full background run
    python Fast_Fetch/import_xprimehub.py --status                    # Show current database counts
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import os
import re
import signal
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Add Fast_Fetch to sys.path
BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch
from config import staging_db_path
from domain_resolver import get_active_base_url, resolve_if_dead

DEFAULT_BASE_URL = "https://xprimehub.pics"
SITE_NAME = "xprimehub"
DEFAULT_DB_PATH = staging_db_path("xprimehub")
STATUS_FILE = BASE_DIR / "xprimehub_status.json"

STOP_REQUESTED = False


def _sigint_handler(signum, frame):
    global STOP_REQUESTED
    print("\n[!] Graceful shutdown requested... Finishing current requests.", flush=True)
    STOP_REQUESTED = True


signal.signal(signal.SIGINT, _sigint_handler)
signal.signal(signal.SIGTERM, _sigint_handler)


def get_ssl_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class XprimeHubClient:
    """HTTP Client with rate limiting and retry handling for XprimeHub & Nexdrive."""

    def __init__(self, base_url: str | None = None, request_interval: float = 0.3, retries: int = 3):
        # Session 106: the registry is the source of truth for the
        # live domain; an explicit base_url (CLI --base-url) still wins.
        self.base_url = (base_url or get_active_base_url(SITE_NAME, DEFAULT_BASE_URL)).rstrip("/")
        self.request_interval = max(0.0, request_interval)
        self.retries = max(1, retries)
        self.ssl_ctx = get_ssl_context()
        self._next_request_at = 0.0
        self._lock = threading.Lock()

    def _wait(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next_request_at:
                time.sleep(self._next_request_at - now)
            self._next_request_at = time.monotonic() + self.request_interval

    def _fetch(self, url: str, referer: str | None = None, timeout: int = 15) -> tuple[int, str, str, dict]:
        """One GET with retries. Returns (status, final_url, text, headers).

        Headers are lower-cased. A transport failure after all retries is
        (0, url, "", {}). ``get_text`` is the headers-free view of this;
        ``get_with_headers`` is the full view (the WP REST sync needs
        ``X-WP-Total`` to page reliably).
        """
        headers = {
            "User-Agent": fast_fetch.USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            headers["Referer"] = referer
        elif url.startswith(self.base_url):
            headers["Referer"] = self.base_url + "/"

        req = urllib.request.Request(url, headers=headers)
        for attempt in range(self.retries):
            self._wait()
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx) as resp:
                    text = resp.read().decode("utf-8", errors="replace")
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    return resp.status, resp.geturl(), text, hdrs
            except urllib.error.HTTPError as e:
                if attempt == self.retries - 1:
                    try:
                        hdrs = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
                    except Exception:
                        hdrs = {}
                    return e.code, url, "", hdrs
                time.sleep(1.0)
            except Exception:
                if attempt == self.retries - 1:
                    return 0, url, "", {}
                time.sleep(1.0)
        return 0, url, "", {}

    def get_text(self, url: str, referer: str | None = None, timeout: int = 15) -> tuple[int, str, str]:
        status, final_url, text, _hdrs = self._fetch(url, referer=referer, timeout=timeout)
        return status, final_url, text

    def get_with_headers(self, url: str, referer: str | None = None, timeout: int = 15) -> tuple[int, str, str, dict]:
        """Like get_text but also returns the lower-cased response headers."""
        return self._fetch(url, referer=referer, timeout=timeout)



def sync_sitemap_to_db(client: XprimeHubClient, db_path: Path) -> int:
    """Fetches all post XML sub-sitemaps from XprimeHub and populates sitemap_cache."""
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()

    main_sitemap_url = f"{client.base_url}/sitemap.xml"
    print(f"[*] Fetching master sitemap index from {main_sitemap_url}...", flush=True)
    status, _, xml_text = client.get_text(main_sitemap_url)
    if status != 200 or not xml_text:
        sub_sitemaps = [f"{client.base_url}/post-sitemap.xml"]
    else:
        sub_locs = re.findall(r'<loc>(https?://[^<]+)</loc>', xml_text)
        sub_sitemaps = [l.strip() for l in sub_locs if "post-sitemap" in l]
        if not sub_sitemaps:
            sub_sitemaps = [f"{client.base_url}/post-sitemap.xml"]

    print(f"[*] Found {len(sub_sitemaps)} post sub-sitemap files to ingest.", flush=True)

    all_urls = []
    for idx, s_url in enumerate(sub_sitemaps, 1):
        print(f"    [{idx}/{len(sub_sitemaps)}] Ingesting {s_url}...", flush=True)
        s_code, _, s_xml = client.get_text(s_url)
        if s_code != 200 or not s_xml:
            continue
        locs = re.findall(r'<loc>(https?://[^<]+)</loc>', s_xml)
        post_urls = [
            l.strip() for l in locs
            if l.strip().endswith("/") and not any(k in l for k in ["/category/", "/tag/", "/page/"])
        ]
        all_urls.extend(post_urls)

    unique_urls = list(dict.fromkeys(all_urls))
    print(f"[✓] Discovered {len(unique_urls):,} total unique post URLs across all sitemaps.", flush=True)

    records = [
        (url, None, url.rstrip("/").split("/")[-1], 0, "xprimehub")
        for url in unique_urls
    ]

    with fast_fetch._DB_WRITE_LOCK:
        with fast_fetch.get_db() as conn:
            for start in range(0, len(records), 2000):
                chunk = records[start:start + 2000]
                conn.executemany(
                    """
                    INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(loc) DO UPDATE SET
                        slug = excluded.slug,
                        site = excluded.site;
                    """,
                    chunk,
                )

    print(f"[✓] Successfully populated {len(records):,} URLs into sitemap_cache in {db_path.name}\n", flush=True)
    return len(records)


def _is_post_link(link: str, base_url: str) -> bool:
    """A WP REST ``link`` worth queueing: on this host, not a taxonomy/page URL."""
    if not link or not link.startswith(base_url):
        return False
    return not any(k in link for k in ["/category/", "/tag/", "/page/"])


def sync_wp_rest_to_db(client: XprimeHubClient, db_path: Path, per_page: int = 100,
                       max_page_retries: int = 8) -> int:
    """Seeds sitemap_cache from the open WP REST posts route (proven live
    2026-11-23: X-WP-Total 7296, no auth).

    POISONED EDGE CACHE (measured 2026-11-23, Oracle VM egress): the same
    ``/wp-json/wp/v2/posts?per_page=100&page=N`` URL answers at random with
    one of several cached bodies — the per_page=1 body (1 item), the
    per_page=2 body (2 items), page 1's 100-item body, or page 2's 100-item
    body — all HTTP 200, all ``cf-cache-status: HIT``, for ANY page number.
    A cache-buster query param does NOT help and neither do no-cache request
    headers: the cache key ignores the query string. So this sync NEVER
    trusts a page at face value. It reads ``X-WP-Total`` (7296 in every
    variant), derives the page count, and accepts a page only when it
    returns its full expected item count AND every queued post id is
    strictly below every id accepted so far (WP lists newest-first, so a
    later page's ids must all be older). A page that never fills in after
    ``max_page_retries`` is logged and skipped — the sync continues instead
    of truncating the catalog at a poisoned page, and the sitemap seed
    still covers the skipped URLs. In practice the edge cache only ever
    serves the page-1 and page-2 bodies, so a REST seed covers at most the
    newest ~200 posts (measured live 2026-11-23: pages 3-73 all skipped);
    the sitemap seed is the full enumeration. Queueing is identical to
    ``sync_sitemap_to_db`` (same columns, same site tag) so the existing
    page scraper picks the queue up unchanged. The WP post date lands in
    ``lastmod``; the WP post id has no column in this schema and is not
    stored.
    """
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()

    def _fetch_page(page: int):
        url = (f"{client.base_url}/wp-json/wp/v2/posts"
               f"?per_page={per_page}&page={page}&_fields=id,date,slug,link")
        status, _, text, headers = client.get_with_headers(url)
        if status != 200 or not text:
            return None, None, status
        try:
            items = json.loads(text)
        except json.JSONDecodeError:
            return None, None, status
        if not isinstance(items, list):
            return None, None, status
        total = None
        try:
            total = int((headers or {}).get("x-wp-total") or 0) or None
        except (TypeError, ValueError):
            total = None
        return items, total, status

    probe_items, total, status = _fetch_page(1)
    if probe_items is None:
        print(f"[!] WP REST page 1 -> {status}; nothing seeded.", flush=True)
        return 0
    if total is None:
        # No total header (offline/mock client): fall back to paging until a
        # short or empty page, the pre-2026-11-23 behaviour.
        total_pages = None
    else:
        total_pages = max(1, -(-total // per_page))

    queued: list[tuple] = []
    failed_pages: list[int] = []
    floor_id: int | None = None  # smallest post id accepted so far
    page = 1
    pending_first = probe_items  # page 1 already fetched once
    while True:
        if total_pages is not None and page > total_pages:
            break
        if total_pages is None:
            want = per_page
        elif page < total_pages:
            want = per_page
        else:
            want = max(0, total - per_page * (total_pages - 1))
        accepted = None
        for _ in range(max_page_retries):
            if pending_first is not None:
                items_p = pending_first
                pending_first = None
            else:
                items_p, _, _ = _fetch_page(page)
            if items_p is None:
                continue
            kept = [it for it in items_p if isinstance(it, dict)
                    and _is_post_link((it.get("link") or "").strip(), client.base_url)]
            if total_pages is None and len(kept) < per_page:
                accepted = kept  # fallback mode: a short page IS the last page
                break
            if len(kept) < want:
                continue  # poisoned short variant — retry
            ids = [it.get("id") for it in kept if isinstance(it.get("id"), int)]
            if ids and floor_id is not None and max(ids) >= floor_id:
                continue  # poisoned cross-page variant — retry
            accepted = kept
            break
        if accepted is None:
            failed_pages.append(page)
            print(f"[!] WP REST page {page}: no clean copy after"
                  f" {max_page_retries} tries; skipped.", flush=True)
            if total_pages is None:
                break
            page += 1
            continue
        ids = [it.get("id") for it in accepted if isinstance(it.get("id"), int)]
        if ids:
            floor_id = min(ids) if floor_id is None else min(floor_id, min(ids))
        for item in accepted:
            link = (item.get("link") or "").strip()
            queued.append((link, (item.get("date") or None),
                           (item.get("slug") or link.rstrip("/").split("/")[-1]),
                           0, "xprimehub"))
        print(f"    [REST] page {page}: {len(accepted)} posts,"
              f" {len(queued)} queued so far.", flush=True)
        if total_pages is None and len(accepted) < per_page:
            break
        page += 1

    unique = list(dict.fromkeys(queued))
    with fast_fetch._DB_WRITE_LOCK:
        with fast_fetch.get_db() as conn:
            for start in range(0, len(unique), 2000):
                chunk = unique[start:start + 2000]
                conn.executemany(
                    """
                    INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(loc) DO UPDATE SET
                        lastmod = COALESCE(excluded.lastmod, sitemap_cache.lastmod),
                        slug = excluded.slug,
                        site = excluded.site;
                    """,
                    chunk,
                )

    print(f"[✓] WP REST seeded {len(unique):,} post URLs into sitemap_cache"
          f" in {db_path.name}", flush=True)
    if failed_pages:
        print(f"[!] WP REST pages skipped (poisoned cache, no clean copy):"
              f" {failed_pages}", flush=True)
    print(flush=True)
    return len(unique)


def is_valid_download_link(href: str) -> bool:
    """Validates real download mirror URLs and filters out noise/placeholders.

    vglist.cv is NOT filtered here even though it is not a file host: it is
    the bridge's bookmark redirect (301/302 to 1vegamovies.pics, Lane B
    retry §1.3, 2026-12-09) and ``_resolve_nexdrive_anchors`` records it
    as a redirect, never as a file.
    """
    if not href or not href.startswith("http"):
        return False
    href_l = href.lower()
    if any(bad in href_l for bad in [
        "javascript:", "telegram", "whatsapp", "facebook.com",
        "twitter.com", "instagram.com", "how-to-download", "disclaimer", "dmca", "privacy-policy"
    ]):
        return False
    if "nexdrive." in href_l and ("/category/" in href_l or href_l.rstrip("/").endswith(("nexdrive.beer", "nexdrive.pro", "nexdrive.lat", "nexdrive.site"))):
        return False
    if href.startswith("#") or href.strip() == "#":
        return False
    return True


def _resolve_nexdrive_anchors(anchor_list: list[tuple[str, str]]) -> list[dict]:
    """Turns raw nexdrive-page anchors into sources (known hosts unwrapped, rest as-is)."""
    sources = []
    for href, text in anchor_list:
        href_l = href.lower()
        clean_lbl = html.unescape(re.sub(r"<[^>]+>", "", text).strip())
        if "fastdl." in href_l:
            direct_url, res_id, _is_temp = fast_fetch.unwrap_fastdl(href)
            sources.append({
                "source_name": "G-Direct [Instant]",
                "service": "fastdl",
                "resource_id": res_id,
                "source_url": href,
                "final_url": direct_url,
                "playback_type": "direct" if "video-downloads" in direct_url else "download",
            })
        elif "vcloud." in href_l:
            res_id = href.rstrip("/").split("/")[-1].split("?")[0]
            for s_name, s_srv, s_fin, _is_temp in fast_fetch.unwrap_vcloud(href):
                sources.append({
                    "source_name": s_name,
                    "service": s_srv,
                    "resource_id": res_id,
                    "source_url": href,
                    "final_url": s_fin,
                    "playback_type": "direct" if "r2.dev" in s_fin else "download",
                })
        elif "vegadrive." in href_l:
            # Reworked unwrap returns a 4-tuple; a resolved file (is_temp 1)
            # is "direct", the bridge fallback (is_temp 0) is a page to
            # re-resolve at press, not a file. An empty answer (no id in the
            # URL) records nothing.
            direct_url, res_id, _is_temp, _vd_verdict = fast_fetch.unwrap_vegadrive(href)
            if direct_url:
                sources.append({
                    "source_name": "V-Drive [10Gbps]",
                    "service": "vegadrive",
                    "resource_id": res_id,
                    "source_url": href,
                    "final_url": direct_url,
                    "playback_type": "direct" if _is_temp == 1 else "url",
                })
        elif "filebee." in href_l or "filepress." in href_l:
            final_fp, res_id, _is_temp = fast_fetch.unwrap_filepress(href)
            sources.append({
                "source_name": "Filepress [Google Drive]",
                "service": "filepress",
                "resource_id": res_id,
                "source_url": href,
                "final_url": final_fp,
                "playback_type": "download",
            })
        elif "vglist." in href_l:
            # vglist.cv is a bookmark redirect (301/302 to
            # 1vegamovies.pics), not a file host (Lane B retry §1.3,
            # 2026-12-09, 3/3 sampled bridges): record the redirect
            # itself, never resolve it to a file.
            sources.append({
                "source_name": "VgList [Redirect]",
                "service": "vglist",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "playback_type": "url",
            })
        else:
            domain = urllib.parse.urlparse(href).netloc.replace("www.", "")
            sources.append({
                "source_name": clean_lbl or domain,
                "service": domain.split(".")[0],
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "playback_type": "url",
            })
    return sources


def extract_post_data_xprimehub(
    post_url: str,
    page_html: str,
    client: XprimeHubClient | None = None,
    resolve_bridges: bool = True,
) -> dict | None:
    """Parses full media metadata, releases, and nexdrive download links from an XprimeHub post.

    EVERY returned post carries is_18_plus = 1: the whole catalog is adult, by site
    authority, not by title guessing.
    """
    slug = post_url.rstrip("/").split("/")[-1]

    # 1. Metadata Extraction
    meta = fast_fetch.parse_post_metadata(post_url, page_html)
    clean_title = meta["clean_title"]
    year = meta["year"]
    content_type = meta["content_type"]
    seasons = meta["seasons"]
    canonical_key = fast_fetch.generate_canonical_key(clean_title, year)

    # Clean title artifacts from site branding
    clean_title = re.sub(r'\s*XprimeHub.*$', '', clean_title, flags=re.I).strip()
    clean_title = re.sub(r'\s*Official.*$', '', clean_title, flags=re.I).strip()

    # 2. Poster & Backdrops
    poster_url = meta.get("poster_url")
    backdrop_urls = meta.get("backdrop_urls")

    # 3. Synopsis & Genres
    synopsis = meta.get("synopsis")
    genres = meta.get("genres")
    language = meta.get("language") or "Hindi + English"

    # 4. Quality from the title (posts carry it: "... 720p Download")
    q_m = re.search(r"\b(2160p|4k|1080p|720p|480p)\b", meta.get("title", ""), re.I)
    quality = q_m.group(1).lower() if q_m else "720p"
    if quality == "4k":
        quality = "2160p"

    # 5. Extract Nexdrive Bridges (one per post on this site)
    nex_links = re.findall(r'href=[\"\\\'](https?://nexdrive\.[a-z]+/[^\"\\\']+)[\"\\\']', page_html)
    unique_nex = list(dict.fromkeys(nex_links))

    releases = []

    for idx, nex_url in enumerate(unique_nex, 1):
        if not resolve_bridges or not client:
            # Quick staging mode: store the release bridge
            releases.append({
                "release_title": f"{clean_title} Release {idx}",
                "quality": quality,
                "codec": "x264",
                "size": "",
                "languages": language,
                "season": seasons,
                "episode": None,
                "intermediate_url": nex_url,
                "source_site": "xprimehub",
                "sources": [{
                    "source_name": "Nexdrive Gateway",
                    "service": "nexdrive",
                    "source_url": nex_url,
                    "final_url": nex_url,
                    "playback_type": "url",
                }],
            })
            continue

        n_code, n_final, n_html = client.get_text(nex_url, referer=post_url)
        if n_code != 200 or not n_html:
            continue

        # Extract title from Nexdrive <title>
        n_title_m = re.search(r"<title>(.*?)</title>", n_html, re.I)
        raw_title = n_title_m.group(1).strip() if n_title_m else f"{clean_title} Release {idx}"
        raw_title = re.sub(r'\s*-\s*Nexdrive\..*$', '', raw_title, flags=re.I).strip()
        n_title = html.unescape(raw_title)

        rel_base = fast_fetch.parse_release_info(n_title)
        rel_base["intermediate_url"] = nex_url
        rel_base["source_site"] = "xprimehub"

        # Check for explicit episode blocks: -:Episodes: X:- followed by <p> anchors
        ep_blocks = re.findall(r'-:Episodes?:\s*(\d+):-.*?</(?:h[1-6]|p)>\s*<p[^>]*>(.*?)</p>', n_html, re.S | re.I)
        n_before = len(releases)
        if ep_blocks:
            season_str = rel_base["season"] or "S01"
            for ep_num_str, p_content in ep_blocks:
                ep_num = int(ep_num_str)
                ep_code = f"E{ep_num:02d}"
                anchors = re.findall(r'<a\s+[^>]*href=[\"\\\'](https?://[^\"\\\']+)[\"\\\'][^>]*>(.*?)</a>', p_content, re.S)
                valid = [(h, t) for h, t in anchors if is_valid_download_link(h)]
                if valid:
                    ep_entry = dict(rel_base)
                    ep_entry["episode"] = ep_code
                    clean_rel_title = re.sub(r'\s*-\s*S\d+E\d+', '', rel_base['release_title'])
                    ep_entry["release_title"] = f"{clean_rel_title} - {season_str}{ep_code}"
                    ep_entry["sources"] = _resolve_nexdrive_anchors(valid)
                    releases.append(ep_entry)
        else:
            # Check for multiple <p> blocks or single batch/movie release
            p_blocks = []
            for p_match in re.finditer(r"<p[^>]*>(.*?)</p>", n_html, re.S | re.I):
                p_content = p_match.group(1)
                anchors = re.findall(r'<a\s+[^>]*href=[\"\\\'](https?://[^\"\\\']+)[\"\\\'][^>]*>(.*?)</a>', p_content, re.S)
                valid = [(h, t) for h, t in anchors if is_valid_download_link(h)]
                if valid:
                    p_blocks.append(valid)

            all_anchors = []
            for pb in p_blocks:
                all_anchors.extend(pb)

            single_entry = dict(rel_base)
            is_batch = any(b in n_title.lower() for b in ["batch", "complete", "zip", "all episodes"])
            if is_batch and content_type == "series":
                single_entry["episode"] = "Batch"
            single_entry["sources"] = _resolve_nexdrive_anchors(all_anchors)
            releases.append(single_entry)

        # vglist.cv lives OUTSIDE the download <p> blocks (a "Please
        # Bookmark Our Websites" div), so the <p> scan above never sees
        # it — on the live bridges it is the 5th host link. Record the
        # redirect once, on this bridge's first release; a bridge
        # variant that puts it inside a <p> is already caught by the
        # filter + resolver above, and the service check here keeps it
        # from being recorded twice.
        vg_m = re.search(r"""href=["'](https?://vglist\.[a-z]+/?[^"'<>]*)["']""",
                         n_html, re.I)
        if vg_m and len(releases) > n_before:
            first = releases[n_before]
            if not any(s.get("service") == "vglist"
                       for s in first.get("sources", [])):
                first["sources"].extend(
                    _resolve_nexdrive_anchors([(vg_m.group(1), "VgList")]))

    return {
        "url": post_url,
        "slug": slug,
        "title": meta["title"],
        "clean_title": clean_title,
        "year": year,
        "content_type": content_type,
        "seasons": seasons,
        "poster_url": poster_url,
        "backdrop_urls": backdrop_urls,
        "synopsis": synopsis,
        "genres": genres,
        "language": language,
        "source_site": "xprimehub",
        "is_18_plus": 1,
        "canonical_key": canonical_key,
        "releases": releases,
    }


def save_post_record(data: dict, db_path: Path) -> int:
    """Atomically saves media post record and marks URL as scraped in sitemap_cache."""
    fast_fetch.DB_PATH = db_path
    post_id = fast_fetch.save_scraped_data(
        data,
        enrich_metadata=False,
        ensure_db=False,
    )
    with fast_fetch._DB_WRITE_LOCK:
        with fast_fetch.get_db() as conn:
            conn.execute(
                "UPDATE sitemap_cache SET scraped = 1 WHERE loc = ? AND site = 'xprimehub'",
                (data["url"],),
            )
    return post_id


def run_xprimehub_scraper(
    base_url: str = DEFAULT_BASE_URL,
    db_path: Path = DEFAULT_DB_PATH,
    limit: int | None = None,
    workers: int = 5,
    delay: float = 0.3,
):
    """Worker pool orchestrator for scraping XprimeHub titles into staging DB."""
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()

    client = XprimeHubClient(base_url, request_interval=delay)

    # Check pending URLs in sitemap_cache
    with fast_fetch.get_db() as conn:
        cursor = conn.execute(
            "SELECT loc FROM sitemap_cache WHERE site = 'xprimehub' AND scraped = 0 ORDER BY rowid ASC"
        )
        pending_urls = [row["loc"] for row in cursor]

    if not pending_urls:
        print("[*] No pending URLs in sitemap_cache. Syncing sitemaps first...", flush=True)
        sync_sitemap_to_db(client, db_path)
        with fast_fetch.get_db() as conn:
            cursor = conn.execute(
                "SELECT loc FROM sitemap_cache WHERE site = 'xprimehub' AND scraped = 0 ORDER BY rowid ASC"
            )
            pending_urls = [row["loc"] for row in cursor]

    if limit is not None:
        pending_urls = pending_urls[:max(0, limit)]

    total_tasks = len(pending_urls)
    print(f"\n{'='*70}")
    print("🚀 XprimeHub Staging Ingestion Pipeline (18+ — scrape only, never publish)")
    print(f"   Database       : {db_path.name}")
    print(f"   Pending Titles : {total_tasks:,}")
    print(f"   Workers        : {workers} | Delay: {delay}s")
    print(f"{'='*70}\n", flush=True)

    counters = {
        "completed": 0,
        "releases": 0,
        "sources": 0,
        "failed": 0,
        "start_time": time.time(),
    }

    thread_local = threading.local()

    def get_thread_client() -> XprimeHubClient:
        if not hasattr(thread_local, "client"):
            thread_local.client = XprimeHubClient(base_url, request_interval=delay)
        return thread_local.client

    def process_one_url(url: str) -> dict:
        if STOP_REQUESTED:
            return {"skipped": True}
        c = get_thread_client()
        code, final_url, html_text = c.get_text(url)
        if code != 200 or not html_text:
            return {"failed": True, "error": f"HTTP {code}", "url": url}

        data = extract_post_data_xprimehub(final_url, html_text, client=c, resolve_bridges=True)
        if not data or not data.get("releases"):
            with fast_fetch._DB_WRITE_LOCK:
                with fast_fetch.get_db() as conn:
                    conn.execute("UPDATE sitemap_cache SET scraped = -1 WHERE loc = ?", (url,))
            return {"skipped": True, "reason": "no_releases"}

        save_post_record(data, db_path)
        return {
            "completed": True,
            "title": data["clean_title"],
            "releases": len(data["releases"]),
            "sources": sum(len(r["sources"]) for r in data["releases"]),
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(process_one_url, u): u for u in pending_urls}
        for future in concurrent.futures.as_completed(future_map):
            if STOP_REQUESTED:
                break
            try:
                res = future.result()
            except Exception as e:
                res = {"failed": True, "error": str(e)}

            if res.get("completed"):
                counters["completed"] += 1
                counters["releases"] += res.get("releases", 0)
                counters["sources"] += res.get("sources", 0)
            elif res.get("failed"):
                counters["failed"] += 1

            if counters["completed"] % 10 == 0 or counters["completed"] == total_tasks:
                elapsed = time.time() - counters["start_time"]
                speed = counters["completed"] / max(1, elapsed)
                print(
                    f"[{counters['completed']}/{total_tasks}] "
                    f"releases={counters['releases']} sources={counters['sources']} "
                    f"failed={counters['failed']} speed={speed:.2f} titles/sec",
                    flush=True,
                )
                try:
                    with open(STATUS_FILE, "w", encoding="utf-8") as sf:
                        json.dump({
                            "completed": counters["completed"],
                            "total": total_tasks,
                            "releases": counters["releases"],
                            "sources": counters["sources"],
                            "failed": counters["failed"],
                            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        }, sf, indent=2)
                except Exception:
                    pass

    print(f"\n[✓] XprimeHub scraping finished: {counters}", flush=True)


def get_status_summary(db_path: Path):
    """Outputs current stats for the staging database."""
    if not db_path.exists():
        print(f"Database {db_path} does not exist yet.")
        return
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute("SELECT count(*) FROM posts")
    posts = c.fetchone()[0]
    c.execute("SELECT count(*) FROM releases")
    releases = c.fetchone()[0]
    c.execute("SELECT count(*) FROM download_sources")
    sources = c.fetchone()[0]
    c.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'xprimehub' AND scraped = 1")
    scraped = c.fetchone()[0]
    c.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'xprimehub' AND scraped = 0")
    pending = c.fetchone()[0]
    c.execute("SELECT count(*) FROM posts WHERE COALESCE(is_18_plus, 0) = 1")
    flagged = c.fetchone()[0]
    conn.close()

    print("\n" + "=" * 55)
    print(f" 📊 XprimeHub Staging Database Status ({db_path.name})")
    print("=" * 55)
    print(f" Catalog Posts   : {posts:,}")
    print(f" Releases Found  : {releases:,}")
    print(f" Sources Mapped  : {sources:,}")
    print(f" Scraped Titles  : {scraped:,}")
    print(f" Pending Titles  : {pending:,}")
    print(f" Flagged 18+     : {flagged:,} (must equal Catalog Posts)")
    print("=" * 55 + "\n")


def parse_args():
    parser = argparse.ArgumentParser(description="XprimeHub Staging Importer (18+ — scrape only)")
    parser.add_argument("--base-url", default=None, help="Base origin URL (default: registry live domain)")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Target SQLite staging database")
    parser.add_argument("--sync-sitemap", action="store_true", help="Download and sync sitemap XML to database")
    parser.add_argument("--sync-rest", action="store_true", help="Seed sitemap_cache from the WP REST posts route")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of titles to scrape")
    parser.add_argument("--workers", type=int, default=5, help="Worker threads (default: 5)")
    parser.add_argument("--delay", type=float, default=0.3, help="Delay between requests per worker (s)")
    parser.add_argument("--status", action="store_true", help="Print database counts and exit")
    return parser.parse_args()


def main():
    args = parse_args()
    db_path = Path(args.db_path).resolve()

    if args.status:
        get_status_summary(db_path)
        return

    # Session 106: an explicit --base-url wins; otherwise the registry's
    # live domain (the client's None default resolves it the same way).
    base_url = args.base_url or get_active_base_url(SITE_NAME, DEFAULT_BASE_URL)
    client = XprimeHubClient(base_url, request_interval=args.delay)

    if args.sync_sitemap:
        count = sync_sitemap_to_db(client, db_path)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] XprimeHub: sync found 0 posts and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = XprimeHubClient(new_base, request_interval=args.delay)
                sync_sitemap_to_db(client, db_path)
        return

    if args.sync_rest:
        count = sync_wp_rest_to_db(client, db_path)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] XprimeHub: REST sync found 0 posts and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = XprimeHubClient(new_base, request_interval=args.delay)
                sync_wp_rest_to_db(client, db_path)
        return

    run_xprimehub_scraper(
        base_url=base_url,
        db_path=db_path,
        limit=args.limit,
        workers=args.workers,
        delay=args.delay,
    )


if __name__ == "__main__":
    main()
