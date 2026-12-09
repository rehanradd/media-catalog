#!/usr/bin/env python3
"""
import_ssrmovies.py — Dedicated staging importer and scraper for SSRMovies (https://new1.ssrmovies.page).

Key Features:
  1. Dedicated staging SQLite database: ssrmovies.db (isolated from production fast_fetch.db).
  2. Full WP REST API sync: Paginates https://new1.ssrmovies.page/wp-json/wp/v2/posts?per_page=100
     across all ~274 pages (27,362+ catalog titles). Sync stores the full
     REST post (with _embed=1) as raw_json, so extraction runs off the
     post itself — no per-post page fetch (WP REST adoption, 2026-11-23).
  3. Clean Metadata Extraction:
     - Clean Title, Year, Audio/Language (Dual Audio, Hindi, Punjabi, South Dubbed, English).
     - Poster Image extraction (embedded CDN, TMDB, or OpenGraph).
     - Synopsis / Storyline text extraction.
  4. Precise Quality & File Size Parsing:
     - Extracts per-release button text: "Watch & Download in 1080p - 2.8GB",
       extracting exact quality tier (1080p, 720p, 480p, 4K) and file size.
  5. Multi-Mirror LinksZilla Bridge Resolution:
     - Direct Google CDN stream (lh3.googleusercontent.com)
     - Direct Cloudflare R2 10Gbps stream (r2.cloudflarestorage.com)
     - Watch-Online instant web player (watch-online.mom)
     - HubCloud Fast Server (pixel.hubcloud.ist) & PixelDrain CDN
     - GDFlix, 1fichier, Gofile, MegaUp, ClicknUpload mirrors
  6. Resumable via sitemap_cache table in staging SQLite database.
  7. 100% Python Standard Library. Zero external pip packages.

Usage:
    python Fast_Fetch/import_ssrmovies.py --sync-api                 # Ingest all WP REST API post URLs
    python Fast_Fetch/import_ssrmovies.py --sync-18plus             # Ingest the 18+ Movies category only (86 posts)
    python Fast_Fetch/import_ssrmovies.py --limit 10                 # Scrape 10 pending titles
    python Fast_Fetch/import_ssrmovies.py --workers 5 --delay 0.3   # Full background run
    python Fast_Fetch/import_ssrmovies.py --status                   # Show current database counts

18+ category (robots re-check 2026-12-09, report §2 F10): the site's own
WP category id 116 ("18+ Movies", 86 posts) is enumerated by
--sync-18plus via ?categories=116. SCRAPE-ONLY, NEVER PUBLISH: every row
that enumeration produces carries is_18_plus=1 — the flag is set at
extraction time from the post's own category membership (see
is_adult_category_post), preserved by save_scraped_data, and every public
surface denies flagged rows. No publish/serve path exists for this
category, and none is added here.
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
import wp_rest
from config import staging_db_path
from domain_resolver import get_active_base_url, resolve_if_dead

# Live domain verified 2026-11-08 (Session 103): ssrmovies.surf 301s to
# new1.ssrmovies.page, and the WP REST API answers there (27,471 posts).
# The old domain is kept as the redirect source of truth in
# domain_registry.json; the importer points at the live domain directly so
# every request does not pay a redirect hop.
DEFAULT_BASE_URL = "https://new1.ssrmovies.page"
SITE_NAME = "ssrmovies"

# 18+ category (robots re-check 2026-12-09, report §2 F10): the site's own
# WP category id 116, "18+ Movies", 86 posts (X-WP-Total 86, verified live
# 2026-12-09 on site6.ssrmovies.page — new1/site4 301 there now). The
# category is the authority: membership in it flags the row adult, the same
# adult-gate pattern the importer already uses (flag set at extraction time,
# preserved by save_scraped_data, denied by every public surface).
ADULT_CATEGORY_ID = 116
ADULT_CATEGORY_NAME = "18+ Movies"
DEFAULT_DB_PATH = staging_db_path("ssrmovies")
STATUS_FILE = BASE_DIR / "ssrmovies_status.json"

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


class SSRMoviesClient:
    """HTTP Client with rate limiting and retry handling for SSRMovies & LinksZilla."""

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

    def get_text(self, url: str, referer: str | None = None, timeout: int = 15) -> tuple[int, str, str]:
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
                    code = resp.status
                    final_url = resp.geturl()
                    text = resp.read().decode("utf-8", errors="replace")
                    return code, final_url, text
            except urllib.error.HTTPError as e:
                if attempt == self.retries - 1:
                    return e.code, url, ""
                time.sleep(1.0)
            except Exception:
                if attempt == self.retries - 1:
                    return 0, url, ""
                time.sleep(1.0)
        return 0, url, ""

    def get_json(self, url: str, timeout: int = 20) -> tuple[int, dict | list | None, dict]:
        """Fetches JSON and returns (status_code, json_data, headers_dict)."""
        headers = {
            "User-Agent": fast_fetch.USER_AGENT,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        req = urllib.request.Request(url, headers=headers)
        for attempt in range(self.retries):
            self._wait()
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx) as resp:
                    code = resp.status
                    raw_headers = {k.lower(): v for k, v in resp.headers.items()}
                    body = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(body)
                    return code, data, raw_headers
            except urllib.error.HTTPError as e:
                if attempt == self.retries - 1:
                    return e.code, None, {}
                time.sleep(1.0)
            except Exception:
                if attempt == self.retries - 1:
                    return 0, None, {}
                time.sleep(1.0)
        return 0, None, {}


def _ensure_sitemap_raw_json(db_path: Path) -> None:
    """WP REST adoption (2026-11-23): the queue carries the full REST post
    (``raw_json``) so extraction needs no per-post page fetch. The shared
    ``fast_fetch`` schema has no such column; add it when missing."""
    with sqlite3.connect(str(db_path)) as conn:
        cols = {c[1] for c in conn.execute(
            "PRAGMA table_info(sitemap_cache);").fetchall()}
        if "raw_json" not in cols:
            conn.execute("ALTER TABLE sitemap_cache ADD COLUMN raw_json TEXT;")
            conn.commit()


def is_adult_category_post(rest_post: dict | None) -> bool:
    """True when a WP REST post sits in the site's own 18+ category.

    Primary signal is the post's ``categories`` id list (116). Fallback is
    the embedded ``wp:term`` category name ("18+ Movies") for a post whose
    id list is absent. Anything else — including a page-HTML extraction
    with no REST post — is not adult by this rule.
    """
    if not isinstance(rest_post, dict):
        return False
    cats = rest_post.get("categories") or []
    try:
        if any(int(c) == ADULT_CATEGORY_ID for c in cats):
            return True
    except (TypeError, ValueError):
        pass
    embedded = (rest_post.get("_embedded") or {}).get("wp:term") or []
    for group in embedded:
        if not isinstance(group, list):
            continue
        for term in group:
            if not isinstance(term, dict):
                continue
            if (term.get("taxonomy") or "category") != "category":
                continue
            if str(term.get("name") or "").strip().lower() == ADULT_CATEGORY_NAME.lower():
                return True
    return False


def sync_api_to_db(client: SSRMoviesClient, db_path: Path, max_pages: int | None = None,
                   categories: int | None = None) -> int:
    """Fetches post URLs from SSRMovies WP REST API and populates sitemap_cache.

    ``categories`` restricts the enumeration to one WP category id (the
    18+ enumeration passes ADULT_CATEGORY_ID); None syncs the whole catalog.
    """
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()
    _ensure_sitemap_raw_json(db_path)

    cat_q = f"&categories={int(categories)}" if categories is not None else ""
    cat_label = f" (category {categories})" if categories is not None else ""
    print(f"[*] Probing SSRMovies WP REST API at {client.base_url}/wp-json/wp/v2/posts{cat_label}...", flush=True)
    probe_url = f"{client.base_url}/wp-json/wp/v2/posts?per_page=1{cat_q}"
    code, _, headers = client.get_json(probe_url)
    if code != 200:
        print(f"[!] Failed to connect to SSRMovies WP API (HTTP {code})", flush=True)
        return 0

    total_posts_str = headers.get("x-wp-total", "0")
    total_pages_str = headers.get("x-wp-totalpages", "0")
    try:
        total_posts = int(total_posts_str)
        total_pages = int(total_pages_str)
    except ValueError:
        total_posts, total_pages = 0, 0

    print(f"[✓] SSRMovies API reports {total_posts:,} total posts across {total_pages:,} pages.", flush=True)

    with sqlite3.connect(str(db_path)) as conn:
        existing_slugs = set(
            row[0] for row in conn.execute(
                "SELECT slug FROM sitemap_cache WHERE slug IS NOT NULL"
            ).fetchall()
        )
        existing_locs = set(
            row[0] for row in conn.execute(
                "SELECT loc FROM sitemap_cache WHERE loc IS NOT NULL"
            ).fetchall()
        )
    print(f"[*] Pre-loaded {len(existing_slugs):,} existing slugs and {len(existing_locs):,} existing locs from {db_path.name}.", flush=True)

    pages_to_fetch = total_pages
    if max_pages and max_pages < pages_to_fetch:
        pages_to_fetch = max_pages

    total_new = 0
    total_existing = 0
    consecutive_empty_new = 0
    records = []

    for page in range(1, pages_to_fetch + 1):
        if STOP_REQUESTED:
            break
        # _embed=1 carries wp:featuredmedia (poster) + wp:term (category
        # names) inside each post; the whole post is stored as raw_json
        # so the worker extracts from it instead of fetching the page.
        page_url = f"{client.base_url}/wp-json/wp/v2/posts?per_page=100&page={page}&_embed=1{cat_q}"
        p_code, p_data, _ = client.get_json(page_url)
        if p_code != 200 or not isinstance(p_data, list):
            print(f"    [!] Error fetching page {page} (HTTP {p_code})", flush=True)
            continue

        page_new = 0
        for item in p_data:
            post_url = item.get("link")
            if not post_url:
                continue
            slug = item.get("slug") or post_url.rstrip("/").split("/")[-1]
            modified = item.get("modified")

            if (slug and slug in existing_slugs) or (post_url in existing_locs):
                total_existing += 1
            else:
                records.append((post_url, modified, slug, 0, "ssrmovies",
                                json.dumps(item)))
                if slug:
                    existing_slugs.add(slug)
                existing_locs.add(post_url)
                page_new += 1
                total_new += 1

        print(f"    [Page {page:3d}] Found {page_new} brand new, {len(p_data) - page_new} existing (Cumulative New: {total_new:,})", flush=True)

        if len(records) >= 500:
            with fast_fetch._DB_WRITE_LOCK:
                with fast_fetch.get_db() as conn:
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site, raw_json)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            lastmod = COALESCE(excluded.lastmod, sitemap_cache.lastmod),
                            slug = COALESCE(excluded.slug, sitemap_cache.slug),
                            raw_json = COALESCE(excluded.raw_json, sitemap_cache.raw_json)
                        """,
                        records,
                    )
                    conn.commit()
            records.clear()

        if page_new == 0:
            consecutive_empty_new += 1
            if max_pages is None and consecutive_empty_new >= 3:
                print(f"[*] 3 consecutive pages with 0 new titles reached. Stopping sync early.", flush=True)
                break
        else:
            consecutive_empty_new = 0

    if records:
        with fast_fetch._DB_WRITE_LOCK:
            with fast_fetch.get_db() as conn:
                conn.executemany(
                    """
                    INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(loc) DO UPDATE SET
                        lastmod = COALESCE(excluded.lastmod, sitemap_cache.lastmod),
                        slug = COALESCE(excluded.slug, sitemap_cache.slug),
                        raw_json = COALESCE(excluded.raw_json, sitemap_cache.raw_json)
                    """,
                    records,
                )
                conn.commit()

    print(f"[✓] Successfully ingested {total_new:,} brand new titles into sitemap_cache ({total_existing:,} skipped/already known).\n", flush=True)
    return total_new


