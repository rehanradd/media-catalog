#!/usr/bin/env python3
"""Orphan sweep — merge or delete cat_works rows the projector no longer computes.

An orphan is a ``cat_works`` row whose ``work_key`` the incremental projector
no longer derives from the ledger (``project(reset=False)`` never deletes
works, and a re-keyed post's prints are re-inserted under the NEW work, never
moved — so the old work keeps stale release/link rows). The data gate of
2026-12-06 measured 5,340 of them: 4,548 fold leftovers, 786 key twins,
6 conflicts.

Identity rules (plan v2.2 §1.2, applied to the CURRENT schema — there is no
minted ``wid`` and no ``wid_alias`` table yet, so identity is the integer
``id`` + ``work_key`` UNIQUE):
  * resolve everything by ``work_key``, NEVER by a stored id: the
    ``dedup_fold_journal.survivor_id`` is stale in 100% of cases (a
    ``reset=True`` projection re-allocates every ``cat_*`` id). The stable
    reference is ``survivor_work_key``.
  * a merge retires one work row; the survivor keeps every print/link it
    already holds, and re-points the ones it lacks.
  * NEVER auto-merge two distinct works when their metadata/IDs conflict
    without flagging for review (the collision rule).
  * reversibility: every mutation is preceded by a rollback archive (full
    before-images of every deleted/updated row) + a journal row in
    ``orphan_sweep_journal`` (merged_work_id → survivor_work_id, rule,
    swept_at, rollback_path). ``rollback()`` restores the archive exactly.

Print identity: a print is identified by its FULL signature
(label, source_site, origin_url, coverage_type, season_number, resolution,
source_tag, codec, size_bytes, episode_range) — the projector's print key.
A print whose full signature differs but whose STABLE identity
(label, source_site, origin_url) the survivor already holds is descriptor
drift (the same raw release re-described by a newer projector), NOT new
content: the orphan print is deleted and its links are re-pointed to the
survivor's print only where the survivor lacks that ledger link.

Usage:
    python3 -S Fast_Fetch/orphan_sweep.py --db PATH --orphans IDS.txt \\
        [--backup BACKUP.db] [--apply] [--report REPORT.json]
    Default is a dry run: classify + plan, write the report, change nothing.
    --apply refuses without a --backup whose page_count and table counts
    match the live DB exactly (the gate backup, enforced in code).
    python3 -S Fast_Fetch/orphan_sweep.py --db PATH --rollback ARCHIVE.jsonl
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.resolve()))

from catalog_v2 import fold_journal_remap, normalize_title, work_family  # noqa: E402
from catalog_v2 import work_key_for, work_type_for  # noqa: E402

JOURNAL_DDL = """CREATE TABLE IF NOT EXISTS orphan_sweep_journal (
    merged_work_id INTEGER NOT NULL,
    survivor_work_id INTEGER,
    merged_work_key TEXT NOT NULL,
    survivor_work_key TEXT,
    rule TEXT NOT NULL,
    swept_at REAL NOT NULL,
    rollback_path TEXT NOT NULL,
    PRIMARY KEY (merged_work_id)
)"""

# Every table that carries a work_id (from catalog_v2.ensure_schema).
WORK_ID_TABLES = (
    "cat_work_aliases", "cat_work_sites", "cat_seasons", "cat_episodes",
    "cat_parts", "cat_releases", "cat_links", "cat_entitlements",
    "cat_review_queue", "cat_media_segments",
)
COUNT_TABLES = ("posts", "download_sources", "cat_works", "cat_releases", "cat_links")
MAX_CHAIN = 5  # plan §1.2: alias depth 5 is an alarm, not routine operation.


def print_sig(row) -> tuple:
    """Full print signature — the projector's print key (minus work_id)."""
    return (
        str(row["label"] or "").strip().casefold(),
        str(row["source_site"] or ""),
        str(row["origin_url"] or ""),
        str(row["coverage_type"] or ""),
        int(row["season_number"]) if row["season_number"] is not None else 0,
        str(row["resolution"] or ""),
        str(row["source_tag"] or ""),
        str(row["codec"] or ""),
        int(row["size_bytes"] or 0),
        str(row["episode_range"] or ""),
    )


def stable_sig(row) -> tuple:
    """Stable print identity — immune to descriptor drift."""
    return (
        str(row["label"] or "").strip().casefold(),
        str(row["source_site"] or ""),
        str(row["origin_url"] or ""),
    )


def live_counts(conn) -> dict:
    out = {"page_count": conn.execute("PRAGMA page_count").fetchone()[0]}
    for table in COUNT_TABLES:
        out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return out


def ensure_journal(conn) -> None:
    conn.execute(JOURNAL_DDL)


