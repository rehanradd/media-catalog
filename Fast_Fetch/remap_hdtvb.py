#!/usr/bin/env python3
"""Remap hdtvb post URLs from the dead hosts to ``hdhubs4u.pro``.

Why this file exists: the second-egress re-check (29 Nov 2026) found
hdtvb had moved off ``hdboss.in`` to ``hdhubs.in`` (3,732 posts). The
30 Nov re-probe from the Oracle VM followed the chain one hop further
and proved ``hdhubs.in`` is itself only a 301 hop — every old host
(``hdboss.in``, ``hdtvb.net``, ``hdutv.com``) 301s to ``hdhubs.in``,
which 301s to ``hdhubs4u.pro``, which answers 200 with the same
content shape ``hdboss.in`` had on 23 Nov (title "HDHub4u 2026 –
Bollywood, South Hindi Dubbed, Hollywood Movies & Web Series", 58
post links; ``/sitemap.xml`` 200, 5,883 locs; a stored catalog slug
served 200 with its matching title and 3 hubcdn.io ``/cloud/`` refs).
That is a migration, not a death (the vCloud pattern): the stored
rows point at hosts that will never serve again, while the same slugs
live on ``hdhubs4u.pro``. This script rewrites those URLs host-only
(scheme, path, query and fragment preserved) so the API serves live
post URLs and the sweep re-probes them on the live domain.

The rule is one rewrite per row: a row moves only when the URL's
parsed host is exactly one of ``OLD_HOSTS`` (case-insensitive) — never
a raw substring, so ``www.hdtvb.net``, ``evil-hdtvb.net`` and an old
host string inside a path or query are left alone and reported.

What moves (measured live 2026-11-30, read-only):

* ``posts.url`` — 3,732 rows (3,716 ``hdtvb.net`` + 16 ``hdutv.com``;
  ``hdboss.in`` 0, ``hdhubs.in`` 0, ``hdhubs4u.pro`` 0). All 3,732
  slugs are distinct and no slug exists on two old hosts, so the
  rewrite cannot collide on the UNIQUE(url) constraint — the script
  checks that anyway and refuses on a collision.
* ``posts.poster_url`` — 343 rows (all ``hdtvb.net``; the importer
  joins covers against the post page host, so they moved with it).

What deliberately does NOT move:

* ``post_sources.url`` — 7,720 rows on the old hosts (3,850
  ``hdtvb.net`` + 3,870 ``hdutv.com``), but 3,850 slugs sit on BOTH
  hosts, so a plain rewrite would collide on the PRIMARY KEY
  (source_site, url): 7,720 rows would fold to 3,870 distinct new
  URLs. That needs a dedupe decision (one row per slug on the new
  host, drop the twin), which is a gate follow-up, not this remap.
  The script reports the count and the colliding-slug count and
  leaves the table alone.
* ``download_sources`` — 0 rows on any old host (hdtvb posts link out
  to hubcdn.io, not to the site domain), so there is nothing to move.
* ``cat_links`` / ``fts_posts`` — projection-derived; a re-projection
  owns them, not this ledger fix. (Measured 0 old-host rows in
  ``cat_links`` on 30 Nov.)
* ``status`` / any other column — a rewritten row keeps everything
  else; the sweep re-probes on its normal cycle.

Dry run by default; ``--apply`` writes. Idempotent: a second run plans
zero rows, because every rewritten row already carries the new host
(the count guard refuses a zero plan). Batched (``--batch``, default
5000) with a commit per batch, and a verification scan after ``--apply``
that must find zero rows left to fix. Prints the before/after host
distribution for ``source_site='hdtvb'`` and asserts the posts row
count is unchanged.

The count guards: the verdict measured 3,732 ``posts.url`` rows and
343 ``posts.poster_url`` rows on 2026-11-30. The script refuses to run
when either live count is outside ``--expected`` /
``--expected-poster`` +/- ``--tolerance`` (defaults 3732 / 343 / 10%)
or zero — a wildly different count means the wrong database, a table
the sweep already remapped, or new ingestion the gate has not
re-measured. The gate re-measures the counts before running and passes
``--expected`` explicitly when the table has legitimately drifted.

    python3 -S Fast_Fetch/remap_hdtvb.py <db.path>             # dry run
    python3 -S Fast_Fetch/remap_hdtvb.py <db.path> --apply    # write

NEVER run this against the live catalog while the service serves
presses: the gate owns live execution (backup first with
``sqlite3 .backup``, stop the sweep, apply, verify counts, relaunch
the sweep, live-test). The script refuses the live database filename
unless ``--i-understand-live`` is passed, so a stray invocation cannot
be the gate — the gate passes the flag deliberately.

Stdlib only.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse, urlunparse

#: Dead / redirect-hop hosts the stored hdtvb rows still name
#: (measured live 2026-11-30: hdtvb.net 3,716 + hdutv.com 16 post
#: URLs; hdboss.in and hdhubs.in 0 rows, included so a row ingested
#: on either before the gate is still caught).
OLD_HOSTS = frozenset({"hdtvb.net", "hdutv.com", "hdboss.in", "hdhubs.in"})
#: Live domain the same slugs answer 200 on (Oracle VM probe, 2026-11-30).
NEW_HOST = "hdhubs4u.pro"
#: Stored catalog slug the probe proved live on the new host.
PROOF_SLUG = "kesariya-100-s01-2025-hindi-completed-web-series-hevc-esub.html"
#: Expected posts.url rows on an old host at verdict time (2026-11-30).
EXPECTED_URL_ROWS = 3732
#: Expected posts.poster_url rows on an old host at verdict time.
EXPECTED_POSTER_ROWS = 343
#: Count guard: refuse when the live count is further than this from --expected.
DEFAULT_TOLERANCE = 0.10

BATCH = 5000

#: The live catalog filename. Refused without --i-understand-live.
LIVE_DB_NAME = "merged_catalog_20261025.db"

#: SQL pre-filter: LIKE is ASCII case-insensitive, so this catches
#: HDTVB.NET too; the exact-host check in rewrite_url() then drops
#: any false positive (host in a path, a subdomain, a longer name).
CANDIDATE_SQL = (
    "SELECT id, url, poster_url FROM posts WHERE "
    + " OR ".join(
        f"url LIKE '%{h}%' OR poster_url LIKE '%{h}%'" for h in sorted(OLD_HOSTS)
    )
)

UPDATE_URL_SQL = "UPDATE posts SET url = ? WHERE id = ? AND url = ?"
UPDATE_POSTER_SQL = "UPDATE posts SET poster_url = ? WHERE id = ? AND poster_url = ?"

SITE_HOST_SQL = "SELECT url FROM posts WHERE source_site = 'hdtvb'"


def rewrite_url(url: str | None) -> str | None:
    """Return the URL with an old hdtvb host swapped for ``hdhubs4u.pro``.

    Returns ``None`` when the URL must not move: NULL/empty, unparsable,
    no host, or any host other than exactly one of ``OLD_HOSTS``. Scheme,
    userinfo, port, path, params, query and fragment are preserved.
    """
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in OLD_HOSTS:
        return None
    netloc = ""
    if parsed.username:
        netloc += parsed.username
        if parsed.password:
            netloc += ":" + parsed.password
        netloc += "@"
    netloc += NEW_HOST
    if parsed.port:
        netloc += ":%d" % parsed.port
    return urlunparse(parsed._replace(netloc=netloc))


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def _has_columns(conn: sqlite3.Connection) -> bool:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
    return {"url", "poster_url", "source_site"}.issubset(cols)


def host_of(url: str | None) -> str:
    """Parsed hostname for a distribution count, or ``'(none)'``."""
    if not url:
        return "(none)"
    try:
        return (urlparse(url).hostname or "(none)").lower()
    except ValueError:
        return "(unparsable)"


def _old_host_rows(conn: sqlite3.Connection, table: str, column: str) -> dict:
    """Old-host row counts per host in ``table.column`` (report only)."""
    counts = {}
    for host in sorted(OLD_HOSTS):
        counts[host] = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE ?",
            (f"%{host}%",),
        ).fetchone()[0]
    return counts


def scan(conn: sqlite3.Connection) -> dict:
    """Plan the remap without writing anything.

    Returns ``total`` posts rows, ``planned_url`` / ``planned_poster``
    as lists of ``(row_id, old_url, new_url)``, ``skipped`` (candidate
    rows whose host check refused the rewrite), the ``hdtvb_hosts``
    distribution of ``source_site='hdtvb'`` URLs, and report-only
    old-host counts for ``post_sources`` / ``download_sources`` /
    ``cat_links`` (never rewritten by this script).
    """
    total = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    planned_url: list[tuple[int, str, str]] = []
    planned_poster: list[tuple[int, str, str]] = []
    skipped = 0
    for row_id, url, poster_url in conn.execute(CANDIDATE_SQL):
        new_url = rewrite_url(url)
        new_poster = rewrite_url(poster_url)
        if new_url is None and new_poster is None:
            skipped += 1
            continue
        if new_url is not None:
            planned_url.append((int(row_id), url, new_url))
        if new_poster is not None:
            planned_poster.append((int(row_id), poster_url, new_poster))
    hosts: Counter = Counter()
    for (url,) in conn.execute(SITE_HOST_SQL):
        hosts[host_of(url)] += 1
    report: dict = {
        "total": total,
        "planned_url": planned_url,
        "planned_poster": planned_poster,
        "skipped": skipped,
        "hdtvb_hosts": hosts,
    }
    # Report-only tables: post_sources cannot be blind-rewritten (its
    # PRIMARY KEY (source_site, url) collides — 3,850 slugs sit on both
    # old hosts, measured 30 Nov); download_sources / cat_links hold
    # no old-host rows at all (measured 0 on 30 Nov).
    if _table_exists(conn, "post_sources"):
        report["post_sources_old_hosts"] = _old_host_rows(
            conn, "post_sources", "url")
        report["post_sources_colliding_slugs"] = conn.execute(
            "SELECT COUNT(*) FROM (SELECT REPLACE(REPLACE(REPLACE(REPLACE(url, "
            "'https://hdtvb.net/', ''), 'https://hdutv.com/', ''), "
            "'https://hdboss.in/', ''), 'https://hdhubs.in/', '') AS slug "
            "FROM post_sources WHERE source_site = 'hdtvb' "
            "AND (url LIKE '%hdtvb.net%' OR url LIKE '%hdutv.com%' "
            "OR url LIKE '%hdboss.in%' OR url LIKE '%hdhubs.in%') "
            "GROUP BY slug HAVING COUNT(*) > 1)").fetchone()[0]
    if _table_exists(conn, "download_sources"):
        report["download_sources_old_hosts"] = _old_host_rows(
            conn, "download_sources", "source_url")
    if _table_exists(conn, "cat_links"):
        report["cat_links_old_hosts"] = _old_host_rows(
            conn, "cat_links", "url")
    return report


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()[0] > 0


def _check_guard(planned: int, *, expected: int, tolerance: float,
                 column: str) -> None:
    if planned == 0:
        raise SystemExit(
            f"refusing: 0 old-host {column} rows found — wrong database, "
            "or the remap already ran (second run plans zero rows by design)")
    low = expected * (1 - tolerance)
    high = expected * (1 + tolerance)
    if not low <= planned <= high:
        raise SystemExit(
            f"refusing: {planned} old-host {column} rows, outside "
            f"expected {expected} +/- {tolerance:.0%} ({low:.0f}-{high:.0f}) — "
            f"re-measure the table and pass --expected explicitly")


def _check_no_url_collision(conn: sqlite3.Connection,
                            planned_url: list[tuple[int, str, str]]) -> None:
    """Refuse when two planned rows (or an existing row) would share a new URL.

    posts.url is UNIQUE: the live table has 3,732 distinct slugs and no
    cross-host twin (measured 30 Nov), so a collision means the table
    drifted since the verdict — the gate re-measures instead of guessing.
    """
    new_urls = [new for _row_id, _old, new in planned_url]
    if len(set(new_urls)) != len(new_urls):
        raise SystemExit(
            "refusing: planned new post URLs are not distinct — the table "
            "holds cross-host slug twins the verdict did not measure")
    if not new_urls:
        return
    placeholders = ",".join("?" for _ in new_urls)
    clash = conn.execute(
        f"SELECT COUNT(*) FROM posts WHERE url IN ({placeholders})",
        new_urls,
    ).fetchone()[0]
    if clash:
        raise SystemExit(
            f"refusing: {clash} planned new post URL(s) already exist — "
            "the table drifted since the verdict; re-measure first")


def apply_plan(conn: sqlite3.Connection,
               planned_url: list[tuple[int, str, str]],
               planned_poster: list[tuple[int, str, str]],
               *, batch: int = BATCH, progress: bool = True) -> dict:
    """Write the planned rows in batches; returns rows actually updated.

    The ``AND <col> = ?`` guard makes each batch conditional: a row a
    concurrent writer already fixed is skipped, never double-set.
    """
    changed_url = 0
    for start in range(0, len(planned_url), batch):
        chunk = planned_url[start:start + batch]
        cur = conn.executemany(
            UPDATE_URL_SQL, [(new, row_id, old) for row_id, old, new in chunk])
        conn.commit()
        changed_url += cur.rowcount
        if progress:
            print(f"  ... url {min(start + batch, len(planned_url))}/"
                  f"{len(planned_url)} planned, {changed_url} updated",
                  flush=True)
    changed_poster = 0
    for start in range(0, len(planned_poster), batch):
        chunk = planned_poster[start:start + batch]
        cur = conn.executemany(
            UPDATE_POSTER_SQL, [(new, row_id, old) for row_id, old, new in chunk])
        conn.commit()
        changed_poster += cur.rowcount
        if progress:
            print(f"  ... poster_url {min(start + batch, len(planned_poster))}/"
                  f"{len(planned_poster)} planned, {changed_poster} updated",
                  flush=True)
    return {"url": changed_url, "poster": changed_poster}


def run(db_path: Path, *, apply: bool, batch: int = BATCH,
        expected: int = EXPECTED_URL_ROWS,
        expected_poster: int = EXPECTED_POSTER_ROWS,
        tolerance: float = DEFAULT_TOLERANCE,
        progress: bool = True) -> dict:
    """Dry-run or apply the remap on ``db_path``; returns the report."""
    started = time.time()
    conn = _connect(db_path)
    try:
        if not _has_columns(conn):
            raise SystemExit(
                f"{db_path}: posts lacks url/poster_url/source_site")
        before_total = conn.execute(
            "SELECT COUNT(*) FROM posts").fetchone()[0]
        plan = scan(conn)
        _check_guard(len(plan["planned_url"]),
                     expected=expected, tolerance=tolerance, column="url")
        _check_guard(len(plan["planned_poster"]),
                     expected=expected_poster, tolerance=tolerance,
                     column="poster_url")
        _check_no_url_collision(conn, plan["planned_url"])
        samples = []
        for row_id, old, new in plan["planned_url"][:5]:
            samples.append({"id": row_id, "before": old, "after": new})
        proof = [s for s in samples
                 if PROOF_SLUG in s["before"]] or [
            {"id": r, "before": o, "after": n}
            for r, o, n in plan["planned_url"] if PROOF_SLUG in o][:1]
        report = {
            "db": str(db_path),
            "total_rows": plan["total"],
            "planned_url": len(plan["planned_url"]),
            "planned_poster": len(plan["planned_poster"]),
            "skipped_candidates": plan["skipped"],
            "hdtvb_hosts": dict(plan["hdtvb_hosts"].most_common(12)),
            "samples": samples,
            "proof_slug_row": proof[0] if proof else None,
            "post_sources_old_hosts": plan.get("post_sources_old_hosts"),
            "post_sources_colliding_slugs": plan.get(
                "post_sources_colliding_slugs"),
            "download_sources_old_hosts": plan.get(
                "download_sources_old_hosts"),
            "cat_links_old_hosts": plan.get("cat_links_old_hosts"),
        }
        if not apply:
            report["applied"] = {"url": 0, "poster": 0}
            report["verified_remaining"] = len(plan["planned_url"])
            return report
        changed = apply_plan(conn, plan["planned_url"], plan["planned_poster"],
                             batch=batch, progress=progress)
        after_total = conn.execute(
            "SELECT COUNT(*) FROM posts").fetchone()[0]
        if after_total != before_total:
            raise SystemExit(
                f"row count changed during apply: {before_total} -> {after_total}")
        remaining = scan(conn)
        if remaining["planned_url"] or remaining["planned_poster"]:
            raise SystemExit(
                f"verification failed: {len(remaining['planned_url'])} url "
                f"+ {len(remaining['planned_poster'])} poster_url rows still "
                "on an old host")
        report["applied"] = changed
        report["verified_remaining"] = 0
        report["after_hosts"] = dict(
            remaining["hdtvb_hosts"].most_common(12))
        report["seconds"] = round(time.time() - started, 1)
        return report
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path, help="SQLite database path")
    parser.add_argument("--apply", action="store_true",
                        help="write the remap (default is a dry run)")
    parser.add_argument("--batch", type=int, default=BATCH,
                        help="rows per commit (default 5000)")
    parser.add_argument("--expected", type=int, default=EXPECTED_URL_ROWS,
                        help="expected old-host posts.url rows (default 3732)")
    parser.add_argument("--expected-poster", type=int,
                        default=EXPECTED_POSTER_ROWS,
                        help="expected old-host posts.poster_url rows (default 343)")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                        help="count-guard tolerance as a fraction (default 0.10)")
    parser.add_argument("--i-understand-live", action="store_true",
                        help="allow the live catalog filename (gate use only)")
    args = parser.parse_args(argv)
    if args.db.resolve().name == LIVE_DB_NAME and not args.i_understand_live:
        print(f"REFUSED: {args.db} is the live catalog filename. Live execution "
              f"needs owner/gate approval — re-run with --i-understand-live "
              f"from the gate procedure (backup first, sweep stopped).",
              file=sys.stderr)
        return 2
    report = run(args.db, apply=args.apply, batch=args.batch,
                 expected=args.expected, tolerance=args.tolerance,
                 expected_poster=args.expected_poster)
    print(f"db: {report['db']}")
    print(f"posts rows: {report['total_rows']}  "
          f"planned url: {report['planned_url']}  "
          f"planned poster_url: {report['planned_poster']}  "
          f"skipped candidates: {report['skipped_candidates']}")
    print("hdtvb post-url host distribution (top 12):")
    for host, count in report["hdtvb_hosts"].items():
        print(f"  {host}: {count}")
    for sample in report["samples"]:
        print(f"  sample id {sample['id']}: {sample['before']} -> {sample['after']}")
    if report["proof_slug_row"]:
        row = report["proof_slug_row"]
        print(f"  proof slug id {row['id']}: "
              f"{row['before']} -> {row['after']}")
    if report.get("post_sources_old_hosts") is not None:
        print("post_sources old-host rows (REPORT ONLY — not rewritten, "
              "PRIMARY KEY would collide):")
        for host, count in report["post_sources_old_hosts"].items():
            print(f"  {host}: {count}")
        print(f"  colliding slugs (on >1 old host): "
              f"{report['post_sources_colliding_slugs']}")
    if report.get("download_sources_old_hosts") is not None:
        print("download_sources old-host rows (report only): "
              f"{report['download_sources_old_hosts']}")
    if report.get("cat_links_old_hosts") is not None:
        print("cat_links old-host rows (report only): "
              f"{report['cat_links_old_hosts']}")
    if args.apply:
        print(f"applied: url {report['applied']['url']}, "
              f"poster_url {report['applied']['poster']}  "
              f"verified remaining: {report['verified_remaining']}  "
              f"({report['seconds']}s)")
    else:
        print("dry run — nothing written (re-run with --apply to write)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
