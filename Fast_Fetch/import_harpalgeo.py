#!/usr/bin/env python3
"""
import_harpalgeo.py — Dedicated staging importer and scraper for HarPal Geo
(https://www.harpalgeo.tv), Geo Entertainment's official drama site.

MEASURED LIVE FROM THE ORACLE VM, 2026-11-09 (Session 118):
  * Homepage 200 (321 KB): program links /program/<Title>, 11 programs on
    the homepage (the extractor's count); NO .m3u8 on the homepage itself.
  * Program page /program/Bano 200 (306 KB): 12 episode links
    /program/Bano/<id>, titles carry "Episode N" + air date
    ("Bano Episode 26 | ... - 8th Nov 2026").
  * Episode page /program/Bano/26866 200 (302 KB): videojs player, <video>
    present, exactly ONE .m3u8 in the HTML, on Geo's official CDN:
    <5centscdn host>/mp4/raw/..._combined.smil/playlist.m3u8.
  * That playlist fetches 200 (830 B): valid HLS master, 720p / 480p / 240p
    variants (h264 + aac); ffprobe confirms format_name=hls. NO crack needed.
  * /sitemap.xml 307s away — there is no sitemap; the catalog surface is the
    homepage program list + each program page's episode list. The homepage
    lists only the 11 current programs; the fuller catalog is the /programs
    index (30 pages, ~24-25 per page, ~18 new per page, 509 programs —
    measured 2026-11-10, Session 118 sweeps). Pages are /programs,
    /programs/2, ... — ?page=N returns page 1 again.
  * Teaser pages exist alongside full episodes ("Episode 26 Teaser - 7th
    November 2026") — the importer skips any episode link whose label says
    "teaser"; a teaser is not a playable episode.

GOOGLE SITEMAPS (robots re-check 2026-12-09, report §2 F6): the site
also publishes two Google news sitemaps under /assets/uploads/ —
google_videos.xml (500 program-episode entries, fresh to 8 Dec 2026,
with titles/keywords) and google_blog.xml (465 detail pages). Verified
live 2026-12-09: 500 + 465 <loc> each. TRAP: /sitemap.xml is a broken
303 self-redirect loop, and the root paths /google_videos.xml and
/google_blog.xml 307-loop the same way — only the /assets/uploads/
paths answer 200, so --sync-google-sitemaps fetches those and never
/sitemap.xml. The videos sitemap enumerates programs (each episode loc
resolves to its /program/<Title> page); the blog sitemap's /detail/<id>
pages are news pages, not programs, so they are inventoried under
site='harpalgeo-blog' and never enter the program queue. The player URL
is still unreached (prior assignment stands) — nothing here builds it.

Shape: one post per PROGRAM (content_type series, language Urdu, country
Pakistan), one release per full episode (E##, quality 720p — the master
playlist's top variant), one source per release: the direct .m3u8 as
final_url (playback_type "direct", service "5centscdn"), source_url the
episode page. Nothing here probes a playlist at import time beyond the
episode-page fetch; the live-play proof is the Session 118 probe above.

FIELD POPULATION + ATTRIBUTION (2026-11-23, scraper-improvement item 7):
the program page carries far more than title/poster — a full synopsis
(<div class="synopsis_detail">), a cast panel, Director/Producer/Writer/
Production House lines — but the importer saved none of it (synopsis
2.2%, cast 1.2% in the audit). extract_program_metadata now parses all
of them, plus release_date from the earliest episode air date. Two
fields the source genuinely does NOT carry: backdrop (og:image is the
poster; episode stills are not program backdrops) and duration (no
runtime anywhere on the page) — both stay NULL. Genres stay ["Drama"]:
the page names no other genre.

EPISODE ATTRIBUTION (same change): the program page also renders a
"LATEST EPISODES" widget with OTHER programs' episodes (measured live
2026-11-23: /program/Bano lists Nashtar and Uswah episodes), and the
old extractor took every /program/<slug>/<id> link on the page — that
is how 1,546/3,437 releases ended up pointing at the wrong program.
extract_episode_links now takes the program slug and keeps only that
program's own episodes.

100% Python Standard Library. Zero external pip packages.

Usage:
    python Fast_Fetch/import_harpalgeo.py --sync-programs           # List programs (homepage + /programs index) into sitemap_cache
    python Fast_Fetch/import_harpalgeo.py --sync-google-sitemaps    # Enumerate programs from the Google sitemaps into sitemap_cache
    python Fast_Fetch/import_harpalgeo.py --limit 5                 # Scrape 5 pending programs
    python Fast_Fetch/import_harpalgeo.py --workers 3 --delay 0.5   # Full background run
    python Fast_Fetch/import_harpalgeo.py --status                  # Show current database counts
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html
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

# Add Fast_Fetch to sys.path
BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch
from config import staging_db_path
from domain_resolver import get_active_base_url, resolve_if_dead

DEFAULT_BASE_URL = "https://www.harpalgeo.tv"
SITE_NAME = "harpalgeo"
DEFAULT_DB_PATH = staging_db_path("harpalgeo")
STATUS_FILE = BASE_DIR / "harpalgeo_status.json"

# /programs index pagination cap (the site advertises 12 pages; the sync
# loop also stops at the first page that adds no new program).
PROGRAMS_INDEX_MAX_PAGES = 50

# Google sitemaps (robots re-check 2026-12-09, §2 F6). The root paths
# /google_videos.xml and /google_blog.xml 307-loop like /sitemap.xml —
# only the /assets/uploads/ paths answer 200. Never fetch /sitemap.xml.
GOOGLE_VIDEOS_SITEMAP_PATH = "/assets/uploads/google_videos.xml"
GOOGLE_BLOG_SITEMAP_PATH = "/assets/uploads/google_blog.xml"
BLOG_SITE_NAME = "harpalgeo-blog"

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


class HarPalGeoClient:
    """HTTP client with rate limiting and retry handling for HarPal Geo."""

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
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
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


# Matches /program/<Title> (program index) and /program/<Title>/<id> (episode).
PROGRAM_RE = re.compile(r'href=["\']([^"\']*/program/([A-Za-z0-9\-]+)/?)["\']', re.I)
EPISODE_RE = re.compile(r'href=["\']([^"\']*/program/([A-Za-z0-9\-]+)/(\d+)/?)["\']', re.I)
M3U8_RE = re.compile(r'https?://[^\s"\'<>]+\.m3u8(?:[^\s"\'<>]*)', re.I)
EP_NUM_RE = re.compile(r"\bEpisode\s*(\d+)\b", re.I)
AIR_DATE_RE = re.compile(
    r"\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2})\b",
    re.I,
)


def extract_program_links(homepage_html: str) -> list[str]:
    """All /program/<Title> links on the homepage (episode links excluded)."""
    seen: dict[str, None] = {}
    for m in PROGRAM_RE.finditer(homepage_html):
        url = m.group(1)
        # An episode link has a numeric tail; a program link does not.
        if re.search(r"/program/[A-Za-z0-9\-]+/\d+/?$", url):
            continue
        seen[urllib.parse.urljoin(DEFAULT_BASE_URL, url)] = None
    return list(seen)


def extract_episode_links(program_html: str, program_slug: str | None = None) -> list[dict]:
    """Episode links on a program page: url + label; teasers dropped.

    The label is the anchor's own text/title where present; a link whose
    label says "teaser" is a promo, not a playable episode.

    Attribution (2026-11-23): the page also renders a LATEST EPISODES
    widget with OTHER programs' episodes, so when program_slug is given
    only links whose /program/<slug>/ segment matches it are kept — the
    old unfiltered scan attached 1,546/3,437 releases to the wrong
    program. Callers that do not know the slug (legacy) get the old
    unfiltered behaviour.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']*/program/[A-Za-z0-9\-]+/\d+/?)["\'][^>]*>(.*?)</a>',
                         program_html, re.I | re.S):
        url, inner = m.group(1), m.group(2)
        label = html.unescape(re.sub(r"<[^>]+>", "", inner).strip())
        # The "Teaser" marker usually sits on an <img> title attribute
        # INSIDE the anchor, not on the <a> itself — scan the whole anchor.
        title_attrs = " ".join(
            html.unescape(t) for t in re.findall(r'title=["\']([^"\']+)["\']', m.group(0), re.I)
        )
        full_label = f"{label} {title_attrs}".strip()
        if "teaser" in full_label.lower():
            continue
        abs_url = urllib.parse.urljoin(DEFAULT_BASE_URL, url)
        if program_slug:
            slug_m = re.search(r"/program/([A-Za-z0-9\-]+)/\d+/?$", abs_url, re.I)
            if not slug_m or slug_m.group(1).lower() != program_slug.lower():
                continue
        if abs_url in seen:
            continue
        seen.add(abs_url)
        out.append({"url": abs_url, "label": full_label})
    # Fallback: bare hrefs with no anchor text at all (JS-free pages sometimes
    # link episodes from <img> wrappers, not <a> text).
    if not out:
        for m in EPISODE_RE.finditer(program_html):
            abs_url = urllib.parse.urljoin(DEFAULT_BASE_URL, m.group(1))
            if program_slug:
                slug_m = re.search(r"/program/([A-Za-z0-9\-]+)/\d+/?$", abs_url, re.I)
                if not slug_m or slug_m.group(1).lower() != program_slug.lower():
                    continue
            if abs_url not in seen:
                seen.add(abs_url)
                out.append({"url": abs_url, "label": ""})
    return out


