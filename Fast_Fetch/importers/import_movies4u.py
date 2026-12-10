#!/usr/bin/env python3
"""import_movies4u.py — staging importer for Movies4U
(https://movies4u.fly). No importer existed before this file.

Measured live from Frankfurt on 2026-12-09:

* WP-JSON is live: `GET /wp-json/wp/v2/posts?per_page=1` returns 200 with
  `X-WP-Total: 10993`. A secondary `sitemap_index.xml` exists; WP-JSON is
  the enumeration route (one call gives link + content + yoast image).
* Each post carries ONE bridge family: `mdrive.sbs/mdisk/<id>` (NexDrive
  family, new domain), 3-4 links per post — one per quality for movies, one
  per episode-pack for series — with the quality in the text before the
  anchor. Titles carry `1080p | 720p | 480p`, per-episode `[S20E94 Added]`
  markers, IMDb rating text and a storyline.
* CORRECTION to the audit: the mdrive page does NOT fan out to the 6 known
  hosts (fastdl/filebee/vcloud/vegadrive/hubcloud/gdflix — zero hits on the
  live page, verified 9 Dec). It lists one `ziobox.net/<code>` link per
  episode (33 on the sampled Bigg Boss page) under `– Episode NN –` headings.
  ziobox is a NEW shortener: its page is a ViaPlayer app landing page titled
  with the filename (`Bigg.Boss.S20E27.720p.WEB-DL.Hindi.x264-1VeGamovies.tw.mkv`)
  on a Cloudflare Workers thumb host — the final file URL is not in the
  static page. This importer captures ALL mdrive bridges + ALL ziobox links
  per episode (unverified), and records the correction in raw_meta; the
  6-host fan-out behind ziobox is unproven and is not claimed.
* CORRECTION TO THE CORRECTION (verified 10 Dec 2026, Frankfurt, 5 live
  hubs: mdisk/85376, 85379, 112011, 112016, 43698): the hub ROTATED back —
  it now links the known hosts DIRECTLY (vcloud.my, filebee.live,
  fastdl.beer, hubcloud.mov, gdflix.vip, one.vegadrive.app; 1-3 links per
  host family per hub) and carries ZERO ziobox links on every sampled hub.
  The importer now extracts those direct host links alongside ziobox
  (still captured when present) and stores them as sources on the release.
* `mdrive.sbs` is the only bridge; `movies4u.tc` 301s to `.fly`.
  Stdlib only.

Phase C dry-run (Frankfurt, 2026-12-10): WP-JSON X-WP-Total 10,999;
sync queues 10,989 (5 `__trashed-*` correctly dropped + 5 real posts with
percent-encoded slugs, recovered by the DETAIL_RE fix below — the old
charset dropped them). Random 200-post crawl sample: 198 OK, 2 no-links,
658 releases / 658 sources (3.3/post). Full-title census (10,999 titles):
19 carry the site's `[18+]` marker and NONE is flagged by ADULT_RE (it has
no 18+ token) — merge-time flag verification is owed before harvest; this
importer does not change any flag rule. 157 titles carry `UnCut`, which the
repo adult law deliberately does NOT flag on its own."""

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

SITE = "movies4u"
BASE_URL = "https://movies4u.fly"
REST_URL = "https://movies4u.fly/wp-json/wp/v2/posts"
DEFAULT_DB_PATH = Path("/home/ubuntu/radd-stream-data/movies4u.db")
SERVICE_MDRIVE = "mdrive"
SERVICE_ZIOBOX = "ziobox"
PER_PAGE = 100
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
    # Slugs are ASCII, but a handful of live posts carry percent-encoded
    # octets in the slug (Devanagari / 1/2 chars: %e0%a4.., %c2%bd).
    # Measured 2026-12-10 (Frankfurt, full WP-JSON census of 10,999 titles):
    # the old [A-Za-z0-9._-] charset dropped 5 real posts on this alone
    # (e.g. always-home-season-1-...-dubbed-chinese-drama-series-480p-720p-1080p).
    # `%` is allowed ONLY as a %XX octet, so a bare `%` still fails; the
    # first-char class still excludes `_`, so `__trashed-N` posts (5 in the
    # same census) stay dropped.
    r"^https://movies4u\.fly/(?P<slug>[A-Za-z0-9](?:[A-Za-z0-9._\-]|%[0-9A-Fa-f]{2})*)/$",
    re.I)
