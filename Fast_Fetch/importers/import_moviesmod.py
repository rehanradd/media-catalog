#!/usr/bin/env python3
"""import_moviesmod.py — staging importer for MoviesMod
(https://moviesmod.free). No importer existed before this file.

Measured live from Frankfurt on 2026-12-09:

* `sitemap_index.xml` names 26 sub-sitemaps; the `post-sitemap*.xml` files
  hold ~998 `download-` posts each (21,863 total per the audit). WP-JSON is
  401 (auth required, not chased). `/llms.txt` is 34 lines of mostly tag
  links — not an enumeration route; the sitemap is.
* A post title carries the per-quality sizes in line:
  `480p [30MB] || 720p [50MB] || 1080p [100MB]`, plus IMDb links, ESubs/MSubs
  flags, multi-audio labels (Dual/Multi, Hindi-Turkish/Korean) and episode
  counts (`[E144 Added]`).
* One `links.modpro.blog/archives/<id>` bridge per quality, in document
  order, with the quality + size in the text right before the anchor. The
  modpro page is a per-quality hub with five server buttons: two thenaukriadda
  "Fast Google Drive Links", one gdrivepro "G-Drive Direct Links", one
  thenaukriadda "OneDrive Direct Download", one urlflix "Other Storage Server
  Links (Mirror Links)".
* urlflix IS headlessly resolvable: `GET urlflix.xyz/gets/<id>` 302s to
  `/views/<code>`, whose page lists the real file links (anonfiles, bayfiles,
  dropapk, gofile, racaty, ...). This importer follows it and stores every
  file link as a source.
* Series posts do NOT use `links.modpro.blog`: they carry
  `episodes.modpro.blog/archives/<id>` hubs — one "Episode Links" hub and
  one "Batch/Zip File" hub per quality (measured 2026-12-10 on Diagnosis
  S1: 4 hubs, 2 per quality). An episode hub lists one thenaukriadda link
  per episode ("Episode N", each a distinct sid) plus one "All Episodes
  Batch" sid; a batch hub lists the batch sid plus "Fast Server 1/2
  (G-Drive)" thenaukriadda buttons. The "our comment section" link is the
  modpro hub's own sid, not an episode, and is skipped. This importer
  follows both hub kinds and stores one release per episode plus one batch
  release per hub; thenaukriadda sids are stored unverified (see below).
* thenaukriadda is NOT headlessly resolvable past hop 2: `GET ?sid=` returns
  a "Please wait..." auto-POST form; POSTing `_lp_http` returns the blog
  homepage with `_lp_http2/_lp_token/_lp_chain/_lp_hop_index`; POSTing those
  lands on a WordPress blog post with no protector form and no file link in
  static HTML. The sid link is stored as an unverified bridge with that chain
  recorded in raw_meta; no final URL is invented. A browser/JS step is needed
  to finish the follow.
* gdrivepro.xyz is DEAD (domain-for-sale parking page, verified 9 Dec 2026):
  its button is stored with status `dead`, never followed.
* The final file behind thenaukriadda is therefore one hop short of proven
  for the GDrive/OneDrive buttons; the urlflix mirror finals ARE captured.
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

SITE = "moviesmod"
BASE_URL = "https://moviesmod.free"
SITEMAP_INDEX_URL = "https://moviesmod.free/sitemap_index.xml"
DEFAULT_DB_PATH = Path("/home/ubuntu/radd-stream-data/moviesmod.db")
SERVICE_MODPRO = "modpro"
SERVICE_THENAUKRIADDA = "thenaukriadda"
SERVICE_URLFLIX = "urlflix"
SERVICE_GDRIVEPRO = "gdrivepro"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

SITEMAP_TIMEOUT = 60
PAGE_TIMEOUT = 60
# The modpro hubs (links./episodes.) answer 429 on bursts — measured
# 2026-12-10: a 50-post sample at 4 workers / 0.4 s delay 429'd 117 of
# 138 hub fetches, thinning releases to the bridge alone and zeroing
# series posts (their only route is the episodes hub). The limit clears
# within seconds (a lone hub fetch 200s right after), so a hub fetch
# retries a 429 with backoff instead of banking the thin row. A second
# measurement (40 fetches at 1/s, crawl stopped) shows the bucket holds
# ~6 requests per ~10 s window (first 429 on #6, Retry-After 1–10 s),
# so hub attempts are also paced globally to stay under it. The refill
# is ~1 request per 2.3 s (17/40 succeeded at 1/s), so the interval sits
# just above it; 1.7 s still 429'd constantly under the crawl's own load.
HUB_429_RETRIES = 2
HUB_429_BACKOFF = (5.0, 15.0)
HUB_MIN_INTERVAL = 2.5
_HUB_LOCK = threading.Lock()
_HUB_LAST = [0.0]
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
    # (full sitemap census, 21,865 locs): the old `download-` pattern
    # dropped 48 real posts — typo prefixes (dowload-/downlaod-/dowanload-/
    # ownload-/wnload-/downloadthe-/mdownload-/2gbdownload-/hda-download-),
    # no-prefix slugs (cobweb-2023-..., belgravia-..., dont-lets-go-...),
    # and 2x `18-download-`. `__trashed-` stays dropped (negative
    # lookahead); the homepage has no slug segment so it never matches;
    # multi-segment paths (/tags/...) still do not match.
    r"^https://moviesmod\.free/(?P<slug>(?!__trashed-)[^/]+)/$", re.I)
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)
LASTMOD_RE = re.compile(r"<lastmod>\s*([^<\s]+)\s*</lastmod>", re.I)
POST_SITEMAP_RE = re.compile(r"/post-sitemap\d*\.xml$", re.I)
MODPRO_RE = re.compile(
    r"https://links\.modpro\.blog/archives/(?P<id>\d+)", re.I)
EPISODES_MODPRO_RE = re.compile(
    r"https://episodes\.modpro\.blog/archives/(?P<id>\d+)", re.I)
EPISODE_TEXT_RE = re.compile(r"\bEpisode\s*(?P<e>\d{1,3})\b", re.I)
ANCHOR_RE = re.compile(
    r"""<a[^>]+href=['"](?P<href>[^'"]+)['"][^>]*>(?P<text>.*?)</a>""",
    re.S | re.I)
TITLE_SIZE_RE = re.compile(
    r"(?P<q>2160p|1080p|720p|480p|360p)\s*\[\s*(?P<size>\d+(?:\.\d+)?)\s*(?P<unit>MB|GB|TB)\s*\]",
    re.I)
IMDB_RE = re.compile(r"imdb\.com/title/(tt\d+)", re.I)
SUBS_RE = re.compile(r"\b(ESubs|MSubs)\b")
AUDIO_RE = re.compile(
    r"\b(Dual Audio|Multi Audio|Hindi-English|Hindi-Turkish|Hindi-Korean"
    r"|Hindi-Tamil|Hindi-Telugu|Dual|Multi)\b", re.I)
EPISODE_ADDED_RE = re.compile(r"\[E(?P<e>\d+)\s+Added\]", re.I)
THENAUKRIADDA_RE = re.compile(
    r"https://en\.thenaukriadda\.in/\?sid=(?P<sid>[A-Za-z0-9+/=_-]+)", re.I)
URLFLIX_RE = re.compile(r"https://urlflix\.xyz/gets/(?P<id>[A-Za-z0-9]+)", re.I)
GDRIVEPRO_RE = re.compile(r"https://gdrivepro\.xyz/r\.php\?id=(?P<id>[A-Za-z0-9+/=_-]+)", re.I)
OG_IMAGE_RE = re.compile(
    r"""<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)["']""", re.I)