def extract_episode_stream(episode_html: str) -> str | None:
    """The single direct .m3u8 on an episode page, or None."""
    found = M3U8_RE.findall(episode_html)
    if not found:
        return None
    # Prefer the 5centscdn playlist (Geo's official CDN); any .m3u8 otherwise.
    for url in found:
        if "5centscdn" in url.lower():
            return html.unescape(url)
    return html.unescape(found[0])


def parse_episode_title(episode_html: str, episode_url: str) -> dict:
    """Episode number + air date from the episode page <title>.

    Measured shape: "Bano Episode 26 | Haris Waheed ... - 8th Nov 2026 -
    Watch Online". Falls back to the URL id when the title carries no number.
    """
    m = re.search(r"<title>(.*?)</title>", episode_html, re.S | re.I)
    raw = html.unescape(m.group(1).strip()) if m else ""
    ep_m = EP_NUM_RE.search(raw)
    ep_num = int(ep_m.group(1)) if ep_m else None
    date_m = AIR_DATE_RE.search(raw)
    air_date = date_m.group(1) if date_m else None
    if ep_num is None:
        id_m = re.search(r"/(\d+)/?$", episode_url.rstrip("/"))
        ep_num = int(id_m.group(1)) if id_m else None
    return {"title": raw, "episode": ep_num, "air_date": air_date}