def sync_18plus_to_db(client: SSRMoviesClient, db_path: Path, max_pages: int | None = None) -> int:
    """Enumerates the 18+ Movies category (id 116, 86 posts) into sitemap_cache.

    Scrape-only, NEVER publish: the sync stores the full REST post as
    raw_json, and the worker's extraction flags every one of these rows
    is_18_plus=1 from its category membership (see
    is_adult_category_post). No publish/serve path is added for this
    category — the flag is the gate, and every public surface denies
    flagged rows.
    """
    return sync_api_to_db(client, db_path, max_pages=max_pages,
                          categories=ADULT_CATEGORY_ID)


def parse_ssrmovies_release_button(btn_html: str, full_html: str = "") -> dict | None:
    """
    Parses a single LinksZilla download/watch anchor from SSRMovies post body.
    Example button:
      <a href="https://secure.linkszilla.top/view/-Zw8TA6H1r" ...>Watch &amp; Download in 1080p - 2.8GB</a>
    """
    m = re.search(r'href=["\'](https?://(?:secure\.linkszilla\.top/view|dl\.direct-cloud\.top/d)/[^"\']+)["\'][^>]*>(.*?)</a>', btn_html, re.I | re.S)
    if not m:
        return None

    lz_url = m.group(1).strip()
    raw_text = html.unescape(re.sub(r'<[^>]+>', '', m.group(2)).strip())

    # Quality extraction
    qual = "720p"
    qual_m = re.search(r'\b(2160p|4k|1080p|720p|480p)\b', raw_text, re.I)
    if qual_m:
        qual = qual_m.group(1).lower()
        if qual == "4k":
            qual = "2160p"

    # Size extraction (e.g. "2.8GB", "434MB", "1.2 GB")
    size = ""
    size_m = re.search(r'(\d+(?:\.\d+)?\s*(?:GB|MB))', raw_text, re.I)
    if size_m:
        size = size_m.group(1).replace(" ", "")

    # Codec extraction
    codec = "x264"
    if "hevc" in raw_text.lower() or "10bit" in raw_text.lower() or "x265" in raw_text.lower():
        codec = "hevc"

    # Season / Episode extraction if present
    season = None
    episode = None
    ep_m = re.search(r'\b(?:EP|Episode)\s*[-:]?\s*(\d+)\b', raw_text, re.I)
    if ep_m:
        episode = int(ep_m.group(1))
    s_m = re.search(r'\b(?:S|Season)\s*[-:]?\s*(\d+)\b', raw_text, re.I)
    if s_m:
        season = int(s_m.group(1))

    return {
        "url": lz_url,
        "gateway": "linkszilla" if "linkszilla" in lz_url else "direct_cloud",
        "button_text": raw_text,
        "quality": qual,
        "size": size,
        "codec": codec,
        "season": season,
        "episode": episode,
    }