META_DESC_RE = re.compile(
    r"""<meta[^>]+name=["']description["'][^>]+content=["']([^"']+)["']""", re.I)

THENAUKRIADDA_NOTE = (
    "thenaukriadda shortener: GET ?sid= returns a 'Please wait...' auto-POST "
    "form; POSTing _lp_http returns the blog homepage with _lp_http2/_lp_token/"
    "_lp_chain/_lp_hop_index; POSTing those lands on a WordPress blog post "
    "with no protector form and no file link in static HTML (verified 9 Dec "
    "2026). Final file unproven headlessly; needs a browser/JS step. "
    "Stored as an unverified bridge, never resolved to an invented URL.")


def slug_from(loc: str) -> str:
    match = DETAIL_RE.match((loc or "").strip())
    return match.group("slug") if match else ""


def parse_sitemap(xml: str) -> list[tuple[str, str | None]]:
    rows: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for block in re.findall(r"<url>(.*?)</url>", xml or "", re.S | re.I):
        loc_match = LOC_RE.search(block)
        if not loc_match:
            continue
        loc = html_mod.unescape(loc_match.group(1).strip())
        if not DETAIL_RE.match(loc) or loc in seen:
            continue
        mod_match = LASTMOD_RE.search(block)
        rows.append((loc, mod_match.group(1).strip() if mod_match else None))
        seen.add(loc)
    return rows


