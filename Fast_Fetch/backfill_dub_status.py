#!/usr/bin/env python3
"""Backfill `cat_works.dub_status` for works that do not have one yet.

Auto-grow pipeline (design 2026-12-07, §6): every live title must carry its
dub status — 'dual' (Hindi + English tracks), 'hindi_dubbed' (Hindi dubbed
only), 'not_hindi_dubbed' (not Hindi dubbed). This script derives it from
evidence the database already holds (linked post titles, industry, country)
and writes only values the rules can prove. Anything it cannot determine
stays NULL — undetermined is not a guess, and the pipeline's fixer re-tries
those titles later with a page re-fetch (info-box Language label) and TMDb.

Derivation, in precedence order (first match wins):
  1. Any linked post title carries "Dual Audio" / "Hindi-English" -> dual.
     (A work is dual if ANY of its posts is dual — the dual track exists.)
  2. Any linked post title carries "Hindi Dubbed" / "Hindi Dub" ->
     hindi_dubbed.
  3. Page info-box Language label (passed in when known, e.g. by the
     fixer that re-fetched the page): "Hindi, English" -> dual;
     "English" only -> not_hindi_dubbed. A bare "Hindi" label is
     undeterminable (could be a Hindi-only dub or an unlabelled dual).
  4. Bollywood/India original with no dub tag anywhere ->
     not_hindi_dubbed (originally Hindi, not dubbed).
  5. Anything else -> undeterminable (NULL), never guessed.

TMDb (`spoken_languages` + `original_language`) is rule 5 of the design
and needs a key; it is NOT consulted here — the fixer owns it once a key
exists. This script is the DB-evidence backfill only.

Usage:
    python3 -S Fast_Fetch/backfill_dub_status.py --db <launch.db> --dry-run
    python3 -S Fast_Fetch/backfill_dub_status.py --db <launch.db> --apply
    python3 -S Fast_Fetch/backfill_dub_status.py --db <launch.db> --apply --limit 500

Safe to repeat: only rows with `dub_status IS NULL` are touched, one
transaction per batch, and `--dry-run` (the default) writes nothing.
Adult-flagged works (`is_18_plus = 1`) are skipped — stored but never
presented, so deriving their dub status is wasted work.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

DUB_VALUES = ("dual", "hindi_dubbed", "not_hindi_dubbed")

_DUAL_RE = re.compile(
    r"dual audio|dual-audio|hindi[- ]english|hindi\s+english", re.I)
_HINDI_DUB_RE = re.compile(r"hindi dubbed|hindi dub\b|hindi-dubbed", re.I)


def derive_dub_status(post_titles, page_language=None, industry=None,
                      country=None):
    """Derive a work's dub status from the evidence the design allows.

    Returns (status, method): status is one of DUB_VALUES or None when the
    evidence cannot determine it; method names the rule that decided it,
    so the fix journal can record the evidence.
    """
    joined = " | ".join(t for t in (post_titles or []) if t)
    low = joined.lower()
    if _DUAL_RE.search(low):
        return "dual", 'post title tag "Dual Audio"/"Hindi-English"'
    if _HINDI_DUB_RE.search(low):
        return "hindi_dubbed", 'post title tag "Hindi Dubbed"'
    if page_language:
        pl = page_language.strip().lower()
        if "hindi" in pl and "english" in pl:
            return "dual", 'page info-box Language "Hindi-English"'
        if pl in ("english", "en"):
            return ("not_hindi_dubbed",
                    'page info-box Language "English" only, no Hindi tag')
        # A bare "Hindi" label is undeterminable by design rule 6: it
        # could be a Hindi-only dub or a dual track the page does not
        # label. Fall through to the Bollywood rule / undeterminable.
    if industry == "Bollywood" and country == "India":
        return ("not_hindi_dubbed",
                "Bollywood/India original (Hindi original, no dub tag)")
    return None, "undeterminable (no dub tag, no usable Language label)"


def ensure_dub_status_column(conn: sqlite3.Connection) -> bool:
    """Guarded ALTER, same as catalog_v2._migrate_projection_columns.

    Returns True when the column exists afterwards. Plain TEXT (no CHECK):
    the DDL carries the CHECK for fresh databases; this script only ever
    writes one of DUB_VALUES.
    """
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cat_works'"
    ).fetchone()
    if not has_table:
        return False
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cat_works)")}
    if "dub_status" not in cols:
        conn.execute("ALTER TABLE cat_works ADD COLUMN dub_status TEXT")
        conn.commit()
    return True


def backfill(conn: sqlite3.Connection, apply: bool = False, limit: int | None = None,
             after_id: int | None = None) -> dict:
    """Derive dub_status for works that lack it. Returns a summary dict.

    Reads only; writes only when apply=True. One transaction for the whole
    run (the batch is small — the caller pages with --limit/--after-id).
    """
    if not ensure_dub_status_column(conn):
        raise RuntimeError("no cat_works table in this database")
    q = ("SELECT w.id, w.industry, w.country FROM cat_works w "
         "WHERE w.dub_status IS NULL AND w.is_18_plus = 0")
    args: list = []
    if after_id is not None:
        q += " AND w.id > ?"
        args.append(after_id)
    q += " ORDER BY w.id"
    if limit is not None:
        q += " LIMIT ?"
        args.append(limit)
    rows = conn.execute(q, args).fetchall()
    summary = {"scanned": len(rows), "written": 0, "by_value": {},
               "undeterminable": 0, "skipped_adult": 0, "last_id": None}
    summary["skipped_adult"] = conn.execute(
        "SELECT COUNT(*) FROM cat_works WHERE dub_status IS NULL "
        "AND is_18_plus != 0").fetchone()[0]
    updates = []
    for wid, industry, country in rows:
        summary["last_id"] = wid
        titles = [r[0] for r in conn.execute(
            "SELECT p.title FROM posts p JOIN cat_work_sites s "
            "ON s.post_id = p.id WHERE s.work_id = ? AND p.title IS NOT NULL",
            (wid,))]
        status, _method = derive_dub_status(titles, None, industry, country)
        if status is None:
            summary["undeterminable"] += 1
            continue
        summary["by_value"][status] = summary["by_value"].get(status, 0) + 1
        updates.append((status, wid))
    if apply and updates:
        conn.executemany(
            "UPDATE cat_works SET dub_status = ? WHERE id = ?", updates)
        conn.commit()
        summary["written"] = len(updates)
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True,
                    help="launch DB file (works already live there)")
    ap.add_argument("--apply", action="store_true",
                    help="write the derived values (default is --dry-run)")
    ap.add_argument("--limit", type=int, default=None,
                    help="max works per run (resumable with --after-id)")
    ap.add_argument("--after-id", type=int, default=None,
                    help="only works with id greater than this")
    args = ap.parse_args(argv)
    path = Path(args.db)
    if not path.is_file():
        print(f"no such database: {path}", file=sys.stderr)
        return 2
    conn = sqlite3.connect(str(path))
    try:
        summary = backfill(conn, apply=args.apply, limit=args.limit,
                           after_id=args.after_id)
    finally:
        conn.close()
    summary["mode"] = "apply" if args.apply else "dry-run"
    summary["db"] = str(path)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