def extract_post_data_ssrmovies_enhanced(
    post_url: str,
    page_html: str,
    client: SSRMoviesClient | None = None,
    resolve_direct: bool = True,
    rest_post: dict | None = None,
) -> dict | None:
    """Extracts complete, rich catalog metadata and LinksZilla releases
    from an SSRMovies post.

    WP REST adoption (2026-11-23): when ``rest_post`` (one WP REST post
    dict) is given, everything comes from it — title, the labelled info
    block in ``content.rendered`` (IMDb, genres, creators, stars, judges,
    storyline), the poster (featured media, else first content image) and
    the per-quality LinksZilla buttons in the content — and no page fetch
    is needed. Without it the old page-HTML path runs, with the same
    label parsing so neither path fabricates metadata.
    """
    slug = post_url.rstrip("/").split("/")[-1]

    # 1. Clean Title and Year
    if rest_post is not None:
        raw_title = html.unescape(
            str((rest_post.get("title") or {}).get("rendered") or slug))
        # The REST content is the post body; the release buttons and the
        # info block both live in it, exactly as on the rendered page.
        page_html = (rest_post.get("content") or {}).get("rendered") or ""
    else:
        title_m = re.search(r"<title>(.*?)</title>", page_html, re.I)
        raw_title = title_m.group(1).split(" – SSRmovies")[0].split(" | ")[0].strip() if title_m else slug
        raw_title = html.unescape(raw_title)

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None
    if year is None and rest_post is not None:
        # REST only: the title often carries no year ("... S05 NF 1080p
        # ...") while the content's heading line does ("... Show 2025
        # S05 ..."). Take the year from the text before the first info
        # label — later dates (episode air dates) are not the show year.
        _head = wp_rest.content_text(rest_post)
        _imdb_at = _head.find("IMDb:")
        if _imdb_at > 0:
            _head = _head[:_imdb_at]
        _year_m = re.search(r"\b(19\d{2}|20\d{2})\b", _head)
        if _year_m:
            year = int(_year_m.group(1))

    # Strip year and trailing resolution/quality noise
    clean_title = re.sub(r"\s*[\(\[]?\b(19\d{2}|20\d{2})\b.*$", "", raw_title).strip()
    clean_title = re.sub(
        r"\s*(?:2160p|4k|1080p|720p|480p|web-dl|bluray|hdrip|hdtc|hdtv|esubs|dual audio|hindi|org|cleaned|hq|season\s*\d+|s\d+).*$",
        "",
        clean_title,
        flags=re.I,
    ).strip()
    if not clean_title:
        clean_title = slug.replace("-", " ").title()

    canonical_key = fast_fetch.generate_canonical_key(clean_title, year)

    # 2. Content Type (Movie vs Series)
    content_type = "movie"
    # SxxEyy is the usual series form here ("S01E020", "S017E12"): the
    # plain S\d+ alternative needs a word boundary after the digits,
    # which "S01E020" does not have (the E follows the digits), so the
    # compact season+episode form is matched first; a bare "Series"
    # word also marks a series. (Same fix as 7starhd, 2026-11-23: the
    # branch-2 live proof banked 'Sa Re Ga Ma Pa' S01E020 as a movie.)
    if re.search(r'\b(?:Season\s*\d+|S\d+\s*E\d+|S\d+|Complete\s+Series|Series|Episodes?)\b', raw_title, re.I):
        content_type = "series"

    # Labels from the post text (both paths): the info block carries
    # IMDb / genres / creators / stars / judges / storyline. The page
    # path reads them off the stripped page; the REST path off the post.
    labels = wp_rest.post_labels(rest_post) if rest_post is not None \
        else wp_rest.parse_labelled_text(wp_rest.strip_html(page_html))

    # 3. Poster URL
    if rest_post is not None:
        # Featured media first (validated: ssrmovies embeds the site
        # index under that key, which poster_from_post skips), else the
        # first content image — the poster opens every post body.
        poster_url = wp_rest.poster_from_post(rest_post)
    else:
        poster_url = None
        # 3a. Imgurworld or CDN poster tag in <p class="poster">
        poster_m = re.search(r'<p\s+class=["\']poster["\'][^>]*>.*?<img[^>]+src=["\']([^"\']+)["\']', page_html, re.I | re.S)
        if poster_m:
            poster_url = poster_m.group(1)
        else:
            # 3b. TMDB image
            tmdb_m = re.search(r'https?://image\.tmdb\.org/t/p/(?:original|w\d+)/[A-Za-z0-9_\-\.]+\.(?:jpg|jpeg|png|webp)', page_html, re.I)
            if tmdb_m:
                poster_url = tmdb_m.group(0)
            else:
                # 3c. OpenGraph image
                og_m = re.search(r'<meta property="og:image" content="([^"]+)"', page_html)
                if og_m:
                    poster_url = og_m.group(1)

    # 4. Synopsis / Storyline
    if rest_post is not None:
        synopsis = wp_rest.synopsis_from_post(rest_post)
    else:
        synopsis = None
        desc_m = re.search(r'<meta name="description" content="([^"]+)"', page_html)
        if desc_m:
            synopsis = html.unescape(desc_m.group(1).strip())
        elif labels.get("story"):
            synopsis = labels["story"]
        else:
            # Fallback to paragraph before the download links
            p_match = re.search(r'<p style=["\']text-align: center;["\']>(.*?enjoy the full movie.*?)</p>', page_html, re.I | re.S)
            if p_match:
                synopsis = html.unescape(re.sub(r'<[^>]+>', '', p_match.group(1)).strip())

    # 5. Language and Audio
    language = "Hindi"
    raw_lower = raw_title.lower()
    if "punjabi" in raw_lower:
        language = "Punjabi"
    elif "dual audio" in raw_lower:
        language = "Hindi + English"
    elif "multi audio" in raw_lower:
        language = "Multi Audio"
    elif "tamil" in raw_lower or "telugu" in raw_lower or "south" in raw_lower:
        language = "South Hindi Dubbed"
    elif "english" in raw_lower:
        language = "English"

    # Metadata from the source's own labels — never fabricated: a post
    # with no genre label banks None, not a guessed ["Action", "Drama"].
    # "Stars:" + "Judges:" are both on-screen talent, so both go into
    # cast_names; "Creators:" is the show creator, mapped to director.
    if rest_post is not None:
        genres_list = wp_rest.genres_from_post(rest_post)
    else:
        genres_list = labels.get("genres")
    genres = json.dumps(genres_list) if genres_list else None
    imdb_rating = labels.get("imdb_rating")
    cast_parts: list[str] = []
    for _key in ("cast", "judges"):
        for _name in labels.get(_key) or []:
            if _name not in cast_parts:
                cast_parts.append(_name)
    cast_names = ", ".join(cast_parts) if cast_parts else None
    director = labels.get("director")
    release_date = labels.get("release_date")

    # 6. Extract Release Download Buttons (LinksZilla anchors)
    # 6. Extract Release Download Buttons (LinksZilla + direct-cloud anchors).
    # Episode numbers come from the preceding "Ep NN" headings in document order:
    # series buttons carry no episode in their own text, so the last heading
    # before each button is the episode it belongs to.
    heading_eps = []
    for _hm in re.finditer(r"<h[1-6][^>]*>(.*?)</h[1-6]>", page_html, re.I | re.S):
        _ep_m = re.search(r"\bEp\s*0*(\d+)\b", re.sub(r"<[^>]+>", "", _hm.group(1)), re.I)
        if _ep_m:
            heading_eps.append((_hm.start(), int(_ep_m.group(1))))

    button_matches = list(re.finditer(
        r'(<a\s+[^>]*href=[\"\']https?://(?:secure\.linkszilla\.top/view|dl\.direct-cloud\.top/d)/[^\"\']+[\"\'][^>]*>.*?</a>)',
        page_html,
        re.I | re.S,
    ))

    releases = []
    seen_lz_urls = set()

    for _bm in button_matches:
        btn_html = _bm.group(1)
        parsed = parse_ssrmovies_release_button(btn_html, page_html)
        if parsed is None:
            continue
        if parsed["episode"] is None:
            for _pos, _ep_no in heading_eps:
                if _pos < _bm.start():
                    parsed["episode"] = _ep_no
                else:
                    break
        if (parsed["url"], parsed["episode"]) in seen_lz_urls:
            continue
        seen_lz_urls.add((parsed["url"], parsed["episode"]))

        qual = parsed["quality"]
        size_label = f" [{parsed['size']}]" if parsed["size"] else ""
        rel_title = f"{clean_title} ({year or ''}) {qual.upper()}{size_label} WEB-DL"

        sources = []
        if resolve_direct:
            if parsed.get("gateway") == "direct_cloud":
                _cdn_u, _svc, _is_tmp = fast_fetch.unwrap_direct_cloud(parsed["url"])
                sources = [{
                    "source_name": "Direct-Cloud [High Speed]",
                    "service": "direct_cloud",
                    "resource_id": parsed["url"].rstrip("/").split("/")[-1],
                    "source_url": parsed["url"],
                    "final_url": _cdn_u,
                    "is_temporary": _is_tmp,
                }]
            else:
                sources = fast_fetch.unwrap_linkszilla(parsed["url"])
        else:
            sources = [{
                "source_name": "Direct-Cloud Bridge" if parsed.get("gateway") == "direct_cloud" else "LinksZilla Bridge",
                "service": "direct_cloud" if parsed.get("gateway") == "direct_cloud" else "linkszilla",
                "resource_id": parsed["url"].rstrip("/").split("/")[-1],
                "source_url": parsed["url"],
                "final_url": parsed["url"],
                "is_temporary": 0,
            }]

        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": parsed["codec"],
            "size": parsed["size"],
            "languages": language,
            "season": parsed["season"],
            "episode": parsed["episode"],
            "intermediate_url": parsed["url"],
            "source_site": "ssrmovies",
            "sources": sources,
        })

    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": content_type,
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": None,
        "imdb_rating": imdb_rating,
        "genres": genres,
        "cast_names": cast_names,
        "director": director,
        "release_date": release_date,
        "synopsis": synopsis,
        # The 18+ flag comes from the site's own category membership, not
        # the title: a post in category 116 ("18+ Movies") is adult even
        # when its title carries no adult token (see
        # is_adult_category_post). save_scraped_data preserves a 1 here.
        "is_18_plus": 1 if is_adult_category_post(rest_post) else 0,
        "is_animated": 1 if "anime" in raw_lower or "animated" in raw_lower else 0,
        "source_site": "ssrmovies",
        "industry": "Bollywood" if language in ("Hindi", "Punjabi", "South Hindi Dubbed") else "Hollywood",
        "country": "India" if language in ("Hindi", "Punjabi", "South Hindi Dubbed") else "USA",
        "language": language,
        "canonical_key": canonical_key,
        "releases": releases,
    }