MDRIVE_RE = re.compile(r"https://mdrive\.sbs/mdisk/(?P<id>\d+)", re.I)
ZIOBOX_RE = re.compile(r"https://ziobox\.net/(?P<code>[A-Za-z0-9]+)", re.I)
ANCHOR_RE = re.compile(
    r"""<a[^>]+href=['"](?P<href>[^'"]+)['"][^>]*>(?P<text>.*?)</a>""",
    re.S | re.I)
EPISODE_HEADING_RE = re.compile(
    r"[^\w]*(?:Episode|EP)\s*(?P<e>\d{1,3})\s*[^\w]*", re.I)
IMDB_RATING_RE = re.compile(r"(?P<r>\d+(?:\.\d+)?)\s*/\s*10")
IMDB_RE = re.compile(r"imdb\.com/title/(tt\d+)", re.I)
SCREENSHOT_MARKER_RE = re.compile(r"\bScreenshots?\b", re.I)
H3_RE = re.compile(r"<h3[^>]*>(?P<text>.*?)</h3>", re.S | re.I)
TOKEN_RE = re.compile(
    r"(?P<h3><h3[^>]*>.*?</h3>)"
    r"|(?P<a><a[^>]+href=[\"'](?P<href>[^\"']+)[\"'][^>]*>(?P<label>.*?)</a>)",
    re.S | re.I)

MDRIVE_NOTE = (
    "mdrive.sbs/mdisk is a NexDrive-family bridge page. CORRECTION (verified "
    "9 Dec 2026): the page does NOT link the 6 known hosts directly — it "
    "links ziobox.net/<code> once per episode. ziobox is a ViaPlayer landing "
    "page titled with the filename; the final file URL is not in its static "
    "HTML. The 6-host fan-out is unproven and is not claimed. "
    "CORRECTION TO THE CORRECTION (verified 10 Dec 2026, 5 live hubs): the "
    "hub rotated back — it now links the known hosts directly (vcloud.my, "
    "filebee.live, fastdl.beer, hubcloud.mov, gdflix.vip, one.vegadrive.app) "
    "and carries zero ziobox links on every sampled hub. Both shapes are "
    "captured when present.")


def slug_from(loc: str) -> str:
    match = DETAIL_RE.match((loc or "").strip())
    return match.group("slug") if match else ""


def rest_url(slug: str) -> str:
    # safe="%" keeps an already percent-encoded slug byte-identical: the
    # live slugs carry %e0%a4.. octets, and quote() would otherwise turn
    # each `%` into %25, making WP-JSON answer rest-empty for those posts.
    # Plain ASCII slugs are unaffected (they contain no `%`).
    query = (
        f"slug={urllib.parse.quote(slug, safe='%')}"
        "&_fields=id,slug,link,date,title,content,yoast_head_json,categories"
    )
    return f"{REST_URL}?{query}"


def rest_page_url(page: int) -> str:
    query = (
        f"per_page={PER_PAGE}&page={page}"
        "&_fields=id,slug,link,date,title,content,yoast_head_json,categories"
    )
    return f"{REST_URL}?{query}"


