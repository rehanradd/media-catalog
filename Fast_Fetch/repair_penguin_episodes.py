#!/usr/bin/env python3
"""Repair The Penguin S1 phantom episodes (work 4179, imdb tt15435876).

The problem (measured read-only on the live catalog 2026-11-30)
---------------------------------------------------------------
``cat_works`` 4179 ("The Penguin", 2024, series, tmdb 194764) carries
``episode_count = 110``: season 1 holds episodes 1..108 and a phantom
season 0 holds episodes 1 and 5. The real season is 8 episodes
(HBO/TMDb 194764: E01 "After Hours" .. E08 "A Great or Little Thing");
the release labels name only S01E01..S01E08, and the katmoviehd labels
"Episode 01 - 1080p 10bit" name episodes 01..08 one at a time.

Root cause: ``release_descriptor._detect_episode_range`` read the
resolution as a range end — "Episode 01 - 1080p 10bit" minted
"1-108" ("108" is the first three digits of "1080"), "720p" minted
"1-720", "480p" minted "1-480". The projector enumerated the 1-108
span (the 480/720 spans exceed its 120-episode cap and stayed inert)
into 108 ``cat_episodes`` rows, all titled "Server" / "Filesforever
Mirror" / blank and all pointing at the one vegamovies season pack
(``best_release_id = 194969``). Season packs then linked to every one
of those rows, which is why each junk episode carries exactly 41 links
(33 season_pack + 8 episode_range) and no single_episode link at all.
The season-0 rows are the same class of misread: the desicinemas
"/episode/the-penguin-episode-1/" page (episode 1, season unknown) and
the five ssrmovies prints of one "s01-complate" season-pack post, whose
"5.1" audio was read as episode 5 for two of them.

What the apply does (``--apply``; the default is a dry run)
------------------------------------------------------------
- Re-links the six season-0-only releases onto season 1, where the
  evidence puts them: desicinemas 194861 (episode-1 page) -> S1 E01;
  ssrmovies 194978-194982 (one S01-complete post) -> S1 E01-E08.
- Deletes the 102 junk episode rows (S1 numbers 9..108, 100 rows, plus
  the two season-0 rows) and their ``cat_release_episodes`` links
  (4,106 at measurement time: 100 x 41 + 6; recomputed live, never
  assumed).
- Deletes the now-empty season-0 row; sets season 1's count to 8 and
  the work's ``episode_count`` to 8.
- Recomputes the eight survivors' ``absolute_number`` (1..8) and
  ``best_release_id`` with the projector's own rule (quality first,
  then fresher print, then later row, among linked prints with
  ``streamable_count > 0`` and no unresolved identity review), and
  clears the junk server-name titles ("Server", "Filesforever Mirror")
  on the survivors so no episode is titled after a stream server.
- Writes a rollback CSV first (``--rollback-csv``, default
  ``penguin_episodes_rollback.csv`` next to the DB); ``--restore``
  reverses an apply from that CSV.

What it deliberately does NOT touch
------------------------------------
``cat_releases`` is left alone: the stored ``episode_range`` strings
("1-108" / "1-720" / "1-480") and coverage types are part of the print
dedupe key, so editing them would mint duplicate prints on the next
reset=False projection. The parser guard (same branch) stops the mint
at the source, so the next full projection re-derives them correctly.

Never run this against the live database. The gate applies it to a
staging copy (``sqlite3 <live.db> ".backup <copy.db>"``), runs
``--verify``, and only then swaps. Dry run is the default: without
``--apply`` nothing is written (the rollback CSV is still written, so
the gate can inspect exactly what would change).
"""

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

WORK_ID = 4179
WORK_KEY = "imdb:tt15435876"
SEASON1_ID = 4999
SEASON0_ID = 5000
KEEP = tuple(range(1, 9))  # the real S1 episodes, E01..E08

# release_id -> season-1 episode numbers it is re-linked onto.
# Verified live 2026-11-30: each of these links ONLY to season-0 rows.
RELINK = {
    194861: (1,),              # desicinemas /episode/the-penguin-episode-1/
    194978: KEEP,              # ssrmovies S01-complete 1080p [4.30GB]
    194979: KEEP,              # ssrmovies S01-complete 1080p [3.96GB]
    194980: KEEP,              # ssrmovies S01-complete 720p [2.12GB]
    194981: KEEP,              # ssrmovies S01-complete 720p [1.95GB]
    194982: KEEP,              # ssrmovies S01-complete 480p [1.6GB]
}
JUNK_TITLES = ("Server", "Filesforever Mirror")

