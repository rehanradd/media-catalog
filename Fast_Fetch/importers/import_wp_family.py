#!/usr/bin/env python3
"""
import_wp_family.py — staging importer for four WordPress-family catalogs.

Each site is configured in SITES; the code path is shared because the measured
page shape is shared: WordPress permalinks, a Yoast/Rank-Math sitemap, an
og:* block, one to four iframes, and quality-labelled download anchors.

Measured on 2026-10-29 (see /tmp/new_site_candidates_20261028.json):

* moviesmela.com — open WP REST, X-WP-Total 20,888, four post sitemaps,
  iframe embeds (pkembed.site, do7go.com, dd133.com, mxdrop.to).
* moviehax.run — WordPress + Dooplay; the catalogue lives in the movies CPT,
  so posts sitemaps are tiny and movies-sitemap.xml is the catalog surface.
  "18+ ... Adult" titles share the same catalogue, so the adult rule runs here.
  Its pages write href=/src= attributes with no quotes (sweep S4, 2026-11-23),
  so the anchor/iframe patterns accept quoted and bare values alike.
* thebollyflix.gen.in — WP, X-WP-Total 17,827, one bflixcdn.xyz iframe per post;
  the family hops domains, so identity is title+year, never the host.
  SUPERSEDED 2026-12-09 (Frankfurt probes): gen.in and io.in are both
  Cloudflare-403 dead; the live base is bollyflix3.asia, a Next.js app, not
  WordPress — WP-JSON 404s there and there is no sitemap. Enumeration walks
  the homepage pagination (/?page=N) collecting /movie/ links, and the only
  download route is /download/<slug> -> bfdl.link (?v=0/?v=1), which the
  importer now follows (see _follow_bollyflix_downloads).
* hindidubbedmovies.pk — WordPress, movies sitemap 1,963 locs + series
  sitemap 221 locs (measured 2026-12-09). A movie post already carries its
  trembed iframe (`?trembed=0&trid=N&trtype=1`); following it one hop
  yields the inner player iframe (vidsrcme.su on the Maidaan sample — the
  inner player varies per title, so whatever the trembed page embeds is
  captured, nothing hardcoded). A series page carries no player itself:
  it links `/season/<slug>-N/` pages, each linking `/episode/.../` pages,
  each episode page carrying its own trembed chain. The crawl follows
  both hops; the trembed iframe itself stays banked beside the player.
* animeworld.live — WP, 895 posts (550 in Anime/Movies/Series/Cartoon;
  Blog editorials excluded), Hindi-dub episode pages; the player is
  injected by page script, so only server-rendered iframes/anchors are stored.
  Measured live 2026-11-23: 34/34 sampled title pages (newest 30 + oldest 4)
  carry NO server-rendered player at all — only a YouTube trailer iframe and
  outbound Crunchyroll/Netflix "Watch" links — so the crawl declines every
  page as no-playable-object. The REST/sitemap enumeration works; staging
  playable animeworld rows needs a real-browser pass, not a parser tweak.
  GUIDE-ONLY (robots re-check 2026-12-09, §2 F13): no downloads exist on
  this site — the harvester is titles/metadata only, and that is recorded
  as `"guide_only": True` in the site config. /llms.txt is a second
  enumeration route: a 905-link markdown catalog dump (895 posts + 10
  pages) with title + URL + synopsis per post; sync_llms() seeds it.

Every source row is written `status='unverified'` with `is_temporary=0` unless
the site itself says otherwise: nothing here probes or activates a link. The
first HTTP 429 records `kind=rate-limited` and pauses the run without spending
attempts on the remaining rows, as the other importers do.

Stdlib only.
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch  # noqa: E402
import wp_rest  # noqa: E402

try:
    from domain_resolver import get_active_base_url, resolve_if_dead
except Exception:  # noqa: BLE001 - registry wiring is optional offline
    def get_active_base_url(site_name, fallback_default=None, registry_path=None):  # type: ignore
        return fallback_default or ""

    def resolve_if_dead(site_name, registry_path=None):  # type: ignore
        return ""

DATA_DIR = Path("/home/ubuntu/radd-stream-data")
PAGE_TIMEOUT = 30
RATE_LIMIT_STATUS = 429
MAX_SCRAPE_ATTEMPTS = 3
_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

_RATE_LIMITED = threading.Event()
STOP_REQUESTED = False

# "rabbit" left on 2026-10-29: 0/12 sampled live titles are adult (*Wallace & Gromit: The
# Curse of the Were-Rabbit*, *1001 Rabbit Tales*, *Jojo Rabbit*). "adult" stays — 10/12 of
# its sampled rows are real product, and deleting it would surface Brazzers-class material
# in a general-audience app. A bare word is judged by its live titles, not by the
# dictionary; `fast_fetch.ADULT_TITLE_PATTERNS` carries the reasoning and the table.
ADULT_KEYWORDS = {
    "18+", "erotic", "hotshots", "ullu", "kooku", "primeplay", "hentai",
    "uncensored", "sex", "porn", "adult", "lust", "sensual", "naked", "nude",
    "charmsukh", "palang tod", "rasmalai", "chull", "bhabhi", "jalebi",
}

QUALITY_RE = re.compile(r"\b(2160p|1440p|1080p|720p|480p|360p|240p|4k)\b", re.I)
SIZE_RE = re.compile(r"\b\d+(?:\.\d+)?\s?(?:mb|gb)\b", re.I)
DOWNLOAD_WORD_RE = re.compile(r"\bdownload\b", re.I)
# Image-button download anchors carry no label at all (no quality token, no
# size), so the label gate in _sources_from_html drops them — including
# moviehax's download buttons, which are <a href=...><img ...></a> banners
# in the post body (measured 2026-11-23: filemoon /d/<code>/<Title>.mp4 and
# pixeldrain /u/<id>, one pair per series post, inside <div class=wp-content>,
# wrapping the site's own fast-download banner images; filemoon answers 206
# to a 1-byte Range probe, pixeldrain's sampled 2024 files are 404/stale).
# An empty-label image-button anchor counts as a source ONLY on a host here.
# Deliberately NOT listed, on the same measurement: wishfast.top (its button
# 302s to an ad redirector, aipages.dev) and d0000d.com (unproven — its
# /d/<code> 301s to playmogo.com, which answers a Cloudflare challenge, so
# no live file was confirmed); listeamed.net is out too (the whole domain,
# homepage included, now 302s to an ad-click tracker, junimedclk.com).
# Host match is exact or a subdomain of a listed host.
IMAGE_BUTTON_BRIDGE_HOSTS = ("filemoon.sx", "pixeldrain.com")
BRACKET_RE = re.compile(r"\[[^\]]*\]?")
PAREN_PACKAGING_RE = re.compile(
    r"\((?:[^)]*\b(?:\d{3,4}p|4k|hd|uhd|web-?dl|bluray|hevc|10bit|esub|dual|multi)\b[^)]*)\)",
    re.I)
_TRAILING_JUNK = (r"(?:480p|720p|1080p|2160p|4k|hd|uhd|hdrip|web-?dl|webrip|"
                  r"bluray|blu-ray|10bit|hevc|x264|x265|esub|dual\s+audio|"
                  r"multi\s+audio|full\s+movie|movie|film)")
TRAILING_JUNK_RE = re.compile(
    r"(?:(?:[\s,]+|[\s,]*&[\s,]*)" + _TRAILING_JUNK + r")+$", re.I)
SERIES_RE = re.compile(
    r"(?:^|[\s\-_\[\(])(?:s\d{1,2}(?:e\d{1,3})?|season\s*\d+|episode\s*\d+|"
    r"ep\s*\d+|complete\s+series|web\s*series|tv\s*series)(?:$|[\s\-_\]\)])",
    re.I)
SEASON_RE = re.compile(r"(?:season\s*(\d+)|s(\d{1,2})(?:e\d{1,3})?)", re.I)
EPISODE_RE = re.compile(r"(?:episode\s*(\d+)|e(\d{1,3}))", re.I)
YEAR_RE = re.compile(r"\((19\d{2}|20\d{2})\)")
LANGUAGE_WORDS = ("hindi", "tamil", "telugu", "malayalam", "kannada", "punjabi",
                  "bengali", "marathi", "gujarati", "english", "korean", "turkish",
                  "chinese", "japanese", "urdu")
ANIMATED_WORDS = ("anime", "animation", "animated", "cartoon")

IFRAME_TAG_RE = re.compile(r"<iframe\b[^>]*>", re.I)
# An attribute value is quoted ("..." or '...', and may then contain ">" or
# spaces) or bare — moviehax writes href=/src= with no quotes at all
# (sweep S4, 2026-11-23: 110 unquoted vs 4 quoted href= per post), so the
# quoted-only patterns used to miss every bridge on its pages. A bare value
# ends at whitespace, a quote, a backtick or the tag's ">", per the HTML rule
# for unquoted attribute values; "=" stays legal inside it so a query string
# (...?a=b) is not cut short. One capture group per quoting style.
_ATTR_VALUE = r"""(?:"([^"]+)"|'([^']+)'|([^\s"'`>]+))"""
SRC_ATTR_RE = re.compile(
    r"\b(?:data-litespeed-src|data-lazy-src|data-src|src)=\s*" + _ATTR_VALUE, re.I)
