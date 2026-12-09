#!/usr/bin/env python3
"""
import_hdhed.py — hdhed.com (hdtvb's real site) POST search client.

hdtvb's registry base hdri.pro serves NO robots.txt and NO sitemap at
any standard path (every unknown path returns the same 170,989-byte
homepage); the homepage itself names canonical https://hdhed.com/ (63
mentions), a DataLife Engine site (robots re-check 2026-12-09 §2 F4).
hdhed.com carries the real robots.txt (610 B), a 5,909-URL sitemap,
and a working server-side search — plus a real DLE RSS 2.0 feed
(/rss.xml, newest posts; parsed by the enumeration-supplement module).

The search call shape (probed live 2026-12-09, VM curl):

  * ``POST /index.php`` with form body
    ``do=search&subaction=search&story=<q>`` → 200, 166,988 B,
    51 mentions of the query, 14 real result links (movies +
    per-episode posts, 2012–2026).
  * The GET form WITHOUT ``subaction=search`` returns the shell with
    no results — the POST + subaction are the call shape, not an
    optimisation.

Each result is a DLE ``<li class="thumb">`` card: a poster
``<figure>`` whose anchor carries no text, and a ``<figcaption>``
anchor ``<a href="https://hdhed.com/<slug>.html">Title</a>``.
``parse_search_results`` takes the figcaption anchors (non-empty
title text), dedupes by URL, and drops the static pages
(/rules.html, /dmca.html, /statistics.html) and off-site links.

Stdlib only. No auth, no clearance, no keys. This module is a search
client only: it stages nothing and writes no database.

Usage:
    python3 -S Fast_Fetch/importers/import_hdhed.py search avengers
    python3 -S Fast_Fetch/importers/import_hdhed.py search "captain america" --limit 5
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

SITE = "hdhed"
SITE_NAME = "hdhed"
DEFAULT_BASE_URL = "https://hdhed.com"
# hdri.pro is the alias the registry names; it serves the homepage for
# every unknown path (no robots/sitemap), so the canonical base is hdhed.
ALIAS_BASE_URL = "https://hdri.pro"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
SEARCH_TIMEOUT = 30
DEFAULT_LIMIT = 50

POST_LINK_RE = re.compile(
    r"""<a[^>]+href=["']([^"']+\.html)["'][^>]*>(.*?)</a>""", re.I | re.S)
# Robots-disallowed static pages on hdhed.com, plus the site's other
# static pages observed carrying title text on the live search page
# (2026-12-09: disclaimer, how-to-download, join-our-group,
# request-a-movie — not posts, never results).
STATIC_PAGES = {"rules.html", "dmca.html", "statistics.html",
                "disclaimer.html", "how-to-download.html",
                "join-our-group.html", "request-a-movie.html"}


def _clean_title(title: str | None) -> str:
    text = html_mod.unescape(str(title or "")).strip()
    text = re.sub(r"""\s+""", " ", text)
    return text


def search_url(base_url: str = DEFAULT_BASE_URL) -> str:
    """The DLE search endpoint: POST /index.php on the canonical base."""
    return base_url.rstrip("/") + "/index.php"


def build_search_body(query: str) -> str:
    """The form body: do=search&subaction=search&story=<q>.

    The subaction is what makes the search run — the same URL fetched
    by GET (or posted without it) returns the shell with no results.
    """
    return urllib.parse.urlencode(
        {"do": "search", "subaction": "search", "story": query})


def http_post(url: str, body: str, timeout: int = SEARCH_TIMEOUT) -> tuple:
    """One form POST. Returns (status, text). Transport failure is (0, "")."""
    data = body.encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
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


def parse_search_results(html: str, base_url: str = DEFAULT_BASE_URL) -> list:
    """Result links off a DLE search page: [{url, title, slug}].

    Takes the figcaption anchors (the ones carrying title text); the
    figure's poster anchor has no text and is skipped, not mistaken
    for a titleless result. Static pages and off-site links are
    dropped; duplicates collapse in first-seen order.
    """
    base = base_url.rstrip("/") + "/"
    out = []
    seen = set()
    for href, inner in POST_LINK_RE.findall(html or ""):
        url = urllib.parse.urljoin(base, href)
        if not url.startswith(base):
            continue
        slug = url.rstrip("/").split("/")[-1]
        if slug.lower() in STATIC_PAGES:
            continue
        title = _clean_title(re.sub(r"""<[^>]+>""", " ", inner))
        if not title:
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": title,
                    "slug": slug[:-len(".html")] if slug.endswith(".html") else slug})
    return out


def search_hdhed(query: str, base_url: str = DEFAULT_BASE_URL, post=None,
                 limit: int = DEFAULT_LIMIT) -> list:
    """POST search on hdhed.com. Returns [{url, title, slug}].

    Live 2026-12-09: ``story=avengers`` → 200, 166,988 B, 14 real
    result links. Fails closed: a blank query, a non-200, or an empty
    body returns []. ``post`` is the injectable (status, body)
    callable; the live path posts the form body to /index.php.
    """
    if not (query or "").strip():
        return []
    post = post or http_post
    status, body = post(search_url(base_url), build_search_body(query.strip()))
    if status != 200 or not body:
        return []
    return parse_search_results(body, base_url)[:max(0, limit)]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="hdhed.com POST search client")
    sub = parser.add_subparsers(dest="command", required=True)
    search_cmd = sub.add_parser("search", help="POST-search hdhed.com")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--base-url", default=DEFAULT_BASE_URL)
    search_cmd.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "search":
        results = search_hdhed(args.query, base_url=args.base_url,
                               limit=args.limit)
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