_HG_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
# Small words that stay lowercase mid-title when a program name is rebuilt
# from its slug (the page's <h1> is preferred; this is the fallback).
_HG_SMALL_WORDS = {"ki", "ka", "ke", "pe", "aur", "se", "mein", "main", "ka"}


def _clean_program_name(slug: str) -> str:
    """'aasmanon pe likha' -> 'Aasmanon pe Likha' from a URL slug."""
    words = urllib.parse.unquote(slug).replace("-", " ").split()
    cleaned = []
    for i, word in enumerate(words):
        low = word.lower()
        if i > 0 and low in _HG_SMALL_WORDS:
            cleaned.append(low)
        else:
            cleaned.append(word[:1].upper() + word[1:])
    return " ".join(cleaned)


def air_date_to_iso(air_date: str | None) -> str | None:
    """'8th Nov 2026' -> '2026-11-08'. None when unparseable."""
    if not air_date:
        return None
    m = re.search(
        r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(20\d{2})",
        air_date.strip(),
    )
    if not m:
        return None
    month = _HG_MONTHS.get(m.group(2).lower()[:3])
    if not month:
        return None
    day = int(m.group(1))
    if not 1 <= day <= 31:
        return None
    return f"{m.group(3)}-{month:02d}-{day:02d}"


def _hg_plain_text(html_fragment: str) -> str:
    """Tags stripped, entities decoded, whitespace collapsed."""
    text = re.sub(r"<[^>]+>", " ", html_fragment or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def extract_program_metadata(program_html: str, program_name: str) -> dict:
    """Synopsis / cast / director / credits from a program page.

    Measured live 2026-11-23 (/program/Bano): the page carries a
    <div class="synopsis_detail"> with the full story text followed by
    "Production House: … Producer: … Director: … Writer: …" lines, and a
    "<Program> Cast" accordion panel whose <ul> lists the cast by name.
    When the panel is absent, cast falls back to the episode link title
    attributes ("Bano Episode 39 | Haris Waheed - Hina Tariq - …"),
    whose names are " - " separated. Returns synopsis, cast_names
    (comma-joined), director, and raw_meta (JSON of production house /
    producer / writer) — each None when the page does not carry it.
    """
    synopsis = None
    director = None
    extras: dict[str, str] = {}
    syn_m = re.search(
        r'<div\s+class=["\']synopsis_detail["\'][^>]*>(.*?)</div>\s*</div>',
        program_html, re.S | re.I,
    )
    if syn_m:
        div_text = _hg_plain_text(syn_m.group(1))
        # The div opens with an "<h3> Bano synopsis" heading; drop it.
        heading = re.compile(
            rf"^{re.escape(program_name)}\s+synopsis\b\s*", re.I)
        div_text = heading.sub("", div_text)
        # The credits follow the story in the same div; split there so the
        # story stays clean and the credit values stay bounded by the div.
        cut = re.search(r"\bProduction House\s*:", div_text, re.I)
        if cut:
            synopsis = div_text[:cut.start()].strip() or None
            credits_text = div_text[cut.start():]
        else:
            synopsis = div_text or None
            credits_text = ""

        def _credit(label: str) -> str | None:
            m = re.search(
                rf"{re.escape(label)}\s*:\s*(.+?)(?=\s+(?:Production House|Producer|Director|Writer)\s*:|\s*$)",
                credits_text,
                re.I,
            )
            return m.group(1).strip() if m and m.group(1).strip() else None

        director = _credit("Director")
        for label, key in (("Production House", "production_house"),
                           ("Producer", "producer"), ("Writer", "writer")):
            value = _credit(label)
            if value:
                extras[key] = value
    raw_meta = json.dumps(extras) if extras else None

    cast_names = None
    cast_panel = re.search(
        r"Cast\s*</a>.*?<ul>(.*?)</ul>", program_html, re.S | re.I)
    if cast_panel:
        names = [
            _hg_plain_text(item)
            for item in re.findall(r"<li[^>]*>(.*?)</li>", cast_panel.group(1), re.S | re.I)
        ]
        names = [n for n in names if n]
        if names:
            cast_names = ", ".join(names)
    if not cast_names:
        # Fallback: "Episode N | Name One - Name Two - Name Three" in the
        # episode anchors' title attributes.
        seen: list[str] = []
        for title_attr in re.findall(r'title=["\']([^"\']+)["\']', program_html, re.I):
            seg = title_attr.split("|")
            if len(seg) < 2:
                continue
            for part in seg[1].split(" - "):
                name = part.strip()
                if name and name not in seen and "Har Pal Geo" not in name:
                    seen.append(name)
            if seen:
                break
        if seen:
            cast_names = ", ".join(seen)

    return {
        "synopsis": synopsis,
        "cast_names": cast_names,
        "director": director,
        "raw_meta": raw_meta,
    }


def extract_program_data_harpalgeo(
    program_url: str,
    program_html: str,
    episode_pages: dict[str, str],
) -> dict | None:
    """Builds one series post (one release per full episode) for a program.

    episode_pages maps episode URL -> fetched episode HTML. A program with
    no playable episode yields None (nothing to store).
    """
    slug = program_url.rstrip("/").split("/")[-1]
    # The page's <h1> carries the program name in its proper case
    # ("Bano"); the slug is only the fallback ("aasmanon pe likha" is
    # lowercase in the URL, so a slug-derived title is title-cased).
    h1_m = re.search(r"<h1[^>]*>(.*?)</h1>", program_html, re.S | re.I)
    h1_text = _hg_plain_text(h1_m.group(1)) if h1_m else ""
    program_name = h1_text or _clean_program_name(slug)
    if not program_name:
        return None

    og_m = re.search(r'<meta\s+property=["\']og:image["\']\s+content=["\']([^"\']+)["\']',
                     program_html, re.I)
    poster_url = og_m.group(1).strip() if og_m else None
    title_m = re.search(r"<title>(.*?)</title>", program_html, re.S | re.I)
    raw_title = html.unescape(title_m.group(1).strip()) if title_m else program_name
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None
    # Program metadata (field population, 2026-11-23): synopsis, cast,
    # director and credits from the program page itself.
    program_meta = extract_program_metadata(program_html, program_name)

    releases = []
    for ep in extract_episode_links(program_html, program_slug=slug):
        ep_html = episode_pages.get(ep["url"])
        if not ep_html:
            continue
        stream = extract_episode_stream(ep_html)
        if not stream:
            continue
        info = parse_episode_title(ep_html, ep["url"])
        ep_num = info["episode"]
        ep_code = f"E{ep_num:02d}" if isinstance(ep_num, int) else None
        releases.append({
            "release_title": f"{program_name} Episode {ep_num}" if ep_num else program_name,
            "quality": "720p",
            "codec": "x264",
            "size": "",
            "languages": "Urdu",
            "season": "S01",
            "episode": ep_code,
            "intermediate_url": ep["url"],
            "source_site": SITE_NAME,
            "air_date": info["air_date"],
            "sources": [{
                "source_name": "HarPal Geo HLS [720p]",
                "service": "5centscdn",
                "resource_id": stream.rstrip("/").split("/")[-2] if "/" in stream else stream,
                "source_url": ep["url"],
                "final_url": stream,
                "playback_type": "direct",
            }],
        })

    if not releases:
        return None
    releases.sort(key=lambda r: (r["episode"] or ""))
    # Year / release date come from this program's OWN episodes only —
    # the releases list is already slug-filtered, so a foreign episode
    # page a caller happened to pass cannot leak its dates in.
    # The program's release date is its first episode's air date — the
    # earliest air date the source carries for this program — and the
    # year fallback is that date's year (the program's start year).
    air_dates = [air_date_to_iso(r.get("air_date")) for r in releases]
    release_date = min((d for d in air_dates if d), default=None)
    if year is None and release_date:
        year = int(release_date[:4])

    return {
        "url": program_url,
        "slug": slug,
        "title": program_name,
        "clean_title": program_name,
        "year": year,
        "content_type": "series",
        "seasons": "S01",
        "poster_url": poster_url,
        "backdrop_urls": None,
        "synopsis": program_meta["synopsis"],
        "genres": json.dumps(["Drama"]),
        "cast_names": program_meta["cast_names"],
        "director": program_meta["director"],
        # Backdrop / duration: the source carries neither (see module
        # docstring) — NULL, not fabricated.
        "duration": None,
        "release_date": release_date,
        "raw_meta": program_meta["raw_meta"],
        "language": "Urdu",
        "source_site": SITE_NAME,
        "is_18_plus": 0,
        "canonical_key": fast_fetch.generate_canonical_key(program_name, year),
        "releases": releases,
    }


# ---------------------------------------------------------------------------
# Google sitemaps (robots re-check 2026-12-09, §2 F6)
# ---------------------------------------------------------------------------

_GOOGLE_URL_BLOCK_RE = re.compile(r"<url>(.*?)</url>", re.I | re.S)
_GOOGLE_LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.I | re.S)
_GOOGLE_NEWS_TITLE_RE = re.compile(r"<news:title>\s*(.*?)\s*</news:title>", re.I | re.S)
_GOOGLE_NEWS_DATE_RE = re.compile(r"<news:publication_date>\s*(.*?)\s*</news:publication_date>", re.I | re.S)
_GOOGLE_NEWS_KEYWORDS_RE = re.compile(r"<news:keywords>\s*(.*?)\s*</news:keywords>", re.I | re.S)
# An episode loc is /program/<slug>/<numeric id>; the program page is the
# same URL without the numeric tail.
_GOOGLE_EPISODE_LOC_RE = re.compile(
    r"^(https?://[^/]+/program/[A-Za-z0-9\-]+)/\d+/?$", re.I)