def write_status(data: dict):
    """Atomically updates STATUS_FILE."""
    try:
        tmp = STATUS_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        tmp.replace(STATUS_FILE)
    except Exception:
        pass


def get_db_stats(db_path: Path) -> dict:
    """Returns database summary counts."""
    if not db_path.exists():
        return {"exists": False}
    with sqlite3.connect(db_path) as conn:
        posts = conn.execute("SELECT count(*) FROM posts").fetchone()[0]
        releases = conn.execute("SELECT count(*) FROM releases").fetchone()[0]
        sources = conn.execute("SELECT count(*) FROM download_sources").fetchone()[0]
        sitemap_total = conn.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'ssrmovies'").fetchone()[0]
        sitemap_scraped = conn.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'ssrmovies' AND scraped = 1").fetchone()[0]
        direct_r2 = conn.execute("SELECT count(*) FROM download_sources WHERE final_url LIKE '%.r2.%'").fetchone()[0]
        gdirect = conn.execute("SELECT count(*) FROM download_sources WHERE service = 'google_cdn' OR final_url LIKE '%googleusercontent%'").fetchone()[0]
        stream_count = conn.execute("SELECT count(*) FROM download_sources WHERE service = 'stream' OR final_url LIKE '%watch-online%'").fetchone()[0]

    return {
        "exists": True,
        "posts": posts,
        "releases": releases,
        "sources": sources,
        "sitemap_total": sitemap_total,
        "sitemap_scraped": sitemap_scraped,
        "sitemap_pending": sitemap_total - sitemap_scraped,
        "direct_r2": direct_r2,
        "gdirect": gdirect,
        "streams": stream_count,
    }


