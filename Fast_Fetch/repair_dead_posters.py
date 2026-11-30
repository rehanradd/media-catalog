#!/usr/bin/env python3
"""Repair works whose poster_url sits on a dead poster host (sweep 2026-11-30).

Evidence, measured 2026-11-30 against the live catalog from two egresses
(Oracle VM + hatch):

* ``www.jiopic.com/images/...`` — 6/6 sampled distinct URLs HTTP 404 from
  BOTH egresses. 702 works, 479 distinct URLs. The host answers, the old
  ``/images/`` paths are gone (restructure/removal, not an outage).
* ``keepimg.com/images/...`` — image URLs HTTP 403 from both egresses, with
  and without a ``Referer``; the host homepage answers 200, so the host is
  alive but the images do not serve. 304 works, 238 distinct URLs.

Beyond T5's set: T5 repairs works sharing one poster URL across >10 works
(``poster_guard.shared_poster_counts``, threshold 10). These 1,006 works are
NOT in that set — the repaired T5 extract still carries 495 jiopic + 257
keepimg works, and the live top-shared list is unchanged from the pristine
snapshot for these hosts. There is almost nothing to re-attach: 0 of the
1,006 works has a ``tmdb_id``, only 10 jiopic works have an alternate poster
on a linked post, 0 keepimg works do. So the repair re-attaches the linked
post's poster where one exists and otherwise clears the dead poster to NULL
— the same "cleared" path T5 uses for works it cannot re-resolve.

PREP ONLY. Dry-run by default: it prints the plan and, with ``--out``, writes
the diff CSV, and writes nothing to any database. ``--apply`` writes ONLY the
database file named on the command line, which must be a staging copy. The
live catalog file is refused unless ``--allow-live`` is passed; the gate owns
the live apply. Never point this at the live DB outside a gate.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlparse

# Host (bare, without a leading www.) -> (observed HTTP status, evidence).
# A host lands here only on a dead verdict from two egresses, never on one
# 404/403 and never on a rate limit (Imgur 429 from the VM alone is NOT dead:
# it answers 200 from hatch egress).
DEAD_POSTER_HOSTS = {
    "jiopic.com": ("404", "6/6 sampled /images/ URLs 404, VM + hatch, 2026-11-30"),
    "keepimg.com": ("403", "image URLs 403, VM + hatch, +/- Referer; homepage 200"),
}

LIVE_DB_NAME = "merged_catalog_20261025.db"
LIVE_DATA_DIR = "/home/ubuntu/radd-stream-data"


def poster_host(url: str | None) -> str:
    """Bare host of a poster URL (``www.`` stripped, lowercased); ``""`` if none."""
    if not url:
        return ""
    try:
        host = (urlparse(url).hostname or "").lower()
    except (ValueError, AttributeError):
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def is_dead_poster_url(url: str | None, dead_hosts=None) -> bool:
    """True when the poster's host is a measured-dead poster host."""
    hosts = DEAD_POSTER_HOSTS if dead_hosts is None else dead_hosts
    return poster_host(url) in hosts


def find_affected(conn: sqlite3.Connection, dead_hosts=None):
    """Works stuck on a dead-host poster: ``[(work_id, poster_url)]`` by id."""
    hosts = DEAD_POSTER_HOSTS if dead_hosts is None else dead_hosts
    rows = conn.execute(
        "SELECT id, poster_url FROM cat_works"
        " WHERE poster_url IS NOT NULL AND poster_url <> '' ORDER BY id"
    ).fetchall()
    return [(row[0], row[1]) for row in rows if row[1] and poster_host(row[1]) in hosts]