def parse_google_sitemap(xml_text: str) -> list[dict]:
    """Parse one Google news sitemap into entry dicts.

    Each ``<url>`` yields ``{"loc", "title", "publication_date",
    "keywords"}`` — title/keywords from the ``news:news`` block when the
    entry carries one, else None / "". Entries without a ``<loc>`` are
    dropped. The files use CRLF line endings; the patterns tolerate them.
    """
    entries = []
    for block in _GOOGLE_URL_BLOCK_RE.findall(xml_text or ""):
        loc_m = _GOOGLE_LOC_RE.search(block)
        if not loc_m:
            continue
        loc = html.unescape(loc_m.group(1)).strip()
        if not loc:
            continue
        title_m = _GOOGLE_NEWS_TITLE_RE.search(block)
        date_m = _GOOGLE_NEWS_DATE_RE.search(block)
        kw_m = _GOOGLE_NEWS_KEYWORDS_RE.search(block)
        entries.append({
            "loc": loc,
            "title": html.unescape(title_m.group(1)).strip() if title_m else None,
            "publication_date": date_m.group(1).strip() if date_m else None,
            "keywords": html.unescape(kw_m.group(1)).strip() if kw_m else "",
        })
    return entries


def program_url_from_episode_loc(loc: str, base_url: str | None = None) -> str | None:
    """The program page for a google_videos.xml episode loc, or None.

    ``https://harpalgeo.tv/program/Bano/27053`` →
    ``<base_url>/program/Bano``. A loc that is already a program page (no
    numeric tail) or is not a /program/ URL returns None. The result is
    re-based onto ``base_url`` (the registry live domain) so the queue
    holds one origin, not a bare/www mix.
    """
    m = _GOOGLE_EPISODE_LOC_RE.match((loc or "").strip())
    if not m:
        return None
    program_url = m.group(1)
    if base_url:
        parts = urllib.parse.urlparse(program_url)
        base = urllib.parse.urlparse(base_url.rstrip("/"))
        program_url = urllib.parse.urlunparse(
            (base.scheme or parts.scheme, base.netloc or parts.netloc,
             parts.path, "", "", ""))
    return program_url