ANCHOR_RE = re.compile(
    r"<a\b[^>]*href=\s*" + _ATTR_VALUE + r"[^>]*>(.*?)</a>", re.I | re.S)


def _attr_value(match: re.Match | None) -> str:
    """The value of a quoted-or-unquoted attribute match.

    SRC_ATTR_RE/ANCHOR_RE carry one capture group per quoting style, so
    exactly one of the leading groups is set; the anchor's inner text is the
    trailing group and is never returned here.
    """
    if match is None:
        return ""
    for group in match.groups()[:3]:
        if group is not None:
            return group
    return ""
OG_RE = r"<meta[^>]+property=[\"']og:{name}[\"'][^>]+content=[\"']([^\"']*)[\"']"
META_RE = r"<meta[^>]+name=[\"']{name}[\"'][^>]+content=[\"']([^\"']*)[\"']"
TAG_RE = re.compile(r"<a\b[^>]*rel=[\"']tag[\"'][^>]*>(.*?)</a>", re.I | re.S)
AD_HOSTS = ("doubleclick.net", "googlesyndication.com", "googleadservices.com",
            "adservice.google.com", "amazon-adsystem.com", "googletagmanager.com",
            "googletagservices.com", "google-analytics.com")

SITES = {
    "moviehax": {
        "base": "https://moviehax.run",
        "db": DATA_DIR / "moviehax.db",
        "sitemaps": ["https://moviehax.run/sitemap_index.xml"],
        "display_names": ["Moviehax"],
        # Dooplay prints server buttons, not embeds; each button answers through
        # the theme's own POST action (measured: doo_player_ajax -> embed_url).
        "dooplay": True,
        "exclude": r"/(?:category|tag|author|page|genre|about|contact|dmca|"
                   r"privacy|disclaimer|request|how-to|feed|wp-json|sitemap|"
                   r"movies|tv-shows)/?$",
    },
    "bollyflix": {
        "base": "https://bollyflix3.asia",
        "db": DATA_DIR / "bollyflix.db",
        # Next.js, not WordPress (measured 2026-12-09): /wp-json/ 404s and
        # there is no sitemap. Enumeration walks the homepage pagination
        # (/?page=N) collecting /movie/ links; the post page links only to
        # /download/<slug>, which hands off to bfdl.link (?v=0/?v=1).
        "sitemaps": [],
        "listing_pages": {"path_prefix": "/movie/", "max_pages": 500},
        "display_names": ["Bollyflix"],
        "generic_titles": ["bollyflix"],
        "exclude": r"/(?:category|tag|author|page|genre|about|contact|dmca|"
                   r"privacy|disclaimer|request|how-to|feed|wp-json|sitemap)",
    },
    "animeworld": {
        "base": "https://animeworld.live",
        "db": DATA_DIR / "animeworld.db",
        "sitemaps": ["https://animeworld.live/sitemap_index.xml"],
        # WP REST proven live 2026-11-23 (X-WP-Total 820, clean pagination,
        # no edge cache). Categories: Anime 1, Movies 2, Series 3, Cartoon 5;
        # Blog 17 (270 editorials, no title entries) is excluded, leaving 550.
        # Re-check 2026-12-09: X-WP-Total is now 895 (filtered 550 unchanged);
        # /llms.txt lists the same 895 posts + 10 pages in one file.
        "rest": "https://animeworld.live/wp-json/wp/v2/posts",
        "rest_categories": "1,2,3,5",
        # GUIDE-ONLY (re-check §2 F13): no downloads exist on this site —
        # titles/metadata only. The crawl declines every page as
        # no-playable-object; nothing here may add a download path.
        "guide_only": True,
        "llms": "https://animeworld.live/llms.txt",
        "display_names": ["Anime World"],
        "exclude": r"/(?:category|tag|author|page|genre|about|contact|dmca|"
                   r"privacy|disclaimer|request|how-to|feed|wp-json|sitemap)",
    },
    "hindidubbedmovies": {
        "base": "https://hindidubbedmovies.pk",
        "db": DATA_DIR / "hindidubbedmovies.db",
        "sitemaps": [
            "https://hindidubbedmovies.pk/wp-sitemap-posts-movies-1.xml",
            "https://hindidubbedmovies.pk/wp-sitemap-posts-series-1.xml",
        ],
        "display_names": ["Hindi Dubbed Movies"],
        "exclude": r"/(?:category|tag|author|page|about|contact|dmca|privacy|"
                   r"disclaimer|feed|wp-json|sitemap|episodes/|letters/|cast/)",
    },
    "hindianimeszone": {
        "base": "https://hindianimeszone.com",
        "db": DATA_DIR / "hindianimeszone.db",
        "sitemaps": [],
        "rest": "https://hindianimeszone.com/wp-json/wp/v2/posts",
        "display_names": ["Hindi Anime Zone"],
        # The theme prints the abscloud player URL as text, not inside <iframe>.
        "player_hosts": ["abscloud.org"],
        "always_animated": True,
        "exclude": r"/(?:category|tag|author|page|about|contact|dmca|privacy|"
                   r"disclaimer|feed|wp-json|sitemap)",
    },
}


def _resolved_config(site: str, base_url: str | None = None,
                     registry_path: str | Path | None = None) -> dict:
    """A copy of SITES[site] re-pointed at the resolver's current base.

    The registry is the domain authority: for 4 of the 5 family sites the
    registry base equals the hardcoded one (behaviour-identical), while
    bollyflix moves to bollyflix3.asia (gen.in and io.in are both
    Cloudflare-403 dead; the live base is the Next.js app, verified
    2026-12-09). An explicit base_url overrides the resolver; a falsy
    resolved base (retired site, or no registry entry) keeps the hardcoded
    config so the run still targets the documented domain instead of "".
    sitemaps/rest are full URLs built from the hardcoded base, so they are
    re-derived by swapping the old-base prefix for the new one; every other
    key rides along unchanged.
    """
    cfg = dict(SITES[site])
    resolved = (base_url or get_active_base_url(
        site, SITES[site]["base"], registry_path)).rstrip("/")
    if not resolved or resolved == SITES[site]["base"].rstrip("/"):
        return cfg
    old = SITES[site]["base"].rstrip("/")
    cfg["base"] = resolved
    cfg["sitemaps"] = [
        u.replace(old, resolved, 1) if u.startswith(old) else u
        for u in cfg.get("sitemaps") or []]
    rest = cfg.get("rest")
    if rest and rest.startswith(old):
        cfg["rest"] = rest.replace(old, resolved, 1)
    llms = cfg.get("llms")
    if llms and llms.startswith(old):
        cfg["llms"] = llms.replace(old, resolved, 1)
    return cfg

SCHEMA = """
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
    source_site TEXT,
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
    origin_url TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL,
    source_name TEXT,
    service TEXT,
    resource_id TEXT,
    source_url TEXT,
    final_url TEXT,
    playback_type TEXT DEFAULT 'url',
    status TEXT DEFAULT 'unverified',
    is_temporary INTEGER DEFAULT 0,
    quality TEXT,
    last_checked INTEGER
);
CREATE INDEX IF NOT EXISTS idx_wp_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_wp_releases_key ON releases(post_canonical_key);
CREATE INDEX IF NOT EXISTS idx_wp_sources_release ON sources(release_id);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _http_get_full(url: str, timeout: int = PAGE_TIMEOUT, retries: int = 2):
    """GET -> (status, final_url, text, headers). Transport failure -> status 0."""
    last = ""
    for attempt in range(retries + 1):
        if STOP_REQUESTED:
            return 0, url, "", {}
        req = urllib.request.Request(url, headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp.geturl(), body.decode(charset, "replace"), headers
        except urllib.error.HTTPError as exc:
            if exc.code == RATE_LIMIT_STATUS:
                return exc.code, url, "", {}
            if 400 <= exc.code < 500:
                return exc.code, url, "", {}
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))
    return 0, url, last, {}


def http_get(url: str, timeout: int = PAGE_TIMEOUT, retries: int = 2):
    """GET -> (status, final_url, text). Transport failure -> status 0."""
    return _http_get_full(url, timeout=timeout, retries=retries)[:3]


class RateLimited(Exception):
    """Raised mid-page when the site starts answering 429."""


def _http_post(url: str, data: dict, referer: str = "",
               timeout: int = PAGE_TIMEOUT) -> tuple[int, str]:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": _USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": referer,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, "" if exc.code == RATE_LIMIT_STATUS else str(exc)
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"


DOOPLAY_OPTION_RE = re.compile(r"<li\b[^>]*dooplay_player_option[^>]*>", re.I)
DOOPLAY_ATTR_RE = re.compile(r"data-([a-z]+)=[\"']?([^\"'\s>]+)", re.I)
TRAILER_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "dailymotion.com")


def _dooplay_player_sources(html: str, page_url: str, cfg: dict) -> list[dict]:
    """Asks the theme's own player action for each server button it printed."""
    options = []
    for tag in DOOPLAY_OPTION_RE.findall(html):
        attrs = dict(DOOPLAY_ATTR_RE.findall(tag))
        if attrs.get("post") and attrs.get("nume") and attrs.get("type"):
            options.append(attrs)
    host = urllib.parse.urlsplit(cfg.get("base") or page_url).hostname
    out: list[dict] = []
    for attrs in options[:6]:
        status, body = _http_post(
            f"https://{host}/wp-admin/admin-ajax.php",
            {"action": "doo_player_ajax", "post": attrs["post"],
             "nume": attrs["nume"], "type": attrs["type"]},
            referer=page_url,
        )
        if status == RATE_LIMIT_STATUS:
            raise RateLimited()
        if status != 200 or not body.strip():
            continue
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            continue
        embed = payload.get("embed_url") or ""
        if "<iframe" in embed:
            embed = _attr_value(SRC_ATTR_RE.search(embed))
        embed = html_mod.unescape(embed).strip()
        if not embed.startswith(("http://", "https://")):
            continue
        if any(h in embed for h in AD_HOSTS + TRAILER_HOSTS):
            continue
        service = urllib.parse.urlsplit(embed).hostname or "embed"
        out.append({
            "release_title": "Watch online",
            "quality": None,
            "playback_type": "iframe",
            "source_name": service,
            "service": service,
            "resource_id": attrs.get("nume"),
            "source_url": embed,
            "final_url": None,
        })
    return out


