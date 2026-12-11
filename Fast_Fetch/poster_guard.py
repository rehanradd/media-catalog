#!/usr/bin/env python3
"""Shared-poster guard and re-attach repair (FLAG 2 / T5).

Live evidence, measured read-only against the production catalog 2026-11-29:

* ``https://image.tmdb.org/t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg`` —
  the MASTERPLAN (Prime Original, 16 October) backdrop **with its title
  treatment baked in** — is the ``poster_url`` of **8,558** ``cat_works``
  rows, including Toy Story 5 (id 69), Delhi Safari, Space Jam and Tom and
  Jerry. The image was downloaded and looked at: three people at the Arc de
  Triomphe under a giant ``MASTERPLAN`` title. It is a 3840x2160 backdrop,
  not a portrait poster, and it belongs to one work (Masterplan itself,
  id 4017, whose own stored poster is the textless version of the same art).
* ``https://image.tmdb.org/t/p/w500/qsnsKf59pYN3GzfQRqvNjE8tcdz.jpg`` — a
  499x281 Tamil-film backdrop — is shared by **6,673** works.
* ``https://7starhd.rich/wp-content/uploads/2025/08/7starhd-logo.png`` — the
  7StarHD site logo (240x50) — is the "poster" of **4,526** works.

The bad URLs sit on the posts too (12,136 posts carry the Masterplan one,
across ten sites), so the stamping happened upstream of the projection and
``catalog_v2`` then took the first post's poster for the work. The
``backfill_tmdb.py --poster-url`` re-resolve already covers the posts level;
this module covers the served layer:

* **detect** — a poster URL shared by many works is flagged, never silently
  served (the app already flags a poster shared by 2+ works as a
  diagnostics WARNING; the server threshold here is 10, safely above the
  handful of duplicate rows one real work can legitimately occupy);
* **re-attach** — a flagged work gets its poster back from its own pages
  (majority vote over its posts, TMDb-hosted art winning ties), then from
  TMDb by its stored ``tmdb_id``/``imdb_id``, and otherwise ships with
  **no poster at all** — a missing poster is honest, a wrong one is not;
* **repair** — ``repair_shared_posters()`` does that over the whole
  ``cat_works`` table with dry-run by default and exact counts, and this
  file is runnable as a CLI so the gate can run it against a backup first.

A TMDb-sourced repair is transient on its own: the next ``catalog_v2``
rebuild re-votes each work's poster from its own posts' ``poster_votes``
and the guard has no TMDb fallback (the projection stays offline and
deterministic — it never calls TMDb), so a work whose pages name no
usable poster reverts to NULL. The repair therefore **writes the
TMDb poster back into the work's own posts** — the earliest post
belonging to the work, in apply mode only — so the rebuild re-votes it
and the repair survives. Only that one post row moves, and only when it
does not already carry the URL; every other post keeps exactly what the
site/importer filed, and ``--no-write-back`` opts out (the
``cat_works`` fix still lands, but will not survive a rebuild). A
TMDb poster is authoritative art for the work (resolved by its stored
identity), so a later genuine own-page poster does not displace it —
the written-back URL wins the vote tie as the earliest-seen TMDb art.
The projection itself is untouched: it re-votes the written-back
poster through the guard it already has.

Stdlib only. No network in this module: the TMDb fallback is an injected
callable, so every path is testable offline. The CLI wires a real one from
``backfill_tmdb.TmdbClient`` when ``--tmdb`` is passed.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path

#: A poster URL on this many works is a bad import, not art. A real work
#: occupies a handful of duplicate rows at most (Masterplan itself sits on
#: three); the live bad ones sit on 4,526–8,558.
SHARED_POSTER_THRESHOLD = 10

#: Tables the detector is allowed to count. The table name is interpolated
#: into SQL, so it is allow-listed here rather than taken from a caller.
_COUNTABLE_TABLES = frozenset({"cat_works", "posts"})

_TMDB_HOST = "image.tmdb.org"


# ── pure URL rules (unit-tested without a database) ─────────────────────────

def _safe_urlparse(url: str):
    """``urlparse`` result, or None when the string cannot be parsed.

    Stored poster URLs are scraped data, not validated input: post 60598
    carries a percent-encoded title string with no "/" after the scheme,
    so its brackets land in the netloc and ``urlparse`` raises
    ``ValueError: Invalid IPv6 URL`` — which killed the 2026-12-04
    projection at ``is_logo_poster``. Every helper below goes through
    here, so none of them can raise on a stored value.
    """
    try:
        return urllib.parse.urlparse(url.strip())
    except ValueError:
        return None


def is_logo_poster(url) -> bool:
    """True when the URL is a site logo, which is never a poster.

    The live case is ``7starhd-logo.png``; the rule is the basename, not
    the host, so any site's logo file is refused the same way. An
    unparseable URL is not provably a logo, so it answers False here —
    and False for ``is_usable_poster`` too, so it is never served."""
    if not isinstance(url, str):
        return False
    parsed = _safe_urlparse(url)
    if parsed is None:
        return False
    basename = parsed.path.rsplit("/", 1)[-1]
    return "logo" in basename.casefold()


def is_usable_poster(url) -> bool:
    """True for a non-empty http(s) URL that is not a site logo.

    An unparseable URL is never usable: the parse is checked here
    directly, not only through ``is_logo_poster``, or a title string
    starting with ``http://`` would pass the prefix check and get voted
    as a poster."""
    if not isinstance(url, str):
        return False
    text = url.strip()
    if _safe_urlparse(text) is None:
        return False
    return (text.startswith(("http://", "https://"))
            and not is_logo_poster(text))


def is_tmdb_hosted(url) -> bool:
    """True for art served by TMDb's image CDN."""
    if not isinstance(url, str):
        return False
    parsed = _safe_urlparse(url)
    if parsed is None:
        return False
    return parsed.netloc == _TMDB_HOST


