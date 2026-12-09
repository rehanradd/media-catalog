#!/usr/bin/env python3
"""
import_filmyzilla.py — Dedicated staging importer and scraper for FilmyZilla (https://www.filmyzilla80.com).

Key Features:
  1. Dedicated staging SQLite database: filmyzilla.db (strictly isolated from fast_fetch.db).
  2. Full XML Sitemap Synchronization:
     - Ingests all 5,000+ movie URLs from /sitemap.xml into sitemap_cache table.
     - Supports category archive discovery for deeper historical catalog indexing.
  3. Clean Title & Media Metadata Normalization:
     - Strips promotional tags ("Free Download Filmyzilla", "Hindi Dubbed Movie", etc.).
     - Extracts release year, genres, release date, and language.
     - Generates clean canonical keys for cross-catalog deduplication.
  4. Ultra-Fast Direct Google CDN Stream Resolution:
     - Extracts resolution tiers (1080p HD, 1080p, 720p HEVC, 720p, 480p).
     - Resolves download endpoints (/download/{server_id}/server_1) using NoRedirectHandler:
       Captures HTTP 302/303 Location headers pointing directly to Google CDN
       (video-downloads.googleusercontent.com / lh3.googleusercontent.com)
       in <50ms with ZERO video payload download.
     - The legacy server pages carry their real downloads as
       /verified/<token>/server_N/ — the token ROTATES (chqv on the old
       trace, 5ry live 2026-12-09) and is parsed from the page, never
       hardcoded. The /verified/ -> /dl/ hop itself 403s headlessly
       (needs JS), so a page whose only route is /verified/ keeps its
       gateway rows and no fabricated file.
     - The mfilmyzilla template serves per-quality fzsdl.xyz/cloud/<id>
       anchors instead (`<div class="dlink dl">`, label
       "Download 440Mb {480p-HEVC}"); those resolve via
       importers.unwrap_fzsdl (R2 Cloud Direct / fffast -> GDrive), merged
       2026-12-09; a missing module still falls back to bridges.
  5. 100% Python Standard Library. Zero external pip packages.
  6. Resumable via sitemap_cache table in staging SQLite database.

Usage:
    python Fast_Fetch/import_filmyzilla.py --sync-sitemap             # Ingest all movie URLs from sitemap
    python Fast_Fetch/import_filmyzilla.py --limit 10                 # Scrape 10 pending titles
    python Fast_Fetch/import_filmyzilla.py --workers 5 --delay 0.3    # Full background crawler
    python Fast_Fetch/import_filmyzilla.py --status                   # Show staging DB metrics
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
from domain_resolver import get_active_base_url, resolve_if_dead
from config import staging_db_path

# Add Fast_Fetch to sys.path
BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

DEFAULT_BASE_URL = "https://www.filmyzilla80.com"
SITE_NAME = "filmyzilla"
DEFAULT_DB_PATH = staging_db_path("filmyzilla")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

STOP_REQUESTED = False

# "rabbit" and "hunters" left after sampling 12 live titles each (0/12 adult: *Jojo
# Rabbit*, *KPop Demon Hunters*); "adult" and "xxx" decisions follow
# `fast_fetch.ADULT_TITLE_PATTERNS` — adult stays, xxx is a suggestion, not a hide.
_ADULT_TITLE_PATTERNS = [
    r"\b18\+", r"\b18\s*\+", r"\badult\b", r"\berotic\b", r"\bhotshots\b",
    r"\bullu\b", r"\bkooku\b", r"\bprimeplay\b",
    r"\bnsfw\b", r"\bporn\b", r"\bboldscene\b",
    # 2026-11-30 home leak (build 2493 pass): adult-short studio brands + the
    # adult-short format. Measured on the live ledger 2026-11-30, all sampled
    # titles adult: oopsfamily 2/2, teflix 29/29, niks 56/56, hulchul 39/39,
    # bullapp 6/6, mojflix 2/2, fliz 18/18, "hot short video/film" 1,736 + 552
    # rows. `niks`/`fliz` are prefix-only: the brands glue ("NiksIndian",
    # "Fliztv"). `hot` alone stays out. See fast_fetch.ADULT_TITLE_PATTERNS.
    r"\boopsfamily\b", r"\bteflix\b", r"\bniks", r"\bhulchul\b",
    r"\bbullapp\b", r"\bmojflix\b", r"\bfliz",
    r"\bhot\W+short\W+(video|film)\b",
]


def _is_adult_title(*texts) -> int:
    """Returns 1 when any title text matches adult patterns."""
    joined = " ".join(t for t in texts if t)
    return 1 if any(re.search(p, joined, re.IGNORECASE) for p in _ADULT_TITLE_PATTERNS) else 0


# B5 (2026-11-18): filmyzilla files web series under "movie" — the site prints
# "Web Series" (and its own typo "Seaosn") in the title while the importer
# hardcoded media_type="movie" and never populated seasons. Live measure on
# the 2026-11-18 catalog: the loose pocket (clean_title LIKE '%season%' OR
# '%web series%') is 243 rows, but ~118 of those are real movies whose titles
# merely contain the word — "Open Season", "Season of the Witch", "Killing
# Season", "Wedding Season", "Happiest Season" — so a bare "season" word is
# NOT a marker here. A marker needs a number, the typo, or the "Web Series"
# suffix. The evidence-backed pocket is 150 rows (143 servable).
_SERIES_MARKER_RES = (
    # The site's own typo, substring on purpose: "Money HeistSeaosn 3" glues
    # it to the previous word, so \b would miss it. "Seaosn" occurs in no
    # real movie title.
    re.compile(r"seaosn", re.IGNORECASE),
    # Season + number, dash optional: "Season 3", "Season - 3", "season1".
    re.compile(r"season\s*[-–]?\s*\d+", re.IGNORECASE),
    # The reliable suffix: "Netflix Original Web Series", "Web Series".
    re.compile(r"web\s+series", re.IGNORECASE),
    # "Complete Season", "COMPLETE MERGED SEASON", "COMPLETE FINAL SEASON",
    # and the "COMPLET SEASON" typo — up to two words may sit between.
    re.compile(r"complet[e]?\s+(?:\w+\s+){0,2}seasons?\b", re.IGNORECASE),
    # Season token, exactly the S0[0-9] shape: "S01", "S09". A bare "S<N>"
    # token is NOT claimed — "S4: The Bob Lazar Story" is a film whose title
    # is the Area 51 facility "S4", not a fourth season (live row 222787,
    # caught by the wider token during verification and then excluded).
    re.compile(r"\bS0\d\b", re.IGNORECASE),
    # Episode code, glued or spaced: "S01E01", "S2E05".
    re.compile(r"s\d{1,2}e\d{1,2}", re.IGNORECASE),
)

_SEASON_NUMBER_RES = (
    re.compile(r"season\s*[-–]?\s*(\d{1,2})", re.IGNORECASE),
    re.compile(r"seaosn\s*(\d{1,2})", re.IGNORECASE),
    re.compile(r"\bS0(\d)\b", re.IGNORECASE),
    re.compile(r"s0?(\d{1,2})e\d{1,2}", re.IGNORECASE),
)


def detect_series_markers(*texts: str) -> tuple[bool, int | None]:
    """Is this title a series, and which season number does it carry?

    Returns (is_series, season_number): season_number is the int when a
    season number is present ("Season 3" -> 3), else None — a "Web Series"
    base row (e.g. Money Heist with no season number) is a series with
    season_number None. A bare "season" word with no number never matches:
    "Season of the Witch" is a movie.
    """
    joined = " ".join(t for t in texts if t)
    if not any(p.search(joined) for p in _SERIES_MARKER_RES):
        return False, None
    for p in _SEASON_NUMBER_RES:
        m = p.search(joined)
        if m:
            return True, int(m.group(1))
    return True, None


def sig_handler(signum, frame):
    global STOP_REQUESTED
    STOP_REQUESTED = True
    print("\n[!] Signal received. Gracefully stopping workers...", flush=True)


signal.signal(signal.SIGINT, sig_handler)
signal.signal(signal.SIGTERM, sig_handler)


def get_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents following redirects so we can inspect the Location header without downloading content."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class FilmyZillaClient:
    """HTTP Client with rate limiting and redirect resolution for FilmyZilla."""

    def __init__(self, base_url: str | None = None, request_interval: float = 0.3, retries: int = 3):
        # Session 106: the registry is the source of truth for the
        # live domain; an explicit base_url (CLI --base-url) still wins.
        self.base_url = (base_url or get_active_base_url(SITE_NAME, DEFAULT_BASE_URL)).rstrip("/")
        self.request_interval = max(0.0, request_interval)
        self.retries = max(1, retries)
        self.ssl_ctx = get_ssl_context()
        self._next_request_at = 0.0
        self._lock = threading.Lock()
        self.no_redirect_opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.ssl_ctx),
            NoRedirectHandler
        )

    def _wait(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next_request_at:
                time.sleep(self._next_request_at - now)
            self._next_request_at = time.monotonic() + self.request_interval

    def get_text(self, url: str, referer: str | None = None, timeout: int = 15) -> tuple[int, str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            headers["Referer"] = referer
        elif url.startswith(self.base_url):
            headers["Referer"] = self.base_url + "/"

        for attempt in range(self.retries):
            if STOP_REQUESTED:
                return 0, url, ""
            self._wait()
            try:
                req = urllib.request.Request(url, headers=headers)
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

    def resolve_direct_cdn(self, download_url: str, referer: str, timeout: int = 10) -> str | None:
        """Resolves 302/303 redirect Location header pointing to Google CDN in <50ms without body download."""
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": referer,
            "Accept": "*/*",
        }
        try:
            req = urllib.request.Request(download_url, headers=headers)
            try:
                res = self.no_redirect_opener.open(req, timeout=timeout)
                # If server didn't redirect but gave 200, check geturl
                final_url = res.geturl()
                if "googleusercontent.com" in final_url:
                    return final_url
            except urllib.error.HTTPError as e:
                if e.code in (301, 302, 303, 307, 308):
                    loc = e.headers.get("Location")
                    if loc:
                        return loc
        except Exception:
            pass
        return None


def init_staging_db(db_path: Path):
    """Initializes isolated SQLite staging schema for FilmyZilla."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sitemap_cache (
                loc TEXT PRIMARY KEY,
                lastmod TEXT,
                slug TEXT,
                scraped INTEGER DEFAULT 0,
                site TEXT DEFAULT 'filmyzilla',
                raw_json TEXT
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sitemap_scraped ON sitemap_cache(scraped);")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE,
                title TEXT NOT NULL,
                original_title TEXT,
                year INTEGER,
                media_type TEXT DEFAULT 'movie',
                seasons TEXT,
                imdb_id TEXT,
                poster_url TEXT,
                synopsis TEXT,
                genres TEXT,
                cast_names TEXT,
                director TEXT,
                languages TEXT,
                rating REAL,
                is_18_plus INTEGER DEFAULT 0,
                site TEXT DEFAULT 'filmyzilla',
                post_url TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_canonical ON posts(canonical_key);")

        # Auto-migration for schema changes
        existing_cols = [c[1] for c in conn.execute("PRAGMA table_info(posts);").fetchall()]
        for col in ["cast_names", "director", "languages", "seasons"]:
            if col not in existing_cols:
                try:
                    conn.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT;")
                except Exception:
                    pass

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                label TEXT,
                quality TEXT,
                resolution TEXT,
                size_bytes INTEGER,
                season_number INTEGER,
                episode_number INTEGER,
                audio_languages TEXT,
                codec TEXT,
                bridge_url TEXT
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_releases_post ON releases(post_id);")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                release_id INTEGER NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
                source_name TEXT,
                service TEXT,
                resource_id TEXT,
                source_url TEXT,
                final_url TEXT,
                is_temporary INTEGER DEFAULT 0,
                quality TEXT
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sources_release ON sources(release_id);")
        _fcols = {c[1] for c in conn.execute("PRAGMA table_info(posts);").fetchall()}
        if "is_18_plus" not in _fcols:
            try:
                conn.execute("ALTER TABLE posts ADD COLUMN is_18_plus INTEGER DEFAULT 0;")
            except Exception:
                pass
        conn.commit()