def programs_from_video_entries(entries: list[dict], base_url: str | None = None) -> list[tuple[str, str | None]]:
    """Deduped (program_url, latest publication_date) from video entries."""
    latest: dict[str, str | None] = {}
    for entry in entries or []:
        program_url = program_url_from_episode_loc(entry.get("loc") or "", base_url)
        if not program_url:
            continue
        date = entry.get("publication_date")
        if program_url not in latest or (date and (latest[program_url] is None or date > latest[program_url])):
            latest[program_url] = date
    return [(url, latest[url]) for url in sorted(latest)]


def sync_google_sitemaps_to_db(client: HarPalGeoClient, db_path: Path) -> dict:
    """Fetch both Google sitemaps and inventory them in sitemap_cache.

    google_videos.xml episode locs resolve to their program URLs, which
    go into sitemap_cache as site='harpalgeo' (scraped=0) — the same
    queue the program scraper reads. google_blog.xml /detail/<id> pages
    are news pages, not programs: they are inventoried under
    site='harpalgeo-blog' so they never enter the program queue. The
    episode locs themselves are NOT stored as rows — the sitemap file
    stays the episode inventory; only the derived programs and the blog
    pages are queued. A non-200 sitemap yields 0 for that feed, never a
    raise. Returns {"programs", "episodes", "blog_pages"}.
    """
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()
    counts = {"programs": 0, "episodes": 0, "blog_pages": 0}

    videos_url = f"{client.base_url}{GOOGLE_VIDEOS_SITEMAP_PATH}"
    print(f"[*] Fetching Google videos sitemap from {videos_url}...", flush=True)
    status, _, videos_xml = client.get_text(videos_url)
    if status != 200 or not videos_xml:
        print(f"[!] Google videos sitemap HTTP {status}; 0 programs.", flush=True)
    else:
        entries = parse_google_sitemap(videos_xml)
        counts["episodes"] = len(entries)
        programs = programs_from_video_entries(entries, client.base_url)
        records = [
            (url, lastmod, url.rstrip("/").split("/")[-1], 0, SITE_NAME)
            for url, lastmod in programs
        ]
        with fast_fetch._DB_WRITE_LOCK:
            with fast_fetch.get_db() as conn:
                for start in range(0, len(records), 2000):
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            slug = excluded.slug,
                            site = excluded.site;
                        """,
                        records[start:start + 2000],
                    )
        counts["programs"] = len(records)
        print(f"[✓] Google videos sitemap: {len(entries)} episode entries -> {len(records)} programs.", flush=True)

    blog_url = f"{client.base_url}{GOOGLE_BLOG_SITEMAP_PATH}"
    print(f"[*] Fetching Google blog sitemap from {blog_url}...", flush=True)
    status, _, blog_xml = client.get_text(blog_url)
    if status != 200 or not blog_xml:
        print(f"[!] Google blog sitemap HTTP {status}; 0 pages.", flush=True)
    else:
        entries = parse_google_sitemap(blog_xml)
        records = [
            (e["loc"], e.get("publication_date"),
             e["loc"].rstrip("/").split("/")[-1], 0, BLOG_SITE_NAME)
            for e in entries
        ]
        with fast_fetch._DB_WRITE_LOCK:
            with fast_fetch.get_db() as conn:
                for start in range(0, len(records), 2000):
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            slug = excluded.slug,
                            site = excluded.site;
                        """,
                        records[start:start + 2000],
                    )
        counts["blog_pages"] = len(records)
        print(f"[✓] Google blog sitemap: {len(records)} detail pages inventoried.", flush=True)
    return counts