def shared_urls(urls, *, threshold: int = SHARED_POSTER_THRESHOLD) -> set[str]:
    """The URLs in `urls` appearing on at least `threshold` works.

    Blank values are not URLs and are never counted. A poster is per-work
    art: the same URL on ten works is already a bad import, and the live
    ones are in the thousands."""
    counts = Counter(url for url in urls if isinstance(url, str) and url.strip())
    return {url for url, count in counts.items() if count >= threshold}


def rank_poster_candidates(counts) -> list[str]:
    """Candidate poster URLs, best first.

    `counts` maps URL -> how many of the work's pages carry it, in
    first-seen order. Most pages win; a tie goes to TMDb-hosted art (the
    metadata authority among site posters), then to the earliest-seen URL,
    so the ranking is deterministic."""
    items = list(counts.items()) if isinstance(counts, dict) else list(counts)
    order = {url: index for index, (url, _count) in enumerate(items)}
    return [url for url, _count in sorted(
        items,
        key=lambda pair: (-pair[1],
                          0 if is_tmdb_hosted(pair[0]) else 1,
                          order[pair[0]]),
    )]


# ── database reads ───────────────────────────────────────────────────────────

def shared_poster_counts(conn: sqlite3.Connection, *,
                         table: str = "cat_works",
                         threshold: int = SHARED_POSTER_THRESHOLD) -> list[tuple[str, int]]:
    """``(poster_url, works)`` pairs shared by >= `threshold` rows, most first."""
    if table not in _COUNTABLE_TABLES:
        raise ValueError(f"cannot count shared posters on table {table!r}")
    rows = conn.execute(
        f"SELECT poster_url, COUNT(*) AS n FROM {table} "
        "WHERE poster_url IS NOT NULL AND poster_url != '' "
        "GROUP BY poster_url HAVING COUNT(*) >= ? ORDER BY n DESC",
        (int(threshold),),
    ).fetchall()
    return [(row[0], int(row[1])) for row in rows]


def blocked_poster_urls(conn: sqlite3.Connection, urls, *,
                        table: str = "posts",
                        threshold: int = SHARED_POSTER_THRESHOLD) -> set[str]:
    """Which of `urls` are shared by >= `threshold` distinct works.

    The serve-layer half of the guard (2026-12-11): the projection guard
    keeps a shared poster off ``cat_works``, but ``/api/v1/posts`` serves
    ``posts.poster_url`` directly, so the Masterplan backdrop stamped on
    thousands of ledger posts still shipped as the poster of Predator
    2025, The Love Hypothesis, The Loved One and The Lovers. A caller
    holding one page of rows asks about just that page's URLs; with
    ``idx_posts_poster_url`` each answer is an index seek, never a scan.

    Distinctness is by work identity, not row count: ``posts`` counts
    distinct ``canonical_key`` (one work's many pages legitimately share
    its poster), ``cat_works`` counts distinct ``work_key``. A database
    without the identity column (hand-built fixtures) falls back to row
    count. Any read failure answers empty — the guard suppresses art, it
    must never break the page that carries it.
    """
    if table not in _COUNTABLE_TABLES:
        raise ValueError(f"cannot count shared posters on table {table!r}")
    wanted = sorted({url for url in urls
                     if isinstance(url, str) and url.strip()})
    if not wanted:
        return set()
    identity = "canonical_key" if table == "posts" else "work_key"
    blocked: set[str] = set()
    try:
        columns = {row[1] for row in
                   conn.execute(f"PRAGMA table_info({table})").fetchall()}
        count_expr = (f"COUNT(DISTINCT {identity})" if identity in columns
                      else "COUNT(*)")
        for start in range(0, len(wanted), 400):
            chunk = wanted[start:start + 400]
            marks = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT poster_url FROM {table} "
                f"WHERE poster_url IN ({marks}) "
                f"GROUP BY poster_url HAVING {count_expr} >= ?",
                (*chunk, int(threshold)),
            ).fetchall()
            blocked.update(row[0] for row in rows)
    except sqlite3.Error:
        return set()
    return blocked