def clean_filmyzilla_title(raw_title: str) -> tuple[str, int | None, str]:
    """Cleans title, extracts year, and returns normalized canonical_key."""
    clean = html.unescape(raw_title).strip()
    clean = re.sub(r"\s*Free\s+Download\s+Filmyzilla.*$", "", clean, flags=re.I)
    clean = re.sub(r"\s*Filmyzilla.*$", "", clean, flags=re.I)
    clean = re.sub(r"\s*(?:Full\s+Movie|Full\s+Movie\s+Download).*$", "", clean, flags=re.I)
    clean = re.sub(r"\s*(?:Hindi\s+Dubbed|Hindi\s+Movie|Hindi\s+HD|Dual\s+Audio|South\s+Movie).*$", "", clean, flags=re.I)
    clean = re.sub(r"\s*Movie.*$", "", clean, flags=re.I)

    year = None
    y_m = re.search(r"\b(19\d{2}|20\d{2})\b", clean)
    if y_m:
        year = int(y_m.group(1))
        clean = re.sub(r"[\(\[]?\s*" + str(year) + r"\s*[\)\]]?", "", clean).strip()

    clean = re.sub(r"\s*[\-\–]\s*$", "", clean).strip()
    clean = re.sub(r"\s+", " ", clean).strip()

    slug_parts = re.sub(r"[^a-zA-Z0-9]+", "_", clean.lower()).strip("_")
    canonical_key = f"{slug_parts}__{year}" if year else slug_parts
    return clean, year, canonical_key


