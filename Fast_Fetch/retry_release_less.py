#!/usr/bin/env python3
"""Item-10 retry pass: audit + requeue for release-less posts/works (2026-11-30).

Diagnosis (measured live, read-only, 30 Nov 2026; gate figures were
29 Nov: 1,240 release-less works / 1,348 release-less posts):

* Ledger posts with zero ``releases``: 1,349. Ledger works with
  ``release_count = 0``: 1,240. Only 4 of those works are a projection
  miss, and all 4 are staleness, not a bug: their releases landed
  2026-11-29, after the last projection (``projected_at``
  2026-11-27 23:36:57 UTC; 185,797 releases post-date it). The next
  projection fixes them; nothing here touches ``cat_*`` tables.
* Class A — moviesflix links_pending stubs: 780 posts / ~782 works.
  The 2026-11-22 bulk import saved real movie/series pages with
  metadata but zero releases and ``raw_meta.links_pending = 1``
  (series pages publish links later via the site's request box).
  104 links_pending posts have since gained releases, so re-crawling
  fills them. The staging requeue below is the retry; the recurrence
  fix (a pending page must not book ``scraped = 1``) is in
  ``importers/import_moviesflix.py`` (``export_staging`` marks it
  retryable instead).
* Class B — other sites, 569 posts: 168 have a ``sitemap_cache`` row
  still inside the retry budget (``scraped = 0`` or ``scraped = -1``
  with ``attempts < 3`` and a transient ``last_cause``), so the normal
  autocrawl re-tries them with no write from this script. 2 rows
  exhausted the budget (``attempts >= 3``) but both are junk-shaped —
  the vegamovies homepage and an hdhub4u ``xmlrpc.php`` endpoint — so
  the classified reset set is 0 and ``--apply`` resets nothing on the
  ledger; the junk classifier runs before the queue check for exactly
  this reason. The rest have no queue row (bulk imports) and are
  reported per site as ``retry_manual`` with the importer that owns
  the re-crawl.
* Class D — not-a-post junk, never retried and never deleted:
  homepages, info pages (how-to-download, join-telegram, trailer
  pages), parked domains, mp4moviez category listings, themoviebox
  Trailer pages, aryplus OST pages, 84 orphan posts with no work.
  Deleting them is an owner-only call; this script only classifies.

Usage (gate-only for --apply; the gate backup comes first):

    python3 -S Fast_Fetch/retry_release_less.py --db catalog.db
    python3 -S Fast_Fetch/retry_release_less.py --db catalog.db --apply
    python3 -S Fast_Fetch/retry_release_less.py --db catalog.db --staging-db moviesflix.db --apply

Dry-run is the default and opens every DB read-only (``mode=ro``), so
it cannot write even by accident. ``--apply`` writes in a single
transaction per DB and is idempotent: a second run reports 0 changes
(the ledger reset only matches ``attempts >= 3`` rows; the staging
requeue only matches ``scraped IN (1, -1)`` rows). Nothing here
deletes a row or touches ``posts`` / ``releases`` / ``cat_*`` tables.
"""

import argparse
import json
import re
import sqlite3
import sys
import urllib.parse
from collections import Counter
from pathlib import Path

# Mirror of fast_fetch.TRANSIENT_CRAWL_CAUSES / MAX_CRAWL_ATTEMPTS.
# Kept local so this script runs standalone; test_backfill_tmdb.py
# (Item10ParityTests) asserts parity with fast_fetch on every run.
TRANSIENT_CRAWL_CAUSES = frozenset({
    "transport_error",
    "timeout",
    "http_403_forbidden",
    "http_429_rate_limited",
    "http_5xx_upstream_error",
    "blocked_challenge",
    "parse_no_releases",
    "parse_error",
    "sqlite_locked",
})
MAX_CRAWL_ATTEMPTS = 3

#: Staging requeue guard: a links_pending page whose sitemap row already
#: failed this many times is left parked for an operator to look at.
MAX_STAGING_ERRORS = 3

#: Paths that are site furniture, not a title page (measured live).
_INFO_PATH_FRAGMENTS = (
    "how-to-download",
    "join-telegram",
    "join-whatsapp",
    "trailer-latest",
    "more-movies-websites",
    "/katmoviehd-com/",
)

#: mp4moviez category listings, e.g. "Hollywood Hindi Dubbed Movies",
#: "Bollywood Movies", "Download Bengali Movies 2014", "New Bollywood
#: Movies", "Bollywwood Movies" (live typo) — a language / industry word
#: plus "Movies", never a single title.
_LISTING_TITLE_RE = re.compile(
    r"^(Download\s+)?(New\s+)?"
    r"(Bollywood|Bollywwood|Hollywood|Tamil|Punjabi|Bengali|Hindi|New South|South)\b"
    r".{0,40}\bMovies\b",
    re.IGNORECASE,
)