def work_poster_candidates(conn: sqlite3.Connection, work_id: int, *,
                           blocked=()) -> list[str]:
    """The distinct usable posters on this work's own pages, best first.

    Pages reach the work through ``cat_releases.origin_url``. That URL is
    the post's own ``posts.url`` on some releases and a merged-away page
    recorded only in ``post_sources.url`` on others — measured live
    2026-11-29 on works 69/30/92, 118 of 137 releases resolve only through
    ``post_sources`` — so both paths are read and each release votes once
    (the direct path wins when a URL is in both). Blocked (shared) URLs
    and site logos never appear: a page whose only poster is the bad import
    contributes nothing, it does not vote for it."""
    blocked_set = frozenset(blocked or ())
    counts: dict[str, int] = {}

    def tally(rows):
        for url, votes in rows:
            if is_usable_poster(url) and url not in blocked_set:
                counts[url] = counts.get(url, 0) + int(votes)

    tally(conn.execute(
        "SELECT p.poster_url, COUNT(*) AS n FROM cat_releases r "
        "JOIN posts p ON p.url = r.origin_url "
        "WHERE r.work_id = ? AND p.poster_url IS NOT NULL AND p.poster_url != '' "
        "GROUP BY p.poster_url",
        (int(work_id),),
    ).fetchall())
    has_sources = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'post_sources'").fetchone() is not None
    if has_sources:
        tally(conn.execute(
            "SELECT p.poster_url, COUNT(*) AS n FROM cat_releases r "
            "JOIN post_sources ps ON ps.url = r.origin_url "
            "JOIN posts p ON p.id = ps.post_id "
            "WHERE r.work_id = ? AND r.origin_url NOT IN "
            "  (SELECT url FROM posts) "
            "  AND p.poster_url IS NOT NULL AND p.poster_url != '' "
            "GROUP BY p.poster_url",
            (int(work_id),),
        ).fetchall())
    return rank_poster_candidates(counts)


def pick_work_poster(conn: sqlite3.Connection, work_id: int, *,
                     blocked=(), tmdb_id=None, imdb_id=None,
                     tmdb_resolver=None) -> tuple[str | None, str]:
    """The replacement poster for one flagged work, plus where it came from.

    Order is the standing rule: the work's own pages first, TMDb by stored
    identity second, and ``(None, "cleared")`` when neither can name one —
    never a fabricated poster. `tmdb_resolver(tmdb_id, imdb_id)` returns a
    poster URL or None and is None when no TMDb lookup is available."""
    candidates = work_poster_candidates(conn, work_id, blocked=blocked)
    if candidates:
        return candidates[0], "posts"
    if tmdb_resolver is not None:
        resolved = tmdb_resolver(tmdb_id, imdb_id)
        if is_usable_poster(resolved):
            return resolved, "tmdb"
    return None, "cleared"


# ── repair ───────────────────────────────────────────────────────────────────

