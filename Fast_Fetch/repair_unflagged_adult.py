"""Flag unflagged adult posts the ingest rules missed (2026-11-30 home leak).

Two adult titles reached the Home feed on build 2493 — "Personal Checkup
OopsFamily" (post 462059) and "Ex Darlings" (post 462063) — because the
ingest-time flag missed them and the v1 feed reads `posts` directly:

* the 9xmovies checker read title + slug only, against a keyword list missing
  the adult-short studio brands (oopsfamily, teflix, niks, hulchul, bullapp,
  mojflix, fliz) and the "hot short video/film" format — and it never consulted
  the extracted genres, which said "Erotic" for post 462059;
* the two posts have no `cat_works` row (ingested 2026-11-29, after the 28 Nov
  projection rebuild), so no work-level protection could see them either —
  514 posts are work-less right now, 102 of them matching this rule
  (repair-script dry-run).

The feed itself is NOT broken: `redact.adult_clause("posts")` excludes flagged
rows from `/api/v1/posts` (verified live 2026-11-30 — a flagged "Ullu" title
returns zero rows, its detail 404s), so flagging the rows is the whole fix.
The repair therefore works on `posts` rows directly and covers unlinked posts,
not only works. The projection re-roll (`PROJECTION_FLAG_SQL`, the same roll-up
`catalog_v2.project()` applies) flips `cat_works` for the linked ones.

Dry-run by default: prints the count, the per-rule breakdown, how many flagged
rows are work-less, and a 20-row sample — and writes nothing. `--apply` writes
the flags (rollback CSV first: id, canonical_key, title, prior flag, rule) and
then re-rolls the projection. A gate backup must exist before `--apply`; the
gate owns that, this script only reminds.

Usage:
    python3 -S Fast_Fetch/repair_unflagged_adult.py --db <catalog.db>
    python3 -S Fast_Fetch/repair_unflagged_adult.py --db <catalog.db> --apply

Measured on the live ledger 2026-11-30 (repair script dry-run, read-only):
2,591 unflagged rows match — 1,879 on a new brand / hot-short pattern, 712
only via genre "erotic". (The loose SQL LIKE pre-count was 2,611; the 20-row
gap is titles with a word between "hot" and "short", which the measured
adjacent-compound format does not cover.)
Genre "adult"/"xxx" is deliberately NOT a rule — "Sausage Party", "The Boys"
and "Foe" carry it and are mainstream — and "ullu" is matched word-boundary
only ("Phullu", "Gullu Dada", "Aatagullu" are mainstream). See
Fast_Fetch/checkpoints/20261130-adult-home-leak.md.
"""

import argparse
import csv
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fast_fetch  # noqa: E402
from backfill_adult_key import PROJECTION_FLAG_SQL  # noqa: E402

#: The 2026-11-30 additions to `fast_fetch.ADULT_TITLE_PATTERNS`, mirrored here
#: for per-rule attribution only — the decision itself is `is_adult_title()`,
#: so this list can never flag a row the shared rule would not.
NEW_PATTERNS = (
    r"\boopsfamily\b", r"\bteflix\b", r"\bniks", r"\bhulchul\b",
    r"\bbullapp\b", r"\bmojflix\b", r"\bfliz",
    r"\bhot\W+short\W+(video|film)\b",
)
NEW_COMPILED = [re.compile(p, re.IGNORECASE) for p in NEW_PATTERNS]


def _genres_say_erotic(genres_json):
    """True when "erotic" is a discrete genre value (never "adult"/"xxx")."""
    if not genres_json:
        return False
    try:
        genres = json.loads(genres_json)
    except (ValueError, TypeError):
        genres = None
    if isinstance(genres, list):
        return any(
            isinstance(g, str) and g.strip().lower() == "erotic" for g in genres
        )
    return bool(re.search(r"\berotic\b", str(genres_json), re.IGNORECASE))