def mdrive_links(content: str) -> list[dict]:
    """Every mdrive bridge in the post content, with the quality from the
    text right before the anchor (last quality label in a 500-char window)
    and the batch size from the same window (last `[3.6GB]`-style figure —
    the window also holds the previous quality's size, so the LAST one is
    this bridge's)."""
    found: list[dict] = []
    seen: set[str] = set()
    for match in ANCHOR_RE.finditer(content or ""):
        href = html_mod.unescape(match.group("href").strip())
        bridge = MDRIVE_RE.match(href)
        if not bridge or href in seen:
            continue
        seen.add(href)
        window = _plain(content[max(0, match.start() - 500):match.start()])
        # The LAST quality label before the anchor wins (the window also
        # holds the previous quality heading and the previous anchor).
        quality_matches = list(QUALITY_RE.finditer(window))
        quality = None
        if quality_matches:
            value = quality_matches[-1].group("q").lower()
            quality = "2160p" if value == "4k" else value
        size_matches = list(SIZE_RE.finditer(window))
        size = None
        if size_matches:
            last = size_matches[-1]
            size = size_bytes(f"{last.group('size')}{last.group('unit')}")
        found.append({
            "url": href,
            "mdisk_id": bridge.group("id"),
            "quality": quality,
            "size_bytes": size,
            "label_text": _plain(match.group("text")),
        })
    return found


def ziobox_links(mdrive_html: str) -> list[dict]:
    """Every ziobox link on an mdrive page, with the episode from the nearest
    preceding `Episode NN` heading (movies have no episode — None)."""
    found: list[dict] = []
    seen: set[str] = set()
    episode: int | None = None
    for match in TOKEN_RE.finditer(mdrive_html or ""):
        if match.group("h3"):
            heading = _plain(match.group("h3"))
            ep = EPISODE_HEADING_RE.search(heading)
            if ep:
                episode = int(ep.group("e"))
            continue
        href = html_mod.unescape((match.group("href") or "").strip())
        link = ZIOBOX_RE.match(href)
        if not link or href in seen:
            continue
        # Headings may also sit outside <h3> (plain text "-- Episode 01 --"):
        # fall back to the raw text before the anchor.
        ep = episode
        if ep is None:
            window = _plain(mdrive_html[max(0, match.start() - 300):match.start()])
            ep_match = EPISODE_HEADING_RE.search(window)
            if ep_match:
                ep = int(ep_match.group("e"))
        seen.add(href)
        found.append({
            "url": href,
            "code": link.group("code"),
            "episode": ep,
            "label_text": _plain(match.group("label")),
        })
    return found


# Host families the mdrive hub links directly (verified 10 Dec 2026 on 5
# live hubs). Matched by label, not by exact host: the families rotate
# TLDs (filebee.live/.top/.xyz, hubcloud.mov, gdflix.vip, one.vegadrive.app)
# and subdomains (one.vegadrive.app), so an exact-host list would miss
# most of them. The service stored on the source is the full host.
HUB_HOST_FAMILIES = ("fastdl", "filebee", "vcloud", "vegadrive", "hubcloud",
                     "gdflix", "gdtot", "dgdrive")


def _hub_host_of(href: str) -> str | None:
    """Full host if it belongs to a known file-host family, else None."""
    host = urllib.parse.urlsplit(href or "").netloc.lower()
    if not host:
        return None
    if any(part in HUB_HOST_FAMILIES for part in host.split(".")):
        return host
    return None


def hub_host_links(mdrive_html: str) -> list[dict]:
    """Every known-host link on an mdrive hub page, with the episode from
    the nearest preceding `Episode NN` heading (movies have no episode —
    None). Same TOKEN_RE walk as ziobox_links; the hub rotated from
    ziobox-only (9 Dec) to direct host links (10 Dec, 5 hubs, 0 ziobox),
    so both shapes are captured and either may be empty."""
    found: list[dict] = []
    seen: set[str] = set()
    episode: int | None = None
    for match in TOKEN_RE.finditer(mdrive_html or ""):
        if match.group("h3"):
            heading = _plain(match.group("h3"))
            ep = EPISODE_HEADING_RE.search(heading)
            if ep:
                episode = int(ep.group("e"))
            continue
        href = html_mod.unescape((match.group("href") or "").strip())
        host = _hub_host_of(href)
        if not host or href in seen:
            continue
        # Headings may also sit outside <h3> (plain text "-- Episode 01 --"):
        # fall back to the raw text before the anchor.
        ep = episode
        if ep is None:
            window = _plain(mdrive_html[max(0, match.start() - 300):match.start()])
            ep_match = EPISODE_HEADING_RE.search(window)
            if ep_match:
                ep = int(ep_match.group("e"))
        seen.add(href)
        found.append({
            "url": href,
            "host": host,
            "episode": ep,
            "label_text": _plain(match.group("label")),
        })
    return found