def parse_size_string(size_str: str | None) -> int | None:
    """Parses human readable size (e.g. '1.03 GB', '450 MB') into bytes."""
    if not size_str:
        return None
    m = re.search(r"([0-9\.]+)\s*(GB|MB|KB)", size_str, re.I)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "GB":
        return int(val * 1024 * 1024 * 1024)
    elif unit == "MB":
        return int(val * 1024 * 1024)
    elif unit == "KB":
        return int(val * 1024)
    return None


def parse_quality_and_codec(label_text: str) -> tuple[str, str, str]:
    """Extracts quality, resolution, and codec from server link label."""
    label_upper = label_text.upper()
    
    # Resolution
    res = "720p"
    if "1080P" in label_upper:
        res = "1080p"
    elif "720P" in label_upper:
        res = "720p"
    elif "480P" in label_upper:
        res = "480p"
    elif "2160P" in label_upper or "4K" in label_upper:
        res = "2160p"
    
    # Quality label
    qual = res
    if "HDTS" in label_upper:
        qual = f"{res} HDTS"
    elif "HDRIP" in label_upper:
        qual = f"{res} HDRip"
    elif "WEB-DL" in label_upper:
        qual = f"{res} WEB-DL"
    elif "BLURAY" in label_upper:
        qual = f"{res} BluRay"
    
    # Codec
    codec = "x264"
    if "HEVC" in label_upper or "X265" in label_upper or "10BIT" in label_upper:
        codec = "hevc"

    return qual, res, codec


#: An fzsdl cloud anchor on an mfilmyzilla-template post page:
#: <div class="dlink dl"><a href="https://fzsdl.xyz/cloud/7OMzuVp1qE">
#: <div class="dll">Download 440Mb {480p-HEVC}</div></a></div>
#: (probed live 2026-12-09: 4 anchors on the How to Rob a Bank post.)
_FZSDL_CLOUD_ANCHOR_RE = re.compile(
    r"""<a\s[^>]*?href\s*=\s*["'](?P<href>https?://(?:www\.)?fzsdl\.xyz/cloud/
        (?P<id>[A-Za-z0-9_-]+))["'][^>]*?>(?P<label>.*?)</a>""",
    re.I | re.S | re.X,
)

#: A post lists one cloud anchor per quality — 4 on the traced post.
_MAX_FZSDL_ANCHORS = 8


def extract_fzsdl_cloud_links(html_text: str | None, page_url: str = "") -> list[dict]:
    """Per-quality fzsdl.xyz/cloud/<id> anchors on a post page.

    Returns ``[{"cloud_url", "cloud_id", "label", "quality", "resolution",
    "codec", "size_bytes"}, ...]`` in page order, deduped by cloud id.
    An empty list means the post uses the other template (filmyzilla95
    /server/ links) — not an error, just the other layout.
    """
    if not html_text:
        return []
    links: list[dict] = []
    seen: set[str] = set()
    for m in _FZSDL_CLOUD_ANCHOR_RE.finditer(html_text):
        cloud_id = m.group("id")
        if cloud_id in seen:
            continue
        seen.add(cloud_id)
        label = re.sub(r"<[^>]+>", " ", m.group("label") or "")
        label = re.sub(r"\s+", " ", html.unescape(label)).strip()
        qual, res, codec = parse_quality_and_codec(label)
        size_m = re.search(r"([\d\.]+\s*(?:GB|MB|KB))", label, re.I)
        links.append({
            "cloud_url": html.unescape(m.group("href")).strip(),
            "cloud_id": cloud_id,
            "label": label,
            "quality": qual,
            "resolution": res,
            "codec": codec,
            "size_bytes": parse_size_string(size_m.group(1)) if size_m else None,
        })
        if len(links) >= _MAX_FZSDL_ANCHORS:
            break
    return links


