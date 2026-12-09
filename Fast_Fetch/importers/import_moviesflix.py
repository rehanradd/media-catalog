#!/usr/bin/env python3
"""
import_moviesflix.py — staging importer for MoviesFlix (https://moviesflix11.com).

Measured on 2026-11-22, before this file was written:

* Content domain is moviesflix11.com (moviesflix.net.in is the APK/info domain,
  not the catalogue). The old moviesflix.casa base 301s to moviesflix11.com
  (verified 2026-12-09). Next.js site behind Cloudflare; homepage 200, no sitemap
  (404), so the catalogue is reached by listing-page crawl: /?page=N, ~40
  /movie/<slug> cards per page, pagination up to page ~290 (~10k+ posts).
* A post page is server-rendered and parseable with plain curl, no browser:
  - one literal <script type="application/ld+json"> schema.org Movie/TVSeries
    block — name, description, image (TMDb poster), datePublished,
    dateModified, genre[], aggregateRating, director, actor[], duration
    (ISO-8601, e.g. PT2H39M), inLanguage.
  - a "Movie Info" list — Name, IMDb, Genre, Stars, Director, Language,
    Quality, Size, Format, Runtime.
  - download links as real <a data-dl> anchors to the mfdl.store gateway:
    https://mfdl.store/download/<slug>?v=0|1|2 with label text like
    "Title 2026 — 480p / 300MB [490.56 MB] Standard Download". The gateway
    answers 200 directly (no redirect observed); the final host behind it is
    NOT resolved here, so sources are stored status='unverified',
    playback_type='download', service='mfdl.store', and the durable post-page
    URL is kept in bridge_url for re-resolution. Nothing here mints a token
    and no 'active' status is claimed for a probe that did not happen.
* Series/season posts (e.g. Panchayat Season 5, Dhindora S2, Dexter
  Resurrection S2 — all sampled 2026-11-22) currently publish NO download
  links: the Download Links section is a "request" box ("links usually added
  within 24 hours"). Those posts still become catalog rows with zero
  releases and raw_meta.links_pending=true, so a later re-crawl can fill
  them. If a series page does carry mfdl anchors they are parsed the same
  way as movies, with season_number taken from the slug's "season-N".

Staging only: writes to /home/ubuntu/radd-stream-data/moviesflix.db and
nothing else. Never touches the live catalog. Stdlib only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html as html_mod
import json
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

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SITE = "moviesflix"
BASE_URL = "https://moviesflix11.com"
DOWNLOAD_HOST = "mfdl.store"
DEFAULT_DB_PATH = Path("/home/ubuntu/radd-stream-data/moviesflix.db")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

LISTING_TIMEOUT = 45
PAGE_TIMEOUT = 60
QUEUED_SCRAPE_STATES = (0, 2)
MAX_SCRAPE_ATTEMPTS = 3
#: Item-10 retry pass (2026-11-30): a page saved with links_pending=true
#: is re-marked retryable at most this many times. The site publishes
#: series links "within 24 hours", so two re-marks cover two operator
#: crawl runs; after that the row parks as done-pending (scraped=1) and
#: only a deliberate requeue (retry_release_less.py --staging-db) revives
#: it. Without the cap a series whose links never appear would be
#: re-fetched on every crawl forever.
MAX_PENDING_RETRIES = 2
FAILURE_LEDGER_LIMIT = 8
LEGAL_MEDIA_TYPES = ("movie", "series")
DEFAULT_SOURCE_STATUS = "unverified"
PLAYBACK_DOWNLOAD = "download"
STOP_REQUESTED = False
RATE_LIMIT_STATUS = 429
_RATE_LIMITED = threading.Event()

PENDING_SELECT = (
    "SELECT loc, lastmod, slug, raw_json, scraped, error_count FROM sitemap_cache "
    "WHERE scraped IN (?, ?) OR (scraped = -1 AND error_count < ?) ORDER BY loc;"
)

POST_COLUMNS = (
    "canonical_key", "title", "clean_title", "year", "media_type", "poster_url",
    "backdrop_url", "backdrop_urls", "imdb_id", "tmdb_id", "imdb_rating",
    "synopsis", "genres", "director", "cast_names", "duration", "release_date",
    "languages", "industry", "country", "seasons", "url", "slug",
    "is_18_plus", "is_animated", "source_site", "raw_meta",
)
RELEASE_COLUMNS = (
    "post_canonical_key", "label", "quality", "resolution", "size_bytes",
    "codec", "season_number", "episode_number", "audio_languages",
    "bridge_url", "origin_url", "raw_meta",
)
SOURCE_COLUMNS = (
    "release_id", "source_name", "service", "resource_id", "source_url",
    "final_url", "playback_type", "status", "is_temporary", "quality",
    "last_checked",
)
INTEGER_COLUMNS = {
    "year", "size_bytes", "season_number", "episode_number", "is_18_plus",
    "is_animated", "is_temporary", "last_checked",
}

ADULT_RE = re.compile(
    r"\b(?:xxx|hentai|porn\w*|erotic|nsfw|adult|onlyfans|brazzers|bangbros|milf"
    r"|hardcore|blowjobs?|threesome|orgasm|sex)\b"
    r"|step(?:sis|mom|dad|bro|sister|brother|daughter|son)"
    r"|f[-\s]?ck(?:ed|ing)?",
    re.I)
LANG_TAG_RE = re.compile(r"\[([^\]]+)\]")
KNOWN_LANGUAGES = {
    "hindi", "english", "tamil", "telugu", "malayalam", "kannada", "punjabi",
    "bengali", "marathi", "gujarati", "urdu", "bhojpuri", "korean", "japanese",
    "spanish", "french", "german", "dual audio", "multi audio",
}
LANGUAGE_CODES = {
    "en": "English", "hi": "Hindi", "ta": "Tamil", "te": "Telugu",
    "ml": "Malayalam", "kn": "Kannada", "pa": "Punjabi", "bn": "Bengali",
    "mr": "Marathi", "gu": "Gujarati", "ur": "Urdu", "ko": "Korean",
    "ja": "Japanese", "es": "Spanish", "fr": "French", "de": "German",
}
MOVIE_URL_RE = re.compile(
    r"^https://moviesflix11\.com/movie/(?P<slug>[A-Za-z0-9][A-Za-z0-9._\-]*)$", re.I)
LD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.S | re.I)
# Real <a data-dl> anchors on the post page (also present in the RSC payload
# as escaped JSON, but the plain-HTML anchors are the reliable source).
DL_ANCHOR_RE = re.compile(
    r'<a[^>]*href="(https://mfdl\.store/download/[^"]+)"[^>]*>(.*?)</a>',
    re.S | re.I)
SIZE_RE = re.compile(r"\[([0-9]+(?:\.[0-9]+)?)\s*(MB|GB)\]", re.I)
QUALITY_RE = re.compile(r"\b(2160p|1080p|720p|480p|300MB|100MB)\b", re.I)
INFO_LI_RE = re.compile(
    r"<li[^>]*>\s*<b>([^<]+)</b>\s*<span>([^<]*)</span>", re.S)
SEASON_RE = re.compile(r"season-(\d+)", re.I)
DURATION_ISO_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")
RUNTIME_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", re.I)


def _signal_handler(signum, frame):
    global STOP_REQUESTED
    STOP_REQUESTED = True
    print(f"\n[!] [{SITE}] signal {signum}: finishing the row in flight, then "
          f"stopping. Run again to resume.", flush=True)


def _install_signal_handlers() -> bool:
    try:
        signal.signal(signal.SIGINT, _signal_handler)
        signal.signal(signal.SIGTERM, _signal_handler)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _build_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


_SSL_CONTEXT = _build_ssl_context()
_TRANSPORT_ERROR = threading.local()


def transport_error() -> str:
    return getattr(_TRANSPORT_ERROR, "last", "")


def _request(url: str, extra_headers: dict | None = None) -> urllib.request.Request:
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/json,*/*"}
    if extra_headers:
        headers.update(extra_headers)
    return urllib.request.Request(url, headers=headers)


def http_get(url: str, timeout: int = PAGE_TIMEOUT, retries: int = 2):
    """GET -> (status, final_url, text, headers). Transport failure -> status 0."""
    last_error = ""
    _TRANSPORT_ERROR.last = ""
    for attempt in range(retries + 1):
        if STOP_REQUESTED:
            return 0, url, "", {}
        try:
            with urllib.request.urlopen(
                    _request(url), timeout=timeout,
                    context=_SSL_CONTEXT) as resp:
                body = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return (resp.status, resp.geturl(),
                        body.decode(charset, "replace"), dict(resp.headers))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
            charset = (exc.headers.get_content_charset()
                       if exc.headers else None) or "utf-8"
            return exc.code, url, body.decode(charset, "replace"), dict(exc.headers or {})
        except Exception as exc:  # URLError, timeout, reset
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    _TRANSPORT_ERROR.last = last_error
    print(f"[!] [{SITE}] {url} -> transport failure ({last_error})", flush=True)
    return 0, url, "", {}


# ---------------------------------------------------------------------------
# Listing crawl (no sitemap on this site)
# ---------------------------------------------------------------------------

LISTING_LINK_RE = re.compile(r'href="(/movie/[A-Za-z0-9][A-Za-z0-9._\-]*)"', re.I)


def listing_url(page: int) -> str:
    return f"{BASE_URL}/" if page <= 1 else f"{BASE_URL}/?page={page}"


def parse_listing(html: str) -> list[str]:
    """Absolute /movie/ URLs found on a listing page, deduped, in order."""
    rows: list[str] = []
    seen: set[str] = set()
    for path in LISTING_LINK_RE.findall(html or ""):
        loc = urllib.parse.urljoin(BASE_URL, path)
        if not MOVIE_URL_RE.match(loc) or loc in seen:
            continue
        seen.add(loc)
        rows.append(loc)
    return rows


def slug_from(loc: str) -> str:
    match = MOVIE_URL_RE.match((loc or "").strip())
    return match.group("slug") if match else ""


def sync_listings(pages: int = 10, db_path: Path | str = DEFAULT_DB_PATH,
                  delay: float = 0.5, verbose: bool = True) -> int:
    """Queue /movie/ URLs from listing pages 1..pages into sitemap_cache."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        queued = 0
        for page in range(1, pages + 1):
            if STOP_REQUESTED:
                break
            url = listing_url(page)
            status, _final, text, _headers = http_get(url, timeout=LISTING_TIMEOUT)
            if status != 200:
                print(f"[!] [{SITE}] listing p{page} -> HTTP {status}", flush=True)
                if status == 0:
                    break
                continue
            rows = parse_listing(text)
            if not rows:
                print(f"[!] [{SITE}] listing p{page} -> 0 movie links, "
                      f"stopping listing walk", flush=True)
                break
            conn.executemany(
                """
                INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json, error_count)
                VALUES (?, NULL, ?, 0, '{}', 0)
                ON CONFLICT(loc) DO UPDATE SET slug = excluded.slug;
                """,
                [(loc, slug_from(loc)) for loc in rows],
            )
            conn.commit()
            queued += len(rows)
            if verbose:
                print(f"[*] [{SITE}] listing p{page}: {len(rows)} links "
                      f"(queued total {queued})", flush=True)
            if page < pages:
                time.sleep(delay)
        return queued
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_jsonld(html: str) -> dict | None:
    """The schema.org Movie/TVSeries block; breadcrumb lists are ignored."""
    for raw in LD_RE.findall(html or ""):
        try:
            data = json.loads(raw.strip())
        except (json.JSONDecodeError, TypeError):
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if not isinstance(item, dict):
                continue
            for node in _as_list(item.get("@graph")) or [item]:
                if not isinstance(node, dict):
                    continue
                if str(node.get("@type") or "").lower() in (
                        "movie", "tvseries", "tvshow", "tvseason"):
                    return node
    return None


