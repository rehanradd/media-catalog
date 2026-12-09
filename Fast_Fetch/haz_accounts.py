#!/usr/bin/env python3
"""haz_accounts.py — hindianimeszone haz-accounts/v1/posts batch lookup.

Robots re-check §2 F3 / §4 Q8 (lane-B §4). The site's robots.txt
disallows ``/?haz_all_posts=`` — a path no prior report had ever
mentioned — and probing it exposed a custom WP REST family. The one
anonymously usable, content-bearing endpoint is the batch lookup:

    GET /wp-json/haz-accounts/v1/posts?ids=<id,...>
        -> 200 {"items": [{"id", "title", "url", "image"}]}

Verified live 2026-12-09 from the VM with a real WP post id (12677);
a 2-ID call returned the 1 valid item; without IDs it answers 400
``{"code": "haz_ids", "message": "Provide up to 24 post IDs."}``.
WP-JSON enumeration is live too (860 posts), so the feed is: enumerate
post IDs from WP-JSON, then resolve title/URL/poster in batches of 24.

Deliberately NOT built here: ``haz-auto/v1/*`` (403 — needs a WP
Application Password; owner-credentials decision if ever pursued) and
the ``haz-donors`` download-policy (a Turnstile policy shape only —
the download itself still needs a Turnstile solve).

100% Python standard library only. No live network in the tests: the
HTTP fetch is injected.
"""

from __future__ import annotations

import urllib.parse

#: Live base for hindianimeszone.
HAZ_BASE_URL = "https://hindianimeszone.com"

#: The endpoint path, relative to the site base.
HAZ_POSTS_PATH = "/wp-json/haz-accounts/v1/posts"

#: The server's own limit, from its 400 error message.
MAX_IDS_PER_CALL = 24


def _validate_ids(ids) -> list[int]:
    """Normalizes ``ids`` to a list of positive ints, or raises ValueError."""
    if not ids:
        raise ValueError("at least one post ID is required (max 24 per call)")
    clean: list[int] = []
    for raw in ids:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError(f"post IDs must be ints, got {raw!r}")
        if raw <= 0:
            raise ValueError(f"post IDs must be positive, got {raw!r}")
        clean.append(raw)
    return clean


def batch_lookup_url(base_url: str, ids) -> str:
    """Builds the batch-lookup URL for up to 24 post IDs.

    Raises ValueError for an empty list, non-int / non-positive IDs,
    or more than 24 IDs (the server answers those with 400 haz_ids).
    """
    clean = _validate_ids(ids)
    if len(clean) > MAX_IDS_PER_CALL:
        raise ValueError(
            f"at most {MAX_IDS_PER_CALL} post IDs per call, got {len(clean)}")
    query = urllib.parse.urlencode({"ids": ",".join(str(i) for i in clean)})
    return f"{(base_url or HAZ_BASE_URL).rstrip('/')}{HAZ_POSTS_PATH}?{query}"


def parse_batch_response(data) -> tuple[list[dict], str | None]:
    """Parses a haz-accounts/v1/posts response body.

    Returns ``(items, error)`` where items are ``{id, title, url,
    image}`` dicts in response order and error is the server's error
    code (e.g. ``"haz_ids"``) or None. Malformed items (missing id /
    title / url, wrong types) are skipped; a missing ``items`` key
    yields no items. ``image`` may be absent or null.
    """
    if not isinstance(data, dict):
        return [], "bad_response"
    error = data.get("code")
    if error is not None and not isinstance(error, str):
        error = str(error)
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        return [], error
    items: list[dict] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        post_id = raw.get("id")
        title = raw.get("title")
        url = raw.get("url")
        if (isinstance(post_id, bool) or not isinstance(post_id, int)
                or not isinstance(title, str) or not title
                or not isinstance(url, str) or not url):
            continue
        image = raw.get("image")
        items.append({
            "id": post_id,
            "title": title,
            "url": url,
            "image": image if isinstance(image, str) else None,
        })
    return items, error


def ids_from_wpjson_posts(posts) -> list[int]:
    """Extracts post IDs from WP-JSON post dicts, for the batch feed.

    Skips posts without a usable int ``id``; duplicates are kept in
    order here (``lookup_posts`` dedupes by ID).
    """
    ids: list[int] = []
    for post in posts or []:
        if not isinstance(post, dict):
            continue
        post_id = post.get("id")
        if isinstance(post_id, int) and not isinstance(post_id, bool) and post_id > 0:
            ids.append(post_id)
    return ids


def lookup_posts(ids, fetch, base_url: str = HAZ_BASE_URL) -> list[dict]:
    """Resolves title/URL/poster for post IDs via the batch endpoint.

    ``ids`` are chunked into calls of at most 24; ``fetch`` is an
    injected callable taking a URL and returning ``(status,
    parsed_json)``. A chunk whose call is not 200 (or whose body is not
    a dict) contributes no items — matching the live behaviour that a
    2-ID call returns just the 1 valid item. Results are deduped by ID,
    first-seen order kept. Raises ValueError for empty / invalid IDs.
    """
    clean = _validate_ids(ids)
    items: list[dict] = []
    seen: set[int] = set()
    for start in range(0, len(clean), MAX_IDS_PER_CALL):
        url = batch_lookup_url(base_url, clean[start:start + MAX_IDS_PER_CALL])
        try:
            status, data = fetch(url)
        except Exception:
            continue
        if status != 200 or not isinstance(data, dict):
            continue
        chunk_items, _error = parse_batch_response(data)
        for item in chunk_items:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
    return items