BEST_RELEASE_SQL = """
SELECT re.release_id FROM cat_release_episodes re
JOIN cat_releases r ON r.id = re.release_id
WHERE re.episode_id = ?
  AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
  AND r.streamable_count > 0 AND r.identity_suspect = 0
ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC LIMIT 1
"""


def _one(conn, sql, params=()):
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


def inspect(conn):
    """Live measurements; nothing here assumes a count, all are read."""
    work = conn.execute(
        "SELECT id, work_key, title, year, work_type, episode_count,"
        " imdb_id, tmdb_id FROM cat_works WHERE id = ?", (WORK_ID,)).fetchone()
    s1 = conn.execute(
        "SELECT id, number, episode_count FROM cat_seasons WHERE id = ?",
        (SEASON1_ID,)).fetchone()
    s0 = conn.execute(
        "SELECT id, number, episode_count FROM cat_seasons WHERE id = ?",
        (SEASON0_ID,)).fetchone()
    s1_eps = conn.execute(
        "SELECT id, number FROM cat_episodes WHERE season_id = ? ORDER BY number",
        (SEASON1_ID,)).fetchall()
    s0_eps = conn.execute(
        "SELECT id, number FROM cat_episodes WHERE season_id = ? ORDER BY number",
        (SEASON0_ID,)).fetchall()
    junk_ids = [e[0] for e in s1_eps if e[1] not in KEEP] + [e[0] for e in s0_eps]
    q = "SELECT COUNT(*) FROM cat_release_episodes WHERE episode_id IN (%s)" % (
        ",".join("?" * len(junk_ids)) if junk_ids else "NULL")
    junk_links = _one(conn, q, junk_ids) if junk_ids else 0
    max_single = _one(conn,
        "SELECT COALESCE(MAX(e.number), 0) FROM cat_release_episodes re"
        " JOIN cat_episodes e ON e.id = re.episode_id"
        " JOIN cat_releases r ON r.id = re.release_id"
        " WHERE e.season_id = ? AND r.coverage_type = 'single_episode'",
        (SEASON1_ID,))
    junk_single = _one(conn,
        "SELECT COUNT(*) FROM cat_release_episodes re"
        " JOIN cat_episodes e ON e.id = re.episode_id"
        " JOIN cat_releases r ON r.id = re.release_id"
        " WHERE e.season_id = ? AND e.number NOT IN (1,2,3,4,5,6,7,8)"
        " AND r.coverage_type = 'single_episode'", (SEASON1_ID,))
    s0_only = conn.execute(
        "SELECT DISTINCT re.release_id FROM cat_release_episodes re"
        " JOIN cat_episodes e ON e.id = re.episode_id"
        " WHERE e.season_id = ? AND re.release_id NOT IN ("
        "  SELECT release_id FROM cat_release_episodes re2"
        "  JOIN cat_episodes e2 ON e2.id = re2.episode_id"
        "  WHERE e2.season_id != ?)", (SEASON0_ID, SEASON0_ID)).fetchall()
    return {
        "work": work, "s1": s1, "s0": s0, "s1_eps": s1_eps, "s0_eps": s0_eps,
        "junk_ids": junk_ids, "junk_links": junk_links,
        "max_single": max_single, "junk_single": junk_single,
        "s0_only": sorted(r[0] for r in s0_only),
    }


def check_preconditions(snap):
    """Fail closed: the junk pattern must be exactly the measured one.

    Returns "repaired" when the work already shows the fixed state.
    """
    work, s1, s0 = snap["work"], snap["s1"], snap["s0"]
    if work is None:
        return "repaired" if snap["s1"] is None else "missing work 4179"
    if tuple(work[1:5]) != (WORK_KEY, "The Penguin", 2024, "series"):
        return f"work 4179 is not The Penguin 2024 series: {tuple(work[1:5])}"
    if not snap["junk_ids"] and work[5] == 8 and s1 and s1[2] == 8 and s0 is None:
        return "repaired"
    if s1 is None or s1[1] != 1:
        return "season 1 row missing or misnumbered"
    if [n for _, n in snap["s1_eps"]] != list(range(1, 109)):
        return "season 1 episodes are not exactly 1..108"
    if [n for _, n in snap["s0_eps"]] != [1, 5]:
        return "season 0 episodes are not exactly {1, 5}"
    if snap["max_single"] != 8:
        return f"max single_episode number is {snap['max_single']}, not 8"
    if snap["junk_single"] != 0:
        return f"{snap['junk_single']} single_episode links point at junk rows"
    if snap["s0_only"] != sorted(RELINK):
        return f"season-0-only releases are {snap['s0_only']}, not {sorted(RELINK)}"
    return None


