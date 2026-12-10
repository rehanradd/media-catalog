#!/usr/bin/env python3
"""import_topmovies.py — staging importer for TopMovies
(https://moviesleech.help). No importer existed before this file.

Measured live from Frankfurt on 2026-12-09:

* `moviesleech.top` is DNS-dead; `moviesleech.help` serves the catalogue.
  Sitemap index `/sitemap_index.xml` -> 19 sub-sitemaps; post-sitemaps hold
  the download posts (3,315 total). NOTE (2026-12-10): the importer's
  original `/sitemap` index URL is the site homepage (200, 0 `<loc>`s) —
  `sync` queued 0 posts until the index was corrected to
  `/sitemap_index.xml` (the registry value, verified live).
* A post (Vakeel Saab 2021) carries `leechpro.blog/archives/<id>` bridges,
  one per quality, with sizes in the title (`720p [800MB] || 1080p [2.7GB]`)
  and a WEB-DL print label. The leechpro hub is the same five-button shape
  as MoviesMod's modpro hub (thenaukriadda x2-3, gdrivepro x1, urlflix x1),
  so this importer reuses that bridge family: thenaukriadda stored
  unverified (multi-hop chain dead-ends at a blog post headlessly, verified
  9 Dec), urlflix followed GET /gets/ -> 302 /views/ -> all file links,
  gdrivepro dead (domain-for-sale).
* Titles carry per-quality sizes, ESubs/MSubs flags and multi-audio labels.
  Stdlib only."""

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

SITE = "topmovies"
BASE_URL = "https://moviesleech.help"
SITEMAP_INDEX_URL = "https://moviesleech.help/sitemap_index.xml"
DEFAULT_DB_PATH = Path("/home/ubuntu/radd-stream-data/topmovies.db")
SERVICE_LEECHPRO = "leechpro"
SERVICE_THENAUKRIADDA = "thenaukriadda"
SERVICE_URLFLIX = "urlflix"
SERVICE_GDRIVEPRO = "gdrivepro"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

SITEMAP_TIMEOUT = 60
PAGE_TIMEOUT = 60
QUEUED_SCRAPE_STATES = (0, 2)
MAX_SCRAPE_ATTEMPTS = 3
FAILURE_LEDGER_LIMIT = 8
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
SIZE_RE = re.compile(r"(?P<size>\d+(?:\.\d+)?)\s*(?P<unit>TB|GB|MB|KB)", re.I)
QUALITY_RE = re.compile(r"(?P<q>2160p|1080p|720p|480p|360p|240p|4k)", re.I)
YEAR_PAREN_RE = re.compile(
    r"^(?P<name>.+?)\s*\((?:[^()]*?)(?P<year>(?:19|20)\d{2})[^()]*\)\s*(?P<rest>.*)$",
    re.S)
SEASON_EP_RE = re.compile(
    r"\bS(?P<s>\d{1,2})(?:E(?P<e>\d{1,2})(?:T(?P<t>\d{1,2}))?)?\b", re.I)
SEASON_WORD_RE = re.compile(
    r"\bSeason\s*(?P<s>\d{1,2})(?:\s*\(?\s*Episode\s*(?P<e>\d{1,2})\)?)?", re.I)
FORMAT_TOKEN_RE = re.compile(
    r"\s*\b(?:HQ|HDTS|HDTC|HDRip|HDCam|BluRay|WEB[- ]?DL|WEBRip|DVDRip|DVDScr"
    r"|PreDVD|CAMRip|CAM|1080p|720p|480p|360p|240p|2160p|4K)\b",
    re.I)
LANGUAGE_NAMES = ("Hindi", "English", "Tamil", "Telugu", "Malayalam", "Kannada",
                  "Punjabi", "Bengali", "Marathi", "Gujarati", "Korean",
                  "Japanese", "Urdu")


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


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(
    _NoRedirectHandler(),
    urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
)
_TRANSPORT_ERROR = threading.local()


def transport_error() -> str:
    return getattr(_TRANSPORT_ERROR, "last", "")


def _request(url: str, referer: str | None = None) -> urllib.request.Request:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    return urllib.request.Request(url, headers=headers)