def _resolve_fzsdl_cloud(cloud_url: str) -> list[dict]:
    """Resolves one fzsdl cloud URL to direct media rows, or [].

    Uses ``importers.unwrap_fzsdl`` (sibling branch fix/fzsdl-r2-resolver:
    R2 Cloud Direct / fffast -> GDrive, both Range-probed; merged
    2026-12-09 as 659427cc). The module's absence is still NOT an error
    — the caller keeps the cloud URL as a bridge instead. Any resolver
    failure also yields []: a failed resolve never becomes a dressed-up
    media row.
    """
    try:
        from importers.unwrap_fzsdl import unwrap_fzsdl
    except ImportError:
        try:
            from unwrap_fzsdl import unwrap_fzsdl  # type: ignore[no-redef]
        except ImportError:
            return []
    try:
        return unwrap_fzsdl(cloud_url) or []
    except Exception:
        return []


def parse_filmyzilla_movie_page(html_text: str, page_url: str) -> dict | None:
    """Parses movie page HTML to extract title, metadata, and server download links."""
    if not html_text:
        return None

    # Title
    t_m = re.search(r"<title>(.*?)</title>", html_text, re.I)
    raw_title = t_m.group(1).strip() if t_m else ""
    if not raw_title:
        # Fallback to h1 or h2
        h_m = re.search(r"<h[12][^>]*>(.*?)</h[12]>", html_text, re.I)
        raw_title = h_m.group(1).strip() if h_m else ""

    clean_title, year, canonical_key = clean_filmyzilla_title(raw_title)
    if not clean_title:
        return None

    # B5: the site's series rows carry the marker in the title ("Seaosn N",
    # "Web Series") while media_type used to be hardcoded "movie" below.
    # Detect on the raw title AND the clean one: cleaning strips "Movie" and
    # promo suffixes, never a series marker, but the raw title is the
    # evidence and must not depend on what cleaning keeps.
    is_series, season_number = detect_series_markers(raw_title, clean_title)
    seasons = f"Season {season_number}" if season_number is not None else None

    # Poster
    poster_url = None
    p_og = re.search(r'<meta\s+property=["\']og:image["\']\s+content=["\']([^"\']+)["\']', html_text, re.I)
    if p_og:
        poster_url = p_og.group(1).split("?")[0]
    else:
        p_m = re.search(r'<img[^>]+src=["\']([^"\'>]+(?:files/images/|upload/)[^"\'>]+)["\']', html_text, re.I)
        if p_m:
            p_src = p_m.group(1)
            if p_src.startswith("//"):
                poster_url = "https:" + p_src
            elif p_src.startswith("/"):
                # Session 106: resolve relative URLs against the page itself,
                # not the pinned DEFAULT_BASE_URL — the host rotates.
                poster_url = urllib.parse.urljoin(page_url, p_src)
            elif p_src.startswith("http"):
                poster_url = p_src
            if poster_url:
                poster_url = poster_url.split("?")[0]

    # Cast
    cast_names = None
    c_m = re.search(r'(?:Cast|Starring)\s*</div>\s*<div[^>]*>\s*([^<]+)', html_text, re.I)
    if not c_m:
        c_m = re.search(r'(?:Cast|Starring)\s*:\s*([^<\n\r]+)', html_text, re.I)
    if c_m:
        clean_c = re.sub(r'<[^>]+>', '', c_m.group(1)).strip()
        if clean_c and len(clean_c) < 300:
            cast_names = clean_c

    # Director
    director = None
    d_m = re.search(r'Director\s*</div>\s*<div[^>]*>\s*([^<]+)', html_text, re.I)
    if not d_m:
        d_m = re.search(r'Director\s*:\s*([^<\n\r]+)', html_text, re.I)
    if d_m:
        clean_d = re.sub(r'<[^>]+>', '', d_m.group(1)).strip()
        if clean_d and len(clean_d) < 150:
            director = clean_d

    # Genres
    genres = []
    g_m = re.search(r'Genres\s*</div>\s*<div[^>]*>\s*([^<]+)', html_text, re.I)
    if not g_m:
        g_m = re.search(r"Genres\s*:\s*([^<\n\r]+)", html_text, re.I)
    if g_m:
        g_raw = re.sub(r"<[^>]+>", "", g_m.group(1)).strip()
        genres = [g.strip() for g in re.split(r"[,/|]+", g_raw) if g.strip()]

    # Language
    languages = ["Hindi"]
    l_m = re.search(r'Language\s*</div>\s*<div[^>]*>\s*([^<]+)', html_text, re.I)
    if not l_m:
        l_m = re.search(r"Language\s*:\s*([^<\n\r]+)", html_text, re.I)
    if l_m:
        l_raw = re.sub(r"<[^>]+>", "", l_m.group(1)).strip()
        langs = [l.strip() for l in re.split(r"[,/|&+\-]+", l_raw) if l.strip()]
        if langs:
            languages = langs

    # Story / Synopsis
    story = None
    story_m = re.search(r"Movie\s*Story\s*:\s*([^<\n\r]+)", html_text, re.I)
    if not story_m:
        story_m = re.search(r'Movie Story\s*:\s*</font></span><span[^>]*><font[^>]*>(.*?)</font>', html_text, re.I | re.S)
    if story_m:
        story = re.sub(r"<[^>]+>", "", story_m.group(1)).strip()

    # Release Date
    release_date = None
    rd_m = re.search(r"Release\s+Date\s*:\s*([^<\n\r]+)", html_text, re.I)
    if rd_m:
        release_date = re.sub(r"<[^>]+>", "", rd_m.group(1)).strip()

    # Server links: modern /server/<slug>.html vs legacy /server/<id>/<slug>.html
    modern_server_page = None
    srv_m = re.search(r'href=["\'](/server/[^"\'>]+\.html)["\']', html_text, re.I)
    if srv_m:
        s_path = srv_m.group(1)
        modern_server_page = urllib.parse.urljoin(page_url, s_path) if s_path.startswith("/") else s_path

    server_matches = re.finditer(
        r'<a[^>]+href=["\'](https?://[\w.-]*filmyzilla[\w.-]*/server/(\d+)/([^"\'<>\s]+\.html)|/server/(\d+)/([^"\'<>\s]+\.html))["\'][^>]*>(.*?)</a>',
        html_text,
        re.I | re.S,
    )

    servers = []
    seen_ids = set()
    for m in server_matches:
        full_href = m.group(1)
        server_id = m.group(2) or m.group(4)
        if server_id in seen_ids:
            continue
        seen_ids.add(server_id)

        if full_href.startswith("/"):
            # Session 106: resolve against the page itself (see poster_url).
            server_url = urllib.parse.urljoin(page_url, full_href)
        else:
            server_url = full_href

        link_text = re.sub(r"<[^>]+>", "", m.group(6)).strip()
        qual, res, codec = parse_quality_and_codec(link_text or full_href)

        servers.append({
            "server_id": server_id,
            "server_url": server_url,
            "label": link_text or f"{clean_title} {qual}",
            "quality": qual,
            "resolution": res,
            "codec": codec,
        })

    # fzsdl cloud anchors (mfilmyzilla template): one per quality.
    fzsdl_links = extract_fzsdl_cloud_links(html_text, page_url)

    if not servers and not modern_server_page and not fzsdl_links:
        return None

    synopsis_text = story if story else (f"Released: {release_date}" if release_date else None)

    return {
        "canonical_key": canonical_key,
        "title": clean_title,
        "original_title": raw_title,
        "year": year,
        "media_type": "series" if is_series else "movie",
        "seasons": seasons,
        "season_number": season_number,
        "imdb_id": None,
        "poster_url": poster_url,
        "genres": json.dumps(genres) if genres else None,
        "cast_names": cast_names,
        "director": director,
        "synopsis": synopsis_text,
        "site": "filmyzilla",
        "post_url": page_url,
        "languages": json.dumps(languages),
        "servers": servers,
        "modern_server_page": modern_server_page,
        "fzsdl_links": fzsdl_links,
    }


