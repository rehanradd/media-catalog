#!/usr/bin/env python3
"""adult_residual_report.py — G1.2 per-row coverage of the cross-key residual.

The residual: public posts (`posts.is_18_plus = 0`) folded into a
non-public work, still served on `/api/v1/posts` under `adult_clause`
alone because the denylist is work-level. G1.2's pass is per-row, not
assumed from the 407 work IDs: every residual row must be shown covered
by exactly one of — the denylist, a flagged ledger release/source, or
the adult-only domain predicate — and the serving predicate must
actually hide it.

Derivation (read-only, one grouped pass over the projection):

    residual post = unflagged post folded (cat_work_sites) into a work
    that is flagged (cat_works.is_18_plus = 1) or denylisted.

Covering mechanisms, per row:
  * "denylist" — the post's work is in `adult_denylist` (G1.1).
  * "flagged-source" — the post's work is flagged, and the flag has a
    flagged folded post behind it (a flagged ledger release/source).
    A flagged work with NO flagged folded post behind it is reported
    separately ("work-flag-only") — the flag's provenance is then
    unexplained, and the row is covered by the work flag but NOT by a
    flagged source. That is a gap to name, not a mechanism to claim.
  * "domain" — the adult-only domain predicate. VACUOUS today: no
    `is_adult_only` flag exists anywhere yet (Phase 2 §2.1), so it
    covers 0 rows. This script verifies that (no such column/table)
    rather than assuming it.

Verification (the "covered" claim is real, not assumed): the script
runs the serving predicate (`redact.adult_post_clause`) over the
residual set and reports how many residual posts it still serves —
expect 0. A row the predicate serves is UNCOVERED, whatever its
mechanism label says.

Usage (report-only by default — read-only connection, writes nothing
except the report file when --out is given):

    python3 -S Fast_Fetch/adult_residual_report.py <db.path> [--out report.json]
    python3 -S Fast_Fetch/adult_residual_report.py <db.path> --assert
        # exit 1 unless every residual row is covered AND hidden

Stdlib only. Never run against a database a projection is writing.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import redact

#: The residual derivation, per post, with its covering mechanism.
#: A post folded into both a flagged and a denylisted work appears once
#: per mechanism; the report dedupes to one row per post.
RESIDUAL_SQL = """
    SELECT p.id, p.clean_title, p.year, w.id, w.title,
           CASE WHEN w.id IN (SELECT work_id FROM adult_denylist)
                THEN 'denylist' ELSE 'flagged-source' END
      FROM posts p
      JOIN cat_work_sites s ON s.post_id = p.id
      JOIN cat_works w ON w.id = s.work_id
     WHERE COALESCE(p.is_18_plus, 0) = 0
       AND (COALESCE(w.is_18_plus, 0) = 1
            OR w.id IN (SELECT work_id FROM adult_denylist))
     ORDER BY p.id, w.id
"""

#: Flagged works whose flag has NO flagged folded post behind it — the
#: provenance gap. A residual post under one of these works is covered
#: by the work flag but not by a flagged ledger release/source.
WORK_FLAG_ONLY_SQL = """
    SELECT w.id, w.title FROM cat_works w
     WHERE COALESCE(w.is_18_plus, 0) = 1 AND NOT EXISTS (
        SELECT 1 FROM cat_work_sites s JOIN posts p ON p.id = s.post_id
         WHERE s.work_id = w.id AND COALESCE(p.is_18_plus, 0) = 1)
"""

#: Residual posts the SERVING predicate still serves — expect 0. The
#: residual is re-derived inside the check (no id list), so it cannot
#: drift from the derivation above.
STILL_SERVED_SQL = f"""
    SELECT COUNT(*) FROM posts p
     WHERE {redact.adult_post_clause('p')}
       AND COALESCE(p.is_18_plus, 0) = 0
       AND EXISTS (
        SELECT 1 FROM cat_work_sites s JOIN cat_works w ON w.id = s.work_id
         WHERE s.post_id = p.id
           AND (COALESCE(w.is_18_plus, 0) = 1
                OR w.id IN (SELECT work_id FROM adult_denylist)))