def find_alt_poster(conn: sqlite3.Connection, work_id: int, dead_hosts=None):
    """First live (non-dead-host) poster on a post linked to this work.

    Walks ``cat_links -> releases -> posts``; a linked post whose own poster
    is on a dead host is skipped, never re-attached. Returns ``None`` when no
    linked post carries a usable poster.
    """
    hosts = DEAD_POSTER_HOSTS if dead_hosts is None else dead_hosts
    rows = conn.execute(
        "SELECT p.poster_url FROM cat_links l"
        " JOIN releases r ON r.id = l.release_id"
        " JOIN posts p ON p.id = r.post_id"
        " WHERE l.work_id = ?"
        " AND p.poster_url IS NOT NULL AND p.poster_url <> ''"
        " ORDER BY p.id",
        (work_id,),
    ).fetchall()
    for (poster,) in rows:
        if poster and poster_host(poster) not in hosts:
            return poster
    return None


def plan_repair(conn: sqlite3.Connection, dead_hosts=None):
    """One plan row per affected work: reattach where an alt exists, else clear.

    Each row is ``{"work_id", "old", "new", "action"}`` with ``action`` in
    ``{"reattach", "clear"}`` and ``new`` ``None`` for a clear.
    """
    plan = []
    for work_id, old in find_affected(conn, dead_hosts):
        alt = find_alt_poster(conn, work_id, dead_hosts)
        if alt is not None:
            plan.append({"work_id": work_id, "old": old, "new": alt, "action": "reattach"})
        else:
            plan.append({"work_id": work_id, "old": old, "new": None, "action": "clear"})
    return plan


def apply_plan(conn: sqlite3.Connection, plan):
    """Write a plan to the open database. Returns ``(reattached, cleared)``."""
    reattached = cleared = 0
    for row in plan:
        conn.execute(
            "UPDATE cat_works SET poster_url = ? WHERE id = ?",
            (row["new"], row["work_id"]),
        )
        if row["action"] == "reattach":
            reattached += 1
        else:
            cleared += 1
    conn.commit()
    return reattached, cleared


def verify_clean(conn: sqlite3.Connection, dead_hosts=None) -> int:
    """Works still on a dead-host poster after a repair (0 when fully repaired)."""
    return len(find_affected(conn, dead_hosts))


def write_diff_csv(path, plan) -> None:
    """Diff CSV: ``work_id,old_poster_url,new_poster_url`` (empty new = cleared)."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["work_id", "old_poster_url", "new_poster_url"])
        for row in plan:
            writer.writerow([row["work_id"], row["old"], row["new"] or ""])


def _looks_live(db_path: str) -> bool:
    path = str(db_path)
    return LIVE_DB_NAME in Path(path).name or path.startswith(LIVE_DATA_DIR)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Repair cat_works posters on dead hosts (dry-run by default)."
    )
    parser.add_argument("--db", required=True, help="SQLite catalog file (a staging copy).")
    parser.add_argument("--apply", action="store_true",
                        help="Write the plan to --db. Without this, dry-run only.")
    parser.add_argument("--out", help="Diff CSV path (work_id,old_poster_url,new_poster_url).")
    parser.add_argument("--allow-live", action="store_true",
                        help="Permit --db to be the live catalog file. Gate only.")
    args = parser.parse_args(argv)

    if _looks_live(args.db) and not args.allow_live:
        print("refusing live catalog path %s without --allow-live" % args.db, file=sys.stderr)
        return 2

    if args.apply:
        conn = sqlite3.connect(args.db)
    else:
        conn = sqlite3.connect("file:%s?mode=ro" % args.db, uri=True)
    try:
        plan = plan_repair(conn)
        reattached = sum(1 for row in plan if row["action"] == "reattach")
        cleared = len(plan) - reattached
        if args.out:
            write_diff_csv(args.out, plan)
        if not args.apply:
            print("dry-run: %d works affected (%d reattach, %d clear); nothing written"
                  % (len(plan), reattached, cleared))
            return 0
        done_reattached, done_cleared = apply_plan(conn, plan)
        remaining = verify_clean(conn)
        print("applied: %d reattached, %d cleared; %d still on a dead host"
              % (done_reattached, done_cleared, remaining))
        return 0 if remaining == 0 else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