def print_status(db_path: Path):
    """Displays terminal formatted status."""
    stats = get_db_stats(db_path)
    print("=" * 60)
    print(f" 📊 SSRMovies Staging DB Status ({db_path.name})")
    print("=" * 60)
    if not stats["exists"]:
        print(f" Database file not found at {db_path}")
        return

    print(f" Total Catalog Posts    : {stats['posts']:,}")
    print(f" Total Releases Found   : {stats['releases']:,}")
    print(f" Total Direct Sources   : {stats['sources']:,}")
    print(f" ⚡ Google CDN Streams   : {stats['gdirect']:,}")
    print(f" ⚡ Cloudflare R2 Streams: {stats['direct_r2']:,}")
    print(f" ▶  Watch-Online Streams : {stats['streams']:,}")
    print("-" * 60)
    print(f" Sitemap / API Cache    : {stats['sitemap_scraped']:,} / {stats['sitemap_total']:,} scraped ({stats['sitemap_pending']:,} pending)")
    print("=" * 60)


def scrape_ssrmovies_worker(
    post_url: str,
    client: SSRMoviesClient,
    resolve_direct: bool = True,
    raw_json_str: str | None = None,
) -> tuple[bool, int, int]:
    """Worker task: extracts releases & sources from a post, persists to SQLite.

    WP REST adoption (2026-11-23): when the queue row carries ``raw_json``
    (the full REST post from sync), extraction runs off it and the worker
    makes NO page fetch at all. Rows synced before the adoption (no
    raw_json) fall back to fetching the post page.
    """
    data = None
    if raw_json_str:
        try:
            rest_post = json.loads(raw_json_str)
        except (json.JSONDecodeError, TypeError):
            rest_post = None
        if isinstance(rest_post, dict) and rest_post.get("content"):
            data = extract_post_data_ssrmovies_enhanced(
                post_url=post_url,
                page_html="",
                client=client,
                resolve_direct=resolve_direct,
                rest_post=rest_post,
            )
    if data is None:
        code, final_url, html_text = client.get_text(post_url)
        if code != 200 or not html_text:
            return False, 0, 0

        data = extract_post_data_ssrmovies_enhanced(
            post_url=final_url,
            page_html=html_text,
            client=client,
            resolve_direct=resolve_direct,
        )
    if not data or not data["releases"]:
        # Mark as scraped to avoid infinite loops on empty/removed posts
        with fast_fetch._DB_WRITE_LOCK:
            with fast_fetch.get_db() as conn:
                conn.execute("UPDATE sitemap_cache SET scraped = 1 WHERE loc = ? AND site = 'ssrmovies'", (post_url,))
                conn.commit()
        return True, 0, 0

    rel_count = len(data["releases"])
    src_count = sum(len(r.get("sources", [])) for r in data["releases"])

    with fast_fetch._DB_WRITE_LOCK:
        post_id = fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
        if post_id:
            with fast_fetch.get_db() as conn:
                conn.execute("UPDATE sitemap_cache SET scraped = 1 WHERE loc = ? AND site = 'ssrmovies'", (post_url,))
                conn.commit()

    return True, rel_count, src_count