def is_junk_post(url: str, title: str, source_site: str, raw_meta: str):
    """Junk reason for a release-less post, or None when it looks real.

    Conservative by design: an unrecognised page is NOT junk, it lands
    in ``retry_manual`` for a human to look at. Every rule below is a
    shape measured live on 30 Nov 2026 (see the module docstring).
    """
    try:
        path = (urllib.parse.urlparse(url or "").path or "").lower()
    except Exception:
        path = ""
    if path in ("", "/"):
        return "homepage"
    if path.endswith(("xmlrpc.php", "wp-json", "robots.txt",
                      "sitemap.xml", "sitemap_index.xml")):
        return "endpoint-page"
    for fragment in _INFO_PATH_FRAGMENTS:
        if fragment in path:
            return "info-page"
    low_title = (title or "").lower()
    if "is for sale" in low_title or "resources and information" in low_title:
        return "parked-domain"
    meta = {}
    try:
        meta = json.loads(raw_meta or "") or {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    post_title = str(meta.get("postTitle") or "")
    if post_title.startswith("Trailer-"):
        return "trailer-page"
    if (title or "").endswith(" OST"):
        return "ost-page"
    if (source_site or "") == "mp4moviez" and _LISTING_TITLE_RE.search(title or ""):
        return "category-listing"
    return None


def _no_rel_post_rows(conn):
    """(id, source_site, url, title, raw_meta) for every release-less post."""
    return conn.execute(
        "SELECT id, source_site, url, title, raw_meta FROM posts"
        " WHERE id NOT IN (SELECT DISTINCT post_id FROM releases)"
        " ORDER BY id"
    ).fetchall()


def _placeholders(values):
    return ",".join("?" for _ in values)


def audit_ledger(conn, *, site=None):
    """Classify every release-less post; counts only, no writes."""
    rows = _no_rel_post_rows(conn)
    if site:
        rows = [r for r in rows if r[1] == site]

    def _one(sql, params=()):
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else 0

    pending_ids = []
    queue_eligible_ids = []
    queue_exhausted_ids = []
    junk = Counter()
    junk_ids = []
    manual_by_site = Counter()
    manual_ids = []
    for post_id, post_site, url, title, raw_meta in rows:
        pending = False
        try:
            pending = json.loads(raw_meta or "") or {}
            pending = bool(pending.get("links_pending")) if isinstance(pending, dict) else False
        except (json.JSONDecodeError, TypeError):
            pending = False
        if pending:
            pending_ids.append(post_id)
            continue
        # Junk first: a how-to-download / trailer page with an eligible
        # queue row is still junk — the autocrawl would re-crawl it and
        # again find no releases. (4 live rows are junk-shaped AND
        # queue-eligible; the raw SQL count of eligible rows is 174,
        # of which 170 are genuinely retryable.)
        reason = is_junk_post(url, title, post_site, raw_meta)
        if reason:
            junk[reason] += 1
            junk_ids.append(post_id)
            continue
        queue_row = conn.execute(
            "SELECT scraped, attempts, last_cause FROM sitemap_cache WHERE loc = ?",
            (url,),
        ).fetchone()
        if queue_row is not None:
            scraped, attempts, last_cause = queue_row
            if (scraped == 0 or (scraped == -1 and (attempts or 0) < MAX_CRAWL_ATTEMPTS)) \
                    and last_cause in TRANSIENT_CRAWL_CAUSES:
                queue_eligible_ids.append(post_id)
                continue
            if scraped == -1 and (attempts or 0) >= MAX_CRAWL_ATTEMPTS \
                    and last_cause in TRANSIENT_CRAWL_CAUSES:
                queue_exhausted_ids.append(post_id)
                continue
        manual_by_site[post_site] += 1
        manual_ids.append(post_id)

    stale_works = [r[0] for r in conn.execute(
        "SELECT DISTINCT w.id FROM cat_works w"
        " JOIN cat_work_sites s ON s.work_id = w.id"
        " JOIN releases r ON r.post_id = s.post_id"
        " WHERE w.release_count = 0"
    ).fetchall()]
    orphan_posts = _one(
        "SELECT COUNT(*) FROM posts p"
        " WHERE p.id NOT IN (SELECT DISTINCT post_id FROM releases)"
        " AND NOT EXISTS (SELECT 1 FROM cat_work_sites s WHERE s.post_id = p.id)"
    )
    works_no_rel = _one("SELECT COUNT(*) FROM cat_works WHERE release_count = 0")
    posts_by_site = Counter(r[1] for r in rows)
    return {
        "posts_no_rel": len(rows),
        "posts_by_site": dict(posts_by_site),
        "works_no_rel": works_no_rel,
        "pending_moviesflix": pending_ids,
        "queue_eligible": queue_eligible_ids,
        "queue_exhausted": queue_exhausted_ids,
        "junk": dict(junk),
        "junk_ids": junk_ids,
        "manual_by_site": dict(manual_by_site),
        "manual_ids": manual_ids,
        "stale_works": stale_works,
        "orphan_posts": orphan_posts,
    }


def apply_ledger(conn, *, limit=None, locs=None):
    """Reset the retry budget on exhausted transient queue rows only.

    ``locs`` scopes the reset to the URLs the audit classified as
    queue-exhausted (junk-first precedence: a homepage / xmlrpc row
    that exhausted its budget is NOT reset). With ``locs=None`` the
    raw scope applies (every exhausted transient row matching a
    release-less post) — the tests use that; ``main()`` always passes
    the classified set. Returns the number of rows reset. A row
    matches only while its ``attempts`` are exhausted, so a second
    run is a no-op.
    """
    params = list(TRANSIENT_CRAWL_CAUSES)
    sql = (
        "UPDATE sitemap_cache SET attempts = 0"
        " WHERE scraped = -1 AND attempts >= ?"
        " AND last_cause IN (" + _placeholders(TRANSIENT_CRAWL_CAUSES) + ")"
        " AND loc IN (SELECT url FROM posts"
        " WHERE id NOT IN (SELECT DISTINCT post_id FROM releases))"
    )
    args = [MAX_CRAWL_ATTEMPTS] + params
    if locs is not None:
        sql += " AND loc IN (" + _placeholders(locs) + ")"
        args += list(locs)
    if limit:
        sql += " AND loc IN (SELECT loc FROM sitemap_cache WHERE scraped = -1" \
               " AND attempts >= ? LIMIT ?)"
        args += [MAX_CRAWL_ATTEMPTS, int(limit)]
    cur = conn.execute(sql, args)
    return cur.rowcount


def audit_staging(conn):
    """Classify moviesflix staging links_pending posts; counts only."""
    def _one(sql, params=()):
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else 0

    pending = _one(
        "SELECT COUNT(*) FROM posts"
        " WHERE json_extract(raw_meta, '$.links_pending') = 1"
        " AND NOT EXISTS (SELECT 1 FROM releases r"
        " WHERE r.post_canonical_key = posts.canonical_key)"
    )
    requeueable = _one(
        "SELECT COUNT(*) FROM sitemap_cache sc"
        " WHERE sc.scraped IN (1, -1) AND sc.error_count < ?"
        " AND sc.loc IN (SELECT url FROM posts"
        " WHERE json_extract(raw_meta, '$.links_pending') = 1"
        " AND NOT EXISTS (SELECT 1 FROM releases r"
        " WHERE r.post_canonical_key = posts.canonical_key))",
        (MAX_STAGING_ERRORS,),
    )
    already_queued = _one(
        "SELECT COUNT(*) FROM sitemap_cache sc"
        " WHERE sc.scraped IN (0, 2)"
        " AND sc.loc IN (SELECT url FROM posts"
        " WHERE json_extract(raw_meta, '$.links_pending') = 1"
        " AND NOT EXISTS (SELECT 1 FROM releases r"
        " WHERE r.post_canonical_key = posts.canonical_key))"
    )
    parked_terminal = pending - requeueable - already_queued
    return {
        "pending": pending,
        "requeueable": requeueable,
        "already_queued": already_queued,
        "parked_terminal": max(0, parked_terminal),
    }


def apply_staging(conn, *, limit=None):
    """Requeue staging links_pending posts for ``crawl_pending``.

    Sets ``scraped = 0`` on rows currently parked/done with fewer than
    ``MAX_STAGING_ERRORS`` failures. A second run matches nothing,
    because the rows it touched are ``scraped = 0`` now.
    """
    sql = (
        "UPDATE sitemap_cache SET scraped = 0"
        " WHERE scraped IN (1, -1) AND error_count < ?"
        " AND loc IN (SELECT url FROM posts"
        " WHERE json_extract(raw_meta, '$.links_pending') = 1"
        " AND NOT EXISTS (SELECT 1 FROM releases r"
        " WHERE r.post_canonical_key = posts.canonical_key))"
    )
    args = [MAX_STAGING_ERRORS]
    if limit:
        sql = (
            "UPDATE sitemap_cache SET scraped = 0 WHERE loc IN ("
            " SELECT loc FROM sitemap_cache"
            " WHERE scraped IN (1, -1) AND error_count < ?"
            " AND loc IN (SELECT url FROM posts"
            " WHERE json_extract(raw_meta, '$.links_pending') = 1"
            " AND NOT EXISTS (SELECT 1 FROM releases r"
            " WHERE r.post_canonical_key = posts.canonical_key))"
            " LIMIT ?)"
        )
        args = [MAX_STAGING_ERRORS, int(limit)]
    cur = conn.execute(sql, args)
    return cur.rowcount


VERIFICATION_QUERIES = (
    "SELECT COUNT(*) FROM posts WHERE id NOT IN"
    " (SELECT DISTINCT post_id FROM releases); -- release-less posts",
    "SELECT COUNT(*) FROM cat_works WHERE release_count = 0;"
    " -- release-less works",
    "SELECT COUNT(*) FROM posts"
    " WHERE json_extract(raw_meta, '$.links_pending') = 1"
    " AND id NOT IN (SELECT DISTINCT post_id FROM releases);"
    " -- still-pending moviesflix posts",
    "SELECT last_cause, COUNT(*) FROM sitemap_cache"
    " WHERE last_cause IN ('parse_no_releases', 'parse_error')"
    " GROUP BY 1; -- queue causes left",
)


def _open(path, *, read_only):
    path = Path(path)
    if read_only:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
    return sqlite3.connect(path, timeout=60)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Item-10 retry pass: audit release-less posts/works;"
                    " --apply requeues them (dry-run default).")
    parser.add_argument("--db", required=True,
                        help="ledger catalog DB (merged catalog)")
    parser.add_argument("--staging-db", default=None,
                        help="moviesflix staging DB (moviesflix.db)")
    parser.add_argument("--apply", action="store_true",
                        help="actually reset/requeue (default: dry-run report only)")
    parser.add_argument("--site", default=None,
                        help="restrict the ledger audit to one source_site")
    parser.add_argument("--limit", type=int, default=None,
                        help="cap the number of rows --apply touches per DB")
    args = parser.parse_args(argv)

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] ledger: {args.db}")
    conn = _open(args.db, read_only=not args.apply)
    try:
        report = audit_ledger(conn, site=args.site)
        print(f"release-less posts: {report['posts_no_rel']}"
              f"  release-less works: {report['works_no_rel']}")
        print(f"by site: {report['posts_by_site']}")
        print(f"class A pending moviesflix (re-crawl fills):"
              f" {len(report['pending_moviesflix'])}")
        print(f"class B queue-eligible (autocrawl retries, no write):"
              f" {len(report['queue_eligible'])}")
        print(f"class B queue-exhausted (this script resets on --apply):"
              f" {len(report['queue_exhausted'])}")
        print(f"class D junk (never retried, never deleted): {report['junk']}")
        print(f"retry-manual by site (no queue row, needs importer re-crawl):"
              f" {report['manual_by_site']}")
        print(f"class C projection-stale works (next projection fixes):"
              f" {len(report['stale_works'])} {report['stale_works'][:8]}")
        print(f"orphan release-less posts (no work at all):"
              f" {report['orphan_posts']}")
        if args.apply:
            with conn:
                exhausted_locs = [
                    conn.execute(
                        "SELECT url FROM posts WHERE id = ?", (pid,)
                    ).fetchone()[0]
                    for pid in report["queue_exhausted"]
                ]
                reset = apply_ledger(conn, limit=args.limit,
                                     locs=exhausted_locs)
            print(f"[APPLY] ledger queue rows reset: {reset}")
    finally:
        conn.close()

    if args.staging_db:
        print(f"[{mode}] staging: {args.staging_db}")
        scon = _open(args.staging_db, read_only=not args.apply)
        try:
            srep = audit_staging(scon)
            print(f"staging links_pending without releases: {srep['pending']}"
                  f"  requeueable: {srep['requeueable']}"
                  f"  already queued: {srep['already_queued']}"
                  f"  parked-terminal: {srep['parked_terminal']}")
            if args.apply:
                with scon:
                    requeued = apply_staging(scon, limit=args.limit)
                print(f"[APPLY] staging rows requeued: {requeued}")
        finally:
            scon.close()

    print("verify after the gate with:")
    for query in VERIFICATION_QUERIES:
        print(f"  {query}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
