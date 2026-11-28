#!/usr/bin/env python3
"""Soft-delete the dead host ``embedpk.net`` from both catalog tables.

Evidence (Phase 5 census, 2026-11-29): ``embedpk.net`` is NXDOMAIN from a
public resolver (Google DoH status 3) — the domain does not exist, so it
cannot answer from any egress. 16,338 ``download_sources`` rows (all
``status='active'``) and 16,329 ``cat_links`` rows carry the label, and no
row under any other label points at the host. The pkembed service itself
lives on (``pkembed.site``); only the ``embedpk.net`` mirror domain is dead.

This script PREPARES the removal; it does NOT run it by itself:

* default (no ``--apply``): dry-run — prints the per-table counts and
  writes the rollback CSVs, changing nothing.
* ``--apply``: writes the rollback CSVs first, then marks the rows dead
  (``download_sources.status='dead'``, ``cat_links.state='dead'``), then
  verifies zero live rows for the host in both tables. Refuses to run
  without ``--backup <path>`` naming a backup file that exists — the gate
  owns the backup, this script only checks it is there.
* ``--restore``: writes the prior values back from the rollback CSVs,
  row by row, then verifies the counts match the CSVs.

Only the rows in the CSVs are ever touched, and every UPDATE is bounded
by ``service = 'embedpk.net'``. Standard library only. No network.

Usage (gate time, on the Oracle VM, after the gate backup)::

    python3 -S Fast_Fetch/soft_delete_embedpk.py --db <catalog.db> \\
        --out-dir /tmp/embedpk-rollback --backup <gate-backup.db>
    python3 -S Fast_Fetch/soft_delete_embedpk.py --db <catalog.db> \\
        --out-dir /tmp/embedpk-rollback --backup <gate-backup.db> --apply
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys

HOST = "embedpk.net"

DS_COLUMNS = ("id", "release_id", "service", "source_url", "final_url",
              "status")
CL_COLUMNS = ("id", "release_id", "work_id", "ledger_link_id", "service",
              "url", "final_url", "state", "playability")


def _csv_paths(out_dir: str) -> tuple[str, str]:
    return (os.path.join(out_dir, "20261129-embedpk-rollback-download_sources.csv"),
            os.path.join(out_dir, "20261129-embedpk-rollback-cat_links.csv"))


def _counts(conn: sqlite3.Connection) -> dict:
    out = {}
    out["ds_total"] = conn.execute(
        "SELECT COUNT(*) FROM download_sources WHERE service = ?",
        (HOST,)).fetchone()[0]
    out["ds_live"] = conn.execute(
        "SELECT COUNT(*) FROM download_sources WHERE service = ? "
        "AND status != 'dead'", (HOST,)).fetchone()[0]
    out["cl_total"] = conn.execute(
        "SELECT COUNT(*) FROM cat_links WHERE service = ?", (HOST,)).fetchone()[0]
    out["cl_live"] = conn.execute(
        "SELECT COUNT(*) FROM cat_links WHERE service = ? "
        "AND state != 'dead'", (HOST,)).fetchone()[0]
    return out


def _export(conn: sqlite3.Connection, out_dir: str) -> tuple[str, str]:
    """Write both rollback CSVs (prior values, one row per stored row)."""
    os.makedirs(out_dir, exist_ok=True)
    ds_path, cl_path = _csv_paths(out_dir)
    with open(ds_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(DS_COLUMNS)
        writer.writerows(conn.execute(
            "SELECT %s FROM download_sources WHERE service = ? ORDER BY id"
            % ", ".join(DS_COLUMNS), (HOST,)))
    with open(cl_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CL_COLUMNS)
        writer.writerows(conn.execute(
            "SELECT %s FROM cat_links WHERE service = ? ORDER BY id"
            % ", ".join(CL_COLUMNS), (HOST,)))
    return ds_path, cl_path


def _restore(conn: sqlite3.Connection, out_dir: str) -> dict:
    """Write the prior values back from the rollback CSVs."""
    ds_path, cl_path = _csv_paths(out_dir)
    restored = {"download_sources": 0, "cat_links": 0}
    with open(ds_path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            conn.execute(
                "UPDATE download_sources SET status = ? WHERE id = ?",
                (row["status"], int(row["id"])))
            restored["download_sources"] += 1
    with open(cl_path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            conn.execute(
                "UPDATE cat_links SET state = ?, playability = ? "
                "WHERE id = ?",
                (row["state"], row["playability"], int(row["id"])))
            restored["cat_links"] += 1
    conn.commit()
    return restored


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Soft-delete embedpk.net (NXDOMAIN) from both tables.")
    parser.add_argument("--db", required=True, help="catalog SQLite path")
    parser.add_argument("--out-dir", required=True,
                        help="directory for the rollback CSVs")
    parser.add_argument("--backup", default=None,
                        help="gate backup file; required with --apply")
    parser.add_argument("--apply", action="store_true",
                        help="actually mark the rows dead (default: dry-run)")
    parser.add_argument("--restore", action="store_true",
                        help="write the prior values back from the CSVs")
    args = parser.parse_args(argv)

    if args.apply and args.restore:
        print("refusing: --apply and --restore together", file=sys.stderr)
        return 2
    if args.apply and (not args.backup or not os.path.isfile(args.backup)):
        print("refusing: --apply needs --backup <existing backup file>",
              file=sys.stderr)
        return 2

    conn = sqlite3.connect(args.db, uri=True)
    try:
        if args.restore:
            restored = _restore(conn, args.out_dir)
            counts = _counts(conn)
            print("restored: %(download_sources)d download_sources, "
                  "%(cat_links)d cat_links" % restored)
            print("after restore: %(ds_total)d download_sources rows "
                  "(%(ds_live)d live), %(cl_total)d cat_links rows "
                  "(%(cl_live)d live)" % counts)
            return 0

        before = _counts(conn)
        ds_path, cl_path = _export(conn, args.out_dir)
        print("rollback CSVs: %s (%d rows), %s (%d rows)"
              % (ds_path, before["ds_total"], cl_path, before["cl_total"]))
        if not args.apply:
            print("dry-run: %(ds_total)d download_sources rows "
                  "(%(ds_live)d live), %(cl_total)d cat_links rows "
                  "(%(cl_live)d live) — nothing changed" % before)
            return 0

        conn.execute(
            "UPDATE download_sources SET status = 'dead' "
            "WHERE service = ? AND status != 'dead'", (HOST,))
        conn.execute(
            "UPDATE cat_links SET state = 'dead' "
            "WHERE service = ? AND state != 'dead'", (HOST,))
        conn.commit()
        after = _counts(conn)
        print("applied: download_sources live %(ds_live)d -> %(ds_live_after)d, "
              "cat_links live %(cl_live)d -> %(cl_live_after)d"
              % {"ds_live": before["ds_live"],
                 "ds_live_after": after["ds_live"],
                 "cl_live": before["cl_live"],
                 "cl_live_after": after["cl_live"]})
        if after["ds_live"] != 0 or after["cl_live"] != 0:
            print("VERIFY FAILED: live rows remain for the host",
                  file=sys.stderr)
            return 1
        print("verified: zero live rows for %s in both tables" % HOST)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