def run_ssrmovies_scraper(
    client: SSRMoviesClient,
    db_path: Path,
    limit: int | None = None,
    workers: int = 5,
    delay: float = 0.3,
    resolve_direct: bool = True,
):
    """Runs concurrent multi-worker scraping of pending SSRMovies post URLs."""
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()
    _ensure_sitemap_raw_json(db_path)

    with fast_fetch.get_db() as conn:
        q = "SELECT loc, raw_json FROM sitemap_cache WHERE scraped = 0 AND site = 'ssrmovies' ORDER BY rowid ASC"
        if limit:
            q += f" LIMIT {int(limit)}"
        rows = conn.execute(q).fetchall()
        pending_urls = [(r[0], r[1]) for r in rows]

    total_pending = len(pending_urls)
    if total_pending == 0:
        print("[✓] No pending SSRMovies posts to scrape! Run --sync-api to ingest new posts.", flush=True)
        return

    print(f"[*] Starting SSRMovies scraping for {total_pending:,} titles with {workers} workers (delay: {delay}s)...", flush=True)
    start_time = time.time()
    completed = 0
    total_rel = 0
    total_src = 0
    failed = 0

    status_data = {
        "site": "ssrmovies",
        "total": total_pending,
        "completed": 0,
        "pending": total_pending,
        "releases": 0,
        "sources": 0,
        "failed": 0,
        "start_time": start_time,
        "speed": 0.0,
    }
    write_status(status_data)

    thread_local = threading.local()

    def get_thread_client():
        if not hasattr(thread_local, "client"):
            thread_local.client = SSRMoviesClient(base_url=client.base_url, request_interval=delay)
        return thread_local.client

    def task_fn(url_and_raw):
        url, raw_json_str = url_and_raw
        t_client = get_thread_client()
        return scrape_ssrmovies_worker(
            url, t_client, resolve_direct=resolve_direct,
            raw_json_str=raw_json_str)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(task_fn, url): url[0] for url in pending_urls}
        for future in concurrent.futures.as_completed(future_map):
            if STOP_REQUESTED:
                print("\n[!] Cancelling pending tasks for graceful exit...", flush=True)
                executor.shutdown(wait=False, cancel_futures=True)
                break

            try:
                ok, rels, srcs = future.result()
                if ok:
                    completed += 1
                    total_rel += rels
                    total_src += srcs
                else:
                    failed += 1
            except Exception:
                failed += 1

            if (completed + failed) % 10 == 0 or (completed + failed) == total_pending:
                elapsed = max(0.1, time.time() - start_time)
                speed = (completed + failed) / elapsed
                rem = max(0, total_pending - (completed + failed))
                eta_s = rem / speed if speed > 0 else 0
                eta_str = time.strftime("%H:%M:%S", time.gmtime(eta_s))
                print(
                    f"    [{completed + failed}/{total_pending}] releases={total_rel:,} sources={total_src:,} failed={failed} "
                    f"speed={speed:.2f} titles/sec ETA: {eta_str}",
                    flush=True,
                )

                status_data.update({
                    "completed": completed,
                    "pending": rem,
                    "releases": total_rel,
                    "sources": total_src,
                    "failed": failed,
                    "speed": round(speed, 2),
                    "eta": eta_str,
                })
                write_status(status_data)

    print(f"\n[✓] SSRMovies scrape finished in {time.time() - start_time:.1f}s: {completed:,} completed, {total_rel:,} releases, {total_src:,} sources, {failed} failed.", flush=True)
    print_status(db_path)