def _chunked(seq, n=500):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def classify(conn, orphan_ids):
    """Classify every orphan work id. Read-only.

    Returns a list of records: {id, class, target, ...} where class is one
    of fold / id_upgrade / key_twin / conflict / new_posts / stale_empty /
    stale_content / unknown / missing_row, and target is the live survivor
    work id for the merge classes (None otherwise).
    """
    conn.row_factory = sqlite3.Row
    orphan_set = set(orphan_ids)
    journal = {r["merged_work_key"]: dict(r) for r in
               conn.execute("SELECT * FROM dedup_fold_journal")} if _has_table(conn, "dedup_fold_journal") else {}
    remap = fold_journal_remap(conn)

    live_by_key, live_by_imdb, live_by_tmdb, live_by_fam, live_by_id = {}, {}, {}, {}, {}
    for r in conn.execute(
            "SELECT id, work_key, title, year, work_type, imdb_id, tmdb_id, is_18_plus FROM cat_works"):
        if r["id"] in orphan_set:
            continue
        d = dict(r)
        live_by_key[d["work_key"]] = d
        live_by_id[d["id"]] = d
        if d["imdb_id"]:
            live_by_imdb.setdefault(str(d["imdb_id"]), []).append(d)
        if d["tmdb_id"] not in (None, "", 0):
            live_by_tmdb.setdefault(str(d["tmdb_id"]), []).append(d)
        fam = work_family(d["work_type"] or "unknown")
        live_by_fam.setdefault((normalize_title(d["title"] or ""), d["year"], fam), []).append(d)

    works = {}
    for ids in _chunked(sorted(orphan_set)):
        for r in conn.execute(
                f"SELECT * FROM cat_works WHERE id IN ({','.join('?' * len(ids))})", ids):
            works[r["id"]] = dict(r)
    counts = {}
    for ids in _chunked(sorted(orphan_set)):
        ph = ",".join("?" * len(ids))
        for r in conn.execute(
                f"SELECT work_id, COUNT(*) n, COALESCE(SUM(streamable_count),0) s,"
                f" COALESCE(SUM(downloadable_count),0) d FROM cat_releases"
                f" WHERE work_id IN ({ph}) GROUP BY work_id", ids):
            counts.setdefault(r["work_id"], {})["releases"] = (r["n"], r["s"], r["d"])
        for r in conn.execute(
                f"SELECT work_id, COUNT(*) n, SUM(CASE WHEN state='active' THEN 1 ELSE 0 END) a"
                f" FROM cat_links WHERE work_id IN ({ph}) GROUP BY work_id", ids):
            counts.setdefault(r["work_id"], {})["links"] = (r["n"], r["a"])

    sites = {}
    if _has_table(conn, "cat_work_sites"):
        for ids in _chunked(sorted(orphan_set)):
            ph = ",".join("?" * len(ids))
            for r in conn.execute(
                    f"SELECT work_id, post_id FROM cat_work_sites WHERE work_id IN ({ph})", ids):
                sites.setdefault(r["work_id"], set()).add(r["post_id"])
    all_post_ids = sorted({p for s in sites.values() for p in s})
    post_key = {}
    for ids in _chunked(all_post_ids):
        ph = ",".join("?" * len(ids))
        for r in conn.execute(
                f"SELECT id, clean_title, title, year, content_type, is_animated,"
                f" imdb_id, tmdb_id FROM posts WHERE id IN ({ph})", ids):
            title = r["clean_title"] or r["title"] or "Unknown"
            wtype = work_type_for(r["content_type"] or "movie", int(r["is_animated"] or 0), title)
            key = work_key_for(title, r["year"], wtype, r["imdb_id"] or "", r["tmdb_id"])
            post_key[r["id"]] = remap.get(key, key)

    def raw_states(work_id):
        rows = conn.execute(
            "SELECT ds.status, COUNT(*) n FROM cat_links cl"
            " JOIN download_sources ds ON ds.id = cl.ledger_link_id"
            " WHERE cl.work_id = ? GROUP BY ds.status", (work_id,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def resolve_fold_target(wkey, depth=0):
        """Journal survivor by KEY, following the chain if the survivor is
        itself an orphan. Returns (live_work_id or None, chain)."""
        chain = []
        key = wkey
        while depth < MAX_CHAIN:
            j = journal.get(key)
            if j is None:
                return None, chain
            skey = j["survivor_work_key"]
            chain.append(skey)
            live = live_by_key.get(skey)
            if live is not None:
                return live["id"], chain
            # Survivor key is not live: is it another orphan's key?
            orphan_row = works.get(_orphan_id_for_key(works, skey))
            if orphan_row is None:
                return None, chain  # survivor key has no work at all
            key = skey
            depth += 1
        return None, chain  # depth alarm: chain longer than 5

    records = []
    for wid in sorted(orphan_set):
        w = works.get(wid)
        if w is None:
            records.append({"id": wid, "class": "missing_row", "target": None})
            continue
        c = counts.get(wid, {})
        rel = c.get("releases", (0, 0, 0))
        lnk = c.get("links", (0, 0))
        rec = {"id": wid, "work_key": w["work_key"], "title": w["title"], "year": w["year"],
               "work_type": w["work_type"], "is_18_plus": w["is_18_plus"],
               "imdb_id": w["imdb_id"], "tmdb_id": w["tmdb_id"],
               "identity_suspect": w["identity_suspect"],
               "releases": rel[0], "streamable": rel[1], "downloadable": rel[2],
               "links": lnk[0], "active_links": lnk[1],
               "site_posts": len(sites.get(wid, ()))}
        targets = {}
        for pid in sites.get(wid, ()):
            k = post_key.get(pid)
            if k is None:
                targets["<post gone>"] = targets.get("<post gone>", 0) + 1
            elif k in live_by_key:
                t = live_by_key[k]["id"]
                targets[t] = targets.get(t, 0) + 1
            else:
                targets[f"<no live work: {k}>"] = targets.get(f"<no live work: {k}>", 0) + 1
        rec["post_targets"] = {str(k): v for k, v in targets.items()}
        live_targets = sorted(t for t in targets if isinstance(t, int))

        id_twins = []
        if w["imdb_id"]:
            id_twins += [x["id"] for x in live_by_imdb.get(str(w["imdb_id"]), [])]
        if w["tmdb_id"] not in (None, "", 0):
            id_twins += [x["id"] for x in live_by_tmdb.get(str(w["tmdb_id"]), [])]
        id_twins = sorted(set(id_twins))
        fam = work_family(w["work_type"] or "unknown")
        fam_twins = sorted({x["id"] for x in live_by_fam.get(
            (normalize_title(w["title"] or ""), w["year"], fam), [])})
        rec["id_twins"] = id_twins
        rec["fam_twins"] = fam_twins
        j = journal.get(w["work_key"])
        rec["fold_survivor_key"] = (j["survivor_work_key"] if j else None)
        rec["fold_rule"] = (j["rule"] if j else None)

        twin_rows = [live_by_id[t] for t in set(id_twins + fam_twins) if t in live_by_id]
        conflict = any(
            (w["imdb_id"] and tw["imdb_id"] and str(w["imdb_id"]) != str(tw["imdb_id"]))
            or (w["tmdb_id"] not in (None, "", 0) and tw["tmdb_id"] not in (None, "", 0)
                and str(w["tmdb_id"]) != str(tw["tmdb_id"]))
            for tw in twin_rows)

        if j is not None:
            target, chain = resolve_fold_target(w["work_key"])
            rec["fold_chain"] = chain
            # The fold's premise is contradicted when the orphan's surviving
            # posts compute to a DIFFERENT live work than the journal
            # survivor: two candidate survivors -> human review, never a
            # blind merge (the Monkey King 2014 case: journal says
            # imdb:tt1867084, the post now carries imdb:tt1717715).
            if live_targets and target is not None and target not in live_targets:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = "post-trace disagrees with fold journal"
            elif target is None:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = "fold chain unresolved (depth or missing survivor)"
            else:
                rec["class"] = "fold"
                rec["target"] = target
        elif conflict:
            rec["class"] = "conflict"
            rec["target"] = None
            rec["conflict_reason"] = "twin ids disagree"
        elif id_twins:
            if len(id_twins) == 1:
                rec["class"] = "id_upgrade"
                rec["target"] = id_twins[0]
            else:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = "multiple id twins"
        elif fam_twins:
            if len(fam_twins) == 1:
                rec["class"] = "key_twin"
                rec["target"] = fam_twins[0]
            else:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = "multiple family twins"
        elif live_targets:
            if len(set(live_targets)) == 1:
                rec["class"] = "key_twin"
                rec["target"] = live_targets[0]
            else:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = "posts point at multiple live works"
        elif any(str(k).startswith("<no live work") for k in targets):
            rec["class"] = "new_posts"
            rec["target"] = None
        elif rel[0] == 0 and lnk[0] == 0:
            rec["class"] = "stale_empty"
            rec["target"] = None
        else:
            states = raw_states(wid)
            rec["raw_link_states"] = states
            # Delete only when every raw link is proven dead/expired (or the
            # links dangle with no raw row at all). An active — or never
            # probed (unchecked) — raw link means playable content may exist.
            live_raw = [s for s in states if s not in ("dead", "expired")]
            if live_raw:
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = f"raw links not proven dead: {live_raw}"
            else:
                rec["class"] = "stale_content"
                rec["target"] = None
        # Adult-flag agreement (AGENTS.md adult law): a merge must not change
        # public visibility silently. A flagged orphan into an unflagged
        # survivor would serve flagged content publicly; an unflagged orphan
        # into a flagged survivor would hide currently-public content (the
        # G1.3 adult-fold decision, evidence-based, not this sweep's). Both
        # directions go to human review.
        if rec.get("class") in ("fold", "id_upgrade", "key_twin") and rec.get("target"):
            surv = live_by_id.get(rec["target"])
            if surv is not None and int(w["is_18_plus"] or 0) != int(surv["is_18_plus"] or 0):
                rec["class"] = "conflict"
                rec["target"] = None
                rec["conflict_reason"] = (
                    f"adult-flag disagreement: orphan={w['is_18_plus']} "
                    f"survivor={surv['is_18_plus']}")
        records.append(rec)
    return records


def _orphan_id_for_key(works, key):
    for wid, w in works.items():
        if w["work_key"] == key:
            return wid
    return None


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# ── Planning ─────────────────────────────────────────────────────────────────

def _load_prints(conn, work_id):
    rows = conn.execute(
        "SELECT * FROM cat_releases WHERE work_id = ? ORDER BY id", (work_id,)).fetchall()
    return [dict(r) for r in rows]


def _load_links_by_release(conn, work_id):
    out = {}
    for r in conn.execute(
            "SELECT * FROM cat_links WHERE work_id = ? ORDER BY id", (work_id,)):
        out.setdefault(r["release_id"], []).append(dict(r))
    return out


def _count_where(conn, table, column, value):
    if not _has_table(conn, table):
        return 0
    return conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (value,)).fetchone()[0]


def plan(conn, records):
    """Build the mutation plan from classification records. Read-only.

    Returns a JSON-serializable plan: per-orphan actions, review items,
    totals, and the live-counts snapshot the apply pre-flight checks.
    """
    conn.row_factory = sqlite3.Row
    actions, review = [], []
    totals = {"orphans": 0, "merged": 0, "deleted": 0, "review": 0,
              "prints_repoint": 0, "prints_delete": 0,
              "links_repoint": 0, "links_delete": 0, "links_deduped": 0,
              "works_delete": 0}
    survivor_before = {}
    # (release_id, url) pairs each survivor will hold after the apply,
    # keyed by survivor work id. Seeded from the survivor's current links
    # and extended as re-points are planned, so a second orphan merging
    # into the same survivor dedupes against the first one's re-points too.
    survivor_url_sets = {}
    for rec in records:
        cls = rec["class"]
        if cls in ("conflict", "new_posts", "unknown", "missing_row"):
            review.append({"id": rec["id"], "class": cls,
                           "work_key": rec.get("work_key"),
                           "reason": rec.get("conflict_reason", "needs human review")})
            totals["review"] += 1
            continue
        totals["orphans"] += 1
        target = rec.get("target")
        act = {"id": rec["id"], "class": cls, "work_key": rec.get("work_key"),
               "target": target, "survivor_key": None,
               "prints": [], "links": [], "derived": {},
               "review_moved": 0}
        if target is not None:
            totals["merged"] += 1
            srow = conn.execute("SELECT work_key FROM cat_works WHERE id = ?", (target,)).fetchone()
            act["survivor_key"] = srow["work_key"] if srow else None
            if target not in survivor_before:
                survivor_before[target] = {
                    "prints": conn.execute(
                        "SELECT COUNT(*) FROM cat_releases WHERE work_id = ?", (target,)).fetchone()[0],
                    "links": conn.execute(
                        "SELECT COUNT(*) FROM cat_links WHERE work_id = ?", (target,)).fetchone()[0],
                }
            # Survivor print indexes.
            sprints = _load_prints(conn, target)
            s_full = {print_sig(p): p["id"] for p in sprints}
            s_stable = {}
            for p in sprints:
                s_stable.setdefault(stable_sig(p), []).append(p["id"])
            s_links = _load_links_by_release(conn, target)
            s_ledgers = {}
            for rid, links in s_links.items():
                s_ledgers[rid] = {l["ledger_link_id"] for l in links}
            url_set = survivor_url_sets.setdefault(target, set())
            for rid, links in s_links.items():
                for l in links:
                    if l.get("url") is not None:
                        url_set.add((rid, l["url"]))
            # Orphan prints: duplicate / drift / genuine.
            for p in _load_prints(conn, rec["id"]):
                fs, ss = print_sig(p), stable_sig(p)
                if fs in s_full:
                    spid = s_full[fs]
                    disp = "delete"
                elif ss in s_stable:
                    spid = s_stable[ss][0]
                    disp = "delete"  # descriptor drift, not new content
                else:
                    spid = None
                    disp = "repoint"
                act["prints"].append({"id": p["id"], "disposition": disp,
                                      "survivor_release_id": spid})
                if disp == "repoint":
                    totals["prints_repoint"] += 1
                else:
                    totals["prints_delete"] += 1
            # Orphan links.
            o_links = _load_links_by_release(conn, rec["id"])
            pmap = {x["id"]: x for x in act["prints"]}
            for rid, links in o_links.items():
                p = pmap[rid]
                for l in links:
                    if p["disposition"] == "repoint":
                        spid = rid
                        ledger_dup = False
                    else:
                        spid = p["survivor_release_id"]
                        ledger_dup = l["ledger_link_id"] in s_ledgers.get(spid, set())
                    if ledger_dup:
                        act["links"].append({"id": l["id"], "disposition": "delete",
                                            "survivor_release_id": spid})
                        totals["links_delete"] += 1
                    elif l.get("url") is not None and (spid, l["url"]) in url_set:
                        # The survivor's print already holds this file URL
                        # under a different raw link: re-pointing would
                        # violate UNIQUE(cat_links.release_id, url) at apply
                        # time (the 2026-12-06 apply failure — the plan only
                        # compared ledger_link_ids, so the dry-run could not
                        # see it). Drop the duplicate instead of re-pointing
                        # it; the survivor keeps its copy. Counted separately
                        # from links_delete so the gate report shows how many
                        # re-points the collision class would have broken.
                        act["links"].append({"id": l["id"], "disposition": "delete",
                                            "survivor_release_id": spid})
                        totals["links_deduped"] += 1
                    else:
                        act["links"].append({"id": l["id"], "disposition": "repoint",
                                            "survivor_release_id": spid})
                        totals["links_repoint"] += 1
                        if l.get("url") is not None:
                            url_set.add((spid, l["url"]))
            # Review rows move to the survivor (id-keyed, safe to revert).
            if _has_table(conn, "cat_review_queue"):
                act["review_moved"] = _count_where(conn, "cat_review_queue", "work_id", rec["id"])
        else:
            totals["deleted"] += 1
            # Stale work: everything under it goes (prints + links + derived).
            for p in _load_prints(conn, rec["id"]):
                act["prints"].append({"id": p["id"], "disposition": "delete",
                                      "survivor_release_id": None})
                totals["prints_delete"] += 1
            for rid, links in _load_links_by_release(conn, rec["id"]).items():
                for l in links:
                    act["links"].append({"id": l["id"], "disposition": "delete",
                                         "survivor_release_id": None})
                    totals["links_delete"] += 1
        # Derived rows under the orphan (deleted; the projector regenerates
        # the survivor's from its prints on the next run). Aliases are in
        # this set too: they die with the orphan and are re-derived.
        for table in ("cat_work_aliases", "cat_work_sites", "cat_seasons", "cat_episodes",
                      "cat_parts", "cat_entitlements", "cat_media_segments"):
            n = _count_where(conn, table, "work_id", rec["id"])
            if n:
                act["derived"][table] = n
        if _has_table(conn, "cat_release_episodes"):
            ids = [x["id"] for x in act["prints"]]
            n = 0
            for chunk in _chunked(ids):
                n += conn.execute(
                    f"SELECT COUNT(*) FROM cat_release_episodes WHERE release_id IN"
                    f" ({','.join('?' * len(chunk))})", chunk).fetchone()[0]
            if n:
                act["derived"]["cat_release_episodes"] = n
        if _has_table(conn, "cat_link_evidence"):
            lids = [x["id"] for x in act["links"] if x["disposition"] == "delete"]
            n = 0
            for chunk in _chunked(lids):
                n += conn.execute(
                    f"SELECT COUNT(*) FROM cat_link_evidence WHERE link_id IN"
                    f" ({','.join('?' * len(chunk))})", chunk).fetchone()[0]
            if n:
                act["derived"]["cat_link_evidence"] = n
        totals["works_delete"] += 1
        actions.append(act)
    return {"created_at": time.time(), "live_counts": live_counts(conn),
            "survivor_before": {str(k): v for k, v in survivor_before.items()},
            "actions": actions, "review": review, "totals": totals}


# ── Apply / rollback ─────────────────────────────────────────────────────────

def _snapshot_row(conn, table, pk_value, pk="id"):
    row = conn.execute(f"SELECT * FROM {table} WHERE {pk} = ?", (pk_value,)).fetchone()
    return dict(row) if row is not None else None


def _write_archive_line(fh, obj):
    fh.write(json.dumps(obj) + "\n")


def _append_archive_line(path, obj):
    """Append one line to the rollback archive after apply_plan flushed it.

    Safe only because apply_plan writes every pre-planned before-image and
    flushes before the mutation loop, and writes nothing more to the file
    while mutations run — so an append lands after all of them, in order.
    """
    with open(path, "a", encoding="utf-8") as fh:
        _write_archive_line(fh, obj)


def _dedupe_link(conn, link_id, rollback_path):
    """Delete a link that duplicates a URL the survivor already holds, and
    archive the full row (plus its evidence rows) so rollback() restores it.

    The archive's pre-written entry for this link says "update" — it was
    planned as a re-point. This compensating "delete" entry is appended
    after it, so on rollback (reverse order) the row is re-inserted first
    and the earlier "update" then sets the same work/release ids: a no-op
    that leaves the restored row exact."""
    row = conn.execute("SELECT * FROM cat_links WHERE id = ?", (link_id,)).fetchone()
    if row is not None:
        _append_archive_line(rollback_path, {"op": "delete", "table": "cat_links",
                                             "row": dict(row)})
    if _has_table(conn, "cat_link_evidence"):
        for er in conn.execute("SELECT * FROM cat_link_evidence WHERE link_id = ?",
                               (link_id,)):
            _append_archive_line(rollback_path, {"op": "delete", "table": "cat_link_evidence",
                                                 "row": dict(er)})
        conn.execute("DELETE FROM cat_link_evidence WHERE link_id = ?", (link_id,))
    conn.execute("DELETE FROM cat_links WHERE id = ?", (link_id,))


def apply_plan(conn, plan, *, backup_path, rollback_path):
    """Apply a plan. Refuses without a matching backup; writes the rollback
    archive BEFORE any mutation; one transaction; post-checks before commit.
    Returns a report dict. Raises ValueError on any pre/post-check failure.
    """
    conn.row_factory = sqlite3.Row
    if not backup_path or not Path(backup_path).is_file():
        raise ValueError("refusing to apply: no --backup file given (backup first)")
    bconn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        b_counts = {"page_count": bconn.execute("PRAGMA page_count").fetchone()[0]}
        for table in COUNT_TABLES:
            b_counts[table] = bconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        bconn.close()
    live_now = live_counts(conn)
    planned = plan["live_counts"]
    if b_counts != planned or live_now != planned:
        raise ValueError(
            "refusing to apply: counts moved since the plan was built\n"
            f"  planned: {planned}\n  backup:  {b_counts}\n  live:    {live_now}")
    ensure_journal(conn)
    now = time.time()
    archive = open(rollback_path, "w", encoding="utf-8")
    try:
        _write_archive_line(archive, {"op": "header", "created_at": now,
                                      "backup": str(backup_path),
                                      "live_counts": planned,
                                      "plan_totals": plan["totals"]})
        # Capture before-images for every row the plan touches.
        for act in plan["actions"]:
            oid, target = act["id"], act["target"]
            work = _snapshot_row(conn, "cat_works", oid)
            if work is not None:
                _write_archive_line(archive, {"op": "delete", "table": "cat_works", "row": work})
            for p in act["prints"]:
                row = _snapshot_row(conn, "cat_releases", p["id"])
                if row is None:
                    continue
                if p["disposition"] == "delete":
                    _write_archive_line(archive, {"op": "delete", "table": "cat_releases", "row": row})
                else:
                    _write_archive_line(archive, {"op": "update", "table": "cat_releases",
                                                  "id": p["id"], "before": {"work_id": row["work_id"]}})
            for l in act["links"]:
                row = _snapshot_row(conn, "cat_links", l["id"])
                if row is None:
                    continue
                if l["disposition"] == "delete":
                    _write_archive_line(archive, {"op": "delete", "table": "cat_links", "row": row})
                else:
                    _write_archive_line(archive, {"op": "update", "table": "cat_links",
                                                  "id": l["id"],
                                                  "before": {"work_id": row["work_id"],
                                                             "release_id": row["release_id"]}})
            for table in ("cat_work_sites", "cat_seasons", "cat_episodes", "cat_parts",
                          "cat_media_segments", "cat_review_queue"):
                if not _has_table(conn, table):
                    continue
                for r in conn.execute(f"SELECT * FROM {table} WHERE work_id = ?", (oid,)):
                    d = dict(r)
                    if table == "cat_review_queue" and target is not None:
                        _write_archive_line(archive, {"op": "update", "table": table,
                                                      "id": d["id"], "before": {"work_id": d["work_id"],
                                                                                "release_id": d.get("release_id")}})
                    else:
                        _write_archive_line(archive, {"op": "delete", "table": table, "row": d})
            # Aliases are NOT moved: the projector regenerates the survivor's
            # from its posts on the next run, and a composite-keyed move
            # cannot be rolled back unambiguously. Recorded as plain deletes.
            if _has_table(conn, "cat_work_aliases"):
                for r in conn.execute("SELECT * FROM cat_work_aliases WHERE work_id = ?", (oid,)):
                    _write_archive_line(archive, {"op": "delete", "table": "cat_work_aliases",
                                                  "row": dict(r)})
            # Entitlements: rows on re-pointed prints move with the print
            # (update); every other row under the orphan dies (delete).
            # Recorded separately — never both for the same row.
            repointed = {p["id"] for p in act["prints"] if p["disposition"] == "repoint"}
            if _has_table(conn, "cat_entitlements"):
                for r in conn.execute("SELECT * FROM cat_entitlements WHERE work_id = ?", (oid,)):
                    d = dict(r)
                    if d.get("release_id") in repointed:
                        _write_archive_line(archive, {"op": "update", "table": "cat_entitlements",
                                                      "id": d["id"], "before": {"work_id": d["work_id"]}})
                    else:
                        _write_archive_line(archive, {"op": "delete", "table": "cat_entitlements",
                                                      "row": d})
            # Release-episode + link-evidence rows for deleted prints/links.
            del_prints = [p["id"] for p in act["prints"] if p["disposition"] == "delete"]
            del_links = [l["id"] for l in act["links"] if l["disposition"] == "delete"]
            for chunk in _chunked(del_prints):
                for r in conn.execute(
                        f"SELECT * FROM cat_release_episodes WHERE release_id IN"
                        f" ({','.join('?' * len(chunk))})", chunk):
                    _write_archive_line(archive, {"op": "delete", "table": "cat_release_episodes",
                                                  "row": dict(r)})
            for chunk in _chunked(del_links):
                for r in conn.execute(
                        f"SELECT * FROM cat_link_evidence WHERE link_id IN"
                        f" ({','.join('?' * len(chunk))})", chunk):
                    _write_archive_line(archive, {"op": "delete", "table": "cat_link_evidence",
                                                  "row": dict(r)})
        archive.flush()
        # ── Mutations, one transaction ──
        conn.execute("BEGIN IMMEDIATE")
        try:
            deduped_total = 0
            for act in plan["actions"]:
                deduped_total += _apply_action(conn, act, now, rollback_path)
            if deduped_total:
                # Links the plan marked as re-points but that duplicated a
                # URL the survivor already held: they were deleted, not
                # re-pointed. (Normally plan() dedupes these in advance;
                # this is the safety net for a plan that missed one.)
                plan["totals"]["links_repoint"] -= deduped_total
                plan["totals"]["links_deduped"] = (
                    plan["totals"].get("links_deduped", 0) + deduped_total)
            _post_checks(conn, plan)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        archive.close()
    return {"applied": len(plan["actions"]), "review": len(plan["review"]),
            "totals": plan["totals"], "rollback": str(rollback_path),
            "live_counts_after": live_counts(conn)}


def _apply_action(conn, act, now, rollback_path):
    """Apply one action. Returns the number of links deduped at apply time
    (re-points that turned out to duplicate a URL the survivor already
    held — see the collision check below)."""
    oid, target = act["id"], act["target"]
    pmap = {p["id"]: p for p in act["prints"]}
    deduped = 0
    # Prints first (links reference them).
    for p in act["prints"]:
        if p["disposition"] == "repoint":
            conn.execute("UPDATE cat_releases SET work_id = ? WHERE id = ?", (target, p["id"]))
        else:
            conn.execute("DELETE FROM cat_release_episodes WHERE release_id = ?", (p["id"],))
            conn.execute("DELETE FROM cat_releases WHERE id = ?", (p["id"],))
    for l in act["links"]:
        if l["disposition"] == "repoint":
            row = conn.execute("SELECT url FROM cat_links WHERE id = ?", (l["id"],)).fetchone()
            url = row[0] if row else None
            clash = None
            if url is not None:
                clash = conn.execute(
                    "SELECT id FROM cat_links WHERE release_id = ? AND url = ? AND id != ?",
                    (l["survivor_release_id"], url, l["id"])).fetchone()
            if clash is not None:
                # The survivor's print already holds this file URL under a
                # different raw link: the re-point would violate
                # UNIQUE(cat_links.release_id, url) (the 2026-12-06 apply
                # failure). Drop the duplicate instead — the survivor keeps
                # its copy. The disposition is flipped in the in-memory plan
                # so _post_checks (which counts dispositions) stays honest.
                _dedupe_link(conn, l["id"], rollback_path)
                l["disposition"] = "delete"
                deduped += 1
            else:
                conn.execute("UPDATE cat_links SET work_id = ?, release_id = ? WHERE id = ?",
                             (target, l["survivor_release_id"], l["id"]))
        else:
            conn.execute("DELETE FROM cat_link_evidence WHERE link_id = ?", (l["id"],))
            conn.execute("DELETE FROM cat_links WHERE id = ?", (l["id"],))
    # Entitlements on re-pointed prints move; the rest under the orphan die.
    for p in act["prints"]:
        if p["disposition"] == "repoint":
            conn.execute("UPDATE cat_entitlements SET work_id = ? WHERE release_id = ?",
                         (target, p["id"]))
    conn.execute("DELETE FROM cat_entitlements WHERE work_id = ?", (oid,))
    # Derived rows under the orphan go (the projector regenerates the
    # survivor's from its prints on the next run).
    for table in ("cat_work_sites", "cat_seasons", "cat_episodes", "cat_parts",
                  "cat_media_segments"):
        if _has_table(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE work_id = ?", (oid,))
    # Aliases die with the orphan (the projector regenerates the survivor's
    # from its posts on the next run); review rows move to the survivor.
    if _has_table(conn, "cat_work_aliases"):
        conn.execute("DELETE FROM cat_work_aliases WHERE work_id = ?", (oid,))
    if _has_table(conn, "cat_review_queue"):
        if target is not None:
            for r in conn.execute(
                    "SELECT id, release_id FROM cat_review_queue WHERE work_id = ?", (oid,)).fetchall():
                new_rel = r["release_id"]
                if new_rel is not None and new_rel in pmap:
                    p = pmap[new_rel]
                    new_rel = p["survivor_release_id"] if p["disposition"] == "delete" else new_rel
                conn.execute("UPDATE cat_review_queue SET work_id = ?, release_id = ? WHERE id = ?",
                             (target, new_rel, r["id"]))
        else:
            conn.execute("DELETE FROM cat_review_queue WHERE work_id = ?", (oid,))
    conn.execute("DELETE FROM cat_works WHERE id = ?", (oid,))
    conn.execute(
        "INSERT INTO orphan_sweep_journal (merged_work_id, survivor_work_id, merged_work_key,"
        " survivor_work_key, rule, swept_at, rollback_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (oid, target, act["work_key"], act.get("survivor_key"), act["class"], now, str(rollback_path)))
    return deduped


def _post_checks(conn, plan):
    """In-transaction invariants; any failure rolls the whole apply back."""
    for act in plan["actions"]:
        oid = act["id"]
        if conn.execute("SELECT 1 FROM cat_works WHERE id = ?", (oid,)).fetchone():
            raise ValueError(f"post-check: orphan work {oid} still present")
        for table in WORK_ID_TABLES:
            if _has_table(conn, table):
                n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE work_id = ?", (oid,)).fetchone()[0]
                if n:
                    raise ValueError(f"post-check: {n} rows in {table} still reference work {oid}")
        j = conn.execute("SELECT 1 FROM orphan_sweep_journal WHERE merged_work_id = ?",
                         (oid,)).fetchone()
        if j is None:
            raise ValueError(f"post-check: no journal row for work {oid}")
    # Survivor counts grew by exactly the re-pointed amounts.
    for tid, before in plan["survivor_before"].items():
        tid = int(tid)
        prints = conn.execute("SELECT COUNT(*) FROM cat_releases WHERE work_id = ?", (tid,)).fetchone()[0]
        links = conn.execute("SELECT COUNT(*) FROM cat_links WHERE work_id = ?", (tid,)).fetchone()[0]
        want_p = before["prints"] + sum(
            1 for a in plan["actions"] if a["target"] == tid
            for p in a["prints"] if p["disposition"] == "repoint")
        want_l = before["links"] + sum(
            1 for a in plan["actions"] if a["target"] == tid
            for l in a["links"] if l["disposition"] == "repoint")
        if prints != want_p or links != want_l:
            raise ValueError(
                f"post-check: survivor {tid} prints {prints} != {want_p} or links {links} != {want_l}")


def rollback(conn, archive_path):
    """Restore a previous apply from its rollback archive. Returns counts."""
    conn.row_factory = sqlite3.Row
    restored = {"delete": 0, "update": 0}
    lines = Path(archive_path).read_text(encoding="utf-8").splitlines()
    ops = [json.loads(x) for x in lines if x.strip()]
    header = ops[0] if ops and ops[0].get("op") == "header" else {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for obj in reversed(ops[1:]):
            op = obj["op"]
            if op == "delete":
                row = obj["row"]
                cols = ", ".join(row.keys())
                conn.execute(f"INSERT INTO {obj['table']} ({cols}) VALUES"
                             f" ({','.join('?' * len(row))})", list(row.values()))
                restored["delete"] += 1
            elif op == "update":
                # Every update entry is keyed by the row's integer id, so the
                # revert cannot touch a different row.
                table, before = obj["table"], obj["before"]
                sets = ", ".join(f"{k} = ?" for k in before)
                conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?",
                             list(before.values()) + [obj["id"]])
                restored["update"] += 1
        # Journal rows this apply wrote.
        conn.execute("DELETE FROM orphan_sweep_journal WHERE rollback_path = ?",
                     (str(archive_path),))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"restored": restored, "header": header}


# ── Orchestrator + CLI ───────────────────────────────────────────────────────

def sweep(conn, orphan_ids, *, backup_path=None, rollback_path=None, apply=False):
    """Classify + plan; apply only when apply=True (which needs backup_path).
    Always returns the report dict; writes nothing unless apply=True."""
    records = classify(conn, orphan_ids)
    planned = plan(conn, records)
    report = {"totals": planned["totals"], "review": planned["review"],
              "live_counts": planned["live_counts"],
              "actions": len(planned["actions"])}
    if not apply:
        return report
    if rollback_path is None:
        raise ValueError("--apply needs --rollback-path for the archive")
    result = apply_plan(conn, planned, backup_path=backup_path, rollback_path=rollback_path)
    report.update(result)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Orphan sweep: merge or delete stale cat_works rows.")
    ap.add_argument("--db", required=True)
    ap.add_argument("--orphans", help="file with one work id per line")
    ap.add_argument("--backup", help="gate backup DB; required with --apply")
    ap.add_argument("--apply", action="store_true", help="apply (default: dry run)")
    ap.add_argument("--rollback-path", help="where to write the rollback archive (JSONL)")
    ap.add_argument("--rollback", help="restore a previous apply from its archive")
    ap.add_argument("--report", help="where to write the JSON report")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(args.db)
    try:
        if args.rollback:
            out = rollback(conn, args.rollback)
            print(json.dumps(out, indent=1))
            return 0
        if not args.orphans:
            ap.error("--orphans is required (unless --rollback)")
        orphan_ids = [int(x) for x in Path(args.orphans).read_text().split() if x.strip().isdigit()]
        report = sweep(conn, orphan_ids, backup_path=args.backup,
                       rollback_path=args.rollback_path, apply=args.apply)
        if args.report:
            Path(args.report).write_text(json.dumps(report, indent=1))
        print(json.dumps({k: v for k, v in report.items() if k != "review"}, indent=1))
        print(f"review items: {len(report['review'])}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