def http_get(url: str, timeout: int = PAGE_TIMEOUT, retries: int = 2,
             follow_redirects: bool = True, referer: str | None = None):
    last_error = ""
    _TRANSPORT_ERROR.last = ""
    opener = (urllib.request.urlopen if follow_redirects else _NO_REDIRECT_OPENER.open)
    for attempt in range(retries + 1):
        if STOP_REQUESTED:
            return 0, url, "", {}
        try:
            kwargs = {"timeout": timeout}
            if follow_redirects:
                kwargs["context"] = _SSL_CONTEXT
            with opener(_request(url, referer), **kwargs) as resp:
                body = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return (resp.status, resp.geturl(),
                        body.decode(charset, "replace"), dict(resp.headers))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
            charset = (exc.headers.get_content_charset() if exc.headers else None) or "utf-8"
            return exc.code, url, body.decode(charset, "replace"), dict(exc.headers or {})
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    _TRANSPORT_ERROR.last = last_error
    print(f"[!] [{SITE}] {url} -> transport failure ({last_error})", flush=True)
    return 0, url, "", {}


# ---------------------------------------------------------------------------
# Shared parsing helpers
# ---------------------------------------------------------------------------


def _text(fragment: str) -> str:
    """Tags to spaces, block closers to newlines, entities decoded."""
    text = re.sub(r"<br\s*/?>|</p>|</h[1-6]>|</div>|</li>", "\n", fragment or "",
                  flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return "\n".join(line.strip() for line in text.splitlines())


def _plain(fragment: str) -> str:
    return re.sub(r"\s+", " ", _text(fragment)).strip()


def split_title(raw: str | None) -> tuple[str, int | None, str]:
    """`Toxic (2026) V2 HQ HDTS ...` -> ("Toxic", 2026, "V2 HQ HDTS ...")."""
    text = re.sub(r"\s+", " ", html_mod.unescape(raw or "")).strip()
    match = YEAR_PAREN_RE.match(text)
    if match:
        name = match.group("name").strip()
        year = int(match.group("year"))
        rest = match.group("rest").strip()
    else:
        cut = FORMAT_TOKEN_RE.search(text)
        name = text[:cut.start()] if cut else text
        rest = text[cut.start():].strip() if cut else ""
        year = None
    name = re.sub(
        r"\s+(?:full\s+)?(?:movie|series|web\s+series|tv\s+show"
        r"|reality\s+show|show)\s*$", "", name, flags=re.I)
    return name.strip(" -|:,"), year, rest


def season_episode_of(text: str | None) -> tuple[int | None, int | None, int | None]:
    if not text:
        return None, None, None
    match = SEASON_EP_RE.search(text)
    if match:
        season = int(match.group("s"))
        episode = int(match.group("e")) if match.group("e") else None
        end = int(match.group("t")) if match.group("t") else None
        return season, episode, end
    match = SEASON_WORD_RE.search(text)
    if match:
        season = int(match.group("s"))
        episode = int(match.group("e")) if match.group("e") else None
        return season, episode, None
    return None, None, None


def quality_of(text: str | None) -> str | None:
    match = QUALITY_RE.search(text or "")
    if not match:
        return None
    value = match.group("q").lower()
    return "2160p" if value == "4k" else value


def size_bytes(text: str | None) -> int | None:
    match = SIZE_RE.search(text or "")
    if not match:
        return None
    unit = match.group("unit").upper()
    factor = {"KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}[unit]
    return int(float(match.group("size")) * factor)


def languages_for(*texts) -> list[str]:
    found: list[str] = []
    for text in texts:
        for name in LANGUAGE_NAMES:
            if re.search(r"\b" + name + r"\b", text or "", re.I):
                if name not in found:
                    found.append(name)
    return found


def split_names(value: str | None) -> list[str]:
    return [p.strip() for p in re.split(r",|\s+and\s+", value or "") if p.strip()]


DETAIL_RE = re.compile(
    # Post-sitemaps hold only post URLs, so any single-segment slug is a
    # post: the `download-` prefix is not universal. Measured 2026-12-10
    # (full sitemap census, 3,316 locs): the old pattern dropped 9 real
    # posts with typo prefixes (ownload- x8, mdownload- x1). `__trashed-`
    # stays dropped (negative lookahead); the homepage has no slug segment
    # so it never matches; multi-segment paths still do not match.
    r"^https://moviesleech\.help/(?P<slug>(?!__trashed-)[^/]+)/$", re.I)
LEECHPRO_RE = re.compile(
    r"https://leechpro\.blog/archives/(?P<id>\d+)", re.I)
THENAUKRIADDA_RE = re.compile(
    r"https://(?:en\.)?thenaukriadda\.(?:com|in)/\?sid=(?P<sid>[A-Za-z0-9+/=]+)",
    re.I)
URLFLIX_RE = re.compile(
    r"https://urlflix\.xyz/(?:gets|go)/(?P<id>[A-Za-z0-9]+)", re.I)
URLFLIX_VIEW_RE = re.compile(
    r"https://urlflix\.xyz/views/(?P<code>[A-Za-z0-9]+)", re.I)
GDRIVEPRO_RE = re.compile(
    r"https://gdrivepro\.xyz/(?:d|download)/(?P<id>[A-Za-z0-9]+)", re.I)
ANCHOR_RE = re.compile(
    r"""<a[^>]+href=['"](?P<href>[^'"]+)['"][^>]*>(?P<text>.*?)</a>""",
    re.S | re.I)
IMDB_RE = re.compile(r"imdb\.com/title/(tt\d+)", re.I)
TITLE_SIZE_RE = re.compile(
    r"(?P<q>480p|720p|1080p|2160p|4k)\s*\[(?P<size>[\d.]+)\s*(?P<unit>MB|GB|TB)\]",
    re.I)
PRINT_RE = re.compile(
    r"\b(WEB-DL|WEBRip|BluRay|HDRip|HDCAM|HDTS|CAM|DVDRip)\b", re.I)

THENAUKRIADDA_NOTE = (
    "thenaukriadda is a multi-hop shortener: GET ?sid= -> 'Please wait...' "
    "auto-POST form; POST -> blog homepage with _lp_http2/_lp_token/_lp_chain "
    "(base64 JSON list with the next blog-post URL); POSTing those lands on a "
    "WordPress blog post with no protector form and no drive links in static "
    "HTML (verified 9 Dec 2026). Needs browser/JS; stored unverified.")
GDRIVEPRO_NOTE = "gdrivepro.xyz is dead (domain-for-sale parking page, 9 Dec 2026)."


def slug_from(loc: str) -> str:
    match = DETAIL_RE.match((loc or "").strip())
    return match.group("slug") if match else ""


def title_sizes(raw_title: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for match in TITLE_SIZE_RE.finditer(raw_title or ""):
        quality = match.group("q").lower()
        quality = "2160p" if quality == "4k" else quality
        unit = match.group("unit").upper()
        factor = {"MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}[unit]
        out[quality] = int(float(match.group("size")) * factor)
    return out


def leechpro_links(post_html: str) -> list[dict]:
    """Every leechpro bridge, with the quality/size from the text right
    before the anchor (last label in a 500-char window wins)."""
    found: list[dict] = []
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(post_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        bridge = LEECHPRO_RE.match(href)
        if not bridge or href in seen:
            continue
        seen.add(href)
        window = _plain(post_html[max(0, match.start() - 500):match.start()])
        label_matches = list(TITLE_SIZE_RE.finditer(window))
        quality = None
        size = None
        if label_matches:
            last = label_matches[-1]
            quality = last.group("q").lower()
            unit = last.group("unit").upper()
            factor = {"MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}[unit]
            size = int(float(last.group("size")) * factor)
        else:
            quality = quality_of(window)
        found.append({
            "url": href,
            "archive_id": bridge.group("id"),
            "quality": quality,
            "size_bytes": size,
        })
    return found


def leechpro_servers(hub_html: str) -> dict[str, list[dict]]:
    """The five-button hub: thenaukriadda / urlflix / gdrivepro, by family."""
    out = {"thenaukriadda": [], "urlflix": [], "gdrivepro": []}
    seen: set[tuple[str, str]] = set()
    for match in ANCHOR_RE.finditer(hub_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        tag = match.group(0)
        title_match = re.search(r"""title=["']([^"']+)["']""", tag, re.I)
        title_attr = html_mod.unescape(title_match.group(1)) if title_match else ""
        if (href, title_attr) in seen:
            continue
        sid = THENAUKRIADDA_RE.match(href)
        if sid:
            seen.add((href, title_attr))
            out["thenaukriadda"].append({"url": href, "sid": sid.group("sid"),
                                         "label": title_attr or "thenaukriadda"})
            continue
        uf = URLFLIX_RE.match(href)
        if uf:
            seen.add((href, title_attr))
            out["urlflix"].append({"url": href, "id": uf.group("id"),
                                   "label": title_attr or "urlflix"})
            continue
        gd = GDRIVEPRO_RE.match(href)
        if gd:
            seen.add((href, title_attr))
            out["gdrivepro"].append({"url": href, "id": gd.group("id"),
                                     "label": title_attr or "gdrivepro"})
    return out


def urlflix_files(view_html: str) -> list[str]:
    """Every file link on a urlflix /views/ page (not urlflix's own nav)."""
    found: list[str] = []
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(view_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        if not href.startswith("http") or "urlflix.xyz" in href:
            continue
        if any(bad in href for bad in ("/login.php", "/signup.php")):
            continue
        if href in seen:
            continue
        seen.add(href)
        found.append(href)
    return found


def follow_urlflix(url: str) -> tuple[list[str], str]:
    """GET /gets/<id> -> 302 /views/<code> -> file links. Returns (files, note)."""
    status, final, _body, headers = http_get(url, timeout=PAGE_TIMEOUT, retries=1,
                                             follow_redirects=False)
    if status in (404, 410):
        return [], "urlflix 404"
    if 300 <= status < 400:
        location = headers.get("Location") or headers.get("location") or ""
        view = URLFLIX_VIEW_RE.match(urllib.parse.urljoin(url, location))
        if not view:
            return [], f"urlflix redirect to {location or final}"
        status, _final, body, _h = http_get(
            urllib.parse.urljoin(url, location), timeout=PAGE_TIMEOUT, retries=1)
        if status != 200:
            return [], f"urlflix views page HTTP {status}"
        return urlflix_files(body), ""
    if status != 200:
        return [], f"urlflix HTTP {status}"
    return urlflix_files(_body), ""


def build_record(loc: str, post_html: str, bridges: list[dict]) -> dict | None:
    slug = slug_from(loc)
    title_match = re.search(r"<title>(.*?)</title>", post_html or "", re.S | re.I)
    raw_title = _plain(title_match.group(1)) if title_match else slug
    raw_title = re.sub(r"\s*-\s*TopMovies.*$", "", raw_title, flags=re.I).strip()
    name_title = re.sub(r"^Download\s+", "", raw_title, flags=re.I)
    name_title = re.sub(r"\{[^}]*\}", "", name_title)
    title, year, rest = split_title(name_title)
    if not slug or not title:
        return None
    sizes = title_sizes(raw_title)
    languages = languages_for(raw_title)
    imdb_match = IMDB_RE.search(post_html)
    print_match = PRINT_RE.search(raw_title)
    media_type = "series" if re.search(r"\b(series|season)\b", raw_title, re.I) else "movie"
    releases: list[dict] = []
    for bridge in bridges:
        quality = bridge["quality"] or quality_of(raw_title) or "720p"
        size = bridge["size_bytes"] or sizes.get(quality)
        sources: list[dict] = [{
            "source_name": SITE,
            "service": SERVICE_LEECHPRO,
            "resource_id": bridge["archive_id"],
            "source_url": bridge["url"],
            "final_url": None,
            "playback_type": PLAYBACK_DOWNLOAD,
            "status": DEFAULT_SOURCE_STATUS,
            "is_temporary": 0,
            "quality": quality,
            "last_checked": None,
            "label": "leechpro",
        }]
        servers = bridge.get("servers", {})
        for entry in servers.get("thenaukriadda", []):
            sources.append({
                "source_name": SITE,
                "service": SERVICE_THENAUKRIADDA,
                "resource_id": entry["sid"],
                "source_url": entry["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": entry["label"],
            })
        for entry in servers.get("urlflix", []):
            for file_url in entry.get("files", []):
                sources.append({
                    "source_name": SITE,
                    "service": SERVICE_URLFLIX,
                    "resource_id": entry["id"],
                    "source_url": file_url,
                    "final_url": None,
                    "playback_type": PLAYBACK_DOWNLOAD,
                    "status": DEFAULT_SOURCE_STATUS,
                    "is_temporary": 0,
                    "quality": quality,
                    "last_checked": None,
                    "label": entry["label"],
                })
        for entry in servers.get("gdrivepro", []):
            sources.append({
                "source_name": SITE,
                "service": SERVICE_GDRIVEPRO,
                "resource_id": entry["id"],
                "source_url": entry["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": "dead",
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": entry["label"],
            })
        releases.append({
            "label": f"{title} [{quality}]",
            "quality": quality,
            "resolution": quality,
            "size_bytes": size,
            "codec": print_match.group(1).upper() if print_match else None,
            "season_number": None,
            "episode_number": None,
            "audio_languages": json.dumps(languages, ensure_ascii=False)
            if languages else None,
            "bridge_url": bridge["url"],
            "origin_url": loc,
            "raw_meta": {
                "archive_id": bridge["archive_id"],
                "thenaukriadda_links": len(servers.get("thenaukriadda", [])),
                "urlflix_files": sum(len(e.get("files", []))
                                     for e in servers.get("urlflix", [])),
                "thenaukriadda_note": THENAUKRIADDA_NOTE,
                "gdrivepro_note": GDRIVEPRO_NOTE,
            },
            "sources": sources,
        })
    return {
        "canonical_key": slug,
        "title": title,
        "clean_title": title,
        "year": year,
        "media_type": media_type,
        "poster_url": None,
        "backdrop_url": None,
        "backdrop_urls": None,
        "imdb_id": imdb_match.group(1) if imdb_match else None,
        "tmdb_id": None,
        "imdb_rating": None,
        "synopsis": None,
        "genres": None,
        "director": None,
        "cast_names": None,
        "duration": None,
        "release_date": None,
        "languages": json.dumps(languages, ensure_ascii=False) if languages else None,
        "industry": None,
        "country": None,
        "seasons": None,
        "url": loc,
        "slug": slug,
        "is_18_plus": 1 if ADULT_RE.search(raw_title) else 0,
        "is_animated": 0,
        "releases": releases,
        "raw_meta": {
            "site": SITE,
            "sitemap_loc": loc,
            "raw_title": raw_title,
            "title_suffix": rest or None,
            "title_sizes": sizes,
            "link_source": ("post -> leechpro bridge per quality -> hub: "
                            "thenaukriadda (unresolved, see note) + urlflix "
                            "(followed to file links) + gdrivepro (dead)"),
        },
    }


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------

def _sitemap_locs(xml: str) -> list[str]:
    return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml or "")


def sync_catalog(limit: int | None = None, db_path: Path | str = DEFAULT_DB_PATH,
                 verbose: bool = True) -> int:
    status, _final, index_xml, _headers = http_get(SITEMAP_INDEX_URL,
                                                   timeout=SITEMAP_TIMEOUT)
    if status != 200:
        print(f"[!] [{SITE}] sitemap index -> HTTP {status}", flush=True)
        return 0
    subs = [u for u in _sitemap_locs(index_xml) if "sitemap" in u]
    rows: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for sub in subs:
        if "post-sitemap" not in sub:
            continue
        status, _final, body, _headers = http_get(sub, timeout=SITEMAP_TIMEOUT)
        if status != 200:
            print(f"[!] [{SITE}] {sub} -> HTTP {status}", flush=True)
            continue
        for loc in _sitemap_locs(body):
            if not DETAIL_RE.match(loc) or loc in seen:
                continue
            seen.add(loc)
            rows.append((loc, None))
        if verbose:
            print(f"[*] [{SITE}] {sub}: {len(rows)} post URLs", flush=True)
        if limit and len(rows) >= limit:
            rows = rows[:limit]
            break

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        conn.executemany(
            """
            INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json, error_count)
            VALUES (?, ?, ?, 0, '{}', 0)
            ON CONFLICT(loc) DO UPDATE SET
                lastmod = excluded.lastmod, slug = excluded.slug;
            """,
            [(loc, mod, slug_from(loc)) for loc, mod in rows],
        )
        conn.commit()
    finally:
        conn.close()
    return len(rows)


# ---------------------------------------------------------------------------
# Fetch one post
# ---------------------------------------------------------------------------

def fetch_record(loc: str, slug: str):
    """(record, None) on success, (None, failure) otherwise."""
    status, final, body, headers = http_get(loc, timeout=PAGE_TIMEOUT, retries=1,
                                            follow_redirects=False)
    if status == RATE_LIMIT_STATUS:
        return rate_limited_failure(status, final)
    if status in (404, 410):
        return None, _failure(f"http-{status}", status, final, f"http-{status}")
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
    bridges = leechpro_links(body)
    if not bridges:
        return None, _failure("no-links", status, final,
                              "post carries no leechpro bridge link")
    for bridge in bridges:
        status, _f, hub_html, _h = http_get(bridge["url"], timeout=PAGE_TIMEOUT,
                                            retries=1)
        if status != 200:
            bridge["servers"] = {"thenaukriadda": [], "urlflix": [],
                                 "gdrivepro": []}
            continue
        servers = leechpro_servers(hub_html)
        for entry in servers["urlflix"]:
            files, note = follow_urlflix(entry["url"])
            entry["files"] = files
            entry["urlflix_note"] = note
        bridge["servers"] = servers
    record = build_record(loc, body, bridges)
    if record is None:
        return None, _failure("no-content", status, final,
                              "post has no usable title")
    if not record["releases"]:
        return None, _failure("no-links", status, final,
                              "leechpro bridges carry no quality")
    return record, None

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
    source_site TEXT DEFAULT 'topmovies',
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
CREATE INDEX IF NOT EXISTS idx_topmovies_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_topmovies_posts_type ON posts(media_type);
CREATE INDEX IF NOT EXISTS idx_topmovies_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_topmovies_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_topmovies_releases_post ON releases(post_canonical_key);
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
                              if post.get("media_type") in ("movie", "series")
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

            conn.execute(
                """
                INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json, error_count)
                VALUES (?, NULL, ?, 1, ?, 0)
                ON CONFLICT(loc) DO UPDATE SET
                    scraped = 1, slug = excluded.slug,
                    raw_json = excluded.raw_json, error_count = 0;
                """,
                (post["url"], row["slug"],
                 json.dumps({"slug": row["slug"], "status": "ok",
                             "releases": len(releases)}, ensure_ascii=False)),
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
        return fetch_record(row["loc"], row["slug"] or slug_from(row["loc"]))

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
                park_now = (failure or {}).get("kind") in (
                    "http-404", "http-410", "rest-empty", "no-content")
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


def rate_limited_failure(status: int, final: str):
    _RATE_LIMITED.set()
    return None, _failure("rate-limited", status, final,
                          "http-429: site-wide rate limit, crawl paused")


# ---------------------------------------------------------------------------
# Sample / stats
# ---------------------------------------------------------------------------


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
            "unverified_sources": one(
                "SELECT COUNT(*) FROM sources WHERE status = 'unverified'"),
            "active_sources": one("SELECT COUNT(*) FROM sources WHERE status = 'active'"),
            "18_plus": one("SELECT COUNT(*) FROM posts WHERE is_18_plus = 1"),
            "animated": one("SELECT COUNT(*) FROM posts WHERE is_animated = 1"),
        }
    finally:
        conn.close()



def sample_page(url: str) -> dict | None:
    record, failure = fetch_record(url, slug_from(url))
    if record is None:
        print(f"[!] [{SITE}] {url} -> {(failure or {}).get('kind')}: "
              f"{(failure or {}).get('detail')}")
        return None
    return record



def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"topmovies staging importer ({BASE_URL} -> {DEFAULT_DB_PATH})")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="queue post URLs")
    sync.add_argument("--db", default=str(DEFAULT_DB_PATH))
    sync.add_argument("--limit", type=int)

    crawl = sub.add_parser("crawl", help="fetch pending posts and write staging rows")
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
        count = sync_catalog(limit=args.limit, db_path=args.db)
        print(f"[✓] [{SITE}] queued {count} post URLs -> {args.db}")
        return 0
    if args.command == "crawl":
        crawl_pending(limit=args.limit, db_path=args.db, workers=args.workers,
                      delay=args.delay)
        return 0
    if args.command == "sample":
        record = sample_page(args.url)
        if record is None:
            return 1
        print(json.dumps({k: v for k, v in record.items() if k != "releases"},
                         indent=2, ensure_ascii=False))
        print(f"releases={len(record['releases'])} "
              f"sources={sum(len(r['sources']) for r in record['releases'])}")
        for rel in record["releases"]:
            print("  ", rel["label"], rel["quality"], rel["size_bytes"],
                  rel["season_number"], rel["episode_number"])
        return 0
    if args.command == "stats":
        print(json.dumps(stats(args.db), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