def work_post_ids(conn: sqlite3.Connection, work_id: int, *,
                  tmdb_id=None, imdb_id=None) -> list[int]:
    """Post ids belonging to this work, earliest first.

    Same two paths as ``work_poster_candidates`` (direct
    ``posts.url = origin_url`` plus the ``post_sources`` path for merged-away
    pages), so a write-back lands on a post the projection actually files
    under this work. When the work has no release rows at all — a repair
    run against a database that was never projected — fall back to posts
    carrying the work's own stored TMDb/IMDb identity."""
    ids: set[int] = set()
    for row in conn.execute(
            "SELECT p.id FROM cat_releases r "
            "JOIN posts p ON p.url = r.origin_url WHERE r.work_id = ?",
            (int(work_id),)).fetchall():
        ids.add(int(row[0]))
    has_sources = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'post_sources'").fetchone() is not None
    if has_sources:
        for row in conn.execute(
                "SELECT p.id FROM cat_releases r "
                "JOIN post_sources ps ON ps.url = r.origin_url "
                "JOIN posts p ON p.id = ps.post_id "
                "WHERE r.work_id = ? AND r.origin_url NOT IN "
                "  (SELECT url FROM posts)",
                (int(work_id),)).fetchall():
            ids.add(int(row[0]))
    if not ids:
        stored_tmdb = None
        try:
            stored_tmdb = (int(tmdb_id)
                           if tmdb_id not in (None, "", 0) else None)
        except (TypeError, ValueError):
            stored_tmdb = None
        clauses = []
        params: list = []
        if stored_tmdb is not None:
            clauses.append("tmdb_id = ?")
            params.append(stored_tmdb)
        if imdb_id:
            clauses.append("imdb_id = ?")
            params.append(str(imdb_id).strip())
        if clauses:
            for row in conn.execute(
                    "SELECT id FROM posts WHERE " + " OR ".join(clauses)
                    + " ORDER BY id",
                    params).fetchall():
                ids.add(int(row[0]))
    return sorted(ids)


def write_back_tmdb_poster(conn: sqlite3.Connection, work_id: int,
                           poster_url: str, *, tmdb_id=None,
                           imdb_id=None) -> int | None:
    """Stamp a TMDb-repaired poster onto the work's earliest post.

    Returns the post id written, or None when the work has no post to
    stamp (then the ``cat_works`` fix stands alone and will not survive
    a rebuild) or the earliest post already carries the URL. Only the
    earliest post moves: one vote is enough — a TMDb-sourced work has,
    by construction, no other usable unblocked candidate — and every
    other post keeps what the site filed."""
    if not is_usable_poster(poster_url):
        return None
    post_ids = work_post_ids(conn, work_id, tmdb_id=tmdb_id, imdb_id=imdb_id)
    if not post_ids:
        return None
    target = post_ids[0]
    current = conn.execute(
        "SELECT poster_url FROM posts WHERE id = ?", (target,)).fetchone()
    if current is not None and current[0] == poster_url:
        return None
    conn.execute(
        "UPDATE posts SET poster_url = ? WHERE id = ?",
        (poster_url, target))
    return target


def repair_shared_posters(conn: sqlite3.Connection, *,
                          threshold: int = SHARED_POSTER_THRESHOLD,
                          dry_run: bool = True,
                          tmdb_resolver=None,
                          limit: int = 0,
                          write_back: bool = True) -> dict:
    """Re-attach every work stuck on a shared poster. Returns exact counts.

    `limit` caps how many flagged works are processed (0 = all) so a first
    gate-time run can prove the yield on a slice. In dry-run mode nothing
    is written; in apply mode each changed row gets its new poster (or NULL
    when nothing could name one) and a fresh ``updated_at``. A TMDb-sourced
    repair is additionally written back to the work's earliest post (see
    ``write_back_tmdb_poster``) so the next rebuild re-votes it instead of
    clearing it — unless `write_back` is False. The underlying posts are
    otherwise untouched — the ledger keeps what the sites filed."""
    flagged = shared_poster_counts(conn, table="cat_works", threshold=threshold)
    blocked = {url for url, _count in flagged}
    counters: dict = {
        "dry_run": bool(dry_run),
        "flagged_urls": [{"poster_url": url, "works": count}
                         for url, count in flagged],
        "works_flagged": 0,
        "fixed_from_posts": 0,
        "fixed_from_tmdb": 0,
        "cleared": 0,
        "updated": 0,
        "written_back_to_posts": 0,
    }
    if not flagged:
        return counters
    now = time.time()
    processed = 0
    with conn:
        for bad_url, _count in flagged:
            rows = conn.execute(
                "SELECT id, tmdb_id, imdb_id FROM cat_works "
                "WHERE poster_url = ? ORDER BY id",
                (bad_url,),
            ).fetchall()
            for row in rows:
                if limit and processed >= limit:
                    break
                processed += 1
                work_id = int(row[0])
                replacement, source = pick_work_poster(
                    conn, work_id, blocked=blocked,
                    tmdb_id=row[1], imdb_id=row[2],
                    tmdb_resolver=tmdb_resolver)
                counters["works_flagged"] += 1
                if source == "posts":
                    counters["fixed_from_posts"] += 1
                elif source == "tmdb":
                    counters["fixed_from_tmdb"] += 1
                else:
                    counters["cleared"] += 1
                if not dry_run:
                    conn.execute(
                        "UPDATE cat_works SET poster_url = ?, updated_at = ? "
                        "WHERE id = ?",
                        (replacement, now, work_id))
                    counters["updated"] += 1
                    if source == "tmdb" and write_back:
                        target = write_back_tmdb_poster(
                            conn, work_id, replacement,
                            tmdb_id=row[1], imdb_id=row[2])
                        if target is not None:
                            counters["written_back_to_posts"] += 1
            if limit and processed >= limit:
                break
    return counters


