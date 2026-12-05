#!/usr/bin/env python3
"""adult_denylist.py — G1.1 interim adult denylist maintenance.

The exposed set: public works (`cat_works.is_18_plus = 0`) that contain >= 1
flagged folded post. The v2/v1 work-level public-visibility predicate
(`redact.adult_work_clause`) excludes these work_ids, so the works are hidden
from search, browse, detail, play and download while staying in the catalog,
flagged, for the Phase 1 fold to reconcile.

Derivation (design doc §1 — the WHERE clause of the plan's PROJECTION_FLAG_SQL,
as a SELECT):

    SELECT w.id FROM cat_works w
     WHERE w.is_18_plus = 0
       AND EXISTS (
        SELECT 1 FROM cat_work_sites s
        JOIN posts p ON p.id = s.post_id
        WHERE s.work_id = w.id AND COALESCE(p.is_18_plus, 0) = 1);

INTERIM per Claude flag 5b (plan v2.2 closure): the final design is a
precomputed column on `cat_works` (e.g. `has_flagged_source`) maintained by
the merge/projector path when classifications change, replacing the
denylist-table read. That path does not exist yet (no scheduler daemon, no
change journal, no merge-time classification hook — gates G3/G5). Until it
does, this script — re-derive + upsert, runnable by the operator/watchdog —
is the maintenance mechanism. A small static-table lookup is NOT a
request-time ledger read, which §3.1 forbids.

Usage (report-only by default — read-only connection, writes nothing):

    python3 -S Fast_Fetch/adult_denylist.py <db.path>               # report
    python3 -S Fast_Fetch/adult_denylist.py <db.path> --apply       # upsert new rows
    python3 -S Fast_Fetch/adult_denylist.py <db.path> --apply --prune
        # also DELETE denylisted rows no longer exposed (explicit flag only,
        # and the report names every pruned row)
    python3 -S Fast_Fetch/adult_denylist.py <db.path> --assert      # exit 1 unless
        # the adult assertion (§4) is 0 — the serving predicate hides every
        # exposed work. Requires the denylist table to exist.

The assertion (§4, design doc): "no public work has any flagged ledger
release or source" — over the SERVING predicate, i.e. with the denylist leg
applied. The domain leg is VACUOUS today: `domains_config` has no adult_only
flag and the `domain_registry` `is_adult_only` construct is Phase 2 (§2.1);
this script does not pretend to enforce it.

Stdlib only. Never run --apply while a projection is writing the same
database.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import catalog_v2

CREATE_TABLE_SQL = catalog_v2.ADULT_DENYLIST_DDL

#: Source tag stamped on every row this script inserts. The G1.1 seed used
#: `g11-derivation-20261205` with the derivation time; later refreshes stamp
#: their own run.
DEFAULT_SOURCE = "g11-derivation-20261205"
DEFAULT_DECIDED_AT = "2026-12-05T23:30:00+05:00"

#: The exposed-works derivation (design doc §1).
EXPOSED_WORKS_SQL = """
    SELECT w.id FROM cat_works w
     WHERE w.is_18_plus = 0
       AND EXISTS (
        SELECT 1 FROM cat_work_sites s
        JOIN posts p ON p.id = s.post_id
        WHERE s.work_id = w.id AND COALESCE(p.is_18_plus, 0) = 1)
     ORDER BY w.id
"""

#: The adult assertion, WITHOUT the denylist leg: the count the hide must
#: drive to zero (35 at the G1.1 derivation).
ASSERTION_WITHOUT_LEG_SQL = """
    SELECT COUNT(*) FROM cat_works w
     WHERE w.is_18_plus = 0
       AND EXISTS (
        SELECT 1 FROM cat_work_sites s
        JOIN posts p ON p.id = s.post_id
        WHERE s.work_id = w.id AND COALESCE(p.is_18_plus, 0) = 1)
"""

#: The adult assertion, WITH the denylist leg — over the SERVING predicate.
#: Expect 0 after the hide.
ASSERTION_SQL = """
    SELECT COUNT(*) FROM cat_works w
     WHERE w.is_18_plus = 0
       AND w.id NOT IN (SELECT work_id FROM adult_denylist)
       AND EXISTS (
        SELECT 1 FROM cat_work_sites s
        JOIN posts p ON p.id = s.post_id
        WHERE s.work_id = w.id AND COALESCE(p.is_18_plus, 0) = 1)
