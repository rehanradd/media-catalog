"""Enumeration supplements: sitemap-index / llms.txt / RSS parsers.

Robots re-check 2026-12-09 §2 F13 + §1 tables (item Q14). Four
supplements for enumerating posts without scraping list pages:

* 10xflix — WordPress sitemap index ``/m/wp-sitemap.xml`` (index of
  10 post sitemaps + page/category/tag/users).
* bolly4u — google-sitemap-generator index ``/sitemap.xml`` (NOT
  ``sitemap_index.xml`` — that file is a 404 HTML page). The index
  lists ``post-sitemap.xml``, ``post-sitemap2.xml`` … at least 8.
  ``/recommended/`` is a dead 404 (stale robots entry).
* ssrmovies — ``llms.txt`` (8.5 KB, AIOSEO post list, URLs on the
  ``site6.ssrmovies.page`` alias). Quirk: ``sitemap.xml`` serves
  homepage HTML, not XML; use ``sitemap_index.xml`` (82 KB real
  index) for the sitemap path.
* dramadog — ``llms.txt`` (6 KB, browse structure, not a post list):
  27,267 series, ``/new``, ``/tropes``, ``/platform/<name>``.
* hdhed — ``/rss.xml`` → 200, 6,230 B, real DLE RSS 2.0, newest
  posts (10 ``<item turbo="true">`` items with title/link/guid/
  pubDate).

Pure parsers: no fetching, no staging, no DB writes. Every parser
fails closed (unparsable/empty input → []) and is namespace-tolerant
(the sitemap files carry the sitemaps.org namespace; the RSS carries
dc/content/media/turbo namespaces).
"""

import re
import xml.etree.ElementTree as ET

# Entry points recorded from the live probes (robots re-check §2 F13).
TENXFLIX_SITEMAP_INDEX = "https://10xflix.buzz/m/wp-sitemap.xml"
BOLLY4U_SITEMAP_INDEX = "https://bolly4u.fly/sitemap.xml"
SSRMOVIES_LLMS_URL = "https://site4.ssrmovies.page/llms.txt"
SSRMOVIES_SITEMAP_INDEX = "https://site4.ssrmovies.page/sitemap_index.xml"
DRAMADOG_LLMS_URL = "https://dramadog.app/llms.txt"
HDHED_RSS_URL = "https://hdhed.com/rss.xml"

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(https?://[^\s)<>\"]+)")


def _local(tag: str) -> str:
    """Strip an XML namespace prefix: ``{ns}loc`` → ``loc``."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def parse_sitemap_index(xml_text: str) -> list:
    """Child-sitemap URLs out of a ``<sitemapindex>`` document.

    Returns the ``<loc>`` of every ``<sitemap>`` entry, in document
    order, duplicates collapsed. Works for the 10xflix WP index
    (``wp-sitemap-posts-post-1.xml`` … ``-10.xml``) and the bolly4u
    google-sitemap-generator index (``post-sitemap.xml``,
    ``post-sitemap2.xml`` …). Unparsable/empty input → [].
    """
    try:
        root = ET.fromstring(xml_text or "")
    except Exception:
        return []
    out = []
    for sitemap in root.iter():
        if _local(sitemap.tag) != "sitemap":
            continue
        for child in sitemap:
            if _local(child.tag) == "loc" and (child.text or "").strip():
                url = child.text.strip()
                if url not in out:
                    out.append(url)
    return out


def parse_sitemap_urls(xml_text: str) -> list:
    """Post URLs out of a ``<urlset>`` document: every ``<loc>``.

    The child sitemaps a ``parse_sitemap_index`` returns (10xflix
    post sitemaps, bolly4u post-sitemaps, the ssrmovies
    ``sitemap_index.xml`` children) all carry their posts this way.
    A sitemap index document passed here by mistake returns [] —
    its ``<loc>`` entries sit under ``<sitemap>``, not ``<url>``.
    Unparsable/empty input → [].
    """
    try:
        root = ET.fromstring(xml_text or "")
    except Exception:
        return []
    out = []
    for url_el in root.iter():
        if _local(url_el.tag) != "url":
            continue
        for child in url_el:
            if _local(child.tag) == "loc" and (child.text or "").strip():
                url = child.text.strip()
                if url not in out:
                    out.append(url)
    return out


def parse_llms_txt(text: str) -> list:
    """``[{title, url}]`` out of an ``llms.txt`` file.

    Two line shapes, both seen live:
    * markdown link — ``- [Under the Turban 2026 …](https://site6.…/)``
      (ssrmovies AIOSEO post list, 80 counted) → title + url;
    * bare URL — ``- New arrivals: https://dramadog.app/new``
      (dramadog browse structure) → title is the text before the
      URL (``New arrivals``), url is the URL.
    Lines with no URL are skipped; duplicates collapse, first-seen
    order kept. Empty input → [].
    """
    out = []
    seen = set()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        md = _MD_LINK_RE.search(line)
        if md:
            title, url = md.group(1).strip(), md.group(2).strip()
        else:
            bare = _BARE_URL_RE.search(line)
            if not bare:
                continue
            url = bare.group(1).rstrip(".,;")
            if "<" in url or ">" in url:
                # A template placeholder, e.g. /drama/<slug> — not a
                # real URL. Skip the line.
                continue
            title = line[:bare.start()].lstrip("- ").rstrip(": ").strip()
            if not title:
                title = url
        if "<" in url or ">" in url:
            # A template placeholder, e.g. /drama/<slug> — not a real URL.
            continue
        if url not in seen:
            seen.add(url)
            out.append({"title": title, "url": url})
    return out


def parse_rss_items(xml_text: str) -> list:
    """``[{title, url, guid, pub_date}]`` out of an RSS 2.0 feed.

    hdhed ``/rss.xml`` (DLE): 10 ``<item turbo="true">`` items;
    ``<link>`` is the post URL, ``<guid isPermaLink="true">`` the
    same URL. A guid that is not a URL is kept as-is (not used as
    the post URL). Unparsable/empty input → [].
    """
    try:
        root = ET.fromstring(xml_text or "")
    except Exception:
        return []
    out = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        fields = {}
        for child in item:
            fields.setdefault(_local(child.tag), (child.text or "").strip())
        link = fields.get("link") or ""
        if not link:
            continue
        out.append({"title": fields.get("title") or link,
                    "url": link,
                    "guid": fields.get("guid") or None,
                    "pub_date": fields.get("pubDate") or None})
    return out


def main():
    """Tiny CLI: parse a local file. ``python3 -S import_enumeration.py
    <kind> <path>`` — kind is one of sitemap-index, sitemap-urls,
    llms, rss. Prints one URL (or title<TAB>url) per line."""
    import json
    import sys

    if len(sys.argv) != 3 or sys.argv[1] not in (
            "sitemap-index", "sitemap-urls", "llms", "rss"):
        print("usage: import_enumeration.py "
              "<sitemap-index|sitemap-urls|llms|rss> <path>")
        return 2
    kind, path = sys.argv[1], sys.argv[2]
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if kind == "sitemap-index":
        for url in parse_sitemap_index(text):
            print(url)
    elif kind == "sitemap-urls":
        for url in parse_sitemap_urls(text):
            print(url)
    elif kind == "llms":
        for entry in parse_llms_txt(text):
            print("%s\t%s" % (entry["title"], entry["url"]))
    else:
        for item in parse_rss_items(text):
            print(json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