# ── CLI ──────────────────────────────────────────────────────────────────────

def _tmdb_resolver(client):
    """A ``(tmdb_id, imdb_id) -> poster URL | None`` resolver over a client.

    The import is local so importing this module never pulls the network
    client in: offline tests and the projection guard do not need it."""
    import backfill_tmdb as tmdb

    def resolve(tmdb_id, imdb_id):
        stored = None
        try:
            stored = int(tmdb_id) if tmdb_id not in (None, "", 0) else None
        except (TypeError, ValueError):
            stored = None
        detail = None
        if stored:
            for kind in ("movie", "tv"):
                detail = client.detail(kind, stored)
                if detail is not None:
                    break
        if detail is None and imdb_id:
            found = client.find(str(imdb_id).strip())
            picked = tmdb.choose_find_result(found or {}, want_tv=False)
            if picked:
                kind, record = picked
                record_id = record.get("id")
                if record_id:
                    detail = client.detail(kind, int(record_id))
        if detail is None:
            return None
        return tmdb.best_poster(detail)

    return resolve


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flag poster URLs shared by many works and re-attach "
                    "each work from its own pages (TMDb fallback). Dry run "
                    "by default; --apply writes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite catalog (default: config.DB_PATH)")
    parser.add_argument("--threshold", type=int, default=SHARED_POSTER_THRESHOLD,
                        help=f"Works sharing one poster URL before it is "
                             f"flagged (default {SHARED_POSTER_THRESHOLD})")
    parser.add_argument("--apply", action="store_true",
                        help="Write the re-attachments (default is --dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would change without writing"
                             " (the default; contradicts --apply)")
    parser.add_argument("--limit", type=int, default=0,
                        help="Repair at most this many flagged works (0 = all)")
    parser.add_argument("--tmdb", action="store_true",
                        help="Fall back to TMDb by stored tmdb_id/imdb_id when a "
                             "work's own pages name no poster (needs "
                             "TMDB_BEARER_TOKEN or TMDB_API_KEY)")
    parser.add_argument("--no-write-back", dest="write_back",
                        action="store_false", default=True,
                        help="Do not stamp a TMDb-repaired poster back onto the "
                             "work's earliest post (the cat_works fix still "
                             "lands, but will not survive the next rebuild)")
    return parser


def main(argv=None) -> int:
    import os

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.threshold < 2 or args.limit < 0:
        parser.error("--threshold must be >= 2 and --limit >= 0")
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run contradict each other")
    if args.db is not None:
        db_path = args.db
    else:
        import config
        db_path = Path(config.DB_PATH)
    if not db_path.exists():
        print(f"[!] no database at {db_path}", file=sys.stderr)
        return 2
    resolver = None
    if args.tmdb:
        import backfill_tmdb as tmdb

        bearer = os.environ.get("TMDB_BEARER_TOKEN", "").strip()
        api_key = os.environ.get("TMDB_API_KEY", "").strip()
        if not bearer and not api_key:
            print("[!] --tmdb needs TMDB_BEARER_TOKEN or TMDB_API_KEY",
                  file=sys.stderr)
            return 2
        resolver = _tmdb_resolver(
            tmdb.TmdbClient(api_key=api_key, bearer_token=bearer))
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        counters = repair_shared_posters(
            conn, threshold=args.threshold, dry_run=not args.apply,
            tmdb_resolver=resolver, limit=args.limit,
            write_back=args.write_back)
    finally:
        conn.close()
    if not counters["flagged_urls"]:
        print(f"[·] no poster URL is shared by >= {args.threshold} works")
        return 0
    for entry in counters["flagged_urls"]:
        print(f"[!] shared poster: {entry['poster_url']} "
              f"on {entry['works']} works")
    print(f"[·] works flagged: {counters['works_flagged']} · "
          f"fixed from pages: {counters['fixed_from_posts']} · "
          f"fixed from TMDb: {counters['fixed_from_tmdb']} · "
          f"cleared to no poster: {counters['cleared']} · "
          f"written back to posts: {counters['written_back_to_posts']}"
          + (" (dry run — nothing was written)" if counters["dry_run"]
             else f" · updated: {counters['updated']}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