def plan(conn, snap):
    """Ordered (action, row-dict) list; the rollback CSV is built from it."""
    rows = []
    s1_keep = {n: eid for eid, n in snap["s1_eps"] if n in KEEP}
    for rel_id, numbers in sorted(RELINK.items()):
        for n in numbers:
            rows.append(("insert_link", {
                "release_id": rel_id, "episode_id": s1_keep[n],
                "ordinal": n, "number": n}))
    for eid in snap["junk_ids"]:
        for rel_id, ordinal in conn.execute(
                "SELECT release_id, ordinal FROM cat_release_episodes"
                " WHERE episode_id = ? ORDER BY release_id", (eid,)):
            rows.append(("delete_link", {
                "release_id": rel_id, "episode_id": eid, "ordinal": ordinal}))
    for eid, number in [(e[0], e[1]) for e in snap["s1_eps"] if e[1] not in KEEP] + \
            [(e[0], e[1]) for e in snap["s0_eps"]]:
        ep = conn.execute(
            "SELECT id, work_id, season_id, number, absolute_number, title,"
            " air_date, runtime_minutes, best_release_id FROM cat_episodes"
            " WHERE id = ?", (eid,)).fetchone()
        rows.append(("delete_episode", {
            "episode_id": ep[0], "work_id": ep[1], "season_id": ep[2],
            "number": ep[3], "absolute_number": ep[4], "title": ep[5],
            "air_date": ep[6], "runtime_minutes": ep[7],
            "best_release_id": ep[8]}))
    rows.append(("delete_season", {
        "season_id": snap["s0"][0], "work_id": WORK_ID, "number": 0,
        "old_episode_count": snap["s0"][2]}))
    for n in KEEP:
        eid = s1_keep[n]
        old = conn.execute(
            "SELECT absolute_number, title, best_release_id FROM cat_episodes"
            " WHERE id = ?", (eid,)).fetchone()
        best = _one(conn, BEST_RELEASE_SQL, (eid,))
        if best is None:
            # No qualifying print (the projector's own rule): keep the
            # stored best print instead of nulling it.
            best = old[2]
        new_title = None if old[1] in JUNK_TITLES else old[1]
        rows.append(("update_episode", {
            "episode_id": eid, "number": n,
            "old_absolute_number": old[0], "new_absolute_number": n,
            "old_title": old[1], "new_title": new_title,
            "old_best_release_id": old[2], "new_best_release_id": best}))
    rows.append(("update_season", {
        "season_id": SEASON1_ID, "work_id": WORK_ID, "number": 1,
        "old_episode_count": snap["s1"][2], "new_episode_count": 8}))
    rows.append(("update_work", {
        "work_id": WORK_ID, "old_episode_count": snap["work"][5],
        "new_episode_count": 8}))
    return rows


CSV_FIELDS = ["table", "action", "episode_id", "release_id", "season_id",
              "work_id", "number", "absolute_number", "title", "air_date",
              "runtime_minutes", "best_release_id", "ordinal",
              "old_absolute_number", "new_absolute_number",
              "old_title", "new_title", "old_best_release_id",
              "new_best_release_id", "old_episode_count",
              "new_episode_count"]

_TABLE = {"insert_link": "cat_release_episodes", "delete_link": "cat_release_episodes",
          "delete_episode": "cat_episodes", "delete_season": "cat_seasons",
          "update_episode": "cat_episodes", "update_season": "cat_seasons",
          "update_work": "cat_works"}


