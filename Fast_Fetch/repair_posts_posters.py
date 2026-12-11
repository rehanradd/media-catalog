#!/usr/bin/env python3
"""Poster-only repair of shared (blocked) ``posts.poster_url`` values.

Measured live 2026-12-11 (dry-run on a backup copy): 94 poster URLs are
shared by >= 10 distinct ``canonical_key`` values in ``posts`` — 24,112
affected posts / 23,904 keys (the Masterplan backdrop alone sits on
12,106 keys). The serve guard (``poster_guard.blocked_poster_urls`` +
``viewer._art_pair``) already hides that wrong art on every v1 surface,
but hiding is not restoring: the stored value is still wrong, and every
future surface has to re-derive the suppression. This tool repairs the
stored value, posts level only.

Per affected non-adult post, in order:

1. **Own art** — another post with the same ``canonical_key`` carries a
   usable, non-blocked poster: copy it (majority vote, TMDb-hosted art
   winning ties — ``poster_guard.rank_poster_candidates``). Site
   metadata stays primary; 1,943 of the affected keys have this.
2. **Cinemeta** — keyless Stremio Cinemeta lookup by stored ``imdb_id``,
   else guarded title+year search (``backfill_tmdb.CinemetaClient``,
   paced at <= 10 req/s). Cinemeta is IMDb-keyed, so a stored
   ``tmdb_id`` alone cannot be queried there; title+year covers that
   case. Only the meta's ``poster`` is read.
3. **NULL** — nothing could name a poster. The guard already hides the
   blocked value; NULL is the honest stored form of "no poster".

Hard rules:

* **Only ``poster_url`` is ever written.** Genres, synopsis, year,
  rating, backdrop, ``updated_at`` — every other column stays exactly
  as the site filed it. This is why ``backfill_tmdb --force`` is not
  the tool for this job: it overwrites those fields from Cinemeta,
  violating site-metadata-primary.
* **Adult-flagged posts are skipped entirely** and counted (4,086 of
  the affected posts live). No resolver call, no write.
* **Never fabricate a poster.** A resolver answer that is not a usable
  http(s) non-logo URL is a miss. A Cinemeta transport error leaves the
  row untouched (counted as ``errors``) so a re-run can retry it,
  instead of stamping NULL over a transient failure.
* Each UPDATE is pre-conditioned on the current value still equalling
  the blocked URL, so a row fixed another way is never overwritten.

Dry-run by default: resolves and prints exact counts per outcome with
zero writes. ``--apply`` writes, committing in batches; ``--limit`` and
``--after-id`` make the run resumable (the summary prints ``last_id``).

Typical use (gate: backup first, dry-run numbers checked, then apply):

    python3 -S Fast_Fetch/repair_posts_posters.py --db <catalog.db> --dry-run
    python3 -S Fast_Fetch/repair_posts_posters.py --db <catalog.db> --apply
    python3 -S Fast_Fetch/repair_posts_posters.py --db <catalog.db> --apply \
        --limit 2000 --after-id <last_id from the previous run>

Stdlib only.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

import poster_guard

#: The degenerate key titleless pages share; sibling art under it would
#: be another work's poster, so it never counts as own art.
_DEGENERATE_KEYS = frozenset({"", "unknown"})

#: Cinemeta is a free public addon: never pace faster than 10 req/s.
MIN_CINEMETA_INTERVAL = 0.10

_COMMIT_EVERY = 500


def blocked_poster_urls(conn: sqlite3.Connection, *,
                        threshold: int = poster_guard.SHARED_POSTER_THRESHOLD,
                        urls=None) -> list[str]:
    """The blocked set: explicit `urls`, else URLs shared by >= `threshold`
    distinct canonical keys in `posts` (the serve guard's definition)."""
    if urls:
        return sorted({url.strip() for url in urls
                       if isinstance(url, str) and url.strip()})
    rows = conn.execute(
        "SELECT poster_url FROM posts"
        " WHERE poster_url IS NOT NULL AND poster_url != ''"
        " GROUP BY poster_url"
        " HAVING COUNT(DISTINCT canonical_key) >= ?"
        " ORDER BY poster_url",
        (int(threshold),)).fetchall()
    return [row[0] for row in rows]


def _own_art(conn: sqlite3.Connection, canonical_key, blocked: frozenset,
             exclude_id: int) -> str | None:
    """Best usable non-blocked poster on a sibling post of the same key."""
    key = str(canonical_key or "").strip()
    if key.casefold() in _DEGENERATE_KEYS:
        return None
    counts: dict[str, int] = {}
    for url, votes in conn.execute(
            "SELECT poster_url, COUNT(*) FROM posts"
            " WHERE canonical_key = ? AND id != ?"
            " AND COALESCE(is_18_plus, 0) = 0"
            " AND poster_url IS NOT NULL AND poster_url != ''"
            " GROUP BY poster_url", (key, int(exclude_id))):
        if poster_guard.is_usable_poster(url) and url not in blocked:
            counts[url] = counts.get(url, 0) + int(votes)
    ranked = poster_guard.rank_poster_candidates(counts)
    return ranked[0] if ranked else None


def cinemeta_resolver(client):
    """A ``row -> poster URL | None`` resolver over a CinemetaClient.

    Reads only the meta's ``poster``; every other Cinemeta field is
    ignored by construction, so site metadata cannot be overwritten.
    Transport failures propagate as ``backfill_tmdb.CinemetaError``.
    """
    import backfill_tmdb as tmdb

    def resolve(row: dict) -> str | None:
        titles = []
        for value in (row.get("clean_title"), row.get("title")):
            text = str(value or "").strip()
            if text and text not in titles:
                titles.append(text)
        year = tmdb.parse_year(row.get("year"))
        meta = client.lookup(
            imdb_id=tmdb.normalize_imdb_id(row.get("imdb_id")),
            titles=titles, year=year,
            series=tmdb.is_series_like(row.get("content_type"),
                                       row.get("seasons")))
        if not meta or meta.get("adult"):
            return None
        poster = str(meta.get("poster") or "").strip()
        return poster if poster_guard.is_usable_poster(poster) else None

    return resolve


def repair_posts_posters(conn: sqlite3.Connection, *,
                         dry_run: bool = True,
                         limit: int = 0,
                         after_id: int = 0,
                         threshold: int = poster_guard.SHARED_POSTER_THRESHOLD,
                         urls=None,
                         resolver=None) -> dict:
    """Repair every post carrying a blocked poster. Returns exact counts.

    Outcomes: ``own_art`` / ``cinemeta`` / ``null`` (written NULL; the
    ``no_match`` subset is where Cinemeta was consulted and named
    nothing) / ``skipped_adult`` / ``errors`` (resolver transport
    failure, row left untouched). ``last_id`` is the resume point for
    ``--after-id``. In dry-run mode the resolver still runs — exact
    outcome counts are the point — but nothing is written.
    """
    blocked_list = blocked_poster_urls(conn, threshold=threshold, urls=urls)
    blocked = frozenset(blocked_list)
    counters: dict = {
        "dry_run": bool(dry_run),
        "blocked_urls": len(blocked_list),
        "scanned": 0,
        "own_art": 0,
        "cinemeta": 0,
        "null": 0,
        "no_match": 0,
        "skipped_adult": 0,
        "errors": 0,
        "updated": 0,
        "last_id": int(after_id),
    }
    if not blocked_list:
        return counters

    conn.row_factory = sqlite3.Row
    marks = ", ".join("?" for _ in blocked_list)
    query = (
        "SELECT id, title, clean_title, year, content_type, seasons,"
        " poster_url, is_18_plus, canonical_key, tmdb_id, imdb_id"
        f" FROM posts WHERE poster_url IN ({marks}) AND id > ?"
        " ORDER BY id")
    params: list = [*blocked_list, int(after_id)]
    if limit:
        query += " LIMIT ?"
        params.append(int(limit))
    rows = conn.execute(query, params).fetchall()

    # One Cinemeta answer per work, however many of its posts are hit.
    resolve_cache: dict = {}
    pending_writes = 0
    for row in rows:
        counters["scanned"] += 1
        counters["last_id"] = int(row["id"])
        if row["is_18_plus"]:
            counters["skipped_adult"] += 1
            continue
        replacement = _own_art(conn, row["canonical_key"], blocked,
                               int(row["id"]))
        outcome = "own_art" if replacement else None
        if replacement is None and resolver is not None:
            cache_key = (str(row["canonical_key"] or "").strip()
                         or str(row["imdb_id"] or "").strip()
                         or f"{row['clean_title']}|{row['year']}")
            if cache_key not in resolve_cache:
                try:
                    resolve_cache[cache_key] = resolver(dict(row))
                except Exception:  # noqa: BLE001 — transport failure: retry later
                    resolve_cache[cache_key] = _RESOLVE_ERROR
            resolved = resolve_cache[cache_key]
            if resolved is _RESOLVE_ERROR:
                counters["errors"] += 1
                continue
            if poster_guard.is_usable_poster(resolved) \
                    and resolved not in blocked:
                replacement = resolved
                outcome = "cinemeta"
            else:
                counters["no_match"] += 1
        if outcome is None:
            outcome = "null"
        counters[outcome] += 1
        if not dry_run:
            cursor = conn.execute(
                "UPDATE posts SET poster_url = ?"
                " WHERE id = ? AND poster_url = ?",
                (replacement, int(row["id"]), row["poster_url"]))
            counters["updated"] += cursor.rowcount
            pending_writes += cursor.rowcount
            if pending_writes >= _COMMIT_EVERY:
                conn.commit()
                pending_writes = 0
    if not dry_run:
        conn.commit()
    return counters


class _ResolveError:
    """Sentinel: Cinemeta could not be reached for this work."""


_RESOLVE_ERROR = _ResolveError()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Repair shared (blocked) posts.poster_url values, "
                    "poster-only: own sibling art first, keyless Cinemeta "
                    "second, NULL last. Adult-flagged posts are skipped. "
                    "Dry run by default; --apply writes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite catalog (default: config.DB_PATH)")
    parser.add_argument("--threshold", type=int,
                        default=poster_guard.SHARED_POSTER_THRESHOLD,
                        help="Distinct canonical keys sharing one poster URL "
                             "before it is blocked "
                             f"(default {poster_guard.SHARED_POSTER_THRESHOLD})")
    parser.add_argument("--url", action="append", default=None,
                        help="Repair only this blocked poster URL "
                             "(repeatable; default: every blocked URL)")
    parser.add_argument("--apply", action="store_true",
                        help="Write the repairs (default is --dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report exact outcome counts without writing "
                             "(the default; contradicts --apply)")
    parser.add_argument("--limit", type=int, default=0,
                        help="Scan at most this many affected posts (0 = all)")
    parser.add_argument("--after-id", type=int, default=0,
                        help="Resume after this post id (the previous "
                             "run's last_id)")
    parser.add_argument("--no-cinemeta", action="store_true",
                        help="Own-art + NULL only; no Cinemeta lookups")
    parser.add_argument("--cinemeta-interval", type=float,
                        default=MIN_CINEMETA_INTERVAL,
                        help="Seconds between Cinemeta requests "
                             f"(minimum {MIN_CINEMETA_INTERVAL} = 10 req/s)")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.threshold < 2 or args.limit < 0 or args.after_id < 0:
        parser.error("--threshold must be >= 2, --limit/--after-id >= 0")
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run contradict each other")
    if args.cinemeta_interval < MIN_CINEMETA_INTERVAL:
        parser.error(f"--cinemeta-interval must be >= {MIN_CINEMETA_INTERVAL} "
                     "(Cinemeta is capped at 10 req/s)")
    if args.db is not None:
        db_path = args.db
    else:
        import config
        db_path = Path(config.DB_PATH)
    if not db_path.exists():
        print(f"[!] no database at {db_path}", file=sys.stderr)
        return 2
    resolver = None
    if not args.no_cinemeta:
        import backfill_tmdb as tmdb

        resolver = cinemeta_resolver(
            tmdb.CinemetaClient(min_interval=args.cinemeta_interval))
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        counters = repair_posts_posters(
            conn, dry_run=not args.apply, limit=args.limit,
            after_id=args.after_id, threshold=args.threshold,
            urls=args.url, resolver=resolver)
    finally:
        conn.close()
    print(f"[·] blocked poster URLs: {counters['blocked_urls']} · "
          f"posts scanned: {counters['scanned']} · "
          f"own art: {counters['own_art']} · "
          f"cinemeta: {counters['cinemeta']} · "
          f"null: {counters['null']} (no-match: {counters['no_match']}) · "
          f"skipped adult: {counters['skipped_adult']} · "
          f"errors: {counters['errors']} · "
          f"last_id: {counters['last_id']}"
          + (" (dry run — nothing was written)" if counters["dry_run"]
             else f" · updated: {counters['updated']}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