def _image_url(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("url")
    if isinstance(value, str) and value.startswith("http"):
        return value
    return None


def _rating(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("ratingValue")
    if value in (None, ""):
        return None
    try:
        return str(float(value))
    except (TypeError, ValueError):
        return str(value)


def _country(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return str(value) if value else None


def _person_name(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return str(value).strip() if value else None


def languages_for(title: str | None, in_language) -> list[str]:
    """Bracketed tags the title publishes plus the schema language, never invented."""
    found: list[str] = []
    for tag in LANG_TAG_RE.findall(title or ""):
        for piece in re.split(r"[,/&+]|\band\b", tag):
            word = re.sub(r"\s+", " ", piece).strip()
            if word and word.lower() in KNOWN_LANGUAGES:
                found.append(word.title() if word.islower() else word)
    for code in _as_list(in_language):
        name = LANGUAGE_CODES.get(str(code).strip().lower())
        if name:
            found.append(name)
    seen: set[str] = set()
    deduped = []
    for name in found:
        if name.lower() not in seen:
            seen.add(name.lower())
            deduped.append(name)
    return deduped


def year_of(value: str | None) -> int | None:
    match = re.search(r"(?:19|20)\d{2}", value or "")
    return int(match.group(0)) if match else None


def size_bytes(text: str | None) -> int | None:
    match = SIZE_RE.search(text or "")
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).upper()
    return int(amount * (1024 ** 3 if unit == "GB" else 1024 ** 2))


def duration_text(seconds: int | None) -> str | None:
    if not seconds or seconds <= 0:
        return None
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def duration_from_iso(value: str | None) -> int | None:
    match = DURATION_ISO_RE.match((value or "").strip())
    if not match:
        return None
    hours, minutes, seconds = (int(g) if g else 0 for g in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    return total or None


def duration_from_runtime(text: str | None) -> int | None:
    match = RUNTIME_RE.search((text or "").strip())
    if not match or not (match.group(1) or match.group(2)):
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    total = hours * 3600 + minutes * 60
    return total or None


def info_list(html: str) -> dict:
    """The 'Movie Info' <li><b>Key</b><span>Value</span></li> pairs."""
    out: dict = {}
    for key, value in INFO_LI_RE.findall(html or ""):
        key = key.strip().rstrip(":")
        value = html_mod.unescape(re.sub(r"\s+", " ", value)).strip()
        if key and value and key not in out:
            out[key] = value
    return out


def download_links(html: str) -> list[dict]:
    """mfdl.store gateway anchors -> [{url, quality, size_bytes, label_text}]."""
    links: list[dict] = []
    seen: set[str] = set()
    for href, inner in DL_ANCHOR_RE.findall(html or ""):
        href = html_mod.unescape(href.strip())
        if href in seen:
            continue
        seen.add(href)
        text = html_mod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner))).strip()
        quality_match = QUALITY_RE.search(text)
        quality = quality_match.group(1).lower() if quality_match else None
        if quality in ("300mb", "100mb"):
            quality = "480p"
        links.append({
            "url": href,
            "quality": quality,
            "size_bytes": size_bytes(text),
            "label_text": text,
        })
    return links


def clean_title(title: str) -> str:
    """Strip trailing site/quality/audio bracket noise, keep the display title."""
    title = re.sub(r"\s+", " ", (title or "")).strip()
    title = re.sub(r"\s*-\s*MoviesFlix\s*$", "", title, flags=re.I)
    return title


def build_record(loc: str, html: str) -> dict | None:
    """
    Page JSON-LD + info list + mfdl anchors -> one staging record.

    A page that lost its JSON-LD returns None (the caller parks it); a page
    with JSON-LD but no download links still becomes a catalog row with zero
    releases and raw_meta.links_pending=true (series pages publish links
    later via the site's request box).
    """
    ld = parse_jsonld(html)
    if ld is None:
        return None
    slug = slug_from(loc)
    if not slug:
        return None
    title = re.sub(r"\s+", " ", str(ld.get("name") or "")).strip()
    if not title:
        return None
    ld_type = str(ld.get("@type") or "").lower()
    media_type = "series" if any(w in ld_type for w in ("series", "show", "season")) else "movie"
    genres = [str(g) for g in _as_list(ld.get("genre")) if g]
    poster = _image_url(ld.get("image"))
    if not poster:
        og = re.search(r'property="og:image"\s+content="([^"]+)"', html or "")
        poster = og.group(1) if og else None
    release_date = ld.get("datePublished") or ld.get("startDate")
    date_modified = ld.get("dateModified")
    languages = languages_for(title, ld.get("inLanguage"))
    info = info_list(html)
    if info.get("Language"):
        for piece in re.split(r"[,/&]", info["Language"]):
            word = re.sub(r"\s+", " ", piece).strip()
            word = re.sub(r"\s*(audio|dubbed)\s*$", "", word, flags=re.I).strip()
            if word.lower() in KNOWN_LANGUAGES and word not in languages:
                languages.append(word.title() if word.islower() else word)

    director = _person_name(ld.get("director")) or info.get("Director")
    cast = [_person_name(a) for a in _as_list(ld.get("actor"))]
    cast = [c for c in cast if c]
    if not cast and info.get("Stars"):
        cast = [c.strip() for c in info["Stars"].split(",") if c.strip()]
    rating = _rating(ld.get("aggregateRating")) or None
    if not rating and info.get("IMDb"):
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*/\s*10", info["IMDb"])
        rating = match.group(1) if match else None
    if not genres and info.get("Genre"):
        genres = [g.strip() for g in info["Genre"].split(",") if g.strip()]
    seconds = duration_from_iso(ld.get("duration"))
    if seconds is None:
        seconds = duration_from_runtime(info.get("Runtime"))
    duration = duration_text(seconds)

    season_match = SEASON_RE.search(slug)
    season_number = int(season_match.group(1)) if season_match else None
    seasons = [season_number] if season_number else None

    links = download_links(html)
    releases: list[dict] = []
    for link in links:
        quality = link["quality"]
        label = title
        if season_number:
            label += f" S{season_number:02d}"
        if quality:
            label += f" [{quality}]"
        v_match = re.search(r"[?&]v=(\d+)", link["url"])
        releases.append({
            "label": label,
            "quality": quality,
            "resolution": quality,
            "size_bytes": link["size_bytes"],
            "codec": None,
            "season_number": season_number,
            "episode_number": None,
            "bridge_url": loc,
            "origin_url": loc,
            "raw_languages": None,
            "raw_meta": {
                "label_text": link["label_text"],
                "gateway": DOWNLOAD_HOST,
                "variant": v_match.group(1) if v_match else None,
                "format": info.get("Format"),
            },
            "sources": [{
                "source_name": SITE,
                "service": DOWNLOAD_HOST,
                "resource_id": v_match.group(1) if v_match else None,
                "source_url": link["url"],
                "final_url": link["url"],
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
            }],
        })
    for rel in releases:
        rel["audio_languages"] = (json.dumps(languages, ensure_ascii=False)
                                  if languages else None)

    adult_text = " ".join([title] + genres)
    return {
        "canonical_key": slug,
        "title": title,
        "clean_title": clean_title(title),
        "year": year_of(str(release_date or "")) or year_of(title),
        "media_type": media_type,
        "poster_url": poster,
        "backdrop_url": None,
        "backdrop_urls": None,
        "imdb_id": None,
        "tmdb_id": None,
        "imdb_rating": rating,
        "synopsis": (str(ld.get("description") or "").strip() or None),
        "genres": json.dumps(genres, ensure_ascii=False) if genres else None,
        "director": director,
        "cast_names": json.dumps(cast, ensure_ascii=False) if cast else None,
        "duration": duration,
        "release_date": str(release_date) if release_date else None,
        "languages": json.dumps(languages, ensure_ascii=False) if languages else None,
        "industry": None,
        "country": _country(ld.get("countryOfOrigin")),
        "seasons": json.dumps(seasons) if seasons else None,
        "url": loc,
        "slug": slug,
        "is_18_plus": 1 if ADULT_RE.search(adult_text) else 0,
        "is_animated": 1 if any(g.lower() in ("animation", "anime") for g in genres) else 0,
        "releases": releases,
        "raw_meta": {
            "site": SITE,
            "sitemap_loc": loc,
            "ld_type": ld.get("@type"),
            "date_modified": str(date_modified) if date_modified else None,
            "links_pending": not links,
            "link_source": ("public post page; mfdl.store gateway URLs stored "
                            "unverified, playback_type download; bridge_url "
                            "re-resolves them"),
            "info": {k: info[k] for k in ("Quality", "Size", "Format", "Runtime")
                     if info.get(k)},
        },
    }


# ---------------------------------------------------------------------------
# Staging database
# ---------------------------------------------------------------------------

_SCHEMA_TABLES = """
CREATE TABLE IF NOT EXISTS sitemap_cache (
    loc TEXT PRIMARY KEY,
    lastmod TEXT,
    slug TEXT,
    scraped INTEGER DEFAULT 0,
    raw_json TEXT,
    error_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS posts (
    canonical_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    clean_title TEXT NOT NULL,
    year INTEGER,
    media_type TEXT,
    poster_url TEXT,
    backdrop_url TEXT,
    backdrop_urls TEXT,
    imdb_id TEXT,
    tmdb_id TEXT,
    imdb_rating TEXT,
    synopsis TEXT,
    genres TEXT,
    director TEXT,
    cast_names TEXT,
    duration TEXT,
    release_date TEXT,
    languages TEXT,
    industry TEXT,
    country TEXT,
    seasons TEXT,
    url TEXT,
    slug TEXT,
    is_18_plus INTEGER DEFAULT 0,
    is_animated INTEGER DEFAULT 0,
    source_site TEXT DEFAULT 'moviesflix',
    scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    raw_meta TEXT
);

CREATE TABLE IF NOT EXISTS releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_canonical_key TEXT NOT NULL,
    label TEXT,
    quality TEXT,
    resolution TEXT,
    size_bytes INTEGER,
    codec TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    audio_languages TEXT,
    bridge_url TEXT,
    origin_url TEXT,
    raw_meta TEXT,
    FOREIGN KEY (post_canonical_key) REFERENCES posts(canonical_key)
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL,
    source_name TEXT,
    service TEXT,
    resource_id TEXT,
    source_url TEXT,
    final_url TEXT,
    playback_type TEXT DEFAULT 'download',
    status TEXT DEFAULT 'unverified',
    is_temporary INTEGER DEFAULT 0,
    quality TEXT,
    last_checked INTEGER,
    FOREIGN KEY (release_id) REFERENCES releases(id)
);
"""

_SCHEMA_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_moviesflix_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_moviesflix_posts_type ON posts(media_type);
CREATE INDEX IF NOT EXISTS idx_moviesflix_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_moviesflix_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_moviesflix_releases_post ON releases(post_canonical_key);
"""


def _add_missing_columns(conn: sqlite3.Connection, table: str, wanted) -> None:
    have = {c[1] for c in conn.execute(f"PRAGMA table_info({table});").fetchall()}
    for col in wanted:
        if col in have:
            continue
        decl = "INTEGER" if col in INTEGER_COLUMNS else "TEXT"
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl};")


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA_TABLES)
    _add_missing_columns(conn, "posts", POST_COLUMNS + ("scraped_at",))
    _add_missing_columns(conn, "releases", RELEASE_COLUMNS)
    _add_missing_columns(conn, "sources", SOURCE_COLUMNS)
    conn.executescript(_SCHEMA_INDEXES)


def export_staging(db_path: Path | str = DEFAULT_DB_PATH, posts=()) -> dict:
    """Writes parsed records into this site's staging DB and nothing else."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    totals = {"posts_written": 0, "releases_written": 0, "sources_written": 0,
              "skipped": 0}
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        for post in posts or ():
            if not post or not post.get("clean_title") or not post.get("canonical_key"):
                totals["skipped"] += 1
                continue
            releases = post.get("releases") or []
            row = {
                "canonical_key": post["canonical_key"],
                "title": post["title"],
                "clean_title": post["clean_title"],
                "year": post.get("year"),
                "media_type": post.get("media_type")
                              if post.get("media_type") in LEGAL_MEDIA_TYPES
                              else "movie",
                "poster_url": post.get("poster_url"),
                "backdrop_url": post.get("backdrop_url"),
                "backdrop_urls": post.get("backdrop_urls"),
                "imdb_id": post.get("imdb_id"),
                "tmdb_id": post.get("tmdb_id"),
                "imdb_rating": post.get("imdb_rating"),
                "synopsis": post.get("synopsis"),
                "genres": post.get("genres"),
                "director": post.get("director"),
                "cast_names": post.get("cast_names"),
                "duration": post.get("duration"),
                "release_date": post.get("release_date"),
                "languages": post.get("languages"),
                "industry": post.get("industry"),
                "country": post.get("country"),
                "seasons": post.get("seasons"),
                "url": post.get("url"),
                "slug": post.get("slug"),
                "is_18_plus": int(post.get("is_18_plus") or 0),
                "is_animated": int(post.get("is_animated") or 0),
                "source_site": SITE,
                "raw_meta": json.dumps(post.get("raw_meta") or {}, ensure_ascii=False),
            }
            placeholders = ", ".join(f":{c}" for c in POST_COLUMNS)
            updates = ", ".join(
                f"{c} = COALESCE(excluded.{c}, posts.{c})"
                for c in POST_COLUMNS
                if c not in ("canonical_key", "title", "clean_title", "url", "slug",
                             "source_site", "raw_meta", "media_type", "year",
                             "is_18_plus", "is_animated"))
            conn.execute(
                f"""
                INSERT INTO posts ({", ".join(POST_COLUMNS)}) VALUES ({placeholders})
                ON CONFLICT(canonical_key) DO UPDATE SET
                    title = excluded.title,
                    clean_title = excluded.clean_title,
                    media_type = excluded.media_type,
                    url = excluded.url,
                    slug = excluded.slug,
                    source_site = excluded.source_site,
                    raw_meta = excluded.raw_meta,
                    year = COALESCE(excluded.year, posts.year),
                    is_18_plus = MAX(posts.is_18_plus, excluded.is_18_plus),
                    is_animated = MAX(posts.is_animated, excluded.is_animated),
                    {updates},
                    scraped_at = CURRENT_TIMESTAMP;
                """,
                row,
            )
            totals["posts_written"] += 1

            stale = [r["id"] for r in conn.execute(
                "SELECT id FROM releases WHERE post_canonical_key = ?;",
                (post["canonical_key"],)).fetchall()]
            if stale:
                conn.executemany("DELETE FROM sources WHERE release_id = ?;",
                                 [(i,) for i in stale])
                conn.executemany("DELETE FROM releases WHERE id = ?;",
                                 [(i,) for i in stale])

            for rel in releases:
                cur = conn.execute(
                    f"INSERT INTO releases ({', '.join(RELEASE_COLUMNS)})"
                    f" VALUES ({', '.join('?' * len(RELEASE_COLUMNS))});",
                    (post["canonical_key"], rel.get("label"), rel.get("quality"),
                     rel.get("resolution"), rel.get("size_bytes"), rel.get("codec"),
                     rel.get("season_number"), rel.get("episode_number"),
                     rel.get("audio_languages"), rel.get("bridge_url"),
                     rel.get("origin_url"),
                     json.dumps(rel.get("raw_meta") or {}, ensure_ascii=False)),
                )
                totals["releases_written"] += 1
                for src in rel.get("sources") or []:
                    conn.execute(
                        f"INSERT INTO sources ({', '.join(SOURCE_COLUMNS)})"
                        f" VALUES ({', '.join('?' * len(SOURCE_COLUMNS))});",
                        (cur.lastrowid, src.get("source_name"), src.get("service"),
                         src.get("resource_id"), src.get("source_url"),
                         src.get("final_url") or src.get("source_url"),
                         src.get("playback_type", PLAYBACK_DOWNLOAD),
                         src.get("status", DEFAULT_SOURCE_STATUS),
                         int(src.get("is_temporary") or 0),
                         src.get("quality") or rel.get("quality"),
                         src.get("last_checked")),
                    )
                    totals["sources_written"] += 1

            # Item-10 retry pass (2026-11-30): a links_pending page is NOT
            # done. Booking scraped=1 here is how 967 staging posts (780 of
            # them live in the catalog with zero releases) became invisible
            # to crawl_pending, whose PENDING_SELECT only takes scraped IN
            # (0, 2) or parked rows under the error budget. Book retryable
            # (2) while the pending budget lasts, so the next crawl
            # re-fetches the page; a page that gains links books 1 again.
            pending = bool((post.get("raw_meta") or {}).get("links_pending"))
            prior_json = conn.execute(
                "SELECT raw_json FROM sitemap_cache WHERE loc = ?;",
                (post["url"],)).fetchone()
            pending_retries = 0
            if prior_json and prior_json[0]:
                try:
                    pending_retries = int(
                        json.loads(prior_json[0]).get("pending_retries") or 0)
                except (json.JSONDecodeError, TypeError, ValueError):
                    pending_retries = 0
            pending_retries = pending_retries + 1 if pending else 0
            mark = 2 if (pending and pending_retries <= MAX_PENDING_RETRIES) else 1
            conn.execute(
                """
                INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json, error_count)
                VALUES (?, NULL, ?, ?, ?, 0)
                ON CONFLICT(loc) DO UPDATE SET
                    scraped = excluded.scraped, slug = excluded.slug,
                    raw_json = excluded.raw_json, error_count = 0;
                """,
                (post["url"], row["slug"], mark,
                 json.dumps({"slug": row["slug"],
                             "status": "links_pending" if pending else "ok",
                             "pending_retries": pending_retries},
                            ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()
    return totals


# ---------------------------------------------------------------------------
# Queue and crawl
# ---------------------------------------------------------------------------


def _failure(kind: str, http_status: int | None = None, final_url: str | None = None,
             detail: str = "", exception: str | None = None) -> dict:
    return {"kind": kind, "http_status": http_status, "final_url": final_url,
            "detail": detail, "exception": exception}


def _bump_error(db_path: Path, loc: str, failure: dict, park_now: bool = False) -> None:
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        row = conn.execute(
            "SELECT raw_json, error_count, slug FROM sitemap_cache WHERE loc = ?;",
            (loc,)).fetchone()
        attempts = (row[1] if row and row[1] is not None else 0) + 1
        try:
            payload = json.loads(row[0]) if row and row[0] else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload.setdefault("slug", (row[2] if row else None) or slug_from(loc))
        history = payload.get("failures")
        history = history if isinstance(history, list) else []
        attempt = {
            "at": int(time.time()),
            "attempt": attempts,
            "kind": failure.get("kind") or "error",
            "http_status": failure.get("http_status"),
            "final_url": failure.get("final_url"),
            "detail": (failure.get("detail") or "")[:400],
        }
        if failure.get("exception"):
            attempt["exception"] = failure["exception"]
        payload["failures"] = (history + [attempt])[-FAILURE_LEDGER_LIMIT:]
        terminal = attempts >= MAX_SCRAPE_ATTEMPTS or park_now
        payload["status"] = "dead" if terminal else "retrying"
        payload["attempts"] = attempts
        payload["last_error"] = attempt["detail"] or attempt["kind"]
        conn.execute(
            "UPDATE sitemap_cache SET error_count = ?, scraped = ?, raw_json = ? "
            "WHERE loc = ?;",
            (attempts, -1 if terminal else 2,
             json.dumps(payload, ensure_ascii=False), loc))
        conn.commit()
    finally:
        conn.close()


def crawl_pending(limit: int | None = None, db_path: Path | str = DEFAULT_DB_PATH,
                  workers: int = 1, delay: float = 0.4, batch_size: int = 20,
                  verbose: bool = True) -> dict:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        rows = conn.execute(
            PENDING_SELECT, (*QUEUED_SCRAPE_STATES, MAX_SCRAPE_ATTEMPTS)).fetchall()
    finally:
        conn.close()
    if limit:
        rows = rows[:limit]
    _RATE_LIMITED.clear()
    if verbose:
        print(f"[*] [{SITE}] {len(rows)} titles pending "
              f"(workers={workers}, delay={delay}s).", flush=True)

    totals = {"pages": 0, "posts": 0, "releases": 0, "sources": 0,
              "failed_rows": 0, "parked": 0, "failed": 0,
              "paused_rate_limit": False}
    if not rows:
        return totals

    def work(row):
        if STOP_REQUESTED or _RATE_LIMITED.is_set():
            return None
        time.sleep(delay)
        loc = row["loc"]
        status, final, page, headers = http_get(loc, timeout=PAGE_TIMEOUT, retries=0)
        if STOP_REQUESTED and status == 0:
            return None  # aborted by the stop signal; do not spend an attempt
        if status == RATE_LIMIT_STATUS:
            _RATE_LIMITED.set()
            return None, _failure("rate-limited", status, final,
                                  "http-429: site-wide rate limit, crawl paused")
        if 300 <= status < 400:
            location = headers.get("Location") or headers.get("location") or ""
            return None, _failure("redirect", status, location or final,
                                  f"http-{status} -> {location or final}")
        if status != 200:
            if status == 0:
                detail = transport_error() or "transport failure"
                return None, _failure("transport", 0, final, detail,
                                      exception=detail.split(":", 1)[0])
            return None, _failure(f"http-{status}", status, final, f"http-{status}")
        record = build_record(loc, page)
        if record is None:
            return None, _failure("no-jsonld", status, final,
                                  "page has no schema.org Movie/TVSeries block")
        return record, None

    batch: list[dict] = []
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        future_to_row = {pool.submit(work, r): r for r in rows}
        done = 0
        for fut in concurrent.futures.as_completed(future_to_row):
            queued = future_to_row[fut]
            done += 1
            try:
                outcome = fut.result()
            except Exception as exc:
                totals["failed"] += 1
                _bump_error(db_path, queued["loc"], _failure(
                    "exception", None, None, f"{type(exc).__name__}: {exc}",
                    exception=type(exc).__name__))
                continue
            if outcome is None:
                continue
            totals["pages"] += 1
            post, failure = outcome
            if post is None:
                totals["failed_rows"] += 1
                park_now = (failure or {}).get("kind") in ("http-404", "http-410")
                totals["parked"] += int(park_now)
                _bump_error(db_path, queued["loc"], failure or _failure("unknown"),
                            park_now=park_now)
                if _RATE_LIMITED.is_set():
                    totals["paused_rate_limit"] = True
                    break
                continue
            batch.append(post)
            if len(batch) >= batch_size:
                _flush(db_path, batch, totals)
                batch = []
            if verbose and (done == len(rows) or done % 25 == 0):
                print(f"    ... {done}/{len(rows)} pages, {totals['posts']} posts, "
                      f"{totals['sources']} sources, {time.time() - started:.0f}s",
                      flush=True)
            if STOP_REQUESTED:
                break
        _flush(db_path, batch, totals)

    if verbose:
        paused = " paused=rate-limited" if totals["paused_rate_limit"] else ""
        print(f"[✓] [{SITE}] pages={totals['pages']} posts={totals['posts']} "
              f"releases={totals['releases']} sources={totals['sources']} "
              f"failed_rows={totals['failed_rows']} parked={totals['parked']} "
              f"failed={totals['failed']} "
              f"in {time.time() - started:.0f}s{paused}", flush=True)
    return totals


def _flush(db_path: Path, batch: list[dict], totals: dict) -> None:
    if not batch:
        return
    result = export_staging(db_path, batch)
    totals["posts"] += result["posts_written"]
    totals["releases"] += result["releases_written"]
    totals["sources"] += result["sources_written"]
    batch.clear()


# ---------------------------------------------------------------------------
# Sample / stats
# ---------------------------------------------------------------------------


def sample_page(url: str) -> dict | None:
    status, final, page, _headers = http_get(url)
    if status != 200:
        print(f"[!] [{SITE}] {url} -> HTTP {status}")
        return None
    record = build_record(final, page)
    if record is None:
        print(f"[!] [{SITE}] {url} -> no JSON-LD")
        return None
    return record


def stats(db_path: Path | str = DEFAULT_DB_PATH) -> dict:
    db_path = Path(db_path)
    if not db_path.exists():
        return {"db": str(db_path), "exists": False}
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)

        def one(sql: str, *params):
            row = conn.execute(sql, params).fetchone()
            return row[0] if row else None

        return {
            "db": str(db_path),
            "exists": True,
            "sitemap_rows": one("SELECT COUNT(*) FROM sitemap_cache"),
            "scraped": one("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 1"),
            "retryable": one("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 2"),
            "dead": one("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = -1"),
            "pending": one("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 0"),
            "posts": one("SELECT COUNT(*) FROM posts"),
            "movies": one("SELECT COUNT(*) FROM posts WHERE media_type = 'movie'"),
            "series": one("SELECT COUNT(*) FROM posts WHERE media_type = 'series'"),
            "releases": one("SELECT COUNT(*) FROM releases"),
            "sources": one("SELECT COUNT(*) FROM sources"),
            "temporary_sources": one(
                "SELECT COUNT(*) FROM sources WHERE is_temporary = 1"),
            "active_sources": one("SELECT COUNT(*) FROM sources WHERE status = 'active'"),
            "links_pending": one(
                "SELECT COUNT(*) FROM posts WHERE json_extract(raw_meta, "
                "'$.links_pending') = 1"),
            "18_plus": one("SELECT COUNT(*) FROM posts WHERE is_18_plus = 1"),
            "animated": one("SELECT COUNT(*) FROM posts WHERE is_animated = 1"),
        }
    finally:
        conn.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"MoviesFlix staging importer ({BASE_URL} -> {DEFAULT_DB_PATH})")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="queue /movie/ URLs from listing pages")
    sync.add_argument("--db", default=str(DEFAULT_DB_PATH))
    sync.add_argument("--pages", type=int, default=10,
                      help="listing pages to walk, starting at page 1")
    sync.add_argument("--delay", type=float, default=0.5)

    crawl = sub.add_parser("crawl", help="fetch pending pages and write staging rows")
    crawl.add_argument("--db", default=str(DEFAULT_DB_PATH))
    crawl.add_argument("--limit", type=int)
    crawl.add_argument("--workers", type=int, default=1)
    crawl.add_argument("--delay", type=float, default=0.4)

    sample = sub.add_parser("sample", help="parse one URL without writing")
    sample.add_argument("url")

    stats_cmd = sub.add_parser("stats", help="count staging rows")
    stats_cmd.add_argument("--db", default=str(DEFAULT_DB_PATH))

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _install_signal_handlers()
    if args.command == "sync":
        count = sync_listings(pages=args.pages, db_path=args.db, delay=args.delay)
        print(f"[✓] [{SITE}] queued {count} movie URLs -> {args.db}")
        return 0
    if args.command == "crawl":
        crawl_pending(limit=args.limit, db_path=args.db, workers=args.workers,
                      delay=args.delay)
        return 0
    if args.command == "sample":
        record = sample_page(args.url)
        if record is None:
            return 1
        print(json.dumps({
            k: v for k, v in record.items() if k != "releases"
        }, indent=2, ensure_ascii=False))
        print(f"releases={len(record['releases'])} "
              f"sources={sum(len(r['sources']) for r in record['releases'])}")
        for rel in record["releases"][:6]:
            print("  ", rel["label"], rel["quality"], rel["size_bytes"],
                  rel["sources"][0]["source_url"][:80])
        return 0
    if args.command == "stats":
        print(json.dumps(stats(args.db), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