def write_rollback(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for action, d in rows:
            row = {"table": _TABLE[action], "action": action}
            row.update({k: v for k, v in d.items() if k in CSV_FIELDS})
            w.writerow(row)
    return path


def apply_rows(conn, rows):
    for action, d in rows:
        if action == "insert_link":
            conn.execute(
                "INSERT OR IGNORE INTO cat_release_episodes"
                " (release_id, episode_id, ordinal) VALUES (?, ?, ?)",
                (d["release_id"], d["episode_id"], d["ordinal"]))
        elif action == "delete_link":
            conn.execute(
                "DELETE FROM cat_release_episodes WHERE release_id = ?"
                " AND episode_id = ?", (d["release_id"], d["episode_id"]))
        elif action == "delete_episode":
            conn.execute("DELETE FROM cat_episodes WHERE id = ?",
                         (d["episode_id"],))
        elif action == "delete_season":
            conn.execute("DELETE FROM cat_seasons WHERE id = ?",
                         (d["season_id"],))
        elif action == "update_episode":
            conn.execute(
                "UPDATE cat_episodes SET absolute_number = ?, title = ?,"
                " best_release_id = ? WHERE id = ?",
                (d["new_absolute_number"], d["new_title"],
                 d["new_best_release_id"], d["episode_id"]))
        elif action == "update_season":
            conn.execute(
                "UPDATE cat_seasons SET episode_count = ? WHERE id = ?",
                (d["new_episode_count"], d["season_id"]))
        elif action == "update_work":
            conn.execute(
                "UPDATE cat_works SET episode_count = ? WHERE id = ?",
                (d["new_episode_count"], d["work_id"]))


def restore_rows(conn, rows):
    for action, d in reversed(rows):
        if action == "insert_link":
            conn.execute(
                "DELETE FROM cat_release_episodes WHERE release_id = ?"
                " AND episode_id = ?", (d["release_id"], d["episode_id"]))
        elif action == "delete_link":
            conn.execute(
                "INSERT OR IGNORE INTO cat_release_episodes"
                " (release_id, episode_id, ordinal) VALUES (?, ?, ?)",
                (d["release_id"], d["episode_id"], d["ordinal"]))
        elif action == "delete_episode":
            conn.execute(
                "INSERT INTO cat_episodes (id, work_id, season_id, number,"
                " absolute_number, title, air_date, runtime_minutes,"
                " best_release_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (d["episode_id"], d["work_id"], d["season_id"], d["number"],
                 d["absolute_number"], d["title"], d["air_date"],
                 d["runtime_minutes"], d["best_release_id"]))
        elif action == "delete_season":
            conn.execute(
                "INSERT INTO cat_seasons (id, work_id, number, season_type,"
                " episode_count) VALUES (?, ?, ?, 'regular', ?)",
                (d["season_id"], d["work_id"], d["number"],
                 d["old_episode_count"]))
        elif action == "update_episode":
            conn.execute(
                "UPDATE cat_episodes SET absolute_number = ?, title = ?,"
                " best_release_id = ? WHERE id = ?",
                (d["old_absolute_number"], d["old_title"],
                 d["old_best_release_id"], d["episode_id"]))
        elif action == "update_season":
            conn.execute(
                "UPDATE cat_seasons SET episode_count = ? WHERE id = ?",
                (d["old_episode_count"], d["season_id"]))
        elif action == "update_work":
            conn.execute(
                "UPDATE cat_works SET episode_count = ? WHERE id = ?",
                (d["old_episode_count"], d["work_id"]))