"""



def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone() is not None


def derive_exposed(conn) -> list[int]:
    """The exposed work_ids, re-derived read-only from the live projection."""
    return [int(row[0]) for row in conn.execute(EXPOSED_WORKS_SQL)]


def current_denylist(conn) -> list[int]:
    """The work_ids currently denylisted (empty when the table is absent)."""
    if not _has_table(conn, "adult_denylist"):
        return []
    return [int(row[0]) for row in conn.execute(
        "SELECT work_id FROM adult_denylist ORDER BY work_id")]


def assertion_counts(conn) -> tuple[int, int | None]:
    """(exposed without the denylist leg, exposed with it).

    The second number is None when the denylist table does not exist — a
    missing table is a loud failure, not a silent zero: without the table the
    serving predicate itself errors, so the assertion cannot pass.
    """
    without = int(conn.execute(ASSERTION_WITHOUT_LEG_SQL).fetchone()[0] or 0)
    if not _has_table(conn, "adult_denylist"):
        return (without, None)
    with_leg = int(conn.execute(ASSERTION_SQL).fetchone()[0] or 0)
    return (without, with_leg)


def refresh(conn, *, source: str, decided_at: str, prune: bool = False) -> dict:
    """Upsert the derived exposed set into `adult_denylist`.

    Inserts new rows only; never deletes without `prune=True`, and then only
    rows no longer exposed — each pruned row is named in the returned report.
    Returns {"derived": n, "inserted": n, "already": n, "pruned": [ids]}.
    """
    conn.execute(CREATE_TABLE_SQL)
    derived = derive_exposed(conn)
    existing = set(current_denylist(conn))
    inserted = 0
    for work_id in derived:
        if work_id in existing:
            continue
        conn.execute(
            "INSERT INTO adult_denylist (work_id, source, decided_at)"
            " VALUES (?, ?, ?)", (work_id, source, decided_at))
        inserted += 1
    pruned: list[int] = []
    if prune:
        for work_id in sorted(existing - set(derived)):
            conn.execute("DELETE FROM adult_denylist WHERE work_id = ?",
                         (work_id,))
            pruned.append(work_id)
    return {"derived": len(derived), "inserted": inserted,
            "already": len(derived) - inserted, "pruned": pruned}


def run_report(db_path: Path, *, apply: bool, prune: bool, check: bool,
               source: str, decided_at: str) -> int:
    started = time.time()
    if apply:
        conn = sqlite3.connect(str(db_path))
    else:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if not (_has_table(conn, "cat_works")
                and _has_table(conn, "cat_work_sites")):
            print("[!] no projection in this database — run catalog_v2.project() first",
                  file=sys.stderr)
            return 2
        if apply:
            result = refresh(conn, source=source, decided_at=decided_at,
                             prune=prune)
            conn.commit()
            print(f"[✓] denylist: derived {result['derived']:,} exposed works;"
                  f" inserted {result['inserted']:,};"
                  f" already listed {result['already']:,}")
            if prune:
                if result["pruned"]:
                    print(f"[!] pruned {len(result['pruned']):,} rows no longer"
                          f" exposed: {result['pruned']}")
                else:
                    print("[i] prune: nothing to remove")
        else:
            derived = derive_exposed(conn)
            listed = current_denylist(conn)
            missing = sorted(set(derived) - set(listed))
            stale = sorted(set(listed) - set(derived))
            print(f"[i] {db_path}: {len(derived):,} exposed works derived;"
                  f" {len(listed):,} denylisted")
            if missing:
                print(f"[!] {len(missing):,} exposed works NOT denylisted"
                      f" (pass --apply to insert): {missing[:20]}"
                      + (" …" if len(missing) > 20 else ""))
            if stale:
                print(f"[i] {len(stale):,} denylisted rows no longer exposed"
                      f" (pass --apply --prune to remove): {stale[:20]}"
                      + (" …" if len(stale) > 20 else ""))
            if not missing and not stale:
                print("[✓] denylist matches the derived exposed set")
        without, with_leg = assertion_counts(conn)
        if with_leg is None:
            print("[!] adult assertion: denylist table absent — the serving"
                  " predicate cannot run; pass --apply to create it")
        else:
            print(f"[i] adult assertion: exposed without denylist leg {without:,};"
                  f" with serving predicate {with_leg:,}"
                  f" (expect 0)")
        if check:
            if with_leg is None or with_leg != 0:
                print("[!] --assert FAILED: the serving predicate still"
                      f" exposes {with_leg} work(s)", file=sys.stderr)
                return 1
            print("[✓] --assert passed: the serving predicate exposes 0 works")
        return 0
    finally:
        print(f"[i] {time.time() - started:.1f}s", flush=True)
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="G1.1 adult denylist: report (default) or --apply the"
                    " derived exposed set; --assert fails unless the serving"
                    " predicate hides every exposed work.")
    parser.add_argument("db", type=Path, help="catalog database path")
    parser.add_argument("--apply", action="store_true",
                        help="upsert the derived exposed set (creates the table)")
    parser.add_argument("--prune", action="store_true",
                        help="with --apply, also DELETE denylisted rows no longer"
                             " exposed (explicit flag only; every pruned row is reported)")
    parser.add_argument("--assert", dest="check", action="store_true",
                        help="exit 1 unless the adult assertion is 0")
    parser.add_argument("--source", default=DEFAULT_SOURCE,
                        help="source tag stamped on inserted rows")
    parser.add_argument("--decided-at", default=None,
                        help="decided_at stamped on inserted rows"
                             " (default: now, UTC)")
    args = parser.parse_args(argv)
    if args.prune and not args.apply:
        parser.error("--prune only takes effect with --apply")
    decided_at = args.decided_at or datetime.now(timezone.utc).isoformat()
    return run_report(args.db, apply=args.apply, prune=args.prune,
                      check=args.check, source=args.source,
                      decided_at=decided_at)


if __name__ == "__main__":
    raise SystemExit(main())
