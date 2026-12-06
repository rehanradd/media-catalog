#!/usr/bin/env python3
"""adult_reconciliation.py — G1.3 reconciliation report.

Every previously exposed case (the Nov 8 audit's 407 + the 1,190
cross-key residual identities — live: the 35 G1.1 works + the 2,416
residual posts) must be shown as HIDDEN or explicitly QUARANTINED,
with no case unaccounted for. "Quarantined" is a stated status per
case, not a bucket — and a quarantined case that stays publicly
visible says so plainly (that is the plan's deliberate bias: a false
quarantine leaves a row public for a human; a false agree would hide
a legitimate work on a mis-keyed sibling's verdict).

Case sources (all re-derived live, read-only):
  1. The ledger derivation — `backfill_adult_key.classify_exposures`:
     every post under a canonical_key holding both a flagged and an
     unflagged row, split agree / quarantine by the agreement gate
     (title corroboration + no contradicting year). The Nov 8 audit's
     407 = 364 agree + 43 quarantine; the live numbers are reported
     beside them.
  2. The projection derivation — the 35 G1.1 denylisted works
     (`adult_denylist`) and the residual posts
     (`adult_residual_report.derive_residual`).
  3. The contaminated mainstream works — the five denylisted works the
     G1.1 evidence names as mainstream titles contaminated by a flagged
     folded post (cross-key twins): 428085 The Boys, 192213 Akka,
     2696 Neighborhood, 97532 Love Aaj Kal, 92165 Madhoshi.

Statuses:
  * HIDDEN — verified hidden on every public surface the case can
    reach (v1 post predicate for posts, v2 work predicate for works).
  * QUARANTINED — held for human review with a stated reason and a
    named next step. Two shapes: (a) hidden now but the hide is
    provisional — the five contaminated works, which the Phase 1 fold
    must split out rather than leave hidden forever; (b) NOT hidden —
    the agreement-gate refusals, whose title/year contradicts the
    flagged sibling, so the row is most likely a distinct mainstream
    work under a mis-keyed canonical_key, and hiding it would be the
    43-row hazard. The report states `hidden_now` per case so the two
    shapes are never confused.

Out of scope (named, not hidden): the "200-case" human task in the
plan is the 1.4 no_match metadata sample, not an adult-exposure case,
so it is not a row in this report.

Usage (report-only by default — read-only connection, writes nothing
except the report file when --out is given):

    python3 -S Fast_Fetch/adult_reconciliation.py <db.path> [--out report.json]
    python3 -S Fast_Fetch/adult_reconciliation.py <db.path> --assert
        # exit 1 unless every case is HIDDEN or QUARANTINED and every
        # HIDDEN case verifies hidden on its serving predicate

Stdlib only. The ledger derivation loads every post with a
canonical_key into memory (one grouped pass) — run detached on a
loaded box. Never run against a database a projection is writing.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import backfill_adult_key
import redact
from adult_residual_report import derive_residual

#: The five denylisted works the G1.1 evidence names as mainstream
#: titles contaminated by a flagged folded post. They stay hidden in
#: G1.1/G1.2; the Phase 1 fold must split them out, not leave them
#: hidden forever. Reason + next step are per-case, not a bucket.
CONTAMINATED_WORKS = {
    428085: "The Boys (2019) — mainstream series; a flagged folded post"
            " shares its work through a cross-key twin.",
    192213: "Akka (2026) — mainstream series; a flagged folded post"
            " shares its work through a cross-key twin.",
    2696: "Neighborhood (2025) — mainstream movie; a flagged folded"
          " post shares its work through a cross-key twin.",
    97532: "Love Aaj Kal (2009) — mainstream movie; a flagged folded"
           " post shares its work through a cross-key twin.",
    92165: "Madhoshi (2004) — mainstream movie; a flagged folded post"
           " shares its work through a cross-key twin.",
}

#: The Nov 8 audit baseline, for the accounting section (the live
#: numbers are derived beside them; the audit itself is history).
AUDIT_BASELINE = {"exposed_rows": 407, "agree_rows": 364,
                  "quarantine_rows": 43, "residual_identities": 1190}


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view')"
        " AND name = ?", (name,)).fetchone() is not None


def _work_visible_ids(conn, work_ids: list[int]) -> set[int]:
    """Denylisted works the v2 serving predicate still serves — expect {}."""
    if not work_ids:
        return set()
    marks = ",".join("?" for _ in work_ids)
    rows = conn.execute(
        f"SELECT id FROM cat_works w WHERE {redact.adult_work_clause('w')}"
        f" AND w.id IN ({marks})", work_ids).fetchall()
    return {int(r[0]) for r in rows}


def _post_visible_ids(conn, post_ids: list[int]) -> set[int]:
    """Residual posts the v1 serving predicate still serves — expect {}.

    Checked in chunks (SQLite's variable budget), one indexed lookup
    per post against the same predicate the API serves.
    """
    visible: set[int] = set()
    for i in range(0, len(post_ids), 400):
        chunk = post_ids[i:i + 400]
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT p.id FROM posts p"
            f" WHERE {redact.post_visibility_clause(conn, 'p')}"
            f" AND p.id IN ({marks})", chunk).fetchall()
        visible.update(int(r[0]) for r in rows)
    return visible


def build_report(conn) -> dict:
    """The full G1.3 reconciliation report (read-only)."""
    if not (_has_table(conn, "cat_works")
            and _has_table(conn, "cat_work_sites")):
        raise ValueError("no projection in this database — run catalog_v2.project() first")
    started = time.time()
    # classify_exposures reads rows by name (sqlite3.Row); restore the
    # caller's row factory on the way out.
    old_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return _build_report_rows(conn, started)
    finally:
        conn.row_factory = old_factory


def _build_report_rows(conn, started: float) -> dict:
    """The full G1.3 reconciliation report (read-only)."""
    cases: dict = {}

    def add_case(kind: str, case_id: int, **fields):
        key = (kind, case_id)
        if key not in cases:
            cases[key] = {"kind": kind, "id": case_id, **fields}
        return cases[key]

    # ── 1. The ledger derivation (agree / quarantine, per key) ──
    # The verdict is per KEY, all-rows-or-nothing: a row on a refused
    # key stays QUARANTINED even when it individually corroborates a
    # flagged sibling (a half-folded key is not a write this law
    # performs). The per-row agrees flag is detail only, never the
    # status.
    gate = backfill_adult_key.classify_exposures(conn)
    agree_keys = set(gate["agree_keys"])
    ledger_rows: dict = {}
    for key, verdicts in gate["verdicts"].items():
        for post_id, agrees, reason, _source in verdicts:
            ledger_rows[int(post_id)] = {
                "key": key, "agrees": bool(agrees), "reason": reason,
                "key_agrees": key in agree_keys}
    ledger_visible = _post_visible_ids(conn, sorted(ledger_rows))
    for post_id, info in sorted(ledger_rows.items()):
        if info["key_agrees"]:
            # An agree row is folded by the gate — hidden iff the serving
            # predicate hides it (flag, work flag, or denylist leg).
            hidden = post_id not in ledger_visible
            add_case("post", post_id,
                     title=None, status="HIDDEN" if hidden else "EXPOSED",
                     hidden_now=hidden,
                     mechanism="agreement-gated fold" if hidden else None,
                     reason=("corroborates a flagged sibling under key "
                             f"{info['key']}") if hidden else
                            ("agrees with a flagged sibling but the v1"
                             " predicate still serves it"),
                     next_step=None if hidden else
                             "investigate: agree-gated row still served")
        else:
            # A quarantine row is NOT auto-hidden: its title/year
            # contradicts the flagged sibling — or a sibling under the
            # same key does, so the whole key is refused
            # (all-rows-or-nothing) even when this row individually
            # corroborates. It is most likely a distinct mainstream work
            # under a mis-keyed canonical_key. It stays public for a
            # human — the deliberate bias.
            if info["agrees"]:
                why = ("key refused: a sibling under this key disagrees"
                       " with the flagged sibling, so the whole key"
                       " cannot fold (all-rows-or-nothing); this row"
                       " individually corroborates")
            else:
                why = ("agreement gate refused: "
                       f"{info['reason']} under key {info['key']};"
                       " most likely a distinct mainstream work under a"
                       " mis-keyed canonical_key")
            add_case("post", post_id,
                     title=None, status="QUARANTINED",
                     hidden_now=post_id not in ledger_visible,
                     mechanism=None,
                     reason=why,
                     next_step="human review: determine whether the"
                               " classification or the identity is wrong")

    # ── 2. The projection derivation: denylisted works + residual posts ──
    denylisted = [int(r[0]) for r in conn.execute(
        "SELECT work_id FROM adult_denylist ORDER BY work_id")]
    titles = {int(r[0]): r[1] for r in conn.execute(
        "SELECT id, title FROM cat_works WHERE id IN (%s)"
        % ",".join("?" for _ in denylisted), denylisted)} if denylisted else {}
    works_visible = _work_visible_ids(conn, denylisted)
    for wid in denylisted:
        if wid in CONTAMINATED_WORKS:
            add_case("work", wid,
                     title=titles.get(wid), status="QUARANTINED",
                     hidden_now=wid not in works_visible,
                     mechanism="denylist (G1.1)",
                     reason=CONTAMINATED_WORKS[wid],
                     next_step="Phase 1 fold: split the flagged folded"
                               " post out; do not leave hidden forever")
        else:
            hidden = wid not in works_visible
            add_case("work", wid,
                     title=titles.get(wid),
                     status="HIDDEN" if hidden else "EXPOSED",
                     hidden_now=hidden,
                     mechanism="denylist (G1.1)" if hidden else None,
                     reason="public work containing a flagged folded post",
                     next_step=None if hidden else
                             "investigate: denylisted work still served")
    residual = derive_residual(conn)
    residual_visible = _post_visible_ids(conn, sorted(residual))
    for pid, row in sorted(residual.items()):
        case = cases.get(("post", pid))
        if case is not None and case["status"] == "QUARANTINED":
            # A ledger-quarantined row that is ALSO residual: the v1
            # predicate hides it (work flag), but the identity question
            # stands — it stays quarantined, now hidden.
            case["hidden_now"] = pid not in residual_visible
            case["mechanism"] = (case.get("mechanism")
                                 or "+".join(row["mechanisms"]))
            continue
        hidden = pid not in residual_visible
        add_case("post", pid,
                 title=row["title"], status="HIDDEN" if hidden else "EXPOSED",
                 hidden_now=hidden,
                 mechanism="+".join(row["mechanisms"]) if hidden else None,
                 reason=(f"folded into non-public work(s) "
                         f"{row['work_ids']}") if hidden else
                        "residual post the v1 predicate still serves",
                 next_step=None if hidden else
                         "investigate: residual post still served")

    case_list = [cases[k] for k in sorted(cases)]
    by_status: dict = {}
    for case in case_list:
        by_status[case["status"]] = by_status.get(case["status"], 0) + 1
    exposed = [c for c in case_list if c["status"] == "EXPOSED"]
    quarantined_visible = [c for c in case_list
                           if c["status"] == "QUARANTINED"
                           and not c["hidden_now"]]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "gate": "G1.3",
        "audit_baseline": AUDIT_BASELINE,
        "ledger_derivation": {
            "exposed_keys": gate["exposed_keys"],
            "exposed_rows": gate["exposed_rows"],
            "agree_keys": len(gate["agree_keys"]),
            "agree_rows": gate["agree_rows"],
            "quarantine_keys": len(gate["quarantine_keys"]),
            "quarantine_rows": gate["quarantine_rows"],
        },
        "denylist_works": len(denylisted),
        "contaminated_works": sorted(CONTAMINATED_WORKS),
        "residual_posts": len(residual),
        "cases": len(case_list),
        "by_status": by_status,
        "exposed_cases": len(exposed),
        "exposed_case_ids": [(c["kind"], c["id"]) for c in exposed][:50],
        "quarantined_still_visible": len(quarantined_visible),
        "quarantined_still_visible_ids":
            [(c["kind"], c["id"]) for c in quarantined_visible][:50],
        "cases_detail": case_list,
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
    print(f"[i] {db_path}: cases {report['cases']:,}")
    print(f"[i] ledger derivation: exposed rows"
          f" {report['ledger_derivation']['exposed_rows']:,}"
          f" (agree {report['ledger_derivation']['agree_rows']:,},"
          f" quarantine {report['ledger_derivation']['quarantine_rows']:,})"
          f" — audit baseline 407 = 364 agree + 43 quarantine")
    print(f"[i] denylist works: {report['denylist_works']:,}"
          f" (contaminated {len(report['contaminated_works'])});"
          f" residual posts: {report['residual_posts']:,}")
    for status, count in sorted(report["by_status"].items()):
        print(f"[i]   {status}: {count:,}")
    print(f"[i] quarantined but still publicly visible (deliberate:"
          f" agreement-gate refusals stay public for a human):"
          f" {report['quarantined_still_visible']:,}")
    if report["exposed_cases"]:
        print(f"[!] {report['exposed_cases']:,} case(s) are EXPOSED —"
              f" neither hidden nor quarantined:"
              f" {report['exposed_case_ids']}")
    else:
        print("[✓] every case is HIDDEN or explicitly QUARANTINED")
    if out is not None:
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False)
                       + "\n", encoding="utf-8")
        print(f"[i] report written: {out} ({out.stat().st_size:,} bytes)")
    if check:
        if report["exposed_cases"] != 0:
            print("[!] --assert FAILED:"
                  f" {report['exposed_cases']:,} exposed case(s)",
                  file=sys.stderr)
            return 1
        print("[✓] --assert passed: no case unaccounted for")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="G1.3 reconciliation: every previously exposed case"
                    " as HIDDEN or explicitly QUARANTINED; --assert fails"
                    " unless no case is unaccounted for.")
    parser.add_argument("db", type=Path, help="catalog database path")
    parser.add_argument("--out", type=Path, default=None,
                        help="write the per-case JSON report here")
    parser.add_argument("--assert", dest="check", action="store_true",
                        help="exit 1 unless every case is HIDDEN or"
                             " explicitly QUARANTINED")
    args = parser.parse_args(argv)
    return run_report(args.db, out=args.out, check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