def sync_programs_to_db(client: HarPalGeoClient, db_path: Path) -> int:
    """Fetches the homepage program list AND the /programs index pages into
    sitemap_cache (resumable).

    Measured 2026-11-10 (Session 118 sweeps): the homepage lists only the
    11 current programs, while /programs is a 12-page index (~24-25 per
    page, ~18 new per page, ~200+ total). Pages are /programs, /programs/2,
    ... — ?page=N returns page 1 again, so the loop walks /programs/<n>
    and stops at the first page that adds no new program (or a non-200),
    capped at PROGRAMS_INDEX_MAX_PAGES. The INSERT is ON CONFLICT, so
    re-syncs are cheap and never reset a program's scraped state.
    """
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()

    seen: dict[str, None] = {}

    def _collect(page_html: str) -> int:
        new = [u for u in extract_program_links(page_html) if u not in seen]
        for url in new:
            seen[url] = None
        return len(new)

    home_url = f"{client.base_url}/"
    print(f"[*] Fetching homepage program list from {home_url}...", flush=True)
    status, _, home_html = client.get_text(home_url)
    if status != 200 or not home_html:
        print(f"[!] HarPal Geo homepage HTTP {status}; 0 programs.", flush=True)
        return 0
    _collect(home_html)

    page = 1
    while page <= PROGRAMS_INDEX_MAX_PAGES:
        index_url = f"{client.base_url}/programs" + (f"/{page}" if page > 1 else "")
        status, _, index_html = client.get_text(index_url)
        if status != 200 or not index_html:
            print(f"[*] /programs page {page}: HTTP {status}; index ends.", flush=True)
            break
        added = _collect(index_html)
        print(f"[*] /programs page {page}: {added} new program(s).", flush=True)
        if added == 0:
            break
        page += 1
        if STOP_REQUESTED:
            break

    programs = list(seen)
    print(f"[✓] Discovered {len(programs)} programs.", flush=True)
    records = [
        (url, None, url.rstrip("/").split("/")[-1], 0, SITE_NAME)
        for url in programs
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
    return len(records)


def save_post_record(data: dict, db_path: Path) -> int:
    """Atomically saves a program post and marks its URL scraped."""
    fast_fetch.DB_PATH = db_path
    post_id = fast_fetch.save_scraped_data(
        data,
        enrich_metadata=False,
        ensure_db=False,
    )
    with fast_fetch._DB_WRITE_LOCK:
        with fast_fetch.get_db() as conn:
            conn.execute(
                "UPDATE sitemap_cache SET scraped = 1 WHERE loc = ? AND site = 'harpalgeo'",
                (data["url"],),
            )
    return post_id


def run_harpalgeo_scraper(
    base_url: str = DEFAULT_BASE_URL,
    db_path: Path = DEFAULT_DB_PATH,
    limit: int | None = None,
    workers: int = 3,
    delay: float = 0.5,
):
    """Worker pool orchestrator for scraping HarPal Geo programs."""
    fast_fetch.DB_PATH = db_path
    fast_fetch.init_db()

    client = HarPalGeoClient(base_url, request_interval=delay)

    with fast_fetch.get_db() as conn:
        cursor = conn.execute(
            "SELECT loc FROM sitemap_cache WHERE site = 'harpalgeo' AND scraped = 0 ORDER BY rowid ASC"
        )
        pending_urls = [row["loc"] for row in cursor]

    if not pending_urls:
        print("[*] No pending programs in sitemap_cache. Syncing homepage first...", flush=True)
        sync_programs_to_db(client, db_path)
        with fast_fetch.get_db() as conn:
            cursor = conn.execute(
                "SELECT loc FROM sitemap_cache WHERE site = 'harpalgeo' AND scraped = 0 ORDER BY rowid ASC"
            )
            pending_urls = [row["loc"] for row in cursor]

    if limit is not None:
        pending_urls = pending_urls[:max(0, limit)]

    total_tasks = len(pending_urls)
    print(f"\n{'='*70}")
    print("🚀 HarPal Geo Staging Ingestion Pipeline (official Geo dramas, direct HLS)")
    print(f"   Database       : {db_path.name}")
    print(f"   Pending Programs: {total_tasks:,}")
    print(f"   Workers        : {workers} | Delay: {delay}s")
    print(f"{'='*70}\n", flush=True)

    counters = {"completed": 0, "releases": 0, "sources": 0, "failed": 0,
                "start_time": time.time()}
    thread_local = threading.local()

    def get_thread_client() -> HarPalGeoClient:
        if not hasattr(thread_local, "client"):
            thread_local.client = HarPalGeoClient(base_url, request_interval=delay)
        return thread_local.client

    def process_one_url(url: str) -> dict:
        if STOP_REQUESTED:
            return {"skipped": True}
        c = get_thread_client()
        code, _, prog_html = c.get_text(url)
        if code != 200 or not prog_html:
            return {"failed": True, "error": f"HTTP {code}", "url": url}

        episode_pages: dict[str, str] = {}
        # Only this program's own episodes are fetched — the page's
        # LATEST EPISODES widget lists other programs' episodes too.
        for ep in extract_episode_links(prog_html, program_slug=url.rstrip("/").split("/")[-1]):
            if STOP_REQUESTED:
                break
            e_code, _, e_html = c.get_text(ep["url"], referer=url)
            if e_code == 200 and e_html:
                episode_pages[ep["url"]] = e_html

        data = extract_program_data_harpalgeo(url, prog_html, episode_pages)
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
                    f"failed={counters['failed']} speed={speed:.2f} programs/sec",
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

    print(f"\n[✓] HarPal Geo scraping finished: {counters}", flush=True)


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
    c.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'harpalgeo' AND scraped = 1")
    scraped = c.fetchone()[0]
    c.execute("SELECT count(*) FROM sitemap_cache WHERE site = 'harpalgeo' AND scraped = 0")
    pending = c.fetchone()[0]
    conn.close()

    print("\n" + "=" * 55)
    print(f" 📊 HarPal Geo Staging Database Status ({db_path.name})")
    print("=" * 55)
    print(f" Catalog Programs: {posts:,}")
    print(f" Releases Found  : {releases:,}")
    print(f" Sources Mapped  : {sources:,}")
    print(f" Scraped Programs: {scraped:,}")
    print(f" Pending Programs: {pending:,}")
    print("=" * 55 + "\n")


def parse_args():
    parser = argparse.ArgumentParser(description="HarPal Geo Staging Importer (official Geo dramas)")
    parser.add_argument("--base-url", default=None, help="Base origin URL (default: registry live domain)")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Target SQLite staging database")
    parser.add_argument("--sync-programs", action="store_true", help="Sync the homepage program list to the database")
    parser.add_argument("--sync-google-sitemaps", action="store_true", help="Sync the Google sitemaps (/assets/uploads/google_videos.xml + google_blog.xml) to the database")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of programs to scrape")
    parser.add_argument("--workers", type=int, default=3, help="Worker threads (default: 3)")
    parser.add_argument("--delay", type=float, default=0.5, help="Delay between requests per worker (s)")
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
    client = HarPalGeoClient(base_url, request_interval=args.delay)

    if args.sync_google_sitemaps:
        counts = sync_google_sitemaps_to_db(client, db_path)
        if counts["programs"] == 0 and counts["blog_pages"] == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] HarPal Geo: Google sitemaps found 0 entries and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = HarPalGeoClient(new_base, request_interval=args.delay)
                sync_google_sitemaps_to_db(client, db_path)
        return

    if args.sync_programs:
        count = sync_programs_to_db(client, db_path)
        if count == 0:
            # Empty sync: retry once on the chain's verdict, and only then.
            new_base = resolve_if_dead(SITE_NAME)
            if new_base:
                print(f"[!] HarPal Geo: sync found 0 programs and the cached domain is dead; chain found {new_base}; retrying once", flush=True)
                client = HarPalGeoClient(new_base, request_interval=args.delay)
                sync_programs_to_db(client, db_path)
        return

    run_harpalgeo_scraper(
        base_url=base_url,
        db_path=db_path,
        limit=args.limit,
        workers=args.workers,
        delay=args.delay,
    )


if __name__ == "__main__":
    main()