def title_sizes(raw_title: str) -> dict[str, int]:
    """`480p [30MB] || 720p [50MB]` -> {"480p": bytes, ...}."""
    out: dict[str, int] = {}
    for match in TITLE_SIZE_RE.finditer(raw_title or ""):
        quality = match.group("q").lower()
        unit = match.group("unit").upper()
        factor = {"MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}[unit]
        out[quality] = int(float(match.group("size")) * factor)
    return out


def modpro_links(post_html: str) -> list[dict]:
    """Every modpro bridge on the post, with the quality + size from the text
    right before the anchor (the post repeats `720p [1GB]` before each)."""
    found: list[dict] = []
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(post_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        bridge = MODPRO_RE.match(href)
        if not bridge or href in seen:
            continue
        seen.add(href)
        window = _plain(post_html[max(0, match.start() - 500):match.start()])
        # The LAST quality+size label before the anchor decides it (the
        # <title> up-page lists all three — position, not first-seen, wins).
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
            "archives_id": bridge.group("id"),
            "quality": quality,
            "size_bytes": size,
            "label_text": _plain(match.group("text")),
        })
    return found


def episodes_links(post_html: str) -> list[dict]:
    """Every episodes.modpro.blog hub link on a series post, with the
    quality + size from the text right before the anchor (the post repeats
    `720p 10bit [300MB]` before each hub link) and the hub kind:
    'episodes' (per-episode links) or 'batch' (Batch/Zip File)."""
    found: list[dict] = []
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(post_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        hub = EPISODES_MODPRO_RE.match(href)
        if not hub or href in seen:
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
        tag = match.group(0)
        text = _plain(match.group("text"))
        kind = ("batch" if ("batch-zip" in tag or "Batch/Zip" in text)
                else "episodes")
        found.append({
            "url": href,
            "archives_id": hub.group("id"),
            "quality": quality,
            "size_bytes": size,
            "kind": kind,
            "label_text": text,
        })
    return found


def modpro_servers(modpro_html: str) -> dict:
    """The five server buttons on a modpro hub page, by family."""
    out = {"thenaukriadda": [], "urlflix": [], "gdrivepro": []}
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(modpro_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        title_attr = ""
        tag = match.group(0)
        title_match = re.search(r"""title=["']([^"']+)["']""", tag, re.I)
        if title_match:
            title_attr = html_mod.unescape(title_match.group(1))
        # Same href under two button labels is two server entries (the GDrive
        # and OneDrive buttons can share a sid); dedupe on (href, label).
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


def episodes_hub_links(hub_html: str) -> list[dict]:
    """The thenaukriadda links on an episodes hub page: one per episode
    ('Episode N', each a distinct sid), one 'All Episodes Batch', plus the
    batch hub's 'Fast Server N (G-Drive)' buttons (batch entries too).
    The 'our comment section' link carries the modpro hub's own sid, not
    an episode — skipped. Dedupe is on (href, label), as in
    modpro_servers: the same sid under two button labels is two entries."""
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for match in ANCHOR_RE.finditer(hub_html or ""):
        href = html_mod.unescape(match.group("href").strip())
        sid = THENAUKRIADDA_RE.match(href)
        if not sid:
            continue
        text = _plain(match.group("text"))
        if "comment" in text.lower():
            continue
        if (href, text) in seen:
            continue
        seen.add((href, text))
        ep_match = EPISODE_TEXT_RE.search(text)
        found.append({
            "url": href,
            "sid": sid.group("sid"),
            "label": text or "thenaukriadda",
            "episode": int(ep_match.group("e")) if ep_match else None,
            "batch": ep_match is None,
        })
    return found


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
    """GET /gets/<id> -> 302 /views/<code> -> parse file links.
    Returns (files, note). A failure returns ([], reason) — the caller keeps
    the urlflix bridge itself as the durable route."""
    status, final, _body, headers = http_get(url, timeout=PAGE_TIMEOUT,
                                            retries=1, follow_redirects=False)
    if status in (301, 302, 303, 307, 308):
        location = headers.get("Location") or headers.get("location") or ""
        if not location:
            return [], "urlflix 302 with no Location"
        view_url = urllib.parse.urljoin(url, location)
    elif status == 200:
        view_url = final or url
    else:
        return [], f"urlflix /gets/ -> http-{status}"
    status, _final, view_html, _h = http_get(view_url, timeout=PAGE_TIMEOUT,
                                            retries=1)
    if status != 200:
        return [], f"urlflix /views/ -> http-{status}"
    files = urlflix_files(view_html)
    if not files:
        return [], "urlflix /views/ page lists no file links"
    return files, ""


def _pace_hub():
    """Serialize hub attempts across all crawl threads so the shared
    ~6-requests-per-10-s bucket never empties: sleep until at least
    HUB_MIN_INTERVAL has passed since the previous hub attempt. The
    wait is clamped to [0, HUB_MIN_INTERVAL]: if the clock ever jumps
    backwards (or _HUB_LAST holds a larger value than the live clock,
    as the pace test's fake clock does), an unclamped wait would sleep
    for the whole gap — measured 2026-12-10, that stalled the CI step
    for 451 s and killed the Backend CI job at its 15-min timeout."""
    with _HUB_LOCK:
        now = time.monotonic()
        wait = HUB_MIN_INTERVAL - (now - _HUB_LAST[0])
        wait = max(0.0, min(wait, HUB_MIN_INTERVAL))
        if wait > 0:
            time.sleep(wait)
        _HUB_LAST[0] = time.monotonic()


def _hub_get(url: str):
    """GET a modpro/episodes hub, paced then retried on a 429 burst-limit
    with backoff. Returns (status, final, body, headers) like http_get.
    A Retry-After header wins over the backoff table; the wait is capped
    at 120 s."""
    _pace_hub()
    status, final, body, headers = http_get(url, timeout=PAGE_TIMEOUT,
                                            retries=1)
    attempt = 0
    while status == RATE_LIMIT_STATUS and attempt < HUB_429_RETRIES:
        retry_after = headers.get("Retry-After") or headers.get("retry-after") or ""
        try:
            wait = float(retry_after)
        except (TypeError, ValueError):
            wait = HUB_429_BACKOFF[attempt]
        wait = min(wait, 120.0)
        print(f"[!] [{SITE}] hub 429, waiting {wait:.0f}s before retry "
              f"{attempt + 1}/{HUB_429_RETRIES}: {url}", flush=True)
        time.sleep(wait)
        _pace_hub()
        status, final, body, headers = http_get(url, timeout=PAGE_TIMEOUT,
                                                retries=1)
        attempt += 1
    return status, final, body, headers


def poster_for(post_html: str) -> str | None:
    match = OG_IMAGE_RE.search(post_html or "")
    if match:
        return html_mod.unescape(match.group(1))
    match = re.search(r"""<img[^>]+src=["'](https?://[^"']+)["']""",
                      post_html or "", re.I)
    return html_mod.unescape(match.group(1)) if match else None


def _episode_releases(title: str, season: int | None, media_type: str,
                      languages: list[str], bridge: dict, loc: str,
                      title_sizes_map: dict) -> list[dict]:
    """One release per episode on an episodes hub, plus one batch release
    for the hub's batch entries ('All Episodes Batch' / 'Fast Server').
    Per-episode size is unknown (the title size is the whole season), so
    episode releases carry size None; the batch release carries the hub's
    per-quality size, falling back to the title's size for that quality
    (the hub label reads `720p 10bit [300MB]`, which TITLE_SIZE_RE does
    not match — the `10bit`/`x264` sits between quality and bracket)."""
    entries = bridge.get("episodes") or []
    quality = bridge["quality"]
    if quality is None or not entries:
        return []
    season_label = f" S{season:02d}" if season is not None else ""
    is_series = media_type == "series"

    def sources_for(entry: dict) -> list[dict]:
        return [
            {
                "source_name": SITE,
                "service": SERVICE_MODPRO,
                "resource_id": bridge["archives_id"],
                "source_url": bridge["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": bridge["label_text"],
            },
            {
                "source_name": SITE,
                "service": SERVICE_THENAUKRIADDA,
                "resource_id": entry["sid"][:40],
                "source_url": entry["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": entry["label"],
            },
        ]

    def release(label: str, ep: int | None, size: int | None,
                srcs: list[dict]) -> dict:
        return {
            "label": label,
            "quality": quality,
            "resolution": quality,
            "size_bytes": size,
            "codec": None,
            "season_number": season if is_series else None,
            "episode_number": ep if is_series else None,
            "audio_languages": json.dumps(languages, ensure_ascii=False)
            if languages else None,
            "bridge_url": bridge["url"],
            "origin_url": loc,
            "raw_meta": {
                "archives_id": bridge["archives_id"],
                "episodes_hub": bridge.get("kind"),
                "thenaukriadda": THENAUKRIADDA_NOTE,
            },
            "sources": srcs,
        }

    out: list[dict] = []
    for entry in entries:
        ep = entry.get("episode")
        if ep is None:
            continue
        descriptor = (f"{season_label}E{ep:02d}" if season_label
                      else f" E{ep:02d}")
        out.append(release(f"{title}{descriptor} [{quality}]", ep, None,
                           sources_for(entry)))
    batch_entries = [e for e in entries if e.get("episode") is None]
    if batch_entries:
        # One modpro hub source + one thenaukriadda source per batch entry.
        srcs: list[dict] = [sources_for(batch_entries[0])[0]]
        for entry in batch_entries:
            srcs.append(sources_for(entry)[1])
        out.append(release(
            f"{title}{season_label} [Batch] [{quality}]", None,
            bridge["size_bytes"] or title_sizes_map.get(quality), srcs))
    return out


def build_record(loc: str, post_html: str, bridges: list[dict]) -> dict | None:
    title_match = re.search(r"<title>(.*?)</title>", post_html or "", re.S | re.I)
    raw_title = re.sub(r"\s+", " ", html_mod.unescape(
        title_match.group(1) if title_match else "")).strip()
    raw_title = re.sub(r"\s*-\s*MoviesMod.*$", "", raw_title, flags=re.I).strip()
    name_title = re.sub(r"^Download\s+", "", raw_title, flags=re.I)
    name_title = re.sub(r"\{[^}]*\}", "", name_title)
    title, year, rest = split_title(name_title)
    slug = slug_from(loc)
    if not slug or not title:
        return None
    sizes = title_sizes(raw_title)
    season, episode, _end = season_episode_of(raw_title)
    added = EPISODE_ADDED_RE.search(raw_title)
    if added and episode is None:
        episode = int(added.group("e"))
    media_type = "series" if (season is not None or episode is not None
                              or re.search(r"\b(web series|series|season)\b",
                                           raw_title, re.I)) else "movie"
    languages = languages_for(raw_title)
    imdb_match = IMDB_RE.search(post_html or "")
    subs = sorted(set(SUBS_RE.findall(raw_title)))
    audio = sorted(set(a.strip() for a in AUDIO_RE.findall(raw_title)))
    desc_match = META_DESC_RE.search(post_html or "")
    poster = poster_for(post_html)
    releases: list[dict] = []
    for bridge in bridges:
        if bridge.get("kind") in ("episodes", "batch"):
            releases.extend(_episode_releases(
                title, season, media_type, languages, bridge, loc, sizes))
            continue
        quality = bridge["quality"] or quality_of(raw_title)
        size = bridge["size_bytes"]
        if size is None and quality:
            size = sizes.get(quality)
        if quality is None:
            continue
        descriptor = ""
        if season is not None and episode is not None:
            descriptor = f" S{season:02d}E{episode:02d}"
        elif season is not None:
            descriptor = f" S{season:02d}"
        sources: list[dict] = [{
            "source_name": SITE,
            "service": SERVICE_MODPRO,
            "resource_id": bridge["archives_id"],
            "source_url": bridge["url"],
            "final_url": None,
            "playback_type": PLAYBACK_DOWNLOAD,
            "status": DEFAULT_SOURCE_STATUS,
            "is_temporary": 0,
            "quality": quality,
            "last_checked": None,
            "label": bridge["label_text"],
        }]
        for srv in bridge.get("servers", {}).get("thenaukriadda", []):
            sources.append({
                "source_name": SITE,
                "service": SERVICE_THENAUKRIADDA,
                "resource_id": srv["sid"][:40],
                "source_url": srv["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": srv["label"],
            })
        for srv in bridge.get("servers", {}).get("gdrivepro", []):
            sources.append({
                "source_name": SITE,
                "service": SERVICE_GDRIVEPRO,
                "resource_id": srv["id"][:40],
                "source_url": srv["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": "dead",
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": srv["label"],
            })
        for srv in bridge.get("servers", {}).get("urlflix", []):
            for final in srv.get("files", []):
                host = urllib.parse.urlparse(final).netloc or "urlflix"
                sources.append({
                    "source_name": SITE,
                    "service": f"{SERVICE_URLFLIX}-{host}",
                    "resource_id": final,
                    "source_url": srv["url"],
                    "final_url": final,
                    "playback_type": PLAYBACK_DOWNLOAD,
                    "status": DEFAULT_SOURCE_STATUS,
                    "is_temporary": 0,
                    "quality": quality,
                    "last_checked": None,
                    "label": srv["label"],
                })
            if not srv.get("files"):
                sources.append({
                    "source_name": SITE,
                    "service": SERVICE_URLFLIX,
                    "resource_id": srv["id"],
                    "source_url": srv["url"],
                    "final_url": None,
                    "playback_type": PLAYBACK_DOWNLOAD,
                    "status": DEFAULT_SOURCE_STATUS,
                    "is_temporary": 0,
                    "quality": quality,
                    "last_checked": None,
                    "label": srv["label"],
                })
        releases.append({
            "label": f"{title}{descriptor} [{quality}]",
            "quality": quality,
            "resolution": quality,
            "size_bytes": size,
            "codec": None,
            "season_number": season if media_type == "series" else None,
            "episode_number": episode if media_type == "series" else None,
            "audio_languages": json.dumps(languages, ensure_ascii=False)
            if languages else None,
            "bridge_url": bridge["url"],
            "origin_url": loc,
            "raw_meta": {
                "archives_id": bridge["archives_id"],
                "servers": {k: len(v) for k, v in
                            bridge.get("servers", {}).items()},
                "urlflix_note": bridge.get("urlflix_note") or None,
                "thenaukriadda": THENAUKRIADDA_NOTE,
            },
            "sources": sources,
        })
    return {
        "canonical_key": slug,
        "title": title,
        "clean_title": title,
        "year": year,
        "media_type": media_type,
        "poster_url": poster,
        "backdrop_url": None,
        "backdrop_urls": None,
        "imdb_id": imdb_match.group(1) if imdb_match else None,
        "tmdb_id": None,
        "imdb_rating": None,
        "synopsis": (html_mod.unescape(desc_match.group(1)).strip()
                     if desc_match else None),
        "genres": None,
        "director": None,
        "cast_names": None,
        "duration": None,
        "release_date": None,
        "languages": json.dumps(languages, ensure_ascii=False) if languages else None,
        "industry": None,
        "country": None,
        "seasons": json.dumps([season]) if season is not None else None,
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
            "subtitle_flags": subs,
            "audio_labels": audio,
            "episode_added": int(added.group("e")) if added else None,
            "link_source": ("post -> modpro bridge per quality -> modpro hub: "
                            "thenaukriadda (unresolved, see note) + urlflix "
                            "(followed to file links) + gdrivepro (dead); "
                            "series posts -> episodes.modpro.blog hubs: one "
                            "release per episode + one batch release per hub, "
                            "thenaukriadda sids stored unverified"),
        },
    }


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------

def sync_catalog(limit: int | None = None, db_path: Path | str = DEFAULT_DB_PATH,
                 verbose: bool = True) -> int:
    status, _final, xml, _headers = http_get(SITEMAP_INDEX_URL, timeout=SITEMAP_TIMEOUT)
    if status != 200:
        print(f"[!] [{SITE}] sitemap index -> HTTP {status}", flush=True)
        return 0
    subs = [html_mod.unescape(m) for m in LOC_RE.findall(xml or "")]
    post_subs = [u for u in subs if POST_SITEMAP_RE.search(u)]
    if not post_subs:
        print(f"[!] [{SITE}] sitemap index has no post-sitemaps", flush=True)
        return 0
    rows: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for sub in post_subs:
        status, _final, sub_xml, _headers = http_get(sub, timeout=SITEMAP_TIMEOUT)
        if status != 200:
            print(f"[!] [{SITE}] sub-sitemap {sub} -> HTTP {status}", flush=True)
            continue
        for loc, mod in parse_sitemap(sub_xml):
            if loc not in seen:
                rows.append((loc, mod))
                seen.add(loc)
        if verbose:
            print(f"[*] [{SITE}] {sub}: {len(rows)} post URLs so far", flush=True)
    if limit:
        rows = rows[:limit]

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
    status, final, body, headers = http_get(loc, timeout=PAGE_TIMEOUT, retries=1)
    if status == RATE_LIMIT_STATUS:
        return rate_limited_failure(status, final)
    if status in (404, 410):
        return None, _failure(f"http-{status}", status, final, f"http-{status}")
    if status != 200:
        if status == 0:
            detail = transport_error() or "transport failure"
            return None, _failure("transport", 0, final, detail,
                                  exception=detail.split(":", 1)[0])
        return None, _failure(f"http-{status}", status, final, f"http-{status}")
    bridges = modpro_links(body)
    for bridge in bridges:
        status, _f, hub_html, _h = _hub_get(bridge["url"])
        if status != 200:
            bridge["servers"] = {"thenaukriadda": [], "urlflix": [],
                                 "gdrivepro": []}
            bridge["urlflix_note"] = f"modpro hub -> http-{status}"
            continue
        servers = modpro_servers(hub_html)
        bridge["servers"] = servers
        notes = []
        for srv in servers.get("urlflix", []):
            files, note = follow_urlflix(srv["url"])
            srv["files"] = files
            if note:
                notes.append(note)
        bridge["urlflix_note"] = "; ".join(notes) if notes else None
    for bridge in episodes_links(body):
        status, _f, hub_html, _h = _hub_get(bridge["url"])
        if status != 200:
            bridge["episodes"] = []
            bridge["episodes_note"] = f"episodes hub -> http-{status}"
        else:
            bridge["episodes"] = episodes_hub_links(hub_html)
            bridge["episodes_note"] = None
        bridges.append(bridge)
    if not bridges:
        return None, _failure("no-links", status, final,
                              "post carries no modpro bridge link")
    record = build_record(loc, body, bridges)
    if record is None:
        return None, _failure("no-content", status, final,
                              "post has no usable title or slug")
    if not record["releases"]:
        return None, _failure("no-links", status, final,
                              "bridges carry no quality")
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
    source_site TEXT DEFAULT 'moviesmod',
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
CREATE INDEX IF NOT EXISTS idx_moviesmod_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_moviesmod_posts_type ON posts(media_type);
CREATE INDEX IF NOT EXISTS idx_moviesmod_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_moviesmod_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_moviesmod_releases_post ON releases(post_canonical_key);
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
    loc = url if DETAIL_RE.match(url) else url
    record, failure = fetch_record(loc, slug_from(loc))
    if record is None:
        print(f"[!] [{SITE}] {url} -> {(failure or {}).get('kind')}: "
              f"{(failure or {}).get('detail')}")
        return None
    return record



def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"moviesmod staging importer ({BASE_URL} -> {DEFAULT_DB_PATH})")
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