def _meta(html: str, pattern: str) -> str:
    m = re.search(pattern, html, re.I)
    return html_mod.unescape(m.group(1)).strip() if m else ""


def _strip_tags(text: str) -> str:
    return html_mod.unescape(re.sub(r"<[^>]+>", " ", text or "")).strip()


def _is_generic(title: str, cfg: dict) -> bool:
    names = {n.casefold() for n in
             cfg.get("display_names", []) + cfg.get("generic_titles", [])}
    return (title or "").strip().casefold() in names


def _title_from_html(html: str, site: str, cfg: dict) -> str:
    """og:title wins unless it is just the site name; then the post body does."""
    og = _meta(html, OG_RE.format(name="title"))
    if og and not _is_generic(og, cfg):
        return og
    for m in re.finditer(r"<h1[^>]*>(.*?)</h1>", html, re.I | re.S):
        text = _strip_tags(m.group(1))
        if text:
            return text
    tag = _meta(html, r"<title[^>]*>(.*?)</title>")
    if tag and not _is_generic(tag, cfg):
        return tag
    # Bollyflix-style themes repeat the site name in every title tag; the post
    # title opens og:description, terminated by the first "Title:" label.
    desc = _meta(html, OG_RE.format(name="description")) or \
        _meta(html, META_RE.format(name="description"))
    if desc:
        head = re.split(r"\s+(?:Title|Released Date|Release Date|Genres?|Stars|"
                        r"Quality|Plot)\s*:", desc, maxsplit=1)[0]
        if head.strip():
            return head
    return ""


def _clean_title(raw: str, site: str) -> str:
    cfg = SITES.get(site, {})
    title = _strip_tags(raw)
    title = title.split("|")[0].strip()
    for name in cfg.get("display_names", []):
        title = re.sub(r"\s*[|–-]\s*" + re.escape(name) + r"\s*$", "", title, flags=re.I)
    title = re.sub(r"^\s*(?:download|watch)\s+", "", title, flags=re.I)
    title = re.sub(
        r"\s+(?:watch online|free download|full movie|full episode|download)\b.*$",
        "", title, flags=re.I)
    title = BRACKET_RE.sub(" ", title)
    title = PAREN_PACKAGING_RE.sub(" ", title)
    # "Jai Jawaan Jai Kisaan Movie (2015)": the label sits before the year, so
    # the trailing-junk pass would stop at the parentheses.
    title = re.sub(r"\s+(?:full\s+movie|movie|film)\s*(?=\((?:19|20)\d{2}\))",
                   "", title, flags=re.I)
    while True:
        cleaned = TRAILING_JUNK_RE.sub("", title)
        cleaned = re.sub(r"[\s,|–-]+$", "", cleaned)
        if cleaned == title:
            break
        title = cleaned
    return re.sub(r"\s+", " ", title).strip(" -–|")


def _year_of(text: str, slug: str) -> int | None:
    for source in (text, slug):
        m = YEAR_RE.search(source or "")
        if m:
            return int(m.group(1))
    for source in (slug or "",):
        m = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", source)
        if m:
            return int(m.group(1))
    return None


def _int_or_none(regex: re.Pattern, text: str) -> int | None:
    m = regex.search(text or "")
    if not m:
        return None
    for group in m.groups():
        if group:
            return int(group)
    return None


def _is_adult(*texts: str) -> bool:
    clean = re.sub(r"[^a-zA-Z0-9\+]+", " ", " ".join(t or "" for t in texts).lower())
    if "18+" in clean or "18 plus" in clean:
        return True
    return bool(set(clean.split()) & ADULT_KEYWORDS)


def _slug_of(url: str) -> str:
    path = urllib.parse.urlsplit(url).path.strip("/")
    return path.rsplit("/", 1)[-1]


def _sources_from_html(html: str, page_url: str,
                       cfg: dict | None = None) -> list[dict]:
    """Server-rendered players first, then quality-labelled download anchors."""
    cfg = cfg or {}
    base_host = urllib.parse.urlsplit(cfg.get("base", "")).hostname or ""
    internal_hosts = set(cfg.get("internal_hosts") or [])
    if base_host:
        internal_hosts.add(base_host)
    out: list[dict] = []
    seen: set[str] = set()

    def _add_embed(src: str) -> None:
        src = html_mod.unescape(src).strip()
        if not src or src in ("about:blank", "#"):
            return
        if not src.startswith(("http://", "https://", "//")):
            return
        if src.startswith("//"):
            src = "https:" + src
        # Trailers are not playable content: the Dooplay path already drops
        # them (TRAILER_HOSTS), but the generic iframe path banked a YouTube
        # trailer embed as a "Watch online" source. Measured on animeworld
        # 2026-11-23: every title page carries only a YouTube trailer iframe,
        # and banking it would stage trailer-only posts.
        if any(host in src for host in AD_HOSTS + TRAILER_HOSTS) or src in seen:
            return
        seen.add(src)
        host = urllib.parse.urlsplit(src).hostname or "embed"
        out.append({
            "release_title": "Watch online",
            "quality": None,
            "playback_type": "iframe",
            "source_name": host,
            "service": host,
            "resource_id": None,
            "source_url": src,
            "final_url": None,
        })

    for tag in IFRAME_TAG_RE.findall(html):
        for m in SRC_ATTR_RE.finditer(tag):
            _add_embed(_attr_value(m))
    # Some themes drop the player URL into the body text with no <iframe> at all.
    for host in cfg.get("player_hosts") or []:
        for m in re.finditer(
                r"https?://[a-z0-9.-]*" + re.escape(host) + r"[^\s\"'<>]*", html, re.I):
            _add_embed(m.group(0))
    for m in ANCHOR_RE.finditer(html):
        href = html_mod.unescape(_attr_value(m)).strip()
        inner = m.group(4)
        text = _strip_tags(inner)
        if not href.startswith(("http://", "https://")):
            continue
        # Quality must be announced in the link label; a quality token that only
        # appears in the URL is how category shelves get mistaken for downloads.
        quality = QUALITY_RE.search(text)
        size = SIZE_RE.search(text)
        host = urllib.parse.urlsplit(href).hostname or ""
        is_internal = any(host == h or host.endswith("." + h) for h in internal_hosts)
        # A first-party "Download" button that carries its own download route is
        # a real mirror; other internal links are navigation or sibling posts.
        if is_internal and not ("download" in href.lower()
                                and DOWNLOAD_WORD_RE.match(text.strip())):
            continue
        if not (quality or size) and not is_internal:
            # Label-less image-button anchor: a download button whose label is
            # a banner image, not text. It counts ONLY on a proven bridge host
            # (IMAGE_BUTTON_BRIDGE_HOSTS) — the same pages carry image-button
            # links to ad/shortlink hosts, which must stay dropped.
            is_image_button = not text and "<img" in inner.lower()
            is_bridge_host = any(
                host == h or host.endswith("." + h)
                for h in IMAGE_BUTTON_BRIDGE_HOSTS)
            if not (is_image_button and is_bridge_host):
                continue
        if href in seen:
            continue
        seen.add(href)
        q = quality.group(1).lower() if quality else None
        out.append({
            "release_title": text[:120] or (q or "Download"),
            "quality": q,
            "playback_type": "download",
            "source_name": urllib.parse.urlsplit(href).hostname or "download",
            "service": urllib.parse.urlsplit(href).hostname or "download",
            "resource_id": None,
            "source_url": href,
            "final_url": None,
            "size_text": size.group(0) if size else None,
        })
    return out