def extract_post_data_filmyzilla(client: FilmyZillaClient, movie_url: str, resolve_direct: bool = True) -> dict | None:
    """Full extraction pipeline for a single FilmyZilla movie post."""
    code, final_url, html_text = client.get_text(movie_url)
    if code != 200 or not html_text:
        return None

    parsed = parse_filmyzilla_movie_page(html_text, final_url)
    if not parsed:
        return None

    releases_data = []
    _pu = urllib.parse.urlparse(final_url)
    base_url = f"{_pu.scheme}://{_pu.netloc}"

    # Check for modern server page (/server/...html)
    if parsed.get("modern_server_page"):
        s_code, _, s_html = client.get_text(parsed["modern_server_page"])
        if s_code == 200 and s_html:
            dl_links = re.findall(r'href=["\'](/download/(\d+)/server_\d+)["\'][^>]*>(.*?)</a>', s_html, re.S)
            for dl_path, sid, txt in dl_links:
                clean_t = re.sub(r'<[^>]+>', '', txt).strip()
                clean_t = re.sub(r'\s+', ' ', clean_t).strip(" ↓\n\r")
                qual, res, codec = parse_quality_and_codec(clean_t)
                size_m = re.search(r'([\d\.]+\s*(?:GB|MB|KB))', clean_t, re.I)
                size_bytes = parse_size_string(size_m.group(1)) if size_m else None
                download_gw = f"{base_url}{dl_path}"
                sources = []
                if resolve_direct:
                    cdn_url = client.resolve_direct_cdn(download_gw, referer=parsed["modern_server_page"])
                    if cdn_url:
                        # The gateway 302s to the real host (gdflix.dev/file/... on HQ).
                        # Never fabricate a host URL again: record only the redirect target.
                        svc = "gdflix" if "gdflix" in cdn_url else ("google_cdn" if "googleusercontent" in cdn_url else "filmyzilla_server")
                        sources.append({
                            "source_name": "GDFlix Direct" if svc == "gdflix" else "Google CDN Direct",
                            "service": svc,
                            "resource_id": cdn_url.rstrip("/").split("/")[-1],
                            "source_url": download_gw,
                            "final_url": cdn_url,
                            "is_temporary": 1,
                            "quality": qual,
                        })
                sources.append({
                    "source_name": "FilmyZilla Direct Gateway",
                    "service": "filmyzilla_server",
                    "resource_id": sid,
                    "source_url": parsed["modern_server_page"],
                    "final_url": download_gw,
                    "is_temporary": 0,
                    "quality": qual,
                })
                releases_data.append({
                    "label": clean_t or f"{parsed['title']} {qual}",
                    "quality": qual,
                    "resolution": res,
                    "size_bytes": size_bytes,
                    "season_number": parsed.get("season_number"),
                    "episode_number": None,
                    "audio_languages": parsed["languages"],
                    "codec": codec,
                    "bridge_url": download_gw,
                    "sources": sources,
                })

    # Fallback to legacy server list
    if not releases_data and parsed.get("servers"):
        for s in parsed["servers"]:
            server_id = s["server_id"]
            server_url = s["server_url"]
            download_gateway = f"{base_url}/download/{server_id}/server_1"
            sources = []
            if resolve_direct:
                # FZ80 server pages carry their real downloads as
                # /verified/<token>/server_N/ buttons, not
                # /download/<id>/server_N. The token ROTATES (chqv on the
                # old trace, 5ry live 2026-12-09), so it is parsed from the
                # page itself — never hardcoded. Follow each to its real host.
                _sc, _, _shtml = client.get_text(server_url)
                if _sc == 200 and _shtml:
                    for _vpath in dict.fromkeys(re.findall(r'href=[\"\'](/verified/[^/\"\']+/server_\d+/?)[\"\']', _shtml, re.I)):
                        _vurl = urllib.parse.urljoin(server_url, _vpath)
                        _vcdn = client.resolve_direct_cdn(_vurl, referer=server_url)
                        if _vcdn:
                            _svc = "gdflix" if "gdflix" in _vcdn else ("google_cdn" if "googleusercontent" in _vcdn else "filmyzilla_server")
                            sources.append({
                                "source_name": "GDFlix Direct" if _svc == "gdflix" else "Google CDN Direct",
                                "service": _svc,
                                "resource_id": _vcdn.rstrip("/").split("/")[-1],
                                "source_url": _vurl,
                                "final_url": _vcdn,
                                "is_temporary": 1,
                                "quality": s["quality"],
                            })

            if resolve_direct:
                cdn_url = client.resolve_direct_cdn(download_gateway, referer=server_url)
                if cdn_url:
                    _svc1 = "gdflix" if "gdflix" in cdn_url else ("google_cdn" if "googleusercontent" in cdn_url else "filmyzilla_server")
                    sources.append({
                        "source_name": "GDFlix Direct" if _svc1 == "gdflix" else ("Google CDN Direct" if _svc1 == "google_cdn" else "FilmyZilla Direct"),
                        "service": _svc1,
                        "resource_id": server_id,
                        "source_url": download_gateway,
                        "final_url": cdn_url,
                        "is_temporary": 1,
                        "quality": s["quality"],
                    })
                # Also resolve server_2 for backup redundant Google CDN stream
                gw_url_2 = f"{base_url}/download/{server_id}/server_2"
                cdn_url_2 = client.resolve_direct_cdn(gw_url_2, referer=server_url)
                if cdn_url_2:
                    _svc2 = "gdflix" if "gdflix" in cdn_url_2 else ("google_cdn" if "googleusercontent" in cdn_url_2 else "filmyzilla_server")
                    sources.append({
                        "source_name": "GDFlix Direct" if _svc2 == "gdflix" else ("Google CDN Direct" if _svc2 == "google_cdn" else "FilmyZilla Direct"),
                        "service": _svc2,
                        "resource_id": f"{server_id}_2",
                        "source_url": gw_url_2,
                        "final_url": cdn_url_2,
                        "is_temporary": 1,
                        "quality": s["quality"],
                    })

            # Add permanent gateway fallback
            sources.append({
                "source_name": "⚡ FilmyZilla Direct Gateway",
                "service": "filmyzilla_server",
                "resource_id": server_id,
                "source_url": server_url,
                "final_url": download_gateway,
                "is_temporary": 0,
                "quality": s["quality"],
            })

            releases_data.append({
                "label": s["label"],
                "quality": s["quality"],
                "resolution": s["resolution"],
                "size_bytes": None,
                "season_number": parsed.get("season_number"),
                "episode_number": None,
                "audio_languages": parsed["languages"],
                "codec": s["codec"],
                "bridge_url": download_gateway,
                "sources": sources,
            })

    # fzsdl cloud anchors (mfilmyzilla template): one release per quality.
    # Resolved via importers.unwrap_fzsdl (merged 2026-12-09); if the
    # module is absent the cloud URL is stored as a bridge (service
    # fzsdl, is_temporary 0) and the resolver picks it up after the
    # merge — nothing is fabricated.
    if not releases_data and parsed.get("fzsdl_links"):
        for link in parsed["fzsdl_links"]:
            sources = []
            if resolve_direct:
                for row in _resolve_fzsdl_cloud(link["cloud_url"]):
                    sources.append({
                        "source_name": row.get("source_name") or "Fzsdl Direct",
                        "service": row.get("service") or "fzsdl",
                        "resource_id": row.get("resource_id") or link["cloud_id"],
                        "source_url": row.get("source_url") or link["cloud_url"],
                        "final_url": row.get("final_url") or link["cloud_url"],
                        "is_temporary": row.get("is_temporary", 1),
                        "quality": row.get("quality") or link["quality"],
                    })
            sources.append({
                "source_name": "Fzsdl Cloud Gateway",
                "service": "fzsdl",
                "resource_id": link["cloud_id"],
                "source_url": link["cloud_url"],
                "final_url": link["cloud_url"],
                "is_temporary": 0,
                "quality": link["quality"],
            })
            releases_data.append({
                "label": link["label"] or f"{parsed['title']} {link['quality']}",
                "quality": link["quality"],
                "resolution": link["resolution"],
                "size_bytes": link["size_bytes"],
                "season_number": parsed.get("season_number"),
                "episode_number": None,
                "audio_languages": parsed["languages"],
                "codec": link["codec"],
                "bridge_url": link["cloud_url"],
                "sources": sources,
            })

    parsed["releases"] = releases_data
    return parsed


