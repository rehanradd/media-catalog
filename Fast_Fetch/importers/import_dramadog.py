#!/usr/bin/env python3
"""
import_dramadog.py — dramadog.app (short vertical dramas) into a dedicated staging vault.

DramaDog is a short-drama aggregator: 19,972 series across ~30 source
platforms (ReelShort, DramaBox, GoodShort, ShortMax, NetShort, ...), ALL
episodes free, no sign-up. Measured live 2026-11-10 from the Oracle VM:

  * ``https://dramadog.app/`` answers 200, title "DramaDog — Watch Short
    Dramas Free, All Episodes, No Ads".
  * ``/robots.txt`` names ``Sitemap: https://dramadog.app/sitemap.xml``.
  * ``/sitemap.xml`` was a sitemapindex of 30 child sitemaps, one per
    platform (``sitemap-goodshort.xml`` held 2,942 drama URLs) — until
    2026-11-23, when the site flattened it: the per-platform children
    404 now and the index itself is a flat ``<urlset>`` with 1,500
    ``/drama/`` URLs (robots.txt still names it). ``sync`` handles both
    shapes: a sitemapindex fans out to its children, a flat urlset is
    read as the drama list directly.
  * A drama page (``/drama/<slug>``) ships JSON-LD ``TVSeries`` (name,
    image poster, description, genres, ``numberOfEpisodes``) plus
    ``data-ep="N"`` buttons, and embeds the episode-1 stream:
    ``https://v.dramadog.app/hls/<platform>/<id>/ep1.m3u8``.
  * The .m3u8 pattern is predictable AND verified: for
    ``after-divorce-my-three-brothers-spoil-me-rotten`` (66 episodes,
    platform goodshort, id 31001925906) ep1/ep30/ep60 all answer 206
    with a real ``#EXTM3U`` playlist, while ep80 answers 404 — the
    pattern holds exactly to the declared episode count and no further.
  * Platforms whose drama pages carry NO ``v.dramadog.app`` stream in
    static HTML (dramawave, yourchannel, reelshort, stardust, joyreels,
    …) are NOT sourceless: the page ships a JSON-LD ``VideoObject``
    with ep1's ``contentUrl`` on the platform's own CDN
    (``video-v1.mydramawave.com``, ``video.indouzhuan.cn``,
    ``v-mps.crazymaplestudios.com``), and the site exposes an episode
    API ``GET /api/eps/<drama_id>`` returning
    ``[{"host": ..., "urls": [ep1.m3u8, …, epN.m3u8]}]`` — verified
    2026-11-10 on three platforms: URL count == ``numberOfEpisodes``
    exactly (30/30, 70/70, 28/28), all unique .m3u8, ep1/middle/last
    all answer 206 with a real ``#EXTM3U``. The drama id is the poster
    id (``/c/<id>.webp``) and the ``/api/eps/<id>`` link on the page.
    The importer uses the API as the fallback when the page carries no
    ``v.dramadog.app`` stream: ep1 + last episode are Range-probed, the
    middle episodes are stored active-by-pattern exactly as in the
    ``v.dramadog.app`` path.

  * Mirror preference (measured 2026-12-09, exhaustive trace lane A):
    ``/api/eps/<id>`` answers one object per mirror; the rotating
    ``v.<digits>.xyz`` mirror's manifests are Cloudflare-gated even for
    a headless browser, while ``v.dramadog.app`` verifies (`#EXTM3U`,
    10 s segments, ``video.provideoshrot.com`` segments). The
    ``v.dramadog.app`` mirror is preferred by host from the response
    (``prefer_api_mirror``); the rotating hostname is never hardcoded.
  * Cloudflare: the drama pages and ``/api/eps`` answer 403 to plain
    urllib from a datacenter IP — the trace passes them only through a
    headless browser (Obscura `--stealth`). This module has no
    clearance/bypass helper and none is invented here: the fetch seam
    (`fetch=` on `fetch_episode_urls` / `unwrap_dramadog`, `fetcher=`
    on `sync`) is where the operator's CF-passing fetcher is injected,
    and the default plain-urllib path is documented as CF-gated.
    ``unwrap_dramadog`` therefore reports a 403 as `blocked` with a
    note naming the seam, rather than as a dead title.
  * Title search has a CF-free path (robots re-check 2026-12-09 §2
    F7): ``GET /search?q=<term>`` passes Cloudflare with a plain
    browser-UA curl (live 2026-12-09: ``/search?q=test`` → 200, 12
    unique ``/drama/<slug>`` hits), while ``/api/eps`` needs a
    CF-passing fetcher. ``search_dramas`` + ``parse_search_results``
    implement it; top ~10 per query, pagination untested.
  * The site also exposes JSON APIs (netcap 2026-12-09): discovery
    ``GET /api/suggest?q=<term>`` → items ``{t, s, c, e}`` (title,
    slug, cover, episode count); episodes ``GET /api/eps/<id>`` →
    ``[{host, urls}]`` with a PER-DRAMA host set (never hardcode a
    mirror list); flags ``GET /api/geo`` → ``{"tg", "bot", "low"}``;
    telemetry ``POST /api/e`` (page-view + image-performance events
    with a caller-supplied uid). ``suggest_dramas``,
    ``fetch_episode_groups``, ``fetch_geo`` and ``post_telemetry``
    implement them. The /px/ relay fetcher for the manifests those
    APIs return is implemented below (``px_relay_url`` + the
    ``build_record`` relay staging).
  * The episode API's manifest URLs sit on hosts the site's own
    player.js relays through ``GET /px/<host>/<path>`` when the host
    matches ``^https://(video-v\\d+\\.mydramawave\\.com|video\\.toonshort\\.com|oss\\.sixthshort\\.com)/``
    (robots re-check 2026-12-09 §2 F1, P0): the relay returns the
    upstream bytes verbatim and dodges CORS/Referer blocks. Proven live
    2026-12-09: /api/eps/34670 ep1 via /px/ → 200, 1,750 B, valid
    #EXTM3U, byte-identical to the direct fetch. ``build_record`` stages
    the relay URL for PX-host episodes (upstream kept in
    raw_meta.upstream_url); the host always comes from the live /api/eps
    response, never hardcoded.

One post per series (media_type "series"), one release per episode
(season 1, episode N), one source per release: source_url is the drama
page, final_url is the episode .m3u8, playback_type "direct". Episode 1
and the last episode are Range-probed per title (with the dramadog.app
Referer — the episode CDNs 403 a bare probe); the middle episodes are
stored active-by-pattern (the pattern is verified at both ends of every
title, and the play-time Stage-2 probe is the final gate) with
``raw_meta.pattern_derived`` set so the provenance is honest.

Isolation is the whole point: this writes only to the vault named by
``--db``, which defaults to ``/home/ubuntu/radd-stream-data/dramadog.db``.
It never imports the production ``fast_fetch.db``/merged catalog and never
runs the unified ``save_scraped_data`` path. A later ``merge_catalogs.py``
run is the only thing allowed to bring these rows into the unified catalog.

Stdlib only. Polite by default (sequential fetches, a 0.25 s floor between
request starts) because this runs on a one-core box.

Usage:
    python3 -S Fast_Fetch/importers/import_dramadog.py sync --limit 200
    python3 -S Fast_Fetch/importers/import_dramadog.py sync --limit 20 --db /tmp/dramadog.db
    python3 -S Fast_Fetch/importers/import_dramadog.py verify
    python3 -S Fast_Fetch/importers/import_dramadog.py stats
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch  # noqa: E402  (path bootstrap must run first)

try:
    from domain_resolver import get_active_base_url, resolve_if_dead
except Exception:  # noqa: BLE001 - registry wiring is optional offline
    def get_active_base_url(site_name, fallback_default=None, registry_path=None):  # type: ignore
        return fallback_default or ""

    def resolve_if_dead(site_name, registry_path=None):  # type: ignore
        return ""

SITE = "dramadog"
SITE_NAME = "dramadog"
DEFAULT_BASE_URL = "https://dramadog.app"
DEFAULT_DB_PATH = Path("/home/ubuntu/radd-stream-data/dramadog.db")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
PAGE_TIMEOUT = 30
PROBE_TIMEOUT = 15
DEFAULT_DELAY = 0.25
SITEMAP_TIMEOUT = 30
MAX_EPISODES_PER_TITLE = 500

SERVICE = "dramadog"
SERVICE_TIER = 1
# The /api/eps mirror to prefer (see prefer_api_mirror): the stable
# v.dramadog.app host. The rotating v.<digits>.xyz mirror is never named
# anywhere in this module — its hostname rotates and its manifests are
# Cloudflare-gated even for a headless browser.
PREFERRED_API_HOST = "v.dramadog.app"
# Episode CDNs are hotlink-gated: v.73920583.xyz answers 403 to a bare
# Range probe and 206 with Referer: https://dramadog.app/ (measured live
# 2026-11-23). The probe sends the site origin, as a browser player would.
REFERER = DEFAULT_BASE_URL + "/"
PLAYBACK_DIRECT = "direct"
DEFAULT_SOURCE_STATUS = "active"

SITEMAP_INDEX_RE = re.compile(r"""<loc>(https?://[^<]+)</loc>""", re.I)
DRAMA_URL_RE = re.compile(r"""https?://dramadog\.app/drama/([A-Za-z0-9_-]+)/?""")
JSON_LD_RE = re.compile(
    r"""<script[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.I | re.S)
M3U8_RE = re.compile(
    # The stream id is numeric on goodshort/blinkdrama (…/31001925906/…)
    # and the drama slug on blinkdrama/flickreels (…/hearts-under-fire/…);
    # both forms play (ep1/ep2/ep30 → 206, verified live 2026-11-10) and
    # both generalize to epN by substitution, so one pattern covers them.
    r"""https?://v\.dramadog\.app/hls/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/ep1\.m3u8""")
DATA_EP_RE = re.compile(r"""data-ep=["'](\d+)["']""")
EPISODE_COUNT_RE = re.compile(
    r"""numberOfEpisodes["']?\s*:\s*(\d+)""", re.I)
# The drama id behind /api/eps/<id>: the page links it, and the poster
# /c/<id>.webp carries the same number (verified 3/3 platforms).
DRAMA_ID_RE = re.compile(r"""/api/eps/(\d+)""")
POSTER_ID_RE = re.compile(r"""/c/(\d+)\.webp""")
# The /px/ relay (robots re-check 2026-12-09 §2 F1, P0): player.js —
# "if the other side doesn't give cross-site permission or refuses
# external referer, go through this site's /px/ relay" —
# viaRelay = (u) => (!u || !PX.test(u) || (NATIVE && u.includes('mydramawave.com/')) ? u : '/px/' + u.slice(8))
# Live proof 2026-12-09 (VM curl): /api/eps/34670 ep1 manifest relayed
# as /px/video-v6.mydramawave.com/vt/vision/35696/1_…_h264.m3u8 → 200,
# 1,750 B, valid #EXTM3U, byte-identical to the direct fetch. The host
# comes from the live /api/eps response, never hardcoded: video-v<N>
# rotates per episode (v6 → v10 → v81 within one drama, measured live).
PX_RE = re.compile(
    r"""^https://(video-v\d+\.mydramawave\.com|video\.toonshort\.com|oss\.sixthshort\.com)/""")


def log(message: str) -> None:
    print(message, flush=True)


def _clean_title(title: str | None) -> str:
    text = html_mod.unescape(str(title or "")).strip()
    text = re.sub(r"""\s+""", " ", text)
    return text


def _slug_key(slug: str) -> str:
    return "dramadog-%s" % slug


def http_get(url: str, timeout: int = PAGE_TIMEOUT) -> tuple:
    """One GET. Returns (status, text). Transport failure is (0, "")."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "ignore")
        except Exception:
            return e.code, ""
    except Exception:
        return 0, ""


def probe_m3u8(url: str, timeout: int = PROBE_TIMEOUT) -> dict:
    """Range-probe one .m3u8. Returns {ok, status, is_playlist}.

    Sends the dramadog.app Referer: the episode CDNs are hotlink-gated and
    answer 403 to a bare probe (measured 2026-11-23 on v.73920583.xyz).
    """
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Range": "bytes=0-511",
        "Referer": REFERER})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            head = resp.read(512)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            ok = resp.status in (200, 206) and (
                "mpegurl" in ctype or "m3u8" in ctype
                or head[:7] == b"#EXTM3U")
            return {"ok": ok, "status": resp.status,
                    "is_playlist": head[:7] == b"#EXTM3U"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "is_playlist": False}
    except Exception:
        return {"ok": False, "status": 0, "is_playlist": False}


def parse_sitemap_index(xml: str) -> list:
    """Child sitemap URLs from the index (drama sitemaps only)."""
    out = []
    for loc in SITEMAP_INDEX_RE.findall(xml or ""):
        if "sitemap-pages" in loc:
            continue  # static pages, not dramas
        if loc.endswith(".xml"):
            out.append(loc)
    return out


def parse_child_sitemap(xml: str) -> list:
    """Drama page URLs from one per-platform child sitemap."""
    urls = []
    for loc in SITEMAP_INDEX_RE.findall(xml or ""):
        if "/drama/" in loc:
            urls.append(loc.rstrip("/"))
    return urls


def parse_drama_page(html: str, page_url: str) -> dict | None:
    """JSON-LD + ep1 stream off one drama page. None when unparsable.

    Two stream shapes exist. The ``v.dramadog.app`` platforms embed the
    ep1 .m3u8 directly (``platform``/``stream_id``). The other platforms
    (dramawave, yourchannel, reelshort, …) embed no ``v.dramadog.app``
    URL; they carry a JSON-LD ``VideoObject`` with ep1's ``contentUrl``
    on the platform CDN plus a numeric ``drama_id`` (poster ``/c/<id>``
    or the ``/api/eps/<id>`` link) that the ``/api/eps/<id>`` episode
    API answers for — ``fetch_episode_urls`` fills ``episode_urls``.
    """
    slug_m = re.search(r"""/drama/([A-Za-z0-9_-]+)""", page_url)
    slug = slug_m.group(1) if slug_m else ""
    if not slug:
        return None
    ld = {}
    video_object_url = None
    for block in JSON_LD_RE.findall(html or ""):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        if isinstance(data, dict) and data.get("@type") == "TVSeries":
            ld = data
            break
        if isinstance(data, dict):
            graph = data.get("@graph") or []
            for node in graph if isinstance(graph, list) else []:
                if isinstance(node, dict) and node.get("@type") == "TVSeries":
                    ld = node
                    break
        if ld:
            break
    for block in JSON_LD_RE.findall(html or ""):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        if isinstance(data, dict) and data.get("@type") == "VideoObject":
            video_object_url = data.get("contentUrl")
            break
    drama_id = None
    id_m = DRAMA_ID_RE.search(html or "")
    if id_m:
        drama_id = id_m.group(1)
    if not drama_id:
        poster_m = POSTER_ID_RE.search(html or "")
        if poster_m:
            drama_id = poster_m.group(1)
    title = _clean_title(ld.get("name")) if ld else ""
    if not title:
        title_m = re.search(r"""<title>([^<]*)</title>""", html or "", re.I)
        title = _clean_title(title_m.group(1).split("|")[0]) if title_m else slug
    episodes = None
    if ld:
        try:
            episodes = int(ld.get("numberOfEpisodes") or 0) or None
        except (TypeError, ValueError):
            episodes = None
    if not episodes:
        count_m = EPISODE_COUNT_RE.search(html or "")
        if count_m:
            episodes = int(count_m.group(1))
    data_eps = [int(n) for n in DATA_EP_RE.findall(html or "")]
    max_data_ep = max(data_eps) if data_eps else 0
    if not episodes:
        episodes = max_data_ep or 1
    m3u8_m = M3U8_RE.search(html or "")
    platform = m3u8_m.group(1) if m3u8_m else None
    stream_id = m3u8_m.group(2) if m3u8_m else None
    genres = ld.get("genre") if isinstance(ld, dict) else None
    if isinstance(genres, str):
        genres = [genres]
    poster = ld.get("image") if isinstance(ld, dict) else None
    if isinstance(poster, dict):
        poster = poster.get("url")
    year = None
    date_pub = (ld.get("datePublished") or "") if isinstance(ld, dict) else ""
    year_m = re.search(r"""(19|20)\d{2}""", str(date_pub))
    if year_m:
        year = int(year_m.group(0))
    return {
        "url": page_url, "slug": slug, "title": title,
        "clean_title": title, "year": year,
        "synopsis": _clean_title(ld.get("description")) if ld else None,
        "genres": ", ".join(g for g in (genres or []) if g) or None,
        "poster_url": poster if isinstance(poster, str) else None,
        "episodes": episodes, "max_data_ep": max_data_ep,
        "platform": platform, "stream_id": stream_id,
        "drama_id": drama_id, "video_object_url": video_object_url,
        "episode_urls": None,
        "is_18_plus": fast_fetch.is_adult_title(title, source_site=SITE),
        "raw_meta": {"platform": platform, "stream_id": stream_id,
                     "drama_id": drama_id,
                     "video_object_url": video_object_url,
                     "max_data_ep": max_data_ep},
    }


def prefer_api_mirror(data) -> list:
    """The episode .m3u8 list off one ``/api/eps/<id>`` answer, mirror-aware.

    The API answers a list of ``{"host": ..., "urls": [...]}`` objects, one
    per mirror, in no guaranteed order. Measured live 2026-12-09
    (exhaustive site trace, lane A): the first mirror was the rotating
    ``v.<digits>.xyz`` host, whose manifests are Cloudflare-gated even
    for a headless browser, while the second was ``v.dramadog.app``,
    whose manifests verify (`#EXTM3U`, 10 s segments). The preferred
    mirror is therefore picked by host from the response — never
    hardcoded by position, and the rotating hostname is never named
    here at all, so a rotation cannot silently re-point the resolver
    at the gated mirror. A single-mirror answer, or one with no
    preferred host, falls back to the first entry that carries URLs.
    """
    entries = []
    if isinstance(data, list):
        entries = [e for e in data if isinstance(e, dict)]
    elif isinstance(data, dict):
        entries = [data]
    usable = []
    for entry in entries:
        urls = entry.get("urls")
        if not isinstance(urls, list):
            continue
        clean = [u for u in urls
                 if isinstance(u, str) and u.startswith("http")
                 and u.endswith(".m3u8")]
        if clean:
            usable.append((str(entry.get("host") or ""), clean))
    if not usable:
        return []
    for host, urls in usable:
        if host == PREFERRED_API_HOST or any(
                urllib.parse.urlsplit(u).netloc == PREFERRED_API_HOST
                for u in urls):
            return urls
    return usable[0][1]


def fetch_episode_urls(base_url: str, drama_id: str, fetch=None) -> list:
    """Episode .m3u8 list off ``GET <base>/api/eps/<drama_id>``.

    The API answers ``[{"host": ..., "urls": [ep1, …, epN]}]`` with one
    URL per episode in order; the count matched ``numberOfEpisodes``
    exactly on every platform probed live (30/30, 70/70, 28/28). Any
    transport failure, non-200, unparsable body or empty list returns
    [] — the caller then skips the title, never stages a guess. When
    the answer carries several mirrors, the ``v.dramadog.app`` one is
    preferred (see ``prefer_api_mirror``): the rotating mirror's
    manifests are Cloudflare-gated even for a headless browser.
    """
    fetch = fetch or (lambda url: http_get(url, timeout=SITEMAP_TIMEOUT)[0:2])
    if not drama_id:
        return []
    status, body = fetch("%s/api/eps/%s" % (base_url.rstrip("/"), drama_id))
    if status != 200 or not body:
        return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    return prefer_api_mirror(data)


SEARCH_LINK_RE = re.compile(
    r"""<a[^>]+href=["'](/drama/[A-Za-z0-9_-]+/?)["'][^>]*>(.*?)</a>""",
    re.I | re.S)
SEARCH_TITLE_RE = re.compile(r"""<h3[^>]*>(.*?)</h3>""", re.I | re.S)


def parse_search_results(html: str, base_url: str = DEFAULT_BASE_URL) -> list:
    """Drama hits off a ``/search?q=`` page: [{slug, title, url}].

    Each result is ``<a href="/drama/<slug>">`` holding a poster and
    ``<h3 class="card-title">Title</h3>`` (live shape 2026-12-09).
    Duplicates collapse in first-seen order; a missing title falls
    back to the slug. Non-drama links are ignored.
    """
    out = []
    seen = set()
    for href, inner in SEARCH_LINK_RE.findall(html or ""):
        slug = href.strip("/").split("/")[1]
        if slug in seen:
            continue
        seen.add(slug)
        title_m = SEARCH_TITLE_RE.search(inner)
        raw = title_m.group(1) if title_m else inner
        title = _clean_title(re.sub(r"""<[^>]+>""", " ", raw)) or slug
        out.append({"slug": slug, "title": title,
                    "url": base_url.rstrip("/") + "/drama/" + slug})
    return out


def search_dramas(query: str, base_url: str = DEFAULT_BASE_URL, fetch=None,
                  limit: int = 10) -> list:
    """Title search via ``GET <base>/search?q=<query>`` — the CF-free
    search path (robots re-check 2026-12-09 §2 F7). Unlike ``/api/eps``
    (CF-403 for curl, Obscura required), the search page passes
    Cloudflare with a plain browser-UA curl: live 2026-12-09,
    ``/search?q=test`` → 200 with 12 unique /drama/ slugs. Returns up
    to ``limit`` hits (top ~10 per query live; pagination untested).
    Fails closed: a blank query, a non-200, or an empty body returns [].
    """
    if not (query or "").strip():
        return []
    fetch = fetch or (lambda url: http_get(url, timeout=PAGE_TIMEOUT)[0:2])
    url = "%s/search?q=%s" % (base_url.rstrip("/"),
                              urllib.parse.quote_plus(query.strip()))
    status, body = fetch(url)
    if status != 200 or not body:
        return []
    return parse_search_results(body, base_url)[:max(0, limit)]


def parse_suggest_results(body: str, base_url: str = DEFAULT_BASE_URL) -> list:
    """Discovery hits off ``GET /api/suggest?q=``: [{title, slug, cover,
    episodes, url}].

    Items carry ``{t, s, c, e}`` (title, slug, cover, episode count) —
    netcap 2026-12-09: ``q=prison`` → 200, 6 results, first hit "My
    Prison Girlfriend" (slug ``my-prison-girlfriend``, 7 eps). Accepts
    a bare JSON array or a ``{"results"|"data"|"items"|"suggestions":
    [...]}`` wrapper. Unparsable, empty, or slug-less items return [].
    """
    try:
        data = json.loads(body or "")
    except Exception:
        return []
    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("results", "data", "items", "suggestions"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = item.get("s") or ""
        if not slug:
            continue
        try:
            episodes = int(item.get("e") or 0) or None
        except (TypeError, ValueError):
            episodes = None
        out.append({"title": _clean_title(item.get("t")) or str(slug),
                    "slug": str(slug),
                    "cover": item.get("c") or None,
                    "episodes": episodes,
                    "url": base_url.rstrip("/") + "/drama/" + str(slug)})
    return out


def suggest_dramas(query: str, base_url: str = DEFAULT_BASE_URL, fetch=None,
                   limit: int = 10) -> list:
    """Title discovery via ``GET <base>/api/suggest?q=<query>``.

    Netcap 2026-12-09: ``q=prison`` → 200, 6 results. Needs a
    CF-passing fetcher headlessly (unlike ``/search``, which passes
    with a plain curl) — the ``/search`` client stays the CF-free
    fallback. Fails closed: blank query, non-200, or empty body → [].
    """
    if not (query or "").strip():
        return []
    fetch = fetch or (lambda url: http_get(url, timeout=PAGE_TIMEOUT)[0:2])
    url = "%s/api/suggest?q=%s" % (base_url.rstrip("/"),
                                   urllib.parse.quote_plus(query.strip()))
    status, body = fetch(url)
    if status != 200 or not body:
        return []
    return parse_suggest_results(body, base_url)[:max(0, limit)]


def fetch_episode_groups(base_url: str, drama_id: str, fetch=None) -> list:
    """The ``/api/eps/<drama_id>`` answer preserved per host:
    [{host, urls}].

    The host set is PER-DRAMA — netcap 2026-12-09: id 21726 → 2 items
    (``v.73920583.xyz`` + ``v.dramadog.app``, 51 URLs each); id 33475
    → 1 item only (``video-v1.mydramawave.com``, 7 URLs). Never
    hardcode a mirror list; never assume a fixed host count. Any
    transport failure, non-200, unparsable body, or empty list
    returns [] — the caller then skips the title, never stages a guess.
    """
    fetch = fetch or (lambda url: http_get(url, timeout=SITEMAP_TIMEOUT)[0:2])
    if not drama_id:
        return []
    status, body = fetch("%s/api/eps/%s" % (base_url.rstrip("/"), drama_id))
    if status != 200 or not body:
        return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    groups = None
    if isinstance(data, list):
        groups = data
    elif isinstance(data, dict):
        for key in ("results", "data", "items", "episodes"):
            if isinstance(data.get(key), list):
                groups = data[key]
                break
    if not isinstance(groups, list):
        return []
    out = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        urls = [u for u in (group.get("urls") or [])
                if isinstance(u, str) and u.startswith("http")
                and u.endswith(".m3u8")]
        if urls:
            out.append({"host": group.get("host") or None, "urls": urls})
    return out


def fetch_geo(base_url: str = DEFAULT_BASE_URL, fetch=None) -> dict:
    """``GET <base>/api/geo`` — the site's geo/flags probe.

    Netcap 2026-12-09: → 200 ``{"tg": 1, "bot": "dramadog_app_bot",
    "low": 1}``. A flags answer, not content. Fails closed: any
    transport failure, non-200, or unparsable body returns {}.
    """
    fetch = fetch or (lambda url: http_get(url, timeout=PAGE_TIMEOUT)[0:2])
    status, body = fetch(base_url.rstrip("/") + "/api/geo")
    if status != 200 or not body:
        return {}
    try:
        data = json.loads(body)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def http_post_json(url: str, payload: dict, timeout: int = PAGE_TIMEOUT) -> tuple:
    """One JSON POST. Returns (status, text). Transport failure is (0, "")."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": USER_AGENT, "Content-Type": "application/json",
        "Accept": "application/json, */*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "ignore")
        except Exception:
            return e.code, ""
    except Exception:
        return 0, ""


def post_telemetry(events, uid: str, base_url: str = DEFAULT_BASE_URL,
                   post=None) -> dict:
    """``POST <base>/api/e`` — page-view + image-performance telemetry
    with a uid (netcap 2026-12-09).

    The caller supplies the uid and the event list; nothing is
    hardcoded here — no live uid, CSRF value, or signed URL from any
    capture is copied into this module. A blank uid or an empty event
    list sends nothing ({"status": 0, "body": ""}). Returns
    {"status", "body"}; the server's answer is telemetry
    acknowledgement, not content, so no body shape is assumed.
    """
    if not (uid or "").strip() or not events:
        return {"status": 0, "body": ""}
    post = post or http_post_json
    status, body = post(base_url.rstrip("/") + "/api/e",
                        {"uid": uid, "events": list(events)})
    return {"status": status, "body": body or ""}


def px_relay_url(manifest_url: str, base_url: str = DEFAULT_BASE_URL) -> str | None:
    """The /px/ relay URL for one manifest URL, or None when its host is
    not in the PX set. ``u.slice(8)`` in player.js strips the ``https://``
    prefix; the host is taken from the live /api/eps response, so a
    rotating video-v<N> host is relayed as-is and never hardcoded.
    Returns None for non-https URLs, non-PX hosts, and lookalike hosts
    (the regex requires ``/`` right after the host, so
    ``video-v1.mydramawave.com.evil.com`` does not match)."""
    if not isinstance(manifest_url, str) or not PX_RE.match(manifest_url):
        return None
    return base_url.rstrip("/") + "/px/" + manifest_url[len("https://"):]


def relayed_manifest_url(manifest_url: str, base_url: str = DEFAULT_BASE_URL) -> str:
    """The URL to fetch a manifest from: the /px/ relay when its host
    matches PX, the manifest URL itself otherwise."""
    relay = px_relay_url(manifest_url, base_url)
    return relay if relay is not None else manifest_url


def fetch_manifest(manifest_url: str, base_url: str = DEFAULT_BASE_URL,
                   fetch=None) -> dict:
    """Fetch one manifest, through /px/ when its host matches PX.

    Returns {"status", "body", "via_relay", "is_playlist", "url"}.
    A non-200 or a body that is not a playlist is not ok — the caller
    treats it as a failed fetch, never as a staged guess. ``fetch`` is
    the injectable (status, body) callable; the live path uses http_get.
    """
    fetch = fetch or (lambda url: http_get(url, timeout=PROBE_TIMEOUT)[0:2])
    relay = px_relay_url(manifest_url, base_url)
    url = relay if relay is not None else manifest_url
    status, body = fetch(url)
    return {"status": status, "body": body or "",
            "via_relay": relay is not None,
            "is_playlist": (body or "")[:7] == "#EXTM3U", "url": url}


def episode_url(platform: str, stream_id: str, episode: int) -> str:
    return ("https://v.dramadog.app/hls/%s/%s/ep%d.m3u8"
            % (platform, stream_id, episode))


def unwrap_dramadog(drama_url: str, fetch=None, probe=None) -> dict:
    """Drama page URL -> {status, slug, title, drama_id, mirror_host,
    episodes:[{episode, playlist_url, referer, status}], notes}.

    Drama page -> (embedded ``v.dramadog.app`` pattern, or
    ``GET /api/eps/<drama_id>``) -> per-episode ``playlist.m3u8``.
    The API path prefers the ``v.dramadog.app`` mirror (see
    ``prefer_api_mirror``) and never hardcodes the rotating mirror
    host. Every playlist carries ``Referer: https://dramadog.app/``:
    the episode CDNs are hotlink-gated and answer 403 to a bare probe
    (measured 2026-11-23), so the referer is part of the answer, not
    an afterthought.

    `fetch` is (status, body) — the same seam `sync` uses — and
    `probe` is `probe(url) -> {"ok": ..., "status": ..., "is_playlist":
    ...}` in the `probe_m3u8` vocabulary. Without a probe the
    episodes are `unverified` (pattern-derived, both ends unprobed);
    with one, episode 1 and the last episode carry the probe's
    verdict and the middle episodes stay `unverified`, exactly the
    staging rule in `build_record`. A 403 anywhere is `blocked` with
    a note naming the CF-passing fetch seam — the pages are
    Cloudflare-gated to plain urllib, and a gate is not a dead title.
    """
    notes: list[str] = []
    if not drama_url or "/drama/" not in drama_url:
        return {"site": SITE, "url": drama_url, "status": "unknown",
                "slug": None, "title": None, "drama_id": None,
                "mirror_host": None, "episodes": [],
                "notes": ["not a dramadog.app drama URL"]}
    fetch = fetch or (lambda url: http_get(url, timeout=SITEMAP_TIMEOUT)[0:2])
    status, html = fetch(drama_url)
    if status != 200 or not html:
        result_status = ("dead" if status in (404, 410)
                         else "blocked" if status in (401, 403, 429)
                         else "unknown")
        notes.append(f"drama page HTTP {status}")
        if status in (401, 403, 429):
            notes.append("Cloudflare-gated: pass a CF-passing fetcher "
                         "via fetch= (this module invents no bypass)")
        return {"site": SITE, "url": drama_url, "status": result_status,
                "slug": None, "title": None, "drama_id": None,
                "mirror_host": None, "episodes": [], "notes": notes}
    page = parse_drama_page(html, drama_url)
    if page is None:
        return {"site": SITE, "url": drama_url, "status": "unknown",
                "slug": None, "title": None, "drama_id": None,
                "mirror_host": None, "episodes": [],
                "notes": ["drama page did not parse"]}
    urls: list[str] = []
    source = None
    if page.get("platform") and page.get("stream_id"):
        source = "pattern"
        total = min(int(page.get("episodes") or 1), MAX_EPISODES_PER_TITLE)
        urls = [episode_url(page["platform"], page["stream_id"], n)
                for n in range(1, total + 1)]
    elif page.get("drama_id"):
        source = "api"
        base = "%s://%s" % urllib.parse.urlsplit(drama_url)[:2]
        urls = fetch_episode_urls(base, page["drama_id"], fetch)
        if not urls:
            notes.append("GET /api/eps/%s returned no episode URLs"
                         % page["drama_id"])
    if not urls:
        if page.get("video_object_url"):
            notes.append("page carries only a platform VideoObject URL "
                         "(episode 1); the episode API is the per-episode path")
        return {"site": SITE, "url": drama_url, "status": "unknown",
                "slug": page["slug"], "title": page["title"],
                "drama_id": page.get("drama_id"), "mirror_host": None,
                "episodes": [], "notes": notes}
    mirror_host = urllib.parse.urlsplit(urls[0]).netloc or None
    verdicts: dict[int, str] = {}
    if probe is not None:
        for index in (0, len(urls) - 1):
            try:
                answer = probe(urls[index])
            except Exception:
                answer = {"ok": False, "status": 0, "is_playlist": False}
            verdicts[index] = ("active" if (answer or {}).get("ok")
                               else "dead" if (answer or {}).get("status") in (404, 410)
                               else "blocked" if (answer or {}).get("status") in (401, 403, 429)
                               else "unverified")
    episodes = []
    for n, url in enumerate(urls, start=1):
        episodes.append({
            "episode": n, "playlist_url": url, "referer": REFERER,
            "status": verdicts.get(n - 1, "unverified"),
        })
    if verdicts:
        probed = [verdicts[i] for i in sorted(verdicts)]
        overall = ("active" if "active" in probed
                   else "dead" if all(v == "dead" for v in probed)
                   else "blocked" if all(v == "blocked" for v in probed)
                   else "unverified")
    else:
        overall = "unverified"
    notes.append("episode URLs from the %s (%s mirror)"
                 % (("v.dramadog.app pattern" if source == "pattern"
                    else "/api/eps list"), mirror_host))
    return {"site": SITE, "url": drama_url, "status": overall,
            "slug": page["slug"], "title": page["title"],
            "drama_id": page.get("drama_id"), "mirror_host": mirror_host,
            "episodes": episodes, "notes": notes}

def build_record(page: dict, probe=None, base_url: str = DEFAULT_BASE_URL) -> dict | None:
    """One drama page -> one post with one release per episode.

    ``probe`` is the Range-probe callable (default probe_m3u8); tests inject
    a fake. Two URL sources, same proof shape: the episode list is either
    the ``v.dramadog.app`` pattern (platform + stream id) or the
    ``/api/eps/<drama_id>`` list (one explicit .m3u8 per episode).
    Episode 1 and the last episode are probed; middle episodes are
    stored active-by-pattern with raw_meta.pattern_derived set. On the
    API path a last episode that does not probe is trimmed (up to 3
    trailing URLs) instead of staging episodes that do not exist; on
    the pattern path the count falls back to the data-ep max, as before.
    On the API path each manifest URL whose host matches the PX regex is
    staged as its /px/ relay URL (fetch_manifest's rule): the relay
    returns the upstream bytes verbatim and dodges the CORS/Referer
    blocks the upstream hosts enforce in browsers. The upstream URL is
    kept in raw_meta.upstream_url so the staged URL is never a mystery.
    """
    probe = probe or probe_m3u8
    episode_source = None
    urls = []
    relayed = {}
    if page.get("platform") and page.get("stream_id"):
        episode_source = "pattern"
        total = min(int(page.get("episodes") or 1), MAX_EPISODES_PER_TITLE)
        urls = [episode_url(page["platform"], page["stream_id"], n)
                for n in range(1, total + 1)]
    elif page.get("episode_urls"):
        episode_source = "api"
        urls = list(page["episode_urls"])[:MAX_EPISODES_PER_TITLE]
        for upstream in urls:
            relay = px_relay_url(upstream, base_url)
            if relay is not None:
                relayed[upstream] = relay
        urls = [relayed.get(u, u) for u in urls]
    if not urls:
        return None
    first = probe(urls[0])
    if not first["ok"]:
        return None
    last = probe(urls[-1])
    if not last["ok"]:
        if episode_source == "pattern" and page.get("max_data_ep"):
            total = min(int(page["max_data_ep"]), MAX_EPISODES_PER_TITLE)
            urls = [episode_url(page["platform"], page["stream_id"], n)
                    for n in range(1, total + 1)]
            last = probe(urls[-1])
        elif episode_source == "api":
            trimmed = 0
            while len(urls) > 1 and not probe(urls[-1])["ok"] and trimmed < 3:
                urls.pop()
                trimmed += 1
            last = probe(urls[-1])
        if not last["ok"]:
            return None
    total = len(urls)
    if episode_source == "pattern":
        resource_prefix = "%s/%s" % (page["platform"], page["stream_id"])
    else:
        resource_prefix = "api/%s" % (page.get("drama_id") or "unknown")
    releases = []
    upstream_of = {relay: upstream for upstream, relay in relayed.items()}
    for n, url in enumerate(urls, start=1):
        source_meta = {"pattern_derived": n not in (1, total),
                       "probed": n in (1, total),
                       "episode_source": episode_source,
                       "referer": REFERER,
                       "via_relay": url in upstream_of}
        if url in upstream_of:
            source_meta["upstream_url"] = upstream_of[url]
        releases.append({
            "label": "Episode %d" % n, "quality": None, "resolution": None,
            "size_bytes": None, "codec": None, "season": 1, "episode": n,
            "audio": None, "bridge_url": page["url"],
            "raw_meta": {"probed": n in (1, total)},
            "sources": [{
                "source_name": SERVICE, "service": SERVICE,
                "service_tier": SERVICE_TIER,
                "resource_id": "%s/ep%d" % (resource_prefix, n),
                "source_url": page["url"], "final_url": url,
                "playback_type": PLAYBACK_DIRECT,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0, "quality": None,
                "mime_type": "application/vnd.apple.mpegurl",
                "last_checked": int(time.time()),
                "raw_meta": source_meta,
            }],
        })
    return {
        "canonical_key": _slug_key(page["slug"]),
        "title": page["title"], "clean_title": page["clean_title"],
        "year": page["year"], "media_type": "series",
        "poster_url": page["poster_url"], "backdrop_url": None,
        "backdrop_urls": None, "imdb_id": None, "tmdb_id": None,
        "imdb_rating": None, "synopsis": page["synopsis"],
        "genres": page["genres"], "director": None, "cast_names": None,
        "duration": None, "release_date": None, "languages": None,
        "industry": None, "country": None, "seasons": "1",
        "url": page["url"], "slug": page["slug"],
        "is_18_plus": page["is_18_plus"], "is_animated": 0,
        "source_site": SITE, "raw_meta": page["raw_meta"],
        "releases": releases,
    }


# ---------------------------------------------------------------------------
# Staging database (same shape as import_archive / import_themoviebox)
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
    source_site TEXT DEFAULT 'dramadog',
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
    service_tier INTEGER DEFAULT 1,
    resource_id TEXT,
    source_url TEXT,
    final_url TEXT,
    playback_type TEXT DEFAULT 'direct',
    status TEXT DEFAULT 'active',
    is_temporary INTEGER DEFAULT 0,
    quality TEXT,
    mime_type TEXT,
    last_checked INTEGER,
    raw_meta TEXT,
    FOREIGN KEY (release_id) REFERENCES releases(id)
);
"""

_SCHEMA_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_dramadog_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_dramadog_posts_key ON posts(canonical_key);
CREATE INDEX IF NOT EXISTS idx_dramadog_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_dramadog_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_dramadog_releases_post ON releases(post_canonical_key);
CREATE INDEX IF NOT EXISTS idx_dramadog_sitemap_scraped ON sitemap_cache(scraped);
"""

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
    "release_id", "source_name", "service", "service_tier", "resource_id",
    "source_url", "final_url", "playback_type", "status", "is_temporary",
    "quality", "mime_type", "last_checked", "raw_meta",
)
INTEGER_COLUMNS = {
    "year", "size_bytes", "season_number", "episode_number", "is_18_plus",
    "is_animated", "is_temporary", "last_checked", "service_tier",
}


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


def export_staging(db_path: Path | str = DEFAULT_DB_PATH, posts=(),
                   conn: sqlite3.Connection | None = None) -> dict:
    """Upsert records; a re-export of one item replaces its releases+sources."""
    own = conn is None
    totals = {"posts_written": 0, "releases_written": 0, "sources_written": 0,
              "skipped": 0}
    if own:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        for post in posts or ():
            if not post or not post.get("clean_title") or not post.get("canonical_key"):
                totals["skipped"] += 1
                continue
            values = dict(post)
            values["source_site"] = SITE
            values["raw_meta"] = json.dumps(post.get("raw_meta") or {},
                                            ensure_ascii=False)
            columns = [c for c in POST_COLUMNS if c in values]
            updates = ", ".join(
                f"{c} = excluded.{c}" for c in columns
                if c not in ("canonical_key", "scraped_at", "is_18_plus", "is_animated"))
            conn.execute(
                f"INSERT INTO posts ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})"
                f" ON CONFLICT(canonical_key) DO UPDATE SET "
                "is_18_plus = MAX(posts.is_18_plus, excluded.is_18_plus), "
                "is_animated = MAX(posts.is_animated, excluded.is_animated), "
                f"{updates}",
                [values[c] for c in columns])
            conn.execute(
                "DELETE FROM sources WHERE release_id IN ("
                " SELECT id FROM releases WHERE post_canonical_key = ?"
                " AND COALESCE(origin_url,'') = COALESCE(?, ''))",
                (post["canonical_key"], post.get("url")))
            conn.execute(
                "DELETE FROM releases WHERE post_canonical_key = ?"
                " AND COALESCE(origin_url,'') = COALESCE(?, '')",
                (post["canonical_key"], post.get("url")))
            for rel in post.get("releases") or []:
                cur = conn.execute(
                    "INSERT INTO releases (post_canonical_key, label, quality,"
                    " resolution, size_bytes, codec, season_number, episode_number,"
                    " audio_languages, bridge_url, origin_url, raw_meta)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (post["canonical_key"], rel.get("label"), rel.get("quality"),
                     rel.get("resolution"), rel.get("size_bytes"), rel.get("codec"),
                     rel.get("season"), rel.get("episode"), rel.get("audio"),
                     rel.get("bridge_url"), post.get("url"),
                     json.dumps(rel.get("raw_meta") or {}, ensure_ascii=False)))
                totals["releases_written"] += 1
                for src in rel.get("sources") or []:
                    conn.execute(
                        "INSERT INTO sources (release_id, source_name, service,"
                        " service_tier, resource_id, source_url, final_url,"
                        " playback_type, status, is_temporary, quality, mime_type,"
                        " last_checked, raw_meta)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (cur.lastrowid, src.get("source_name") or SERVICE,
                         src.get("service") or SERVICE,
                         src.get("service_tier", SERVICE_TIER),
                         src.get("resource_id"), src.get("source_url"),
                         src.get("final_url"), src.get("playback_type")
                         or PLAYBACK_DIRECT,
                         src.get("status") or DEFAULT_SOURCE_STATUS,
                         src.get("is_temporary") or 0, src.get("quality"),
                         src.get("mime_type"), src.get("last_checked"),
                         json.dumps(src.get("raw_meta") or {}, ensure_ascii=False)))
                    totals["sources_written"] += 1
            totals["posts_written"] += 1
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()
    return totals


def stats(db_path: Path | str = DEFAULT_DB_PATH) -> dict:
    """Count staging rows; the gate audit behind ``verify``."""
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        return {
            "posts": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
            "releases": conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0],
            "sources": conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
            "flagged_18_plus": conn.execute(
                "SELECT COUNT(*) FROM posts WHERE is_18_plus = 1").fetchone()[0],
            "posts_without_release": conn.execute(
                "SELECT COUNT(*) FROM posts p WHERE NOT EXISTS ("
                "SELECT 1 FROM releases r WHERE r.post_canonical_key = p.canonical_key)"
                ).fetchone()[0],
            "sources_without_final_url": conn.execute(
                "SELECT COUNT(*) FROM sources WHERE final_url IS NULL OR final_url = ''"
                ).fetchone()[0],
        }
    finally:
        conn.close()


def verify_db(db_path: Path | str = DEFAULT_DB_PATH) -> tuple[bool, dict]:
    """Gate audit: every post has a release and every source a final URL."""
    result = stats(db_path)
    ok = (result["posts_without_release"] == 0
          and result["sources_without_final_url"] == 0
          and result["posts"] > 0)
    return ok, result


# ---------------------------------------------------------------------------
# Sync (enumerate -> fetch -> parse -> probe -> stage)
# ---------------------------------------------------------------------------

    """One drama page -> one post with one release per episode.

    ``probe`` is the Range-probe callable (default probe_m3u8); tests inject
    a fake. Two URL sources, same proof shape: the episode list is either
    the ``v.dramadog.app`` pattern (platform + stream id) or the
    ``/api/eps/<drama_id>`` list (one explicit .m3u8 per episode).
    Episode 1 and the last episode are probed; middle episodes are
    stored active-by-pattern with raw_meta.pattern_derived set. On the
    API path a last episode that does not probe is trimmed (up to 3
    trailing URLs) instead of staging episodes that do not exist; on
    the pattern path the count falls back to the data-ep max, as before.
    On the API path each manifest URL whose host matches the PX regex is
    staged as its /px/ relay URL (fetch_manifest's rule): the relay
    returns the upstream bytes verbatim and dodges the CORS/Referer
    blocks the upstream hosts enforce in browsers. The upstream URL is
    kept in raw_meta.upstream_url so the staged URL is never a mystery.
    """
    probe = probe or probe_m3u8
    episode_source = None
    urls = []
    relayed = {}
    if page.get("platform") and page.get("stream_id"):
        episode_source = "pattern"
        total = min(int(page.get("episodes") or 1), MAX_EPISODES_PER_TITLE)
        urls = [episode_url(page["platform"], page["stream_id"], n)
                for n in range(1, total + 1)]
    elif page.get("episode_urls"):
        episode_source = "api"
        urls = list(page["episode_urls"])[:MAX_EPISODES_PER_TITLE]
        for upstream in urls:
            relay = px_relay_url(upstream, base_url)
            if relay is not None:
                relayed[upstream] = relay
        urls = [relayed.get(u, u) for u in urls]
    if not urls:
        return None
    first = probe(urls[0])
    if not first["ok"]:
        return None
    last = probe(urls[-1])
    if not last["ok"]:
        if episode_source == "pattern" and page.get("max_data_ep"):
            total = min(int(page["max_data_ep"]), MAX_EPISODES_PER_TITLE)
            urls = [episode_url(page["platform"], page["stream_id"], n)
                    for n in range(1, total + 1)]
            last = probe(urls[-1])
        elif episode_source == "api":
            trimmed = 0
            while len(urls) > 1 and not probe(urls[-1])["ok"] and trimmed < 3:
                urls.pop()
                trimmed += 1
            last = probe(urls[-1])
        if not last["ok"]:
            return None
    total = len(urls)
    if episode_source == "pattern":
        resource_prefix = "%s/%s" % (page["platform"], page["stream_id"])
    else:
        resource_prefix = "api/%s" % (page.get("drama_id") or "unknown")
    releases = []
    upstream_of = {relay: upstream for upstream, relay in relayed.items()}
    for n, url in enumerate(urls, start=1):
        source_meta = {"pattern_derived": n not in (1, total),
                       "probed": n in (1, total),
                       "episode_source": episode_source,
                       "referer": REFERER,
                       "via_relay": url in upstream_of}
        if url in upstream_of:
            source_meta["upstream_url"] = upstream_of[url]
        releases.append({
            "label": "Episode %d" % n, "quality": None, "resolution": None,
            "size_bytes": None, "codec": None, "season": 1, "episode": n,
            "audio": None, "bridge_url": page["url"],
            "raw_meta": {"probed": n in (1, total)},
            "sources": [{
                "source_name": SERVICE, "service": SERVICE,
                "service_tier": SERVICE_TIER,
                "resource_id": "%s/ep%d" % (resource_prefix, n),
                "source_url": page["url"], "final_url": url,
                "playback_type": PLAYBACK_DIRECT,
                "status": DEFAULT_SOURCE_STATUS,
                "is_temporary": 0, "quality": None,
                "mime_type": "application/vnd.apple.mpegurl",
                "last_checked": int(time.time()),
                "raw_meta": source_meta,
            }],
        })
    return {
        "canonical_key": _slug_key(page["slug"]),
        "title": page["title"], "clean_title": page["clean_title"],
        "year": page["year"], "media_type": "series",
        "poster_url": page["poster_url"], "backdrop_url": None,
        "backdrop_urls": None, "imdb_id": None, "tmdb_id": None,
        "imdb_rating": None, "synopsis": page["synopsis"],
        "genres": page["genres"], "director": None, "cast_names": None,
        "duration": None, "release_date": None, "languages": None,
        "industry": None, "country": None, "seasons": "1",
        "url": page["url"], "slug": page["slug"],
        "is_18_plus": page["is_18_plus"], "is_animated": 0,
        "source_site": SITE, "raw_meta": page["raw_meta"],
        "releases": releases,
    }


# ---------------------------------------------------------------------------
# Staging database (same shape as import_archive / import_themoviebox)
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
    source_site TEXT DEFAULT 'dramadog',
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
    service_tier INTEGER DEFAULT 1,
    resource_id TEXT,
    source_url TEXT,
    final_url TEXT,
    playback_type TEXT DEFAULT 'direct',
    status TEXT DEFAULT 'active',
    is_temporary INTEGER DEFAULT 0,
    quality TEXT,
    mime_type TEXT,
    last_checked INTEGER,
    raw_meta TEXT,
    FOREIGN KEY (release_id) REFERENCES releases(id)
);
"""

_SCHEMA_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_dramadog_posts_slug ON posts(slug);
CREATE INDEX IF NOT EXISTS idx_dramadog_posts_key ON posts(canonical_key);
CREATE INDEX IF NOT EXISTS idx_dramadog_sources_status ON sources(status);
CREATE INDEX IF NOT EXISTS idx_dramadog_sources_release ON sources(release_id);
CREATE INDEX IF NOT EXISTS idx_dramadog_releases_post ON releases(post_canonical_key);
CREATE INDEX IF NOT EXISTS idx_dramadog_sitemap_scraped ON sitemap_cache(scraped);
"""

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
    "release_id", "source_name", "service", "service_tier", "resource_id",
    "source_url", "final_url", "playback_type", "status", "is_temporary",
    "quality", "mime_type", "last_checked", "raw_meta",
)
INTEGER_COLUMNS = {
    "year", "size_bytes", "season_number", "episode_number", "is_18_plus",
    "is_animated", "is_temporary", "last_checked", "service_tier",
}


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


def export_staging(db_path: Path | str = DEFAULT_DB_PATH, posts=(),
                   conn: sqlite3.Connection | None = None) -> dict:
    """Upsert records; a re-export of one item replaces its releases+sources."""
    own = conn is None
    totals = {"posts_written": 0, "releases_written": 0, "sources_written": 0,
              "skipped": 0}
    if own:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        for post in posts or ():
            if not post or not post.get("clean_title") or not post.get("canonical_key"):
                totals["skipped"] += 1
                continue
            values = dict(post)
            values["source_site"] = SITE
            values["raw_meta"] = json.dumps(post.get("raw_meta") or {},
                                            ensure_ascii=False)
            columns = [c for c in POST_COLUMNS if c in values]
            updates = ", ".join(
                f"{c} = excluded.{c}" for c in columns
                if c not in ("canonical_key", "scraped_at", "is_18_plus", "is_animated"))
            conn.execute(
                f"INSERT INTO posts ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})"
                f" ON CONFLICT(canonical_key) DO UPDATE SET "
                "is_18_plus = MAX(posts.is_18_plus, excluded.is_18_plus), "
                "is_animated = MAX(posts.is_animated, excluded.is_animated), "
                f"{updates}",
                [values[c] for c in columns])
            conn.execute(
                "DELETE FROM sources WHERE release_id IN ("
                " SELECT id FROM releases WHERE post_canonical_key = ?"
                " AND COALESCE(origin_url,'') = COALESCE(?, ''))",
                (post["canonical_key"], post.get("url")))
            conn.execute(
                "DELETE FROM releases WHERE post_canonical_key = ?"
                " AND COALESCE(origin_url,'') = COALESCE(?, '')",
                (post["canonical_key"], post.get("url")))
            for rel in post.get("releases") or []:
                cur = conn.execute(
                    "INSERT INTO releases (post_canonical_key, label, quality,"
                    " resolution, size_bytes, codec, season_number, episode_number,"
                    " audio_languages, bridge_url, origin_url, raw_meta)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (post["canonical_key"], rel.get("label"), rel.get("quality"),
                     rel.get("resolution"), rel.get("size_bytes"), rel.get("codec"),
                     rel.get("season"), rel.get("episode"), rel.get("audio"),
                     rel.get("bridge_url"), post.get("url"),
                     json.dumps(rel.get("raw_meta") or {}, ensure_ascii=False)))
                totals["releases_written"] += 1
                for src in rel.get("sources") or []:
                    conn.execute(
                        "INSERT INTO sources (release_id, source_name, service,"
                        " service_tier, resource_id, source_url, final_url,"
                        " playback_type, status, is_temporary, quality, mime_type,"
                        " last_checked, raw_meta)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (cur.lastrowid, src.get("source_name") or SERVICE,
                         src.get("service") or SERVICE,
                         src.get("service_tier", SERVICE_TIER),
                         src.get("resource_id"), src.get("source_url"),
                         src.get("final_url"), src.get("playback_type")
                         or PLAYBACK_DIRECT,
                         src.get("status") or DEFAULT_SOURCE_STATUS,
                         src.get("is_temporary") or 0, src.get("quality"),
                         src.get("mime_type"), src.get("last_checked"),
                         json.dumps(src.get("raw_meta") or {}, ensure_ascii=False)))
                    totals["sources_written"] += 1
            totals["posts_written"] += 1
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()
    return totals


def stats(db_path: Path | str = DEFAULT_DB_PATH) -> dict:
    """Count staging rows; the gate audit behind ``verify``."""
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        return {
            "posts": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
            "releases": conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0],
            "sources": conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
            "flagged_18_plus": conn.execute(
                "SELECT COUNT(*) FROM posts WHERE is_18_plus = 1").fetchone()[0],
            "posts_without_release": conn.execute(
                "SELECT COUNT(*) FROM posts p WHERE NOT EXISTS ("
                "SELECT 1 FROM releases r WHERE r.post_canonical_key = p.canonical_key)"
                ).fetchone()[0],
            "sources_without_final_url": conn.execute(
                "SELECT COUNT(*) FROM sources WHERE final_url IS NULL OR final_url = ''"
                ).fetchone()[0],
        }
    finally:
        conn.close()


def verify_db(db_path: Path | str = DEFAULT_DB_PATH) -> tuple[bool, dict]:
    """Gate audit: every post has a release and every source a final URL."""
    result = stats(db_path)
    ok = (result["posts_without_release"] == 0
          and result["sources_without_final_url"] == 0
          and result["posts"] > 0)
    return ok, result


# ---------------------------------------------------------------------------
# Sync (enumerate -> fetch -> parse -> probe -> stage)
# ---------------------------------------------------------------------------

def sync(db_path: Path | str = DEFAULT_DB_PATH, limit: int | None = None,
         base_url: str | None = None, delay: float = DEFAULT_DELAY,
         registry_path: str | Path | None = None,
         fetcher=None, prober=None) -> dict:
    """Walk the sitemap (sitemapindex round-robin, or the flat urlset the
    site switched to 2026-11-23) and stage up to ``limit`` dramas.

    ``fetcher``/``prober`` are injectable for offline tests; the live path
    uses http_get / probe_m3u8. Pages with no ``v.dramadog.app`` stream
    resolve their episodes through ``GET /api/eps/<drama_id>`` instead
    (``fetch_episode_urls``). On a 0-drama sync, ``resolve_if_dead`` runs
    the domain-tracker chain once and the sync is retried on the verified
    base only (Session 106 wiring).
    """
    fetch = fetcher or (lambda url: http_get(url, timeout=SITEMAP_TIMEOUT)[0:2])
    probe = prober or probe_m3u8
    base = (base_url or get_active_base_url(SITE_NAME, DEFAULT_BASE_URL,
                                            registry_path)).rstrip("/")
    totals = {"posts_written": 0, "releases_written": 0, "sources_written": 0,
              "skipped": 0, "pages_fetched": 0, "pages_failed": 0,
              "api_resolved": 0, "base_url": base}
    limit = limit if limit is not None else 200

    def _run_once(base_url_: str) -> list:
        status, index_xml = fetch(base_url_.rstrip("/") + "/sitemap.xml")
        if status != 200 or not index_xml:
            return []
        children = parse_sitemap_index(index_xml)
        queues: list[list] = []
        if children:
            for child in children:
                time.sleep(delay)
                cstatus, cxml = fetch(child)
                if cstatus != 200 or not cxml:
                    continue
                urls = parse_child_sitemap(cxml)
                if urls:
                    queues.append(urls)
        else:
            # Flat urlset (site flattened the sitemap 2026-11-23; the old
            # per-platform children 404): the index itself is the drama list.
            urls = parse_child_sitemap(index_xml)
            if urls:
                queues.append(urls)
        # Round-robin across platforms so the batch is representative,
        # not 200 titles from the first platform's sitemap.
        picked: list = []
        while queues and len(picked) < limit:
            progressed = False
            for q in queues:
                if len(picked) >= limit:
                    break
                if q:
                    picked.append(q.pop(0))
                    progressed = True
            if not progressed:
                break
        return picked

    drama_urls = _run_once(base)
    if not drama_urls and fetcher is None:
        fresh = resolve_if_dead(SITE_NAME, registry_path)
        if fresh and fresh.rstrip("/") != base:
            log("[i] tracker moved %s -> %s; retrying once" % (base, fresh))
            base = fresh.rstrip("/")
            totals["base_url"] = base
            drama_urls = _run_once(base)
    for url in drama_urls:
        time.sleep(delay)
        totals["pages_fetched"] += 1
        status, html = fetch(url)
        if status != 200 or not html:
            totals["pages_failed"] += 1
            continue
        page = parse_drama_page(html, url)
        if not page:
            totals["pages_failed"] += 1
            continue
        if not page.get("platform") and page.get("drama_id"):
            # No v.dramadog.app stream on the page (dramawave,
            # yourchannel, reelshort, …): the episode API carries the
            # per-episode .m3u8 list for this drama id.
            time.sleep(delay)
            page["episode_urls"] = fetch_episode_urls(base, page["drama_id"],
                                                      fetch)
            if page["episode_urls"]:
                totals["api_resolved"] += 1
        record = build_record(page, probe=probe, base_url=base)
        if not record:
            totals["skipped"] += 1
            continue
        written = export_staging(db_path, posts=[record])
        for key in ("posts_written", "releases_written", "sources_written",
                    "skipped"):
            totals[key] += written[key]
    return totals


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DramaDog staging importer")
    sub = parser.add_subparsers(dest="command", required=True)

    sync_cmd = sub.add_parser("sync", help="enumerate + stage dramas")
    sync_cmd.add_argument("--db", default=str(DEFAULT_DB_PATH))
    sync_cmd.add_argument("--limit", type=int, default=200)
    sync_cmd.add_argument("--base-url", default=None)
    sync_cmd.add_argument("--delay", type=float, default=DEFAULT_DELAY)
    sync_cmd.add_argument("--registry", default=None)

    verify_cmd = sub.add_parser("verify", help="gate-audit a staging database")
    verify_cmd.add_argument("--db", default=str(DEFAULT_DB_PATH))

    stats_cmd = sub.add_parser("stats", help="count staging rows")
    stats_cmd.add_argument("--db", default=str(DEFAULT_DB_PATH))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "sync":
        totals = sync(db_path=args.db, limit=args.limit,
                      base_url=args.base_url, delay=args.delay,
                      registry_path=args.registry)
        print(json.dumps(totals, indent=2, ensure_ascii=False))
        return 0
    if args.command == "verify":
        ok, result = verify_db(args.db)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        print("[✓] verify OK" if ok else "[✗] verify FAILED")
        return 0 if ok else 1
    result = stats(args.db)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