def _size_bytes(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s?(mb|gb)", text, re.I)
    if not m:
        return None
    value = float(m.group(1))
    return int(value * (1024 ** 3 if m.group(2).lower() == "gb" else 1024 ** 2))


_BOLLYFLIX_DOWNLOAD_HREF_RE = re.compile(
    r"""href=["']([^"']*/download/[^"'?#]+)["']""", re.I)
_BFDL_RE = re.compile(
    r"""https?://bfdl\.link/download/[^"'\s<>\\]+""", re.I)


def _bollyflix_download_sources(html: str, page_url: str) -> list[dict]:
    """The site's only download route, as bridge sources.

    A bollyflix3 post page links only to ``/download/<slug>`` (a relative
    href, which the generic anchor pass drops, and which carries no quality
    label, so it would fail the label gate too). The bridge itself is the
    durable route; _follow_bollyflix_downloads resolves it to bfdl links
    at crawl time.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for href in _BOLLYFLIX_DOWNLOAD_HREF_RE.findall(html or ""):
        absolute = urllib.parse.urljoin(page_url, href.strip())
        if absolute in seen:
            continue
        seen.add(absolute)
        out.append({
            "release_title": "Download",
            "quality": None,
            "playback_type": "download",
            "source_name": "bollyflix",
            "service": "bollyflix",
            "resource_id": _slug_of(absolute),
            "source_url": absolute,
            "final_url": None,
        })
    return out


def _follow_bollyflix_downloads(post: dict, fetch=None) -> int:
    """Resolves each /download/ bridge on a bollyflix post to bfdl links.

    GETs the download page and captures EVERY ``bfdl.link/download/<slug>``
    link it carries (``?v=0`` and ``?v=1`` when both are published — the
    count varies per post, so nothing is assumed). The bfdl URL is the
    bridge to the direct file (6 h signed at the file level, resolved at
    play time); it is stored unverified, never probed. A bridge that fails
    to load simply keeps its bridge source — the post is not failed for it.
    Returns the number of bfdl sources added.
    """
    fetch = fetch or http_get
    added = 0
    for rel in post.get("releases") or []:
        for src in list(rel.get("sources") or []):
            bridge = src.get("source_url") or ""
            if "/download/" not in bridge or "bollyflix" not in (src.get("service") or ""):
                continue
            try:
                status, _final, body = fetch(bridge)
            except Exception:
                continue
            if status != 200 or not body:
                continue
            known = {s.get("source_url") for s in rel.get("sources") or []}
            for link in sorted(set(_BFDL_RE.findall(body))):
                link = link.rstrip("\\")
                if link in known:
                    continue
                known.add(link)
                rel.setdefault("sources", []).append({
                    "source_name": "bfdl.link",
                    "service": "bfdl.link",
                    "resource_id": _slug_of(link),
                    "source_url": link,
                    "final_url": None,
                    "playback_type": "download",
                    "is_temporary": 0,
                    "status": "unverified",
                })
                added += 1
    return added


_IMDB_RATING_RE = re.compile(
    r"""IMDb(?:\s*Rating)?\s*[:–-]?\s*([0-9.]+(?:\s*/\s*10)?)""", re.I)


def _info_fields_from_html(html: str) -> dict:
    """cast / director / duration / release date / IMDb rating off a page.

    B3 (2026-12-09): the shared parser used to drop all five on every row —
    parse_page filled only og:title/poster/synopsis and export_staging
    hard-coded NULLs. The four info-block fields come from
    fast_fetch._extract_info_fields (visible text, then scripts, then
    JSON-LD); the IMDb rating is a local regex in the same shape
    parse_post_metadata uses. A site that carries nothing (hindianimeszone's
    REST posts) keeps NULLs — no invented data.
    """
    fields = fast_fetch._extract_info_fields(html)
    rating = None
    visible = html_mod.unescape(re.sub(r"""<[^>]+>""", " ", html or ""))
    match = _IMDB_RATING_RE.search(visible)
    if match:
        rating = match.group(1).strip()
    fields["imdb_rating"] = rating
    return fields


def parse_page(html: str, page_url: str, site: str,
               config: dict | None = None) -> dict | None:
    """Maps a server-rendered detail page onto the staging post shape."""
    cfg = config or SITES.get(site, {})
    title_raw = _title_from_html(html, site, cfg)
    title = _clean_title(title_raw, site)
    slug = _slug_of(page_url)
    if not title:
        return None
    year = _year_of(title, slug)
    searchable = f"{title} {slug}"
    season = _int_or_none(SEASON_RE, searchable)
    episode = _int_or_none(EPISODE_RE, searchable)
    is_series = bool(SERIES_RE.search(searchable)) or bool(season or episode)
    clean_title = re.sub(r"\s+", " ", YEAR_RE.sub("", title)).strip(" -–|")
    canonical_key = fast_fetch.generate_canonical_key(clean_title, year)
    if not canonical_key or canonical_key == "unknown":
        return None
    synopsis = _meta(html, OG_RE.format(name="description")) or \
        _meta(html, META_RE.format(name="description"))
    poster = _meta(html, OG_RE.format(name="image"))
    genres = [g.strip() for g in TAG_RE.findall(html) if g.strip()]
    genres = list(dict.fromkeys(_strip_tags(g) for g in genres))[:8]
    info = _info_fields_from_html(html)
    languages = [w.title() for w in LANGUAGE_WORDS
                 if re.search(rf"\b{w}\b", searchable, re.I)]
    sources = _sources_from_html(html, page_url, cfg)
    if site == "bollyflix":
        # The post page's only download route is /download/<slug>; the
        # generic anchor pass drops it (relative href, no quality label).
        known = {s["source_url"] for s in sources}
        sources.extend(
            s for s in _bollyflix_download_sources(html, page_url)
            if s["source_url"] not in known)
    if cfg.get("dooplay"):
        known = {s["source_url"] for s in sources}
        sources.extend(s for s in _dooplay_player_sources(html, page_url, cfg)
                       if s["source_url"] not in known)
    if not sources:
        return None
    releases: dict[tuple, dict] = {}
    for src in sources:
        key = (src["quality"], src["playback_type"])
        rel = releases.setdefault(key, {
            "label": src["release_title"] if key not in releases else None,
            "quality": src["quality"],
            "resolution": src["quality"],
            "size_bytes": _size_bytes(src.get("size_text")),
            "season": season if is_series else None,
            "episode": episode if is_series else None,
            "sources": [],
        })
        if rel["label"] is None:
            rel["label"] = src["release_title"]
        rel["sources"].append({
            "source_name": src["source_name"],
            "service": src["service"],
            "resource_id": src["resource_id"],
            "source_url": src["source_url"],
            "final_url": src["final_url"],
            "playback_type": src["playback_type"],
            "is_temporary": 0,
            "status": "unverified",
        })
    return {
        "url": page_url,
        "slug": slug,
        "title": title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "series" if is_series else "movie",
        "season_number": season if is_series else None,
        "seasons": json.dumps([{"season": season, "episodes": []}])
        if is_series and season else None,
        "poster_url": poster or None,
        "genres": ", ".join(genres) if genres else None,
        "synopsis": synopsis or None,
        "imdb_rating": info.get("imdb_rating"),
        "cast_names": info.get("cast_names"),
        "director": info.get("director"),
        "duration": info.get("duration"),
        "release_date": info.get("release_date"),
        "languages": ", ".join(languages) if languages else "Unknown",
        "industry": "Unknown",
        "country": "Unknown",
        "is_18_plus": 1 if _is_adult(title, slug, synopsis) else 0,
        "is_animated": 1 if cfg.get("always_animated") or
        any(w in searchable.lower() for w in ANIMATED_WORDS) else 0,
        "source_site": site,
        "canonical_key": canonical_key,
        "releases": [dict(rel) for rel in releases.values()],
    }


_HAZ_CODEC_RE = re.compile(r"^(x264|x265|hevc|av1|vp9)", re.I)
_HAZ_EPISODE_SPLIT_RE = re.compile(r"<!--\s*Episode\s*(\d+)[^>]*-->", re.I)
_HAZ_DL_HREF_RE = re.compile(
    r"https://002\.hindianimeszone\.com/download1\.php\?code=[^\"'\s]+", re.I)
_HAZ_LANGUAGE_ABBREV = {
    "jap": "Japanese", "eng": "English", "hin": "Hindi", "tam": "Tamil",
    "tel": "Telugu", "mal": "Malayalam", "kan": "Kannada", "kor": "Korean",
    "chi": "Chinese", "fre": "French", "ger": "German", "spa": "Spanish",
    "rus": "Russian",
}
_HAZ_LANGUAGE_DROP = ("fan", "dubbed", "dub", "fandub", "subbed", "sub",
                      "org", "original")


def _normalize_haz_language(token: str) -> str | None:
    """One Language: token -> a language name.

    This site writes "Hindi Fan Dubbed" and "Jap Org" where a language
    name belongs; the qualifiers are dropped and abbreviations expanded.
    """
    words = [w for w in re.split(r"[\s\-]+", (token or "").strip()) if w]
    words = [w for w in words if w.lower() not in _HAZ_LANGUAGE_DROP]
    if not words:
        return None
    name = " ".join(words)
    if name.lower() in _HAZ_LANGUAGE_ABBREV:
        return _HAZ_LANGUAGE_ABBREV[name.lower()]
    return name.title()


def _haz_quality_codec(q: str) -> tuple[str | None, str | None]:
    """'480p+x264' -> ('480p', 'x264'); '1080p+HQ' -> ('1080p', None)."""
    parts = urllib.parse.unquote_plus(q or "").strip().split()
    if not parts:
        return None, None
    quality = parts[0].lower()
    if not QUALITY_RE.search(quality):
        return None, None
    codec = None
    if len(parts) > 1:
        m = _HAZ_CODEC_RE.match(parts[1])
        codec = m.group(1).lower() if m else None
    return quality, codec


def _haz_episode_releases(content: str, season: int | None) -> list[dict]:
    """One release per (episode, quality) from the download1.php links.

    The Quality: line ("480p 720p 1080p") is a list, never a release
    quality — the real quality/codec come from each link's q param.
    The Watch Online link is the series page, not an episode source,
    and the How-to-Download tail carries no gateway link at all.
    """
    releases: list[dict] = []
    chunks = _HAZ_EPISODE_SPLIT_RE.split(content or "")
    pairs = list(zip(chunks[1::2], chunks[2::2]))
    if not pairs:
        # No episode blocks (movie-style post?): every gateway link is
        # its own release with no episode number.
        pairs = [(None, content or "")]
    for ep_text, block in pairs:
        episode = int(ep_text) if ep_text else None
        for href in _HAZ_DL_HREF_RE.findall(html_mod.unescape(block)):
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
            code = (qs.get("code") or [None])[0]
            q = (qs.get("q") or [None])[0]
            quality, codec = _haz_quality_codec(q or "")
            if not quality or not code:
                continue
            qual_label = f"{quality} {codec}" if codec else quality
            label = (f"Episode {episode} [{qual_label}]" if episode
                     else f"Download [{qual_label}]")
            releases.append({
                "label": label,
                "quality": quality,
                "resolution": quality,
                "size_bytes": None,
                "codec": codec,
                "season": season,
                "episode": episode,
                "sources": [{
                    "source_name": "002.hindianimeszone.com",
                    "service": "002.hindianimeszone.com",
                    "resource_id": code,
                    "source_url": href,
                    "final_url": None,
                    "playback_type": "download",
                    "is_temporary": 0,
                    "status": "unverified",
                }],
            })
    return releases


def parse_rest_post(post: dict, site: str,
                    config: dict | None = None) -> dict | None:
    """Maps one WP REST post dict onto the staging post shape.

    No per-post page fetch: title from title.rendered, metadata from the
    content info box (Genre/Language/Synopsis) and the filtered WP
    categories, poster from the validated featured media, releases from
    the per-episode download1.php gateway links (one per quality x codec).
    The content HTML is also run through _info_fields_from_html — the
    site's posts carry no info block, so those fields stay NULL unless a
    post happens to carry them; the post date is a publish date, never a
    release year.
    """
    cfg = config or SITES.get(site, {})
    raw_title = (post.get("title") or {}).get("rendered") or ""
    post_url = post.get("link") or ""
    title = _clean_title(raw_title, site)
    slug = _slug_of(post_url) or (post.get("slug") or "")
    if not title:
        return None
    year = _year_of(title, slug)
    searchable = f"{title} {slug}"
    season = _int_or_none(SEASON_RE, searchable)
    is_series = bool(SERIES_RE.search(searchable)) or bool(season)
    clean_title = re.sub(r"\s+", " ", YEAR_RE.sub("", title)).strip(" -–|")
    canonical_key = fast_fetch.generate_canonical_key(clean_title, year)
    if not canonical_key or canonical_key == "unknown":
        return None
    labels = wp_rest.post_labels(post)
    genres = wp_rest.genres_from_post(post)
    poster = wp_rest.poster_from_post(post)
    synopsis = wp_rest.synopsis_from_post(post)
    if synopsis:
        # The story value runs into the first episode block ("Episode 1
        # Multi Audio") before the Watch Online stop; cut that tail.
        synopsis = re.sub(r"\s+Episode\s+\d+.*$", "", synopsis,
                          flags=re.S).strip() or None
    langs: list[str] = []
    # labels["languages"] is one string in wp_rest (moviesdrive reads it
    # as such); split it here on the same separators _split_list uses.
    for token in re.split(r"[,/|+]|\s+and\s+", labels.get("languages") or ""):
        name = _normalize_haz_language(token)
        if name and name not in langs:
            langs.append(name)
    languages = ", ".join(langs) if langs else "Unknown"
    content = (post.get("content") or {}).get("rendered") or ""
    releases = _haz_episode_releases(content, season if is_series else None)
    if not releases:
        return None
    info = _info_fields_from_html(content)
    return {
        "url": post_url,
        "slug": slug,
        "title": title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "series" if is_series else "movie",
        "season_number": season if is_series else None,
        "seasons": json.dumps([{"season": season, "episodes": []}])
        if is_series and season else None,
        "poster_url": poster or None,
        "genres": ", ".join(genres) if genres else None,
        "synopsis": synopsis or None,
        "imdb_rating": info.get("imdb_rating"),
        "cast_names": info.get("cast_names"),
        "director": info.get("director"),
        "duration": info.get("duration"),
        "release_date": info.get("release_date"),
        "languages": languages,
        "industry": "Unknown",
        "country": "Unknown",
        "is_18_plus": 1 if _is_adult(title, slug, synopsis) else 0,
        "is_animated": 1 if cfg.get("always_animated") or
        any(w in searchable.lower() for w in ANIMATED_WORDS) else 0,
        "source_site": site,
        "canonical_key": canonical_key,
        "releases": releases,
    }


def export_staging(db_path: Path | str, site: str, posts: list[dict]) -> dict:
    out = {"posts_written": 0, "releases_written": 0, "sources_written": 0,
           "skipped": 0}
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        for post in posts:
            if not post or not post.get("clean_title") or not post.get("canonical_key"):
                out["skipped"] += 1
                continue
            conn.execute(
                """
                INSERT INTO posts (
                    canonical_key, title, clean_title, year, media_type, poster_url,
                    imdb_rating, synopsis, genres, director, cast_names, duration,
                    release_date, languages, industry, country, seasons, url, slug,
                    is_18_plus, is_animated, source_site, raw_meta
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_key) DO UPDATE SET
                    title = excluded.title,
                    clean_title = excluded.clean_title,
                    year = excluded.year,
                    media_type = excluded.media_type,
                    poster_url = COALESCE(excluded.poster_url, posts.poster_url),
                    imdb_rating = COALESCE(excluded.imdb_rating, posts.imdb_rating),
                    synopsis = COALESCE(excluded.synopsis, posts.synopsis),
                    genres = COALESCE(excluded.genres, posts.genres),
                    director = COALESCE(excluded.director, posts.director),
                    cast_names = COALESCE(excluded.cast_names, posts.cast_names),
                    duration = COALESCE(excluded.duration, posts.duration),
                    release_date = COALESCE(excluded.release_date, posts.release_date),
                    languages = COALESCE(excluded.languages, posts.languages),
                    seasons = COALESCE(excluded.seasons, posts.seasons),
                    url = excluded.url,
                    slug = excluded.slug,
                    is_18_plus = MAX(excluded.is_18_plus, posts.is_18_plus),
                    is_animated = MAX(excluded.is_animated, posts.is_animated),
                    scraped_at = CURRENT_TIMESTAMP
                """,
                (post["canonical_key"], post["title"], post["clean_title"],
                 post.get("year"), post.get("content_type") or "movie",
                 post.get("poster_url"), post.get("imdb_rating"),
                 post.get("synopsis"), post.get("genres"),
                 post.get("director"), post.get("cast_names"),
                 post.get("duration"), post.get("release_date"),
                 post.get("languages"), post.get("industry") or "Unknown",
                 post.get("country") or "Unknown", post.get("seasons"),
                 post["url"], post.get("slug"), post.get("is_18_plus", 0),
                 post.get("is_animated", 0), site,
                 json.dumps({"sitemap_loc": post["url"]})),
            )
            out["posts_written"] += 1
            conn.execute(
                "DELETE FROM releases WHERE post_canonical_key = ? AND origin_url = ?",
                (post["canonical_key"], post["url"]),
            )
            for rel in post.get("releases") or []:
                cur = conn.execute(
                    """
                    INSERT INTO releases (
                        post_canonical_key, label, quality, resolution, size_bytes,
                        codec, season_number, episode_number, audio_languages,
                        bridge_url, origin_url
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (post["canonical_key"], rel.get("label"), rel.get("quality"),
                     rel.get("resolution"), rel.get("size_bytes"),
                     rel.get("codec"), rel.get("season"),
                     rel.get("episode"), post.get("languages"), post["url"]),
                )
                out["releases_written"] += 1
                for src in rel.get("sources") or []:
                    conn.execute(
                        """
                        INSERT INTO sources (
                            release_id, source_name, service, resource_id,
                            source_url, final_url, playback_type, status,
                            is_temporary, quality
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cur.lastrowid, src["source_name"], src["service"],
                         src["resource_id"], src["source_url"], src["final_url"],
                         src["playback_type"], src["status"],
                         src["is_temporary"], rel.get("quality")),
                    )
                    out["sources_written"] += 1
            conn.execute(
                """
                INSERT INTO sitemap_cache (loc, slug, scraped) VALUES (?, ?, 1)
                ON CONFLICT(loc) DO UPDATE SET scraped = 1, error_count = 0
                """,
                (post["url"], post.get("slug")),
            )
        conn.commit()
    finally:
        conn.close()
    return out


def parse_sitemap(text: str) -> list[tuple[str, str | None]]:
    out = []
    for loc, lastmod in re.findall(
            r"<loc>\s*(.*?)\s*</loc>(?:\s*<lastmod>\s*(.*?)\s*</lastmod>)?",
            text or "", re.I | re.S):
        out.append((_unwrap_cdata(loc.strip()), _unwrap_cdata(lastmod.strip()) or None))
    return out


def _unwrap_cdata(value: str) -> str:
    """All-in-One-SEO wraps <loc> in CDATA; Yoast does not."""
    m = re.fullmatch(r"<!\[CDATA\[(.*?)\]\]>", value or "", re.S)
    return html_mod.unescape(m.group(1) if m else value)


def _enumerate(site: str, cfg: dict,
               verbose: bool = True) -> tuple[list, dict, int]:
    """Sitemap walk + REST seed -> (locs, by_loc, rest_seeded).

    locs entries are [loc, lastmod, raw_json]: the REST seed backfills
    raw_json so crawl can parse without a per-post page fetch.
    """
    exclude = re.compile(cfg["exclude"], re.I)
    pending = list(cfg["sitemaps"])
    seen: set[str] = set()
    locs: list[list] = []
    by_loc: dict[str, list] = {}
    depth = 0
    while pending and depth < 3:
        nxt = []
        for url in pending:
            status, final, text = http_get(url)
            if status != 200:
                if verbose:
                    print(f"[!] [{site}] sitemap {url} -> {status}", flush=True)
                continue
            entries = parse_sitemap(text)
            children = [loc for loc, _ in entries if loc.lower().endswith((".xml", ".xml.gz"))]
            if children:
                nxt.extend(children)
                continue
            for loc, lastmod in entries:
                if loc in seen or loc.rstrip("/") == cfg["base"].rstrip("/"):
                    continue
                if exclude.search(loc):
                    continue
                seen.add(loc)
                entry = [loc, lastmod, None]
                locs.append(entry)
                by_loc[loc] = entry
        pending = nxt
        depth += 1
    rest_seeded = _seed_rest(cfg, exclude, seen, by_loc, locs, site, verbose)
    _seed_listing_pages(cfg, exclude, seen, by_loc, locs, site, verbose)
    return locs, by_loc, rest_seeded


def sync_catalog(site: str, db_path: Path | str, config: dict | None = None,
                 verbose: bool = True, base_url: str | None = None,
                 registry_path: str | Path | None = None) -> int:
    cfg = config or _resolved_config(site, base_url, registry_path)
    locs, by_loc, rest_seeded = _enumerate(site, cfg, verbose)
    if not locs and not config and base_url is None:
        # The registry base answered nothing: the domain may have moved
        # since the registry was last verified. Probe once and re-enumerate
        # on the fresh base, mirroring the wired importers.
        fresh = resolve_if_dead(site, registry_path)
        if fresh and fresh.rstrip("/") != cfg["base"].rstrip("/"):
            cfg = _resolved_config(site, fresh, registry_path)
            locs, by_loc, rest_seeded = _enumerate(site, cfg, verbose)
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        known = {r[0] for r in conn.execute("SELECT loc FROM sitemap_cache")}
        fresh = [(loc, lm) for loc, lm, _ in locs if loc not in known]
        conn.executemany(
            "INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json)"
            " VALUES (?, ?, ?, 0, ?)"
            " ON CONFLICT(loc) DO UPDATE SET"
            " raw_json = COALESCE(excluded.raw_json, sitemap_cache.raw_json)",
            [(loc, lm, _slug_of(loc), raw) for loc, lm, raw in locs])
        conn.commit()
    finally:
        conn.close()
    if verbose:
        print(f"[*] [{site}] catalog total={len(locs)} new={len(fresh)}"
              f" rest={rest_seeded}", flush=True)
    return len(fresh)


# ---------------------------------------------------------------------------
# llms.txt harvest (robots re-check 2026-12-09, §2 F13 — animeworld)
# ---------------------------------------------------------------------------
#
# /llms.txt is a markdown catalog dump: "# Anime World", a "## Posts"
# section of `- [title](url): synopsis` lines (895 — the same 895 posts
# WP-JSON reports), then a "## Pages" section (10 site pages: polls,
# watchlist, language landings, DMCA, home). Only the Posts section is
# seeded: the Pages are site pages, not posts. Each seeded row carries
# raw_json {"title", "synopsis", "source": "llms.txt"} so the
# title/metadata harvest needs no page fetch. Guide-only sites stay
# guide-only: this seeds locs, never a download path.

_LLMS_ENTRY_RE = re.compile(
    r"""^-\s*\[(.*?)\]\((https?://[^)\s]+)\)(?::\s*(.*))?$""")
_LLMS_HEADING_RE = re.compile(r"""^##\s+(.*?)\s*$""")


def parse_llms_txt(text: str) -> dict:
    """Parse an llms.txt dump into {"posts": [...], "pages": [...]}.

    Each entry is {"title", "url", "synopsis"} — synopsis "" when the
    line carries none. Lines outside the Posts/Pages sections (title,
    blockquote, generator comment) are ignored; a malformed list line
    is dropped, never guessed at.
    """
    out = {"posts": [], "pages": []}
    section = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        heading = _LLMS_HEADING_RE.match(line)
        if heading:
            name = heading.group(1).strip().lower()
            section = "posts" if name == "posts" else (
                "pages" if name == "pages" else None)
            continue
        if section is None or not line.startswith("- ["):
            continue
        m = _LLMS_ENTRY_RE.match(line)
        if not m:
            continue
        out[section].append({
            "title": html_mod.unescape(m.group(1)).strip(),
            "url": m.group(2).strip(),
            "synopsis": html_mod.unescape(m.group(3)).strip() if m.group(3) else "",
        })
    return out


def sync_llms(site: str, db_path: Path | str, config: dict | None = None,
              verbose: bool = True, base_url: str | None = None,
              registry_path: str | Path | None = None) -> int:
    """Seed sitemap_cache from a site's /llms.txt dump (Posts only).

    Returns the number of NEW rows. A site with no "llms" config, or a
    non-200 fetch, returns 0 — never a raise. A loc already queued keeps
    its row; only its raw_json is backfilled when missing.
    """
    cfg = config or _resolved_config(site, base_url, registry_path)
    llms_url = cfg.get("llms")
    if not llms_url:
        if verbose:
            print(f"[!] [{site}] no llms.txt configured", flush=True)
        return 0
    status, _final, text = http_get(llms_url)
    if status != 200 or not text:
        if verbose:
            print(f"[!] [{site}] llms.txt {llms_url} -> {status}", flush=True)
        return 0
    parsed = parse_llms_txt(text)
    posts = parsed["posts"]
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        known = {r[0] for r in conn.execute("SELECT loc FROM sitemap_cache")}
        fresh = [(p["url"], None, _slug_of(p["url"]),
                  json.dumps({"title": p["title"], "synopsis": p["synopsis"],
                              "source": "llms.txt"}, ensure_ascii=False))
                 for p in posts if p["url"] not in known]
        conn.executemany(
            "INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, raw_json)"
            " VALUES (?, ?, ?, 0, ?)"
            " ON CONFLICT(loc) DO UPDATE SET"
            " raw_json = COALESCE(excluded.raw_json, sitemap_cache.raw_json)",
            fresh)
        conn.commit()
    finally:
        conn.close()
    if verbose:
        print(f"[*] [{site}] llms.txt posts={len(posts)}"
              f" pages_skipped={len(parsed['pages'])} new={len(fresh)}",
              flush=True)
    return len(fresh)


def _seed_rest(cfg: dict, exclude: re.Pattern, seen: set[str],
               by_loc: dict[str, list], locs: list[list], site: str,
               verbose: bool) -> int:
    """Seeds the queue from the open WP REST route when no post sitemap exists.

    Fetches the full post (with _embedded) and stores it as raw_json, so
    crawl can parse without a per-post page fetch. A loc already queued
    from a sitemap gets its raw_json backfilled, not a second row.
    """
    rest = cfg.get("rest")
    if not rest:
        return 0
    cats = cfg.get("rest_categories")
    extra = f"&categories={cats}" if cats else ""
    url = f"{rest}?per_page=100&page=1&_embed=1{extra}"
    status, _final, text, headers = _http_get_full(url)
    if status != 200:
        if verbose:
            print(f"[!] [{site}] REST {rest} -> {status}", flush=True)
        return 0
    try:
        pages = int(headers.get("x-wp-totalpages") or 1)
    except ValueError:
        pages = 1
    added = 0
    for page in range(1, pages + 1):
        if page > 1:
            time.sleep(0.3)
            status, _final, text, _headers = _http_get_full(
                f"{rest}?per_page=100&page={page}&_embed=1{extra}")
            if status != 200:
                if verbose:
                    print(f"[!] [{site}] REST page {page} -> {status}", flush=True)
                break
        try:
            items = json.loads(text)
        except json.JSONDecodeError:
            break
        for item in items if isinstance(items, list) else []:
            loc = (item or {}).get("link")
            if not loc or exclude.search(loc):
                continue
            raw = json.dumps(item)
            if loc in by_loc:
                by_loc[loc][2] = raw
                continue
            seen.add(loc)
            entry = [loc, None, raw]
            locs.append(entry)
            by_loc[loc] = entry
            added += 1
    return added


def _seed_listing_pages(cfg: dict, exclude: re.Pattern, seen: set[str],
                        by_loc: dict[str, list], locs: list[list], site: str,
                        verbose: bool) -> int:
    """Seeds the queue from paginated listing pages (Next.js sites).

    ``cfg["listing_pages"]`` is ``{"path_prefix": "/movie/",
    "max_pages": 500}``: page 1 is the base itself, page N >= 2 is
    ``{base}/?page=N``. Every href under ``{base}{path_prefix}`` on a page
    is a post. Stops after two consecutive pages add nothing new (the tail
    past the last page is empty or repeats), so an unknown total needs no
    count up front. A non-200 page ends the walk: page 1 failing means the
    base itself is down, and a later failure means the pagination ended.
    """
    spec = cfg.get("listing_pages")
    if not spec:
        return 0
    base = (cfg.get("base") or "").rstrip("/")
    prefix = spec.get("path_prefix") or "/"
    max_pages = int(spec.get("max_pages") or 500)
    added = 0
    empty_streak = 0
    for page in range(1, max_pages + 1):
        url = base + "/" if page == 1 else f"{base}/?page={page}"
        status, _final, text = http_get(url)
        if status != 200:
            if verbose:
                print(f"[!] [{site}] listing {url} -> {status}", flush=True)
            break
        fresh: set[str] = set()
        for href in re.findall(r"""href=["']([^"']+)["']""", text or "", re.I):
            absolute = urllib.parse.urljoin(base + "/", href.strip())
            if not absolute.startswith(base + prefix):
                continue
            if exclude.search(absolute):
                continue
            fresh.add(absolute.rstrip("/"))
        new = sorted(u for u in fresh if u not in seen)
        if not new:
            empty_streak += 1
            if empty_streak >= 2:
                break
            continue
        empty_streak = 0
        for loc in new:
            seen.add(loc)
            entry = [loc, None, None]
            locs.append(entry)
            by_loc[loc] = entry
            added += 1
    if verbose and added:
        print(f"[*] [{site}] listing pages: {added} post URLs", flush=True)
    return added


def _bump(db_path: Path, loc: str, note: str, *, park: bool = False) -> None:
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        row = conn.execute(
            "SELECT scraped, error_count, raw_json FROM sitemap_cache WHERE loc = ?",
            (loc,)).fetchone()
        count = (row[1] or 0) + 1 if row else 1
        scraped = -1 if park or count >= MAX_SCRAPE_ATTEMPTS else (
            2 if row and row[0] in (0, 2) else 0)
        payload = {}
        if row and row[2]:
            try:
                payload = json.loads(row[2])
            except (json.JSONDecodeError, TypeError):
                payload = {}
        payload.setdefault("failures", []).append({"attempt": count, "kind": note})
        payload["last_note"] = note
        conn.execute(
            "UPDATE sitemap_cache SET scraped = ?, error_count = ?, raw_json = ?"
            " WHERE loc = ?", (scraped, count, json.dumps(payload), loc))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# hindidubbedmovies trembed hop (measured 2026-12-09)
# ---------------------------------------------------------------------------

_TREMBED_RE = re.compile(r"https?://[^\"'\s<>]*[?&]trembed=\d+[^\"'\s<>]*", re.I)
_HDM_SEASON_HREF_RE = re.compile(r"href=[\"']([^\"']*/season/[^\"']*)[\"']", re.I)
_HDM_EPISODE_HREF_RE = re.compile(r"href=[\"']([^\"']*/episode/[^\"']*)[\"']", re.I)
_HDM_SEASON_NUM_RE = re.compile(r"/season/[^/]*[-_](\d+)/?$", re.I)
_HDM_EP_NUM_RE = re.compile(r"episode[-_ ]?(\d+)", re.I)
_HDM_MAX_SEASONS = 10
_HDM_MAX_EPISODES = 200


def _hdm_trembed_urls(html: str) -> list[str]:
    """Every `?trembed=` URL on the page, in order, deduped."""
    urls: list[str] = []
    for match in _TREMBED_RE.finditer(html or ""):
        url = html_mod.unescape(match.group(0)).strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def _hdm_inner_players(html: str) -> list[str]:
    """Inner iframe srcs on a fetched trembed page (the real player)."""
    players: list[str] = []
    for tag in IFRAME_TAG_RE.findall(html or ""):
        for match in SRC_ATTR_RE.finditer(tag):
            src = html_mod.unescape(_attr_value(match)).strip()
            if not src or src in ("about:blank", "#"):
                continue
            if not src.startswith(("http://", "https://", "//")):
                continue
            if src.startswith("//"):
                src = "https:" + src
            if any(h in src for h in AD_HOSTS + TRAILER_HOSTS):
                continue
            if src not in players:
                players.append(src)
    return players


def _hdm_follow_trembed(html: str, page_url: str, base: str | None = None,
                        fetch=None) -> list[dict]:
    """Follow hindidubbedmovies trembed iframes to the players they embed.

    Returns [{"player_url", "season", "episode"}]. Movies: the page's own
    trembed iframes. Series: the page links /season/ pages, each links
    /episode/ pages, each episode page carries its own trembed chain.
    The inner player varies per title (vidsrcme.su on the Maidaan sample),
    so whatever the trembed page embeds is captured — nothing is
    hardcoded. A failed hop is skipped, never fatal: the trembed iframe
    itself is already banked by parse_page. ``fetch`` is
    ``(url) -> (status, final, body)``; the default is :func:`http_get`.
    """
    if fetch is None:
        fetch = http_get
    out: list[dict] = []
    seen: set[str] = set()

    def _from_trembeds(page_html: str, season, episode):
        for trembed in _hdm_trembed_urls(page_html):
            try:
                status, _final, body = fetch(trembed)
            except Exception:
                continue
            if status != 200 or not body:
                continue
            for player in _hdm_inner_players(body):
                if player in seen:
                    continue
                seen.add(player)
                out.append({"player_url": player, "season": season,
                            "episode": episode})

    _from_trembeds(html, None, None)
    base_host = urllib.parse.urlsplit(base or page_url).hostname or ""
    season_urls: list[str] = []
    for href in _HDM_SEASON_HREF_RE.findall(html or ""):
        url = urllib.parse.urljoin(page_url, html_mod.unescape(href))
        if urllib.parse.urlsplit(url).hostname != base_host:
            continue
        if url not in season_urls:
            season_urls.append(url)
    for season_url in season_urls[:_HDM_MAX_SEASONS]:
        season_m = _HDM_SEASON_NUM_RE.search(
            urllib.parse.urlsplit(season_url).path)
        season = int(season_m.group(1)) if season_m else None
        try:
            status, _final, season_body = fetch(season_url)
        except Exception:
            continue
        if status != 200 or not season_body:
            continue
        ep_urls: list[str] = []
        for href in _HDM_EPISODE_HREF_RE.findall(season_body):
            url = urllib.parse.urljoin(season_url, html_mod.unescape(href))
            if urllib.parse.urlsplit(url).hostname != base_host:
                continue
            if url not in ep_urls:
                ep_urls.append(url)
        for ep_url in ep_urls[:_HDM_MAX_EPISODES]:
            ep_m = _HDM_EP_NUM_RE.search(ep_url)
            episode = int(ep_m.group(1)) if ep_m else None
            try:
                status, _final, ep_body = fetch(ep_url)
            except Exception:
                continue
            if status != 200 or not ep_body:
                continue
            _from_trembeds(ep_body, season, episode)
    return out


def _attach_hdm_players(post: dict, players: list[dict]) -> int:
    """Add followed trembed players as iframe sources on the post.

    A player with no episode number joins the release that already holds
    the trembed iframe (same quality None + iframe); an episode player
    gets its own release so its episode number is kept. Returns how many
    player sources were added.
    """
    if not players:
        return 0
    releases = post.setdefault("releases", [])
    added = 0
    for entry in players:
        player = entry["player_url"]
        # Already banked on this post (a rescue-built post followed by the
        # crawl attach, or the same player behind two trembed ids)?
        if any(s.get("source_url") == player for rel in releases
               for s in rel.get("sources") or []):
            continue
        host = urllib.parse.urlsplit(player).hostname or "embed"
        episode = entry.get("episode")
        season = entry.get("season")
        target = None
        if episode is None:
            for rel in releases:
                if rel.get("quality") is None and any(
                        s.get("playback_type") == "iframe"
                        for s in rel.get("sources") or []):
                    target = rel
                    break
        if target is None:
            target = {
                "label": (f"Episode {episode} [Watch online]" if episode
                          else "Watch online"),
                "quality": None, "resolution": None, "size_bytes": None,
                "season": season, "episode": episode, "sources": [],
            }
            releases.append(target)
        target["sources"].append({
            "source_name": host, "service": host, "resource_id": None,
            "source_url": player, "final_url": None,
            "playback_type": "iframe", "is_temporary": 0,
            "status": "unverified",
        })
        added += 1
    return added


def _hdm_post_from_players(body: str, page_url: str, site: str,
                           cfg: dict, players: list[dict]) -> dict | None:
    """A post for a page parse_page declined (no server-rendered source)
    whose trembed chain still yields players — a series page, which links
    seasons and episodes but carries no player itself. Title and year come
    from the page exactly as parse_page derives them; the releases come
    from the followed players, one per episode."""
    title_raw = _title_from_html(body, site, cfg)
    title = _clean_title(title_raw, site)
    slug = _slug_of(page_url)
    if not title:
        return None
    year = _year_of(title, slug)
    searchable = f"{title} {slug}"
    season = _int_or_none(SEASON_RE, searchable)
    episode = _int_or_none(EPISODE_RE, searchable)
    # Episode players imply a series even when the page title never says
    # so (a bare series name with a /season/ link).
    is_series = (bool(SERIES_RE.search(searchable)) or bool(season or episode)
                 or any(p.get("season") or p.get("episode") for p in players))
    clean_title = re.sub(r"\s+", " ", YEAR_RE.sub("", title)).strip(" -–|")
    canonical_key = fast_fetch.generate_canonical_key(clean_title, year)
    if not canonical_key or canonical_key == "unknown":
        return None
    synopsis = _meta(body, OG_RE.format(name="description")) or \
        _meta(body, META_RE.format(name="description"))
    poster = _meta(body, OG_RE.format(name="image"))
    post = {
        "url": page_url,
        "slug": slug,
        "title": title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "series" if is_series else "movie",
        "season_number": season if is_series else None,
        "seasons": json.dumps([{"season": season, "episodes": []}])
        if is_series and season else None,
        "poster_url": poster or None,
        "genres": None,
        "synopsis": synopsis or None,
        "languages": "Unknown",
        "industry": "Unknown",
        "country": "Unknown",
        "is_18_plus": 1 if _is_adult(title, slug, synopsis) else 0,
        "is_animated": 0,
        "source_site": site,
        "canonical_key": canonical_key,
        "releases": [],
    }
    _attach_hdm_players(post, players)
    return post if post["releases"] else None


def crawl(site: str, db_path: Path | str, limit: int | None = None,
          delay: float = 0.5, verbose: bool = True,
          base_url: str | None = None,
          registry_path: str | Path | None = None,
          fetcher=None) -> dict:
    global STOP_REQUESTED
    STOP_REQUESTED = False
    _RATE_LIMITED.clear()
    cfg = _resolved_config(site, base_url, registry_path)
    db_path = Path(db_path)
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        rows = conn.execute(
            "SELECT loc, raw_json FROM sitemap_cache WHERE scraped IN (0, 2)"
            " OR (scraped = -1 AND error_count < ?) ORDER BY rowid",
            (MAX_SCRAPE_ATTEMPTS,)).fetchall()
    finally:
        conn.close()
    if limit:
        rows = rows[:limit]
    totals = {"pages": 0, "posts": 0, "releases": 0, "sources": 0,
              "not_indexable": 0, "failed": 0, "paused_rate_limit": 0,
              "declined_by_reason": {}}
    if verbose:
        print(f"[*] [{site}] {len(rows)} pages pending", flush=True)
    for loc, raw_json in rows:
        if STOP_REQUESTED:
            break
        if _RATE_LIMITED.is_set():
            totals["paused_rate_limit"] += 1
            continue
        post = None
        if raw_json:
            # WP REST post stored at sync: parse it, no page fetch.
            try:
                post = parse_rest_post(json.loads(raw_json), site, config=cfg)
            except (json.JSONDecodeError, TypeError, AttributeError):
                post = None
        if post is not None:
            written = export_staging(db_path, site, [post])
            totals["posts"] += written["posts_written"]
            totals["releases"] += written["releases_written"]
            totals["sources"] += written["sources_written"]
            totals["pages"] += 1
            if verbose and totals["pages"] % 20 == 0:
                print(f"    ... {totals['pages']} pages, {totals['posts']} posts,"
                      f" {totals['sources']} sources", flush=True)
            continue
        time.sleep(delay)
        status, final, body = (fetcher or http_get)(loc)
        totals["pages"] += 1
        if status == RATE_LIMIT_STATUS:
            _RATE_LIMITED.set()
            _bump(db_path, loc, "rate-limited")
            totals["failed"] += 1
            continue
        if status == 0:
            _bump(db_path, loc, "transport")
            totals["failed"] += 1
            continue
        if status in (404, 410, 451):
            _bump(db_path, loc, f"http-{status}", park=True)
            totals["not_indexable"] += 1
            totals["declined_by_reason"][f"http-{status}"] = \
                totals["declined_by_reason"].get(f"http-{status}", 0) + 1
            continue
        if status != 200:
            _bump(db_path, loc, f"http-{status}")
            totals["failed"] += 1
            continue
        try:
            post = parse_page(body, final or loc, site, config=cfg)
        except RateLimited:
            _RATE_LIMITED.set()
            _bump(db_path, loc, "rate-limited")
            totals["failed"] += 1
            continue
        if post is None:
            if site == "hindidubbedmovies":
                # A series page carries no player itself, so parse_page
                # declines it — but its season/episode chain may still
                # yield players. Follow the chain before parking the row.
                try:
                    players = _hdm_follow_trembed(
                        body, final or loc, cfg.get("base"),
                        fetch=fetcher or http_get)
                    if players:
                        post = _hdm_post_from_players(
                            body, final or loc, site, cfg, players)
                except Exception:
                    post = None
            if post is None:
                _bump(db_path, loc, "no-playable-object", park=True)
                totals["not_indexable"] += 1
                totals["declined_by_reason"]["no-playable-object"] = \
                    totals["declined_by_reason"].get("no-playable-object", 0) + 1
                continue
        if site == "bollyflix":
            # Resolve each /download/ bridge to its bfdl links before
            # staging, so the post carries the site's only download route.
            _follow_bollyflix_downloads(post)
        if site == "hindidubbedmovies" and post is not None:
            # The trembed iframe is banked by parse_page; follow it one
            # hop to the player it embeds (and, for series, the season /
            # episode chain). Best-effort: a failed hop never loses the
            # post — the trembed bridge stays.
            try:
                players = _hdm_follow_trembed(
                    body, final or loc, cfg.get("base"),
                    fetch=fetcher or http_get)
                _attach_hdm_players(post, players)
            except Exception:
                pass
        written = export_staging(db_path, site, [post])
        totals["posts"] += written["posts_written"]
        totals["releases"] += written["releases_written"]
        totals["sources"] += written["sources_written"]
        if verbose and totals["pages"] % 20 == 0:
            print(f"    ... {totals['pages']} pages, {totals['posts']} posts,"
                  f" {totals['sources']} sources", flush=True)
    if verbose:
        paused = " paused=rate-limited" if _RATE_LIMITED.is_set() else ""
        print(f"[✓] [{site}] pages={totals['pages']} posts={totals['posts']}"
              f" releases={totals['releases']} sources={totals['sources']}"
              f" not-indexable={totals['not_indexable']}"
              f" failed={totals['failed']}{paused}", flush=True)
        if totals["declined_by_reason"]:
            print(f"    [{site}] declined as: " + ", ".join(
                f"{k}={v}" for k, v in totals["declined_by_reason"].items()),
                flush=True)
    return totals


def stats(site: str, db_path: Path | str) -> dict:
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        ensure_schema(conn)
        return {
            "sitemap": conn.execute("SELECT COUNT(*) FROM sitemap_cache").fetchone()[0],
            "queued": conn.execute(
                "SELECT COUNT(*) FROM sitemap_cache WHERE scraped IN (0, 2)").fetchone()[0],
            "parked": conn.execute(
                "SELECT COUNT(*) FROM sitemap_cache WHERE scraped = -1").fetchone()[0],
            "posts": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
            "adult": conn.execute(
                "SELECT COUNT(*) FROM posts WHERE is_18_plus = 1").fetchone()[0],
            "releases": conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0],
            "sources": conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
        }
    finally:
        conn.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WordPress-family staging importer")
    parser.add_argument("site", choices=sorted(SITES))
    parser.add_argument("command", choices=("sync", "crawl", "stats", "llms"))
    parser.add_argument("--db", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--base-url", default=None,
                        help="fetch from this base instead of the registry's")
    parser.add_argument("--registry", default=None,
                        help="path to domain_registry.json (default: repo copy)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    db = Path(args.db) if args.db else SITES[args.site]["db"]
    if args.command == "sync":
        sync_catalog(args.site, db, verbose=not args.quiet,
                     base_url=args.base_url, registry_path=args.registry)
    elif args.command == "llms":
        sync_llms(args.site, db, verbose=not args.quiet,
                  base_url=args.base_url, registry_path=args.registry)
    elif args.command == "crawl":
        crawl(args.site, db, limit=args.limit, delay=args.delay,
              verbose=not args.quiet, base_url=args.base_url,
              registry_path=args.registry)
    else:
        print(json.dumps(stats(args.site, db), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