def read_rollback(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            d = {}
            for k, v in r.items():
                if v in ("", None):
                    d[k] = None
                elif v.lstrip("-").isdigit():
                    d[k] = int(v)
                else:
                    d[k] = v
            rows.append((r["action"], d))
    return rows


def verify(conn):
    """Post-repair assertions; returns a list of failures (empty = pass)."""
    fails = []
    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r}, want {want!r}")
    work = conn.execute(
        "SELECT episode_count FROM cat_works WHERE id = ?", (WORK_ID,)).fetchone()
    check("work episode_count", work[0] if work else None, 8)
    seasons = conn.execute(
        "SELECT number, episode_count FROM cat_seasons WHERE work_id = ?"
        " ORDER BY number", (WORK_ID,)).fetchall()
    check("seasons", seasons, [(1, 8)])
    eps = conn.execute(
        "SELECT e.number, e.absolute_number, e.title FROM cat_episodes e"
        " JOIN cat_seasons s ON s.id = e.season_id"
        " WHERE e.work_id = ? ORDER BY e.number", (WORK_ID,)).fetchall()
    check("episode numbers", [e[0] for e in eps], list(KEEP))
    check("absolute numbers", [e[1] for e in eps], list(KEEP))
    check("junk titles left",
          [e[2] for e in eps if e[2] in JUNK_TITLES], [])
    check("episodes without a best print",
          _one(conn, "SELECT COUNT(*) FROM cat_episodes e JOIN cat_seasons s"
               " ON s.id = e.season_id WHERE e.work_id = ?"
               " AND e.best_release_id IS NULL", (WORK_ID,)), 0)
    check("orphan links to deleted episodes",
          _one(conn, "SELECT COUNT(*) FROM cat_release_episodes re"
               " WHERE NOT EXISTS (SELECT 1 FROM cat_episodes e"
               " WHERE e.id = re.episode_id)"), 0)
    for rel_id, want in sorted(RELINK.items()):
        got = _one(conn, "SELECT COUNT(*) FROM cat_release_episodes"
                   " WHERE release_id = ?", (rel_id,))
        check(f"release {rel_id} links", got, len(want))
    return fails


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, help="SQLite catalog copy (never the live DB)")
    ap.add_argument("--apply", action="store_true",
                    help="write the repair; default is a dry run")
    ap.add_argument("--restore", action="store_true",
                    help="reverse an apply from --rollback-csv instead")
    ap.add_argument("--rollback-csv", default=None,
                    help="rollback CSV path (default: <db-dir>/penguin_episodes_rollback.csv)")
    ap.add_argument("--verify", action="store_true",
                    help="run the post-repair checks and exit")
    args = ap.parse_args(argv)
    db = Path(args.db)
    csv_path = Path(args.rollback_csv) if args.rollback_csv else \
        db.parent / "penguin_episodes_rollback.csv"
    conn = sqlite3.connect(str(db))
    try:
        if args.restore:
            rows = read_rollback(csv_path)
            with conn:
                restore_rows(conn, rows)
            print(f"restored {len(rows)} rows from {csv_path}")
            fails = verify(conn) if args.verify else []
            if fails:
                print("verify after restore (expected: pre-repair state):")
                for f in fails:
                    print(f"  FAIL {f}")
            return 0
        if args.verify:
            fails = verify(conn)
            if fails:
                print("VERIFY FAILED:")
                for f in fails:
                    print(f"  FAIL {f}")
                return 1
            print("VERIFY OK: 8 episodes (S1 E01-E08), no orphans, 6 releases re-linked")
            return 0
        snap = inspect(conn)
        problem = check_preconditions(snap)
        if problem == "repaired":
            print("nothing to do: work 4179 already shows 8 episodes, no season 0")
            return 0
        if problem:
            print(f"ABORT: {problem}", file=sys.stderr)
            return 2
        rows = plan(conn, snap)
        write_rollback(rows, csv_path)
        n_del_ep = sum(1 for a, _ in rows if a == "delete_episode")
        n_del_link = sum(1 for a, _ in rows if a == "delete_link")
        n_ins_link = sum(1 for a, _ in rows if a == "insert_link")
        print(f"work 4179 The Penguin: episodes {snap['work'][5]} -> 8")
        print(f"  delete {n_del_ep} junk episodes"
              f" (S1 9..108 x100 + S0 x2) and {n_del_link} links")
        print(f"  re-link {len(RELINK)} releases onto S1 ({n_ins_link} links)")
        print(f"  rollback CSV: {csv_path} ({len(rows)} rows)")
        for a, d in rows:
            if a == "update_episode":
                print(f"  E{d['number']:02d}: best {d['old_best_release_id']}"
                      f" -> {d['new_best_release_id']},"
                      f" title {d['old_title']!r} -> {d['new_title']!r}")
        if not args.apply:
            print("DRY RUN: nothing written (pass --apply to write)")
            return 0
        fails = []
        try:
            with conn:
                apply_rows(conn, rows)
                fails = verify(conn)
                if fails:
                    raise _VerifyFailed(fails)
        except _VerifyFailed as exc:
            print("VERIFY FAILED after apply; rolled back, nothing written:",
                  file=sys.stderr)
            for f in exc.fails:
                print(f"  FAIL {f}", file=sys.stderr)
            return 1
        print("APPLIED + VERIFY OK: 8 episodes (S1 E01-E08), no orphans")
        return 0
    finally:
        conn.close()


class _VerifyFailed(Exception):
    def __init__(self, fails):
        super().__init__("verify failed")
        self.fails = fails


if __name__ == "__main__":
    raise SystemExit(main())
