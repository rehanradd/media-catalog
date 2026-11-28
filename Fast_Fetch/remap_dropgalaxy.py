#!/usr/bin/env python3
"""Remap dropgalaxy mirror ``dgdrive.pro`` -> ``dropgalaxy.vip`` in download_sources.

Why this file exists: the Phase 2 item 8 re-probe (28 Nov 2026, Oracle VM;
``Fast_Fetch/checkpoints/20261128-phase2-host-verdicts.md``) proved
``dgdrive.pro`` is a dead mirror domain — it does not resolve anywhere
(SERVFAIL from 8.8.8.8 and no entry from the VM resolver) — while the
same file codes return HTTP 200 on ``dropgalaxy.vip`` (e.g. code
``xuiu7grondjf``). That is a migration, not a death (the vCloud pattern):
the 16,028 ``download_sources`` rows whose ``source_url`` host is
``dgdrive.pro`` point at a host that will never answer again, while the
files live on ``dropgalaxy.vip`` under the same path. This script rewrites
those URLs host-only (scheme, path, query and fragment preserved) so the
sweep can re-probe them on the live domain instead of burning probes on
a dead one.

The rule is one line per row: a row is rewritten only when the URL's
parsed host is exactly ``dgdrive.pro`` (case-insensitive) — never a raw
substring, so ``www.dgdrive.pro``, ``evil-dgdrive.pro`` and a
``dgdrive.pro`` string inside a path or query are left alone and
reported. Both URL columns are handled: ``source_url`` (the 16,028
rows the verdict counted) and ``final_url`` (rewritten only where its
own host is ``dgdrive.pro``).

What this deliberately does NOT touch:

* ``status`` — a rewritten row keeps its status; the sweep re-probes it
  on its normal cycle and owns the verdict. Flipping rows to
  ``unverified`` would reorder sweep work the verdict never asked for.
* ``cat_links`` / ``post_sources`` / ``cat_works`` — projection-derived;
  a re-projection owns them, not this ledger fix.
* Any other host (``dropgalaxy.vip`` 17,158 rows, ``dgdrive.site``
  9,043 rows, and the ~117 rows on other hosts in the verdict's count
  are all left alone).

Dry run by default; ``--apply`` writes. Idempotent: a second run plans
zero rows, because every rewritten row already carries the new host.
Batched (``--batch``, default 5000) with a commit per batch, and a
verification scan after ``--apply`` that must find zero rows left to
fix. Prints the before/after host distribution for
``service='dropgalaxy'`` and asserts the row count is unchanged.

The count guard: the verdict measured 16,028 ``source_url`` rows on
2026-11-28. The script refuses to run when the live count is outside
``--expected`` +/- ``--tolerance`` (defaults 16028 / 10%) or zero —
a wildly different count means the wrong database, a table the sweep
already remapped, or new ingestion the gate has not re-measured. The
gate re-measures the count before running and passes ``--expected``
explicitly when the table has legitimately drifted.

    python3 -S Fast_Fetch/remap_dropgalaxy.py <db.path>             # dry run
    python3 -S Fast_Fetch/remap_dropgalaxy.py <db.path> --apply    # write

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

#: Dead mirror domain (verified SERVFAIL everywhere, 2026-11-28).
OLD_HOST = "dgdrive.pro"
#: Live domain the same file codes answer on (HTTP 200, 2026-11-28).
NEW_HOST = "dropgalaxy.vip"
#: File code the parked-domain check proved live on the new host.
PROOF_CODE = "xuiu7grondjf"
#: Expected dgdrive.pro source_url rows at verdict time (2026-11-28).
EXPECTED_ROWS = 16028
#: Count guard: refuse when the live count is further than this from --expected.
DEFAULT_TOLERANCE = 0.10

BATCH = 5000

#: The live catalog filename. Refused without --i-understand-live.
LIVE_DB_NAME = "merged_catalog_20261025.db"

#: SQL pre-filter: LIKE is ASCII case-insensitive, so this catches
#: DGDRIVE.PRO too; the exact-host check in rewrite_url() then drops
#: any false positive (host in a path, a subdomain, a longer name).
CANDIDATE_SQL = (
    "SELECT id, service, source_url, final_url FROM download_sources "
    "WHERE source_url LIKE '%dgdrive.pro%' OR final_url LIKE '%dgdrive.pro%'"
)

UPDATE_SOURCE_SQL = "UPDATE download_sources SET source_url = ? WHERE id = ? AND source_url = ?"
UPDATE_FINAL_SQL = "UPDATE download_sources SET final_url = ? WHERE id = ? AND final_url = ?"

SERVICE_HOST_SQL = "SELECT source_url FROM download_sources WHERE service = 'dropgalaxy'"


def rewrite_url(url: str | None) -> str | None:
    """Return the URL with host ``dgdrive.pro`` swapped for ``dropgalaxy.vip``.

    Returns ``None`` when the URL must not move: NULL/empty, unparsable,
    no host, or any host other than exactly ``dgdrive.pro``. Scheme,
    userinfo, port, path, params, query and fragment are preserved.
    """
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host != OLD_HOST:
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
    cols = {r[1] for r in conn.execute("PRAGMA table_info(download_sources)")}
    return {"source_url", "final_url", "service"}.issubset(cols)


def host_of(url: str | None) -> str:
    """Parsed hostname for a distribution count, or ``'(none)'``."""
    if not url:
        return "(none)"
    try:
        return (urlparse(url).hostname or "(none)").lower()
    except ValueError:
        return "(unparsable)"


def scan(conn: sqlite3.Connection) -> dict:
    """Plan the remap without writing anything.

    Returns ``total`` download_sources rows, ``planned_source`` /
    ``planned_final`` as lists of ``(row_id, old_url, new_url)``,
    ``by_service`` counts of planned source_url rows, ``skipped``
    (candidate rows whose host check refused the rewrite), and the
    ``dropgalaxy_hosts`` distribution of ``service='dropgalaxy'`` URLs.
    """
    total = conn.execute("SELECT COUNT(*) FROM download_sources").fetchone()[0]
    planned_source: list[tuple[int, str, str]] = []
    planned_final: list[tuple[int, str, str]] = []
    by_service: Counter = Counter()
    skipped = 0
    for row_id, service, source_url, final_url in conn.execute(CANDIDATE_SQL):
        new_source = rewrite_url(source_url)
        new_final = rewrite_url(final_url)
        if new_source is None and new_final is None:
            skipped += 1
            continue
        if new_source is not None:
            planned_source.append((int(row_id), source_url, new_source))
            by_service[str(service)] += 1
        if new_final is not None:
            planned_final.append((int(row_id), final_url, new_final))
    hosts: Counter = Counter()
    for (url,) in conn.execute(SERVICE_HOST_SQL):
        hosts[host_of(url)] += 1
    return {"total": total, "planned_source": planned_source,
            "planned_final": planned_final, "by_service": by_service,
            "skipped": skipped, "dropgalaxy_hosts": hosts}


def apply_plan(conn: sqlite3.Connection,
               planned_source: list[tuple[int, str, str]],
               planned_final: list[tuple[int, str, str]],
               *, batch: int = BATCH, progress: bool = True) -> dict:
    """Write the planned rows in batches; returns rows actually updated.

    The ``AND <col> = ?`` guard makes each batch conditional: a row a
    concurrent writer already fixed is skipped, never double-set.
    """
    changed_source = 0
    for start in range(0, len(planned_source), batch):
        chunk = planned_source[start:start + batch]
        cur = conn.executemany(
            UPDATE_SOURCE_SQL, [(new, row_id, old) for row_id, old, new in chunk])
        conn.commit()
        changed_source += cur.rowcount
        if progress:
            print(f"  ... source_url {min(start + batch, len(planned_source))}/"
                  f"{len(planned_source)} planned, {changed_source} updated",
                  flush=True)
    changed_final = 0
    for start in range(0, len(planned_final), batch):
        chunk = planned_final[start:start + batch]
        cur = conn.executemany(
            UPDATE_FINAL_SQL, [(new, row_id, old) for row_id, old, new in chunk])
        conn.commit()
        changed_final += cur.rowcount
        if progress:
            print(f"  ... final_url {min(start + batch, len(planned_final))}/"
                  f"{len(planned_final)} planned, {changed_final} updated",
                  flush=True)
    return {"source": changed_source, "final": changed_final}


def _check_guard(planned_source: int, *, expected: int, tolerance: float) -> None:
    if planned_source == 0:
        raise SystemExit(
            "refusing: 0 dgdrive.pro source_url rows found — wrong database, "
            "or the remap already ran (second run plans zero rows by design)")
    low = expected * (1 - tolerance)
    high = expected * (1 + tolerance)
    if not low <= planned_source <= high:
        raise SystemExit(
            f"refusing: {planned_source} dgdrive.pro source_url rows, outside "
            f"expected {expected} +/- {tolerance:.0%} ({low:.0f}-{high:.0f}) — "
            f"re-measure the table and pass --expected explicitly")


def run(db_path: Path, *, apply: bool, batch: int = BATCH,
        expected: int = EXPECTED_ROWS, tolerance: float = DEFAULT_TOLERANCE,
        progress: bool = True) -> dict:
    """Dry-run or apply the remap on ``db_path``; returns the report."""
    started = time.time()
    conn = _connect(db_path)
    try:
        if not _has_columns(conn):
            raise SystemExit(
                f"{db_path}: download_sources lacks source_url/final_url/service")
        before_total = conn.execute(
            "SELECT COUNT(*) FROM download_sources").fetchone()[0]
        plan = scan(conn)
        _check_guard(len(plan["planned_source"]),
                     expected=expected, tolerance=tolerance)
        samples = []
        for row_id, old, new in plan["planned_source"][:5]:
            samples.append({"id": row_id, "before": old, "after": new})
        proof = [s for s in samples
                 if PROOF_CODE in s["before"]] or [
            {"id": r, "before": o, "after": n}
            for r, o, n in plan["planned_source"] if PROOF_CODE in o][:1]
        report = {
            "db": str(db_path),
            "total_rows": plan["total"],
            "planned_source": len(plan["planned_source"]),
            "planned_final": len(plan["planned_final"]),
            "skipped_candidates": plan["skipped"],
            "by_service": dict(sorted(plan["by_service"].items(),
                                      key=lambda kv: -kv[1])),
            "dropgalaxy_hosts": dict(plan["dropgalaxy_hosts"].most_common(12)),
            "samples": samples,
            "proof_code_row": proof[0] if proof else None,
        }
        if not apply:
            report["applied"] = {"source": 0, "final": 0}
            report["verified_remaining"] = len(plan["planned_source"])
            return report
        changed = apply_plan(conn, plan["planned_source"], plan["planned_final"],
                             batch=batch, progress=progress)
        after_total = conn.execute(
            "SELECT COUNT(*) FROM download_sources").fetchone()[0]
        if after_total != before_total:
            raise SystemExit(
                f"row count changed during apply: {before_total} -> {after_total}")
        remaining = scan(conn)
        if remaining["planned_source"] or remaining["planned_final"]:
            raise SystemExit(
                f"verification failed: {len(remaining['planned_source'])} source_url "
                f"+ {len(remaining['planned_final'])} final_url rows still on "
                f"dgdrive.pro")
        report["applied"] = changed
        report["verified_remaining"] = 0
        report["after_hosts"] = dict(
            remaining["dropgalaxy_hosts"].most_common(12))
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
    parser.add_argument("--expected", type=int, default=EXPECTED_ROWS,
                        help="expected dgdrive.pro source_url rows (default 16028)")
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
                 expected=args.expected, tolerance=args.tolerance)
    print(f"db: {report['db']}")
    print(f"download_sources rows: {report['total_rows']}  "
          f"planned source_url: {report['planned_source']}  "
          f"planned final_url: {report['planned_final']}  "
          f"skipped candidates: {report['skipped_candidates']}")
    for service, count in report["by_service"].items():
        print(f"  service {service}: {count}")
    print("dropgalaxy service host distribution (top 12):")
    for host, count in report["dropgalaxy_hosts"].items():
        print(f"  {host}: {count}")
    for sample in report["samples"]:
        print(f"  sample id {sample['id']}: {sample['before']} -> {sample['after']}")
    if report["proof_code_row"]:
        row = report["proof_code_row"]
        print(f"  proof code {PROOF_CODE} id {row['id']}: "
              f"{row['before']} -> {row['after']}")
    if args.apply:
        print(f"applied: source_url {report['applied']['source']}, "
              f"final_url {report['applied']['final']}  "
              f"verified remaining: {report['verified_remaining']}  "
              f"({report['seconds']}s)")
    else:
        print("dry run — nothing written (re-run with --apply to write)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