def main():
    parser = argparse.ArgumentParser(description="Dedicated Staging Importer for SSRMovies")
    parser.add_argument("--sync-api", action="store_true", help="Ingest all post URLs from SSRMovies WP REST API")
    parser.add_argument("--sync-18plus", action="store_true", help="Ingest the 18+ Movies category only (id 116, 86 posts; scrape-only, never publish — every row is flagged is_18_plus=1)")
    parser.add_argument("--max-pages", type=int, default=None, help="Maximum WP REST API pages to ingest")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of posts to scrape")
    parser.add_argument("--workers", type=int, default=5, help="Number of concurrent scraper workers")
    parser.add_argument("--delay", type=float, default=0.3, help="Request rate-limit delay in seconds")
    parser.add_argument("--base-url", type=str, default=None, help="Base domain for SSRMovies (default: registry live domain)")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH, help="Path to staging SQLite database")
    parser.add_argument("--status", action="store_true", help="Print staging database stats and exit")
    parser.add_argument("--no-resolve-direct", action="store_true", help="Skip unwrapping LinksZilla mirrors")

    args = parser.parse_args()

    if args.status:
        print_status(args.db_path)
        return

    client = SSRMoviesClient(base_url=args.base_url, request_interval=args.delay)

    if args.sync_18plus:
        count = sync_18plus_to_db(client, args.db_path, max_pages=args.max_pages)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] SSRMovies: 18+ sync found 0 posts and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = SSRMoviesClient(base_url=new_base, request_interval=args.delay)
                sync_18plus_to_db(client, args.db_path, max_pages=args.max_pages)
        if not args.limit:
            return

    if args.sync_api:
        count = sync_api_to_db(client, args.db_path, max_pages=args.max_pages)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] SSRMovies: sync found 0 posts and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = SSRMoviesClient(base_url=new_base, request_interval=args.delay)
                sync_api_to_db(client, args.db_path, max_pages=args.max_pages)
        if not args.limit:
            return

    run_ssrmovies_scraper(
        client=client,
        db_path=args.db_path,
        limit=args.limit,
        workers=args.workers,
        delay=args.delay,
        resolve_direct=not args.no_resolve_direct,
    )


if __name__ == "__main__":
    main()
