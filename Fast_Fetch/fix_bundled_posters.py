#!/usr/bin/env python3
"""Repair the four dead/blocked poster srcs the bundled-home seed tripped over.

Works 7752 (Twisters) and 7644 (Borderlands) carry `m.media-amazon.com`
poster URLs that answer HTTP 404 from both hatch and Oracle VM egress
(verified 2026-11-30; a 5-URL random sample of the other 13,914 Amazon
posters all answered 200, so the deadness is per-image, not a blanket
block). Works 107752 (Breaking Bad) and 107795 (The Last of Us) carry
`md.goojara.to` poster URLs that answer HTTP 403 (Cloudflare HTML) from
server egress and are refused outright by the app's own
`ArtUrlPolicy` — `md.goojara.to` is in none of its allow-lists
(`PUBLIC_IMAGE_HOSTS`, `NEUTRAL_UPLOAD_HOSTS`, `IMAGE_PROXY_HOSTS`),
so those posters never paint live either.

Replacement rule, uniform across the four works: TMDb's current primary
poster for the exact title, served from `image.tmdb.org` (an
`ArtUrlPolicy.PUBLIC_IMAGE_HOSTS` member), in the catalog's existing
`https://image.tmdb.org/t/p/w500/<hash>.jpg` form. Each hash was read off
TMDb's own page for the work (movie 718821 / 365177, TV 1396 / 100088)
on 2026-11-30 and each `w500` URL was verified HTTP 200 `image/jpeg`
from Oracle VM egress. Two of them double-ground: the Twisters hash is
also the poster sibling work 193585 carries, and the Last of Us hash is
also the poster sibling work 7257 carries. The seed build's fallback for
Breaking Bad was sibling work 16902's TMDb poster
(`ggFHVNu6YYI5L9pCfOacjizRGt.jpg`, also a valid Breaking Bad poster);
this fix uses TMDb's current primary instead so all four follow one
rule. The works' own `posts.poster_url` rows carry only the same bad
srcs (plus the refused shared T5 poster
`7ULXMNvmZSi13zN3EZjz8wbER9B.jpg`), so no post-level replacement
exists.

Scope is deliberately these four works only. The same patterns are
wider — 13,916 works carry Amazon posters, 73 works (ids 107741-107813,
one ingest batch) carry goojara posters — but the sampled Amazon rows
are alive and the other 71 goojara rows are unprobed, so a wider sweep
is a separate job, not this fix.

Dry-run by default: prints the plan, the exact UPDATEs, the rollback
SQL and the verification queries, and touches nothing. `--apply`
writes to the `--db` given — a staging copy, never the live catalog:
the script refuses any path whose name is the live catalog file
(`merged_catalog_20261025.db`). Each UPDATE is pre-conditioned on the
current `poster_url` equalling the known-bad value, so a re-run (or a
row that has already been fixed another way) refuses instead of
overwriting. The gate applies this to a staging copy, verifies, and
only then swaps it in through the backup API; the rollback SQL restores
the four old values.

Typical use:

    python3 -S Fast_Fetch/fix_bundled_posters.py
    python3 -S Fast_Fetch/fix_bundled_posters.py --db /tmp/staging.db --apply
    python3 -S Fast_Fetch/fix_bundled_posters.py --db /tmp/staging.db --verify
    python3 -S Fast_Fetch/fix_bundled_posters.py --rollback-file /tmp/bundled-posters-rollback.sql
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlparse

# The live catalog file. This script never writes to it: the gate applies
# the fix to a staging copy and swaps it in through the backup API.
LIVE_DB_NAME = "merged_catalog_20261025.db"

# Every new poster must come from this host: it is the only host this fix
# introduces, and it is a member of ArtUrlPolicy.PUBLIC_IMAGE_HOSTS, so
# the app fetches it directly instead of painting the fallback card.
ALLOWED_NEW_HOST = "image.tmdb.org"

# work_id, title, year, old (bad) poster_url, new poster_url, evidence.
REPAIRS = (
    {
        "work_id": 7752,
        "title": "Twisters",
        "year": 2024,
        "old": "https://m.media-amazon.com/images/M/MV5BZTc3YmEwYTgtM2E1YS00NGQ1LTg1NzYtNTMxMzA5ODFhZThhXkEyXkFqcGdeQXVyNzAwMjU2MTY@._V1_SX300.jpg",
        "new": "https://image.tmdb.org/t/p/w500/pjnD08FlMAIXsfOLKQbvmO0f0MD.jpg",
        "evidence": "TMDb movie 718821 primary poster; also sibling work 193585 poster; "
        "old 404 both egresses, new 200 image/jpeg (46,477 B) from VM egress.",
    },
    {
        "work_id": 7644,
        "title": "Borderlands",
        "year": 2024,
        "old": "https://m.media-amazon.com/images/M/MV5BOWZmOTM5YmMtNjliMi00OGRkLWIwNGUtNDI2NTE3NzZmMDdmXkEyXkFqcGdeQXVyMTUzMTg2ODkz._V1_SX300.jpg",
        "new": "https://image.tmdb.org/t/p/w500/4JGoZu1ZKFpMJTWAP35PCfkMgu8.jpg",
        "evidence": "TMDb movie 365177 primary poster; old 404 both egresses "
        "(flaky: 200 once, then 404), new 200 image/jpeg (115,173 B) from VM egress.",
    },
    {
        "work_id": 107752,
        "title": "Breaking Bad",
        "year": 2008,
        "old": "https://md.goojara.to/20005273.jpg",
        "new": "https://image.tmdb.org/t/p/w500/anFx9aTOOYqgS3v7x3R84Kz67ly.jpg",
        "evidence": "TMDb TV 1396 primary poster; old 403 Cloudflare from VM egress "
        "and refused by ArtUrlPolicy (goojara in no allow-list); "
        "new 200 image/jpeg (105,070 B) from VM egress.",
    },
    {
        "work_id": 107795,
        "title": "The Last of Us",
        "year": 2023,
        "old": "https://md.goojara.to/20233720.jpg",
        "new": "https://image.tmdb.org/t/p/w500/dmo6TYuuJgaYinXBPjrgG9mB5od.jpg",
        "evidence": "TMDb TV 100088 primary poster; also sibling work 7257 poster; "
        "old 403 Cloudflare from VM egress and refused by ArtUrlPolicy; "
        "new 200 image/jpeg (69,490 B) from VM egress.",
    },
)

UPDATE_SQL = "UPDATE cat_works SET poster_url = ? WHERE id = ? AND poster_url = ?;"
VERIFY_SQL = "SELECT id, title, year, poster_url FROM cat_works WHERE id IN (7752, 7644, 107752, 107795) ORDER BY id;"


def plan_lines() -> list[str]:
    lines = []
    for r in REPAIRS:
        lines.append(
            f"work {r['work_id']} {r['title']} ({r['year']}):\n"
            f"  old: {r['old']}\n"
            f"  new: {r['new']}\n"
            f"  evidence: {r['evidence']}"
        )
    return lines


def rollback_sql() -> str:
    lines = [
        "-- Rollback for fix_bundled_posters.py: restores the four old poster srcs.",
        "-- Apply only to the same staging copy the fix was applied to.",
    ]
    for r in REPAIRS:
        lines.append(
            "UPDATE cat_works SET poster_url = '%s' WHERE id = %d AND poster_url = '%s';"
            % (r["old"], r["work_id"], r["new"])
        )
    return "\n".join(lines) + "\n"


def check_db_path(db_path: Path) -> str | None:
    """Refuse the live catalog file. Returns an error string, or None."""
    if db_path.name == LIVE_DB_NAME:
        return (
            f"refusing live catalog {db_path}: run against a staging copy, "
            "never the live DB"
        )
    return None


def current_posters(conn: sqlite3.Connection) -> dict[int, str | None]:
    rows = conn.execute(
        "SELECT id, poster_url FROM cat_works WHERE id IN (7752, 7644, 107752, 107795)"
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def apply(conn: sqlite3.Connection) -> list[str]:
    """Apply the four pre-conditioned UPDATEs. Returns a per-work report."""
    for r in REPAIRS:
        host = urlparse(r["new"]).hostname
        if host != ALLOWED_NEW_HOST:
            raise ValueError(
                f"work {r['work_id']}: new poster host {host!r} is not {ALLOWED_NEW_HOST!r}"
            )
    current = current_posters(conn)
    report = []
    for r in REPAIRS:
        got = current.get(r["work_id"])
        if got is None:
            raise ValueError(f"work {r['work_id']}: no such row in cat_works")
        if got != r["old"]:
            raise ValueError(
                f"work {r['work_id']}: current poster is not the known-bad value "
                f"(got {got!r}); refusing to overwrite"
            )
        cur = conn.execute(UPDATE_SQL, (r["new"], r["work_id"], r["old"]))
        if cur.rowcount != 1:
            raise ValueError(f"work {r['work_id']}: UPDATE affected {cur.rowcount} rows, expected 1")
        report.append(f"work {r['work_id']} {r['title']}: {r['old']} -> {r['new']}")
    return report


def verify(conn: sqlite3.Connection) -> list[str]:
    """Check the four rows carry exactly the new posters. Returns failures."""
    current = current_posters(conn)
    failures = []
    for r in REPAIRS:
        got = current.get(r["work_id"])
        if got != r["new"]:
            failures.append(
                f"work {r['work_id']}: expected {r['new']!r}, got {got!r}"
            )
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Repair the four dead/blocked bundled-seed poster srcs (dry-run by default)."
    )
    parser.add_argument("--db", help="staging DB path (never the live catalog)")
    parser.add_argument("--apply", action="store_true", help="write the fix to --db")
    parser.add_argument("--verify", action="store_true", help="verify the fix in --db")
    parser.add_argument("--rollback-file", help="write the rollback SQL to this path")
    args = parser.parse_args(argv)

    if args.rollback_file:
        Path(args.rollback_file).write_text(rollback_sql(), encoding="utf-8")
        print(f"rollback SQL written to {args.rollback_file}")

    print("Plan (4 works, poster_url only):")
    for line in plan_lines():
        print(line)
    print("\nVerification query:")
    print(VERIFY_SQL)
    print("\nRollback SQL:")
    print(rollback_sql(), end="")

    if not args.apply and not args.verify:
        print("\nDry-run: nothing was written. Pass --apply --db <staging> to write.")
        return 0

    if not args.db:
        print("error: --apply/--verify need --db <staging>", file=sys.stderr)
        return 2
    db_path = Path(args.db)
    if (error := check_db_path(db_path)) is not None:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not db_path.exists():
        print(f"error: no such DB file: {db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(db_path)
    try:
        if args.apply:
            try:
                for line in apply(conn):
                    print(line)
            except ValueError as exc:
                conn.rollback()
                print(f"error: {exc}; nothing was written", file=sys.stderr)
                return 1
            conn.commit()
        failures = verify(conn)
        if failures:
            print("VERIFY FAILED:", file=sys.stderr)
            for failure in failures:
                print(f"  {failure}", file=sys.stderr)
            return 1
        print("VERIFY OK: all four works carry the new TMDb posters.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