def screenshots(content: str, poster: str | None, limit: int = 10) -> list[str]:
    marker = SCREENSHOT_MARKER_RE.search(content or "")
    section = content[marker.end():] if marker else ""
    cut = re.search(r"<h[23][^>]*>\s*Download", section, re.I)
    if cut:
        section = section[:cut.start()]
    urls: list[str] = []
    for match in re.finditer(r'<img[^>]+src="(?P<src>[^"]+)"', section, re.I):
        src = html_mod.unescape(match.group("src").strip())
        if not src.startswith("http") or src == poster or src in urls:
            continue
        urls.append(src)
        if len(urls) >= limit:
            break
    return urls


def poster_for(payload: dict, content: str) -> str | None:
    yoast = payload.get("yoast_head_json") or {}
    images = yoast.get("og_image") or []
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and image.get("url"):
                return str(image["url"])
    if isinstance(yoast.get("og_image"), str):
        return yoast["og_image"]
    match = re.search(r'<img[^>]+src="(?P<src>https?://[^"]+)"', content or "", re.I)
    return html_mod.unescape(match.group("src")) if match else None


def storyline_of(content: str) -> str | None:
    text = _text(content or "")
    for line in text.splitlines():
        if len(line.strip()) > 80:
            return line.strip()
    return None