def save_post_to_staging_db(db_path: Path, post_data: dict) -> bool:
    """Persists post metadata, releases, and direct sources into isolated staging database."""
    if not post_data or not post_data.get("releases"):
        return False

    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()

        # 1. Upsert Post
        cur.execute(
            """
            INSERT INTO posts (
                canonical_key, title, original_title, year, media_type, seasons,
                imdb_id, poster_url, synopsis, genres, cast_names, director, languages, rating, is_18_plus, site, post_url,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT(canonical_key) DO UPDATE SET
                title = excluded.title,
                original_title = excluded.original_title,
                year = COALESCE(excluded.year, posts.year),
                media_type = excluded.media_type,
                seasons = COALESCE(excluded.seasons, posts.seasons),
                imdb_id = COALESCE(excluded.imdb_id, posts.imdb_id),
                poster_url = COALESCE(excluded.poster_url, posts.poster_url),
                synopsis = COALESCE(excluded.synopsis, posts.synopsis),
                genres = COALESCE(excluded.genres, posts.genres),
                cast_names = COALESCE(excluded.cast_names, posts.cast_names),
                director = COALESCE(excluded.director, posts.director),
                languages = COALESCE(excluded.languages, posts.languages),
                rating = COALESCE(excluded.rating, posts.rating),
                is_18_plus = MAX(posts.is_18_plus, excluded.is_18_plus),
                post_url = excluded.post_url,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id;
            """,
            (
                post_data["canonical_key"],
                post_data["title"],
                post_data["original_title"],
                post_data["year"],
                post_data["media_type"],
                post_data.get("seasons"),
                post_data.get("imdb_id"),
                post_data.get("poster_url"),
                post_data.get("synopsis"),
                post_data.get("genres"),
                post_data.get("cast_names"),
                post_data.get("director"),
                post_data.get("languages"),
                post_data.get("rating"),
                _is_adult_title(post_data["title"], post_data.get("original_title")),
                post_data["site"],
                post_data["post_url"],
            ),
        )
        row = cur.fetchone()
        post_id = row[0] if row else None
        if not post_id:
            cur.execute("SELECT id FROM posts WHERE canonical_key = ?", (post_data["canonical_key"],))
            post_id = cur.fetchone()[0]

        # 2. Insert Releases & Sources
        for r in post_data["releases"]:
            cur.execute(
                """
                INSERT INTO releases (
                    post_id, label, quality, resolution, size_bytes,
                    season_number, episode_number, audio_languages, codec, bridge_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id;
                """,
                (
                    post_id,
                    r["label"],
                    r["quality"],
                    r["resolution"],
                    r["size_bytes"],
                    r["season_number"],
                    r["episode_number"],
                    r["audio_languages"],
                    r["codec"],
                    r["bridge_url"],
                ),
            )
            rel_row = cur.fetchone()
            release_id = rel_row[0] if rel_row else None
            if not release_id:
                continue

            for s in r.get("sources", []):
                cur.execute(
                    """
                    INSERT INTO sources (
                        release_id, source_name, service, resource_id,
                        source_url, final_url, is_temporary, quality
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        release_id,
                        s["source_name"],
                        s["service"],
                        s["resource_id"],
                        s["source_url"],
                        s["final_url"],
                        s["is_temporary"],
                        s["quality"],
                    ),
                )

        conn.commit()
    return True


def sync_sitemap_to_db(db_path: Path, base_url: str | None = None, max_items: int | None = None) -> int:
    """Syncs the entire FilmyZilla movie catalog via /sitemap.xml into sitemap_cache."""
    init_staging_db(db_path)
    # Session 106: the base comes from the registry unless given explicitly.
    base_url = (base_url or get_active_base_url(SITE_NAME, DEFAULT_BASE_URL)).rstrip("/")
    client = FilmyZillaClient(base_url=base_url)

    sitemap_url = f"{base_url}/sitemap.xml"
    print(f"[*] Fetching FilmyZilla sitemap from {sitemap_url}...", flush=True)

    code, _, xml_text = client.get_text(sitemap_url, timeout=20)
    if code != 200 or not xml_text:
        print(f"[!] Failed to fetch sitemap. HTTP code: {code}", file=sys.stderr)
        return 0

    urls = re.findall(r"<loc>(https?://[^\s<>\"']+)</loc>", xml_text)
    movie_urls = [u for u in urls if re.search(r"-\d+\.html$", u) or "/movie/" in u]
    print(f"[✓] Sitemap parsed: found {len(movie_urls):,} movie URLs (from {len(urls):,} total entries).", flush=True)

    if max_items:
        movie_urls = movie_urls[:max_items]

    records = []
    for u in movie_urls:
        slug_m = re.search(r"/(?:movie/\d+/)?([^/]+)\.html", u)
        slug = slug_m.group(1) if slug_m else u.rstrip("/").split("/")[-1]
        records.append((u, None, slug, 0, "filmyzilla", None))

    if records:
        with sqlite3.connect(str(db_path)) as conn:
            conn.executemany(
                """
                INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site, raw_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(loc) DO NOTHING;
                """,
                records,
            )
            conn.commit()

    print(f"[✓] Successfully synced {len(records):,} movie URLs into sitemap_cache ({db_path.name}).", flush=True)
    return len(records)


def run_crawler(
    db_path: Path,
    workers: int = 5,
    delay: float = 0.3,
    limit: int | None = None,
    resolve_direct: bool = True,
):
    """Multi-threaded background crawler for FilmyZilla with progress telemetry."""
    init_staging_db(db_path)
    client = FilmyZillaClient(request_interval=delay)

    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()
        query = "SELECT loc, slug FROM sitemap_cache WHERE scraped = 0 ORDER BY rowid ASC"
        if limit:
            query += f" LIMIT {limit}"
        cur.execute(query)
        pending_rows = cur.fetchall()

    if not pending_rows:
        print("[*] No pending titles found in sitemap_cache. Run --sync-sitemap first.", flush=True)
        return

    total_pending = len(pending_rows)
    print(f"[*] Starting FilmyZilla crawler: {total_pending:,} titles queued | {workers} workers | delay {delay}s\n", flush=True)

    completed = 0
    failed = 0
    total_releases = 0
    total_sources = 0
    total_google_cdn = 0
    start_time = time.time()

    def process_item(item):
        loc, slug = item
        post_data = extract_post_data_filmyzilla(client, loc, resolve_direct=resolve_direct)
        if not post_data or not post_data.get("releases"):
            return loc, False, 0, 0, 0

        ok = save_post_to_staging_db(db_path, post_data)
        num_rels = len(post_data["releases"])
        num_srcs = sum(len(r.get("sources", [])) for r in post_data["releases"])
        cdn_cnt = sum(1 for r in post_data["releases"] for s in r.get("sources", []) if s.get("service") == "google_cdn")
        return loc, ok, num_rels, num_srcs, cdn_cnt

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(process_item, row): row for row in pending_rows}

        for future in concurrent.futures.as_completed(futures):
            if STOP_REQUESTED:
                break
            loc, ok, rel_cnt, src_cnt, cdn_cnt = future.result()

            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    "UPDATE sitemap_cache SET scraped = ? WHERE loc = ?",
                    (1 if ok else -1, loc),
                )
                conn.commit()

            if ok:
                completed += 1
                total_releases += rel_cnt
                total_sources += src_cnt
                total_google_cdn += cdn_cnt
            else:
                failed += 1

            total_done = completed + failed
            if total_done % 10 == 0 or total_done == total_pending:
                elapsed = time.time() - start_time
                speed = total_done / max(elapsed, 0.001)
                remaining = total_pending - total_done
                eta_sec = int(remaining / max(speed, 0.001))
                eta_str = f"{eta_sec // 3600:02d}:{(eta_sec % 3600) // 60:02d}:{eta_sec % 60:02d}"

                print(
                    f"  [{total_done:,}/{total_pending:,}] "
                    f"releases={total_releases:,} "
                    f"sources={total_sources:,} "
                    f"google_cdn={total_google_cdn:,} "
                    f"failed={failed:,} "
                    f"speed={speed:.2f} t/s ETA: {eta_str}",
                    flush=True,
                )

    total_time = time.time() - start_time
    print(f"\n[✓] Crawler finished: {completed:,} scraped, {failed:,} failed in {total_time:.1f}s\n", flush=True)


def print_status(db_path: Path):
    """Prints live metrics from the filmyzilla.db staging database."""
    if not db_path.exists():
        print(f"[!] Database {db_path} does not exist yet.", file=sys.stderr)
        return

    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()
        total_sitemap = cur.execute("SELECT COUNT(*) FROM sitemap_cache;").fetchone()[0]
        scraped_ok = cur.execute("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 1;").fetchone()[0]
        pending = cur.execute("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 0;").fetchone()[0]
        failed = cur.execute("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = -1;").fetchone()[0]

        total_posts = cur.execute("SELECT COUNT(*) FROM posts;").fetchone()[0]
        total_releases = cur.execute("SELECT COUNT(*) FROM releases;").fetchone()[0]
        total_sources = cur.execute("SELECT COUNT(*) FROM sources;").fetchone()[0]
        google_cdn = cur.execute("SELECT COUNT(*) FROM sources WHERE service = 'google_cdn';").fetchone()[0]

    print("\n" + "=" * 65)
    print(" 🎬 FILMYZILLA STAGING DATABASE METRICS")
    print("=" * 65)
    print(f" Database Path         : {db_path}")
    print(f" Total Ingested URLs   : {total_sitemap:,}")
    print(f" Successfully Scraped  : {scraped_ok:,}")
    print(f" Pending Titles        : {pending:,}")
    print(f" Failed Titles         : {failed:,}")
    print("-" * 65)
    print(f" Staged Catalog Posts  : {total_posts:,}")
    print(f" Extracted Releases    : {total_releases:,}")
    print(f" Direct Sources        : {total_sources:,}")
    print(f" ⚡ Google CDN Streams : {google_cdn:,}")
    print("=" * 65 + "\n")


def main():
    parser = argparse.ArgumentParser(description="FilmyZilla Dedicated Staging Importer & Scraper")
    parser.add_argument("--sync-sitemap", action="store_true", help="Sync movie URLs from sitemap.xml")
    parser.add_argument("--max-items", type=int, default=None, help="Max items to sync from sitemap")
    parser.add_argument("--workers", type=int, default=5, help="Concurrent crawler worker threads")
    parser.add_argument("--delay", type=float, default=0.3, help="Request delay between worker calls (seconds)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of titles to scrape")
    parser.add_argument("--no-direct", action="store_true", help="Skip direct Google CDN redirect resolution")
    parser.add_argument("--status", action="store_true", help="Print staging database metrics")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH, help="Path to filmyzilla.db")
    args = parser.parse_args()

    if args.status:
        print_status(args.db_path)
        return

    if args.sync_sitemap:
        count = sync_sitemap_to_db(args.db_path, max_items=args.max_items)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] FilmyZilla: sync found 0 posts and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                sync_sitemap_to_db(args.db_path, base_url=new_base, max_items=args.max_items)

    if not args.sync_sitemap or args.limit:
        run_crawler(
            db_path=args.db_path,
            workers=args.workers,
            delay=args.delay,
            limit=args.limit,
            resolve_direct=not args.no_direct,
        )


if __name__ == "__main__":
    main()