def _rule_for(title, url, genres_json):
    """Which rule flags this row, or None. Order is reporting only."""
    joined = " ".join(t for t in (title, url) if t)
    if joined and any(p.search(joined) for p in NEW_COMPILED):
        return "new-brand-or-hot-short"
    if _genres_say_erotic(genres_json):
        return "genre-erotic"
    if fast_fetch.is_adult_title(title or "", url or ""):
        return "old-strong-rule"
    return None


def scan(conn):
    """Every unflagged post the current rule would flag, with its rule."""
    rows = conn.execute(
        "SELECT id, canonical_key, title, url, genres FROM posts "
        "WHERE COALESCE(is_18_plus, 0) = 0"
    ).fetchall()
    flagged = []
    for post_id, key, title, url, genres in rows:
        rule = _rule_for(title, url, genres)
        if rule:
            flagged.append(
                {
                    "id": post_id,
                    "canonical_key": key,
                    "title": title,
                    "rule": rule,
                }
            )
    return flagged


def _unlinked_count(conn, ids):
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    return conn.execute(
        f"SELECT COUNT(*) FROM posts p WHERE p.id IN ({marks}) AND NOT EXISTS "
        f"(SELECT 1 FROM cat_work_sites s WHERE s.post_id = p.id)",
        ids,
    ).fetchone()[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, help="catalog database path")
    ap.add_argument("--apply", action="store_true",
                    help="write the flags (default is dry-run)")
    ap.add_argument("--rollback", default=None,
                    help="rollback CSV path (default: checkpoints/"
                    "20261130-adult-home-leak-rollback.csv)")
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[!] no such database: {db_path}", file=sys.stderr)
        return 2
    rollback_path = (
        Path(args.rollback) if args.rollback else
        Path(__file__).resolve().parent
        / "checkpoints" / "20261130-adult-home-leak-rollback.csv"
    )

    conn = (
        sqlite3.connect(str(db_path)) if args.apply
        else sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    )  # dry-run never opens the ledger writable
    conn.row_factory = sqlite3.Row
    try:
        flagged = scan(conn)
        ids = [r["id"] for r in flagged]
        unlinked = _unlinked_count(conn, ids)
        by_rule = {}
        for r in flagged:
            by_rule[r["rule"]] = by_rule.get(r["rule"], 0) + 1
        print(f"unflagged posts scanned; matching the adult rule: {len(flagged)}")
        for rule in ("new-brand-or-hot-short", "genre-erotic", "old-strong-rule"):
            if by_rule.get(rule):
                print(f"  {rule}: {by_rule[rule]}")
        print(f"  of which work-less (no cat_works row): {unlinked}")
        print("sample:")
        for r in flagged[:20]:
            print(f"  {r['id']} [{r['rule']}] {r['title']}")
        if not args.apply:
            print("dry-run: nothing written. Re-run with --apply to flag them.")
            print(f"rollback CSV would be: {rollback_path}")
            return 0

        print("[!] --apply: a gate backup must exist before this runs.")
        rollback_path.parent.mkdir(parents=True, exist_ok=True)
        with open(rollback_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "canonical_key", "title", "prior_is_18_plus", "rule"])
            for r in flagged:
                w.writerow([r["id"], r["canonical_key"], r["title"], 0, r["rule"]])
        print(f"rollback CSV written: {rollback_path} ({len(flagged)} rows)")
        with conn:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" for _ in chunk)
                conn.execute(
                    f"UPDATE posts SET is_18_plus = 1, "
                    f"updated_at = CURRENT_TIMESTAMP WHERE id IN ({marks}) "
                    f"AND COALESCE(is_18_plus, 0) = 0",
                    chunk,
                )
            cur = conn.execute(PROJECTION_FLAG_SQL)
            print(f"posts flagged: {len(flagged)}; cat_works re-rolled: {cur.rowcount}")
        print("done. Verify: the two Home titles must 404 on /api/v1/posts/<id>.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