def build_record(loc: str, payload: dict, bridges: list[dict]) -> dict | None:
    slug = slug_from(loc) or str(payload.get("slug") or "")
    title_node = payload.get("title") or {}
    raw_name = title_node.get("rendered") if isinstance(title_node, dict) else title_node
    raw_name = _plain(str(raw_name or ""))
    name_title = re.sub(
        r"\[(?:S\d+E\d+|E\d+)\s*Added\]", "", raw_name, flags=re.I)
    name_title = re.sub(r"\(Season\s*\d+\)", "", name_title, flags=re.I)
    name_title = re.sub(r"\s+S\d+(?:\s*-\s*E\d+)?\s*", " ", name_title)
    title, year, rest = split_title(name_title)
    if title:
        # Live titles end "... Hindi TV-Show [S20E94 Added] 1080p | ...":
        # after the quality cut the name still carries the TV-Show shelf
        # label, then the language.
        title = re.sub(r"\s+(?:TV[\s\-]?Show|Web[\s\-]?Series|TV\s+Series)"
                       r"\s*$", "", title, flags=re.I)
        title = re.sub(
            r"\s+(?:" + "|".join(LANGUAGE_NAMES) + r")\s*$", "",
            title, flags=re.I).strip(" -|:,")
    if not slug or not title:
        return None
    content_node = payload.get("content") or {}
    content = content_node.get("rendered") if isinstance(content_node, dict) else content_node
    content = str(content or "")
    season, episode, _end = season_episode_of(raw_name)
    if season is None:
        season, episode, _end = season_episode_of(slug)
    media_type = "series" if (season is not None
                              or re.search(r"\b(tv[- ]?show|web series|series)\b",
                                           raw_name, re.I)) else "movie"
    if media_type != "series":
        season = episode = None
    languages = languages_for(raw_name)
    poster = poster_for(payload, content)
    shots = screenshots(content, poster)
    imdb_match = IMDB_RE.search(content)
    rating_match = IMDB_RATING_RE.search(content)
    releases: list[dict] = []
    for bridge in bridges:
        quality = bridge["quality"] or quality_of(raw_name)
        if quality is None:
            quality = "720p"
        zlinks = bridge.get("ziobox", [])
        hlinks = bridge.get("host_links", [])
        episodes = sorted({z["episode"] for z in zlinks if z["episode"] is not None}
                          | {h["episode"] for h in hlinks if h["episode"] is not None})
        ep = episodes[0] if len(episodes) == 1 else episode
        descriptor = ""
        if season is not None and ep is not None:
            descriptor = f" S{season:02d}E{ep:02d}"
        elif season is not None:
            descriptor = f" S{season:02d}"
        elif len(episodes) > 1:
            descriptor = f" E{episodes[0]:02d}-E{episodes[-1]:02d}"
        sources: list[dict] = [{
            "source_name": SITE,
            "service": SERVICE_MDRIVE,
            "resource_id": bridge["mdisk_id"],
            "source_url": bridge["url"],
            "final_url": None,
            "playback_type": PLAYBACK_DOWNLOAD,
            "status": DEFAULT_SOURCE_STATUS,
            "is_temporary": 0,
            "quality": quality,
            "last_checked": None,
            "label": bridge["label_text"],
        }]
        for z in zlinks:
            z_ep = z["episode"]
            z_label = z["label_text"] or f"Episode {z_ep}" if z_ep else "ziobox"
            sources.append({
                "source_name": SITE,
                "service": SERVICE_ZIOBOX,
                "resource_id": z["code"],
                "source_url": z["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": z_label,
            })
        for h in hlinks:
            h_ep = h["episode"]
            h_label = h["label_text"] or f"Episode {h_ep}" if h_ep else h["host"]
            sources.append({
                "source_name": SITE,
                "service": h["host"],
                "resource_id": urllib.parse.urlsplit(h["url"]).path.strip("/"),
                "source_url": h["url"],
                "final_url": None,
                "playback_type": PLAYBACK_DOWNLOAD,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0,
                "quality": quality,
                "last_checked": None,
                "label": h_label,
            })
        releases.append({
            "label": f"{title}{descriptor} [{quality}]",
            "quality": quality,
            "resolution": quality,
            "size_bytes": bridge.get("size_bytes"),
            "codec": None,
            "season_number": season if media_type == "series" else None,
            "episode_number": ep if media_type == "series" else None,
            "audio_languages": json.dumps(languages, ensure_ascii=False)
            if languages else None,
            "bridge_url": bridge["url"],
            "origin_url": loc,
            "raw_meta": {
                "mdisk_id": bridge["mdisk_id"],
                "ziobox_links": len(zlinks),
                "ziobox_episodes": episodes,
                "hub_host_links": len(hlinks),
                "mdrive_note": MDRIVE_NOTE,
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
        "backdrop_url": shots[0] if shots else None,
        "backdrop_urls": json.dumps(shots, ensure_ascii=False) if shots else None,
        "imdb_id": imdb_match.group(1) if imdb_match else None,
        "tmdb_id": None,
        "imdb_rating": rating_match.group("r") if rating_match else None,
        "synopsis": storyline_of(content),
        "genres": None,
        "director": None,
        "cast_names": None,
        "duration": None,
        "release_date": str(payload.get("date") or "") or None,
        "languages": json.dumps(languages, ensure_ascii=False) if languages else None,
        "industry": None,
        "country": None,
        "seasons": json.dumps([season]) if season is not None else None,
        "url": loc,
        "slug": slug,
        "is_18_plus": 1 if ADULT_RE.search(raw_name) else 0,
        "is_animated": 0,
        "releases": releases,
        "raw_meta": {
            "site": SITE,
            "sitemap_loc": loc,
            "rest_id": payload.get("id"),
            "wp_post_date": payload.get("date"),
            "raw_title": raw_name,
            "title_suffix": rest or None,
            "link_source": ("WP-JSON post -> mdrive.sbs/mdisk bridge -> "
                            "ziobox.net links per episode; see mdrive_note"),
        },
    }


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------

def sync_catalog(limit: int | None = None, db_path: Path | str = DEFAULT_DB_PATH,
                 verbose: bool = True) -> int:
    rows: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    page = 1
    total = None
    while True:
        status, _final, body, headers = http_get(rest_page_url(page),
                                                 timeout=SITEMAP_TIMEOUT)
        if status != 200:
            print(f"[!] [{SITE}] WP-JSON page {page} -> HTTP {status}", flush=True)
            break
        if total is None:
            try:
                total = int(headers.get("X-WP-Total") or headers.get("x-wp-total") or 0)
            except (TypeError, ValueError):
                total = 0
        try:
            items = json.loads(body)
        except json.JSONDecodeError:
            print(f"[!] [{SITE}] WP-JSON page {page} is not JSON", flush=True)
            break
        if not isinstance(items, list) or not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            link = str(item.get("link") or "")
            slug = str(item.get("slug") or "")
            if not DETAIL_RE.match(link) or link in seen:
                continue
            seen.add(link)
            rows.append((link, None))
        if verbose:
            print(f"[*] [{SITE}] WP-JSON page {page}: {len(rows)} post URLs"
                  + (f" / {total}" if total else ""), flush=True)
        if limit and len(rows) >= limit:
            rows = rows[:limit]
            break
        if len(items) < PER_PAGE:
            break
        page += 1
        if page > 10000:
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
    url = rest_url(slug)
    status, final, body, headers = http_get(url, timeout=PAGE_TIMEOUT, retries=1,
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
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return None, _failure("bad-json", status, final, "REST body is not JSON")
    if not isinstance(payload, list):
        return None, _failure("rest-error", status, final, str(payload)[:200])
    if not payload:
        return None, _failure("rest-empty", status, final,
                              "slug not returned by the REST API")
    post = payload[0] if isinstance(payload[0], dict) else {}
    content_node = post.get("content") or {}
    content = content_node.get("rendered") if isinstance(content_node, dict) else content_node
    bridges = mdrive_links(str(content or ""))
    if not bridges:
        return None, _failure("no-links", status, final,
                              "post content carries no mdrive bridge link")
    for bridge in bridges:
        status, _f, hub_html, _h = http_get(bridge["url"], timeout=PAGE_TIMEOUT,
                                            retries=1)
        if status != 200:
            bridge["ziobox"] = []
            bridge["host_links"] = []
            continue
        bridge["ziobox"] = ziobox_links(hub_html)
        bridge["host_links"] = hub_host_links(hub_html)
    record = build_record(loc, post, bridges)
    if record is None:
        return None, _failure("no-content", status, final,
                              "post has no usable title or content")
    if not record["releases"]:
        return None, _failure("no-links", status, final,
                              "mdrive bridges carry no quality")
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
    source_site TEXT DEFAULT 'movies4u',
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
CREATE INDEX IF NOT EXISTS idx_movies4u_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_movies4u_posts_type ON posts(media_type);
CREATE INDEX IF NOT EXISTS idx_movies4u_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_movies4u_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_movies4u_releases_post ON releases(post_canonical_key);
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
    slug = slug_from(url) or url.rstrip("/").rsplit("/", 1)[-1]
    record, failure = fetch_record(url if DETAIL_RE.match(url) else
                                   f"https://movies4u.fly/{slug}/", slug)
    if record is None:
        print(f"[!] [{SITE}] {url} -> {(failure or {}).get('kind')}: "
              f"{(failure or {}).get('detail')}")
        return None
    return record



def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"movies4u staging importer ({BASE_URL} -> {DEFAULT_DB_PATH})")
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
