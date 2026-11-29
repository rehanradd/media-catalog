#!/usr/bin/env python3
"""Repair implausibly small ``download_sources.file_size_bytes`` values.

Data flag 4 (2026-11-29): 26 live rows — all pixeldrain, all ``active`` —
carry ``file_size_bytes = 513`` for files whose releases say 208 MB–
2.7 GB. 513 is the length of the 513-byte Range slice the resolver's
"file" probe asks for (``Range: bytes=0-512``); the probe took the
slice's ``Content-Length`` for the file's size. The write path is fixed
in ``current_hosts.classify_probe`` (Content-Range total + a 1 MiB
floor) and ``link_state.verdict_for`` (same floor), so no new bogus
value can be banked — but the rows already written stay wrong until
this repair runs, because the sweep's ``COALESCE`` keeps a stored size
when a probe returns None.

What this does, per implausible row (``file_size_bytes`` below the
threshold, default 1 MiB):

* the release's ``releases.size`` text parses to bytes (``"2.72GB"``,
  ``"450.00 MB"``, ``"1.81 GB"`` — 1024-based, same convention as the
  importers' ``parse_size_to_bytes``) → the row is set to the true size;
* it does not parse (empty / junk) → the row is set to NULL (unknown),
  never left holding a bogus count.

Dry-run is the default: it prints counts and samples and writes
nothing. ``--apply`` performs the update in one transaction and then
re-counts — the post-apply implausible count must be 0. Live
application is a gate-time operator step, never automatic: run it
against the gate backup first, verify, then against the live catalog
with the sweep stopped.

Usage (from the repo root)::

    python3 -S Fast_Fetch/repair_implausible_sizes.py --db /path/to/catalog.db
    python3 -S Fast_Fetch/repair_implausible_sizes.py --db /path/to/catalog.db --apply
    python3 -S Fast_Fetch/repair_implausible_sizes.py --db /path/to/catalog.db --apply --service pixeldrain

Stdlib only. Never raises on a weird size string: unparsable is NULL.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

#: A video file smaller than this cannot be real; kept in sync with
#: ``current_hosts.MIN_PLAUSIBLE_FILE_BYTES`` and
#: ``link_state.MIN_PLAUSIBLE_FILE_BYTES``.
DEFAULT_THRESHOLD_BYTES = 1_048_576

_SIZE_RE = re.compile(
    r"""(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|B)\b""", re.IGNORECASE)
_BARE_BYTES_RE = re.compile(r"""^\s*(\d+)\s*$""")

# 1024-based, matching the importers' parse_size_to_bytes convention.
_UNIT_MULTIPLIERS = {
    "B": 1,
    "KB": 1024,
    "MB": 1024 ** 2,
    "GB": 1024 ** 3,
    "TB": 1024 ** 4,
}


def parse_release_size(text) -> int | None:
    """Bytes for a ``releases.size`` string, or None when unparsable.

    ``"2.72GB"`` → 2920577761, ``"450.00 MB"`` → 471859200,
    ``"1.81 GB"`` → 1943472701, ``"700MB"`` → 734003200. A bare digit
    string is already bytes. Empty, junk, zero, or negative → None.
    """
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    m = _SIZE_RE.search(text)
    if m:
        try:
            value = float(m.group(1))
        except ValueError:
            return None
        if value <= 0:
            return None
        return int(value * _UNIT_MULTIPLIERS[m.group(2).upper()])
    m = _BARE_BYTES_RE.match(text)
    if m:
        value = int(m.group(1))
        return value if value > 0 else None
    return None


def scan(conn: sqlite3.Connection, threshold: int = DEFAULT_THRESHOLD_BYTES,
         service: str | None = None) -> list[dict]:
    """Implausible rows with their release's size text, ordered by id.

    Each row: ``id``, ``service``, ``file_size_bytes``, ``release_size``,
    ``parsed_bytes`` (None when the release size does not parse).
    """
    sql = """
        SELECT ds.id, ds.service, ds.file_size_bytes, r.size
          FROM download_sources ds
          LEFT JOIN releases r ON r.id = ds.release_id
         WHERE ds.file_size_bytes IS NOT NULL
           AND ds.file_size_bytes < ?
    """
    params: list = [threshold]
    if service:
        sql += " AND ds.service = ?"
        params.append(service)
    sql += " ORDER BY ds.id"
    rows = []
    for row_id, svc, stored, release_size in conn.execute(sql, params):
        rows.append({
            "id": row_id,
            "service": svc,
            "file_size_bytes": stored,
            "release_size": release_size,
            "parsed_bytes": parse_release_size(release_size),
        })
    return rows


def apply_repair(conn: sqlite3.Connection, rows: list[dict]) -> dict:
    """Write the repair for ``scan()`` rows in one transaction.

    Returns ``{"restored": n, "nulled": n}``: restored rows got the true
    size parsed from their release; nulled rows had no parseable release
    size and now read unknown instead of a bogus count.
    """
    restored = nulled = 0
    with conn:
        for row in rows:
            parsed = row["parsed_bytes"]
            if parsed is not None:
                conn.execute(
                    "UPDATE download_sources SET file_size_bytes = ?"
                    " WHERE id = ?", (parsed, row["id"]))
                restored += 1
            else:
                conn.execute(
                    "UPDATE download_sources SET file_size_bytes = NULL"
                    " WHERE id = ?", (row["id"],))
                nulled += 1
    return {"restored": restored, "nulled": nulled}


def count_implausible(conn: sqlite3.Connection,
                      threshold: int = DEFAULT_THRESHOLD_BYTES) -> int:
    """Rows still below the threshold (0 after a successful repair)."""
    return conn.execute(
        "SELECT COUNT(*) FROM download_sources"
        " WHERE file_size_bytes IS NOT NULL AND file_size_bytes < ?",
        (threshold,)).fetchone()[0]


def repair(db_path: Path, threshold: int = DEFAULT_THRESHOLD_BYTES,
           service: str | None = None, apply: bool = False) -> dict:
    """Scan (and, with ``apply``, repair) one catalog. Returns stats."""
    conn = sqlite3.connect("file:%s?mode=%s" % (
        db_path, "rw" if apply else "ro"), uri=True)
    try:
        rows = scan(conn, threshold, service)
        stats: dict = {
            "implausible": len(rows),
            "restored": 0,
            "nulled": 0,
            "recoverable": sum(1 for r in rows if r["parsed_bytes"] is not None),
            "by_service": {},
        }
        for row in rows:
            stats["by_service"][row["service"]] = (
                stats["by_service"].get(row["service"], 0) + 1)
        if apply:
            stats.update(apply_repair(conn, rows))
            stats["remaining"] = count_implausible(conn, threshold)
        return {"rows": rows, "stats": stats}
    finally:
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=BASE_DIR / "fast_fetch.db",
                        help="catalog database path")
    parser.add_argument("--threshold", type=int,
                        default=DEFAULT_THRESHOLD_BYTES,
                        help="bytes below which a stored size is implausible"
                             " (default %(default)s)")
    parser.add_argument("--service", default=None,
                        help="only repair rows of this service")
    parser.add_argument("--apply", action="store_true",
                        help="perform the update (default is --dry-run)")
    args = parser.parse_args(argv)

    result = repair(args.db, args.threshold, args.service, args.apply)
    stats = result["stats"]
    print("implausible rows (file_size_bytes < %d): %d"
          % (args.threshold, stats["implausible"]))
    for svc, count in sorted(stats["by_service"].items()):
        print("  %-24s %d" % (svc, count))
    print("recoverable from releases.size: %d" % stats["recoverable"])
    print("unparseable (would become NULL): %d"
          % (stats["implausible"] - stats["recoverable"]))
    for row in result["rows"][:10]:
        print("  id=%s service=%s stored=%s release_size=%r -> %s"
              % (row["id"], row["service"], row["file_size_bytes"],
                 row["release_size"], row["parsed_bytes"]))
    if args.apply:
        print("restored to true size: %d" % stats["restored"])
        print("nulled (unknown): %d" % stats["nulled"])
        print("remaining implausible: %d" % stats["remaining"])
        if stats["remaining"]:
            print("ERROR: repair left implausible rows behind")
            return 1
    else:
        print("dry-run: nothing written (pass --apply to repair)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