"""


def _denylist_ids(conn) -> set:
    """The work_ids currently denylisted (empty when the table is absent)."""
    if not _has_table(conn, "adult_denylist"):
        return set()
    return {int(r[0]) for r in conn.execute(
        "SELECT work_id FROM adult_denylist")}


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view')"
        " AND name = ?", (name,)).fetchone() is not None


def _domain_leg_vacuous(conn) -> bool:
    """True when no adult-only domain flag exists anywhere to enforce.

    The registry is a JSON file, not a table, and no table carries an
    `is_adult_only` column — checked, not assumed.
    """
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master"
        " WHERE sql LIKE '%is_adult_only%'").fetchall()
    return len(rows) == 0


def derive_residual(conn) -> dict:
    """The residual set, one row per post: {post_id: {...}}.

    `mechanisms` is the sorted list of covering mechanisms for the post
    (usually one; two when the post is folded into both a flagged and a
    denylisted work). `work_ids` is every non-public work it is folded
    into.
    """
    rows: dict = {}
    for pid, title, year, wid, wtitle, mech in conn.execute(RESIDUAL_SQL):
        row = rows.setdefault(int(pid), {
            "post_id": int(pid),
            "title": title,
            "year": year,
            "work_ids": [],
            "work_titles": {},
            "mechanisms": set(),
        })
        row["work_ids"].append(int(wid))
        row["work_titles"][str(wid)] = wtitle
        row["mechanisms"].add(mech)
    for row in rows.values():
        row["mechanisms"] = sorted(row["mechanisms"])
    return rows


def build_report(conn) -> dict:
    """The full G1.2 coverage report (read-only)."""
    if not (_has_table(conn, "cat_works")
            and _has_table(conn, "cat_work_sites")):
        raise ValueError("no projection in this database — run catalog_v2.project() first")
    started = time.time()
    residual = derive_residual(conn)
    flag_only = {int(r[0]): r[1]
                 for r in conn.execute(WORK_FLAG_ONLY_SQL)}
    # A "flagged-source" label is only valid when at least one of the
    # post's FLAGGED works has a flagged folded post behind it. A post
    # whose only flagged works are work-flag-only keeps the denylist leg
    # if it has one, and is otherwise re-labelled work-flag-only — the
    # work flag covers it, but no flagged source does.
    denylisted = _denylist_ids(conn)
    for row in residual.values():
        if "flagged-source" not in row["mechanisms"]:
            continue
        flagged_works = [wid for wid in row["work_ids"]
                         if wid not in denylisted]
        if not any(wid not in flag_only for wid in flagged_works):
            row["mechanisms"].remove("flagged-source")
            row["mechanisms"].append("work-flag-only")
            row["mechanisms"].sort()
    still_served = int(conn.execute(STILL_SERVED_SQL).fetchone()[0] or 0)
    denylisted = int(conn.execute(
        "SELECT COUNT(*) FROM adult_denylist").fetchone()[0] or 0) \
        if _has_table(conn, "adult_denylist") else 0
    by_mechanism: dict = {}
    for row in residual.values():
        key = "+".join(row["mechanisms"])
        by_mechanism[key] = by_mechanism.get(key, 0) + 1
    uncovered = [row for row in residual.values()
                 if "work-flag-only" in row["mechanisms"]]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "gate": "G1.2",
        "residual_posts": len(residual),
        "by_mechanism": by_mechanism,
        "denylist_works": denylisted,
        "work_flag_only_works": len(flag_only),
        "work_flag_only_work_ids": sorted(flag_only)[:50],
        "domain_leg_vacuous": _domain_leg_vacuous(conn),
        "domain_covered_rows": 0,
        "still_served_by_v1_predicate": still_served,
        "uncovered_rows": len(uncovered),
        "uncovered_post_ids": sorted(r["post_id"] for r in uncovered)[:50],
        "rows": [residual[pid] for pid in sorted(residual)],
        "elapsed_s": round(time.time() - started, 1),
    }


def run_report(db_path: Path, *, out: Path | None, check: bool) -> int:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        report = build_report(conn)
    except ValueError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    print(f"[i] {db_path}: residual posts {report['residual_posts']:,}")
    for mech, count in sorted(report["by_mechanism"].items()):
        print(f"[i]   covered by {mech}: {count:,}")
    print(f"[i] denylist works: {report['denylist_works']:,};"
          f" work-flag-only works (no flagged source):"
          f" {report['work_flag_only_works']:,}")
    print(f"[i] domain leg vacuous: {report['domain_leg_vacuous']}"
          f" (covers 0 rows)")
    print(f"[i] residual posts still served by the v1 predicate:"
          f" {report['still_served_by_v1_predicate']:,} (expect 0)")
    if report["uncovered_rows"]:
        print(f"[!] {report['uncovered_rows']:,} residual rows have NO"
              f" flagged-source cover (work-flag-only):"
              f" {report['uncovered_post_ids']}")
    else:
        print("[✓] every residual row is covered by a flagged source or"
              " the denylist")
    if out is not None:
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False)
                       + "\n", encoding="utf-8")
        print(f"[i] report written: {out} ({out.stat().st_size:,} bytes)")
    if check:
        if report["still_served_by_v1_predicate"] != 0:
            print("[!] --assert FAILED: the v1 predicate still serves"
                  f" {report['still_served_by_v1_predicate']:,} residual"
                  " post(s)", file=sys.stderr)
            return 1
        if report["uncovered_rows"] != 0:
            print("[!] --assert FAILED:"
                  f" {report['uncovered_rows']:,} residual row(s) have no"
                  " flagged-source or denylist cover", file=sys.stderr)
            return 1
        print("[✓] --assert passed: every residual row is covered and hidden")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="G1.2 residual coverage: per-row covering mechanism"
                    " + serving-predicate check; --assert fails unless"
                    " every residual row is covered and hidden.")
    parser.add_argument("db", type=Path, help="catalog database path")
    parser.add_argument("--out", type=Path, default=None,
                        help="write the per-row JSON report here")
    parser.add_argument("--assert", dest="check", action="store_true",
                        help="exit 1 unless every residual row is covered"
                             " and hidden by the v1 predicate")
    args = parser.parse_args(argv)
    return run_report(args.db, out=args.out, check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
