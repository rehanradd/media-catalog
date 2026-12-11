#!/usr/bin/env python3
"""serve_gate.py — proven-only serving (owner order 2026-12-11, perfection).

Decision: v4 publishes the full merged catalog, but a title is SHOWN only
when it is proven — at least one verified working play+download path and
correct core metadata. Unproven titles stay hidden until the checker
proves a link, then appear automatically. Nothing broken is ever shown.

The gate is OFF by default (`app_remote_config.feature_serve_gate = 0`),
so merging/deploying this code changes nothing until the operator flips
the flag at the v4 publish gate. `RADD_SERVE_GATE=1` forces it on for a
dry-run serve test on a side port; `RADD_SERVE_GATE=0` forces it off.

Why a precomputed column, not a per-request EXISTS: Mumbai is 1 CPU and
the merged catalog is 238k posts / 196k works / 4.7M links. A listing
that anti-joins `cat_links` per candidate row pays that cost on every
search keystroke. `cat_works.proven` is maintained where the evidence
already lands:

* projection `_finalize` recomputes it for every work (one grouped pass);
* `link_state._sync_updates` refreshes just the works whose links got a
  fresh verdict (the blitz fold / sweep path), so a title appears the
  moment its first link is proven — no re-projection needed.

The serve clause is then one indexed integer test (`w.proven = 1`).

Proven rule (exact): a work is proven when ALL of these hold —

1. Core metadata: non-empty `title`, non-NULL `year`, non-empty
   `poster_url` that is not a shared/wrong poster (the poster guard's
   rule: one URL on >= 10 distinct works is a bad import, suppressed at
   serve time — a title whose only poster is suppressed is not perfect
   and stays hidden until the poster repair lands).
2. At least one link with `state = 'active'` (earned by a probe verdict,
   never inherited — `unchecked` does not count), a real play path
   (`playability IN ('stream', 'both', 'resolve_required')` — direct
   file/manifest or a known resolver; `none`/`webview`/`download`-only
   do not count), a kind the player can start (not
   iframe/embed/external/download — the unified playable rule in
   `catalog_api._link_playable`), a `ledger_link_id` behind the handle,
   on a print that is not `identity_suspect` (a suspect print may be a
   different title; it never proves this one).

The same verified link is the download path: `both`/`resolve_required`
links download through prepare/resolve, and a direct `stream` file or
HLS manifest downloads through the same prepare path the app already
uses. One proven link therefore proves Play and Download together.

Adult/denylist hiding is unchanged and independent: the gate clause is
ANDed beside `redact.adult_work_clause` / `adult_post_clause`, never a
replacement. `include_adult=True` (operator surfaces) bypasses the gate
exactly as it bypasses the adult clause.

Fail-open on configuration, fail-closed on evidence: a missing flag
table/column/row reads as OFF (merging this code can never blank the
catalog), but once the flag is ON a work with no proof is hidden.
"""

from __future__ import annotations

import os
import sqlite3

FLAG_COLUMN = "feature_serve_gate"
ENV_OVERRIDE = "RADD_SERVE_GATE"

#: Poster-guard threshold, mirrored from poster_guard (one URL shared by
#: this many distinct works is a bad import, not artwork).
SHARED_POSTER_MIN_WORKS = 10

_PLAYABLE_KINDS_EXCLUDED = ("iframe", "embed", "external", "download")


def gate_on(conn) -> bool:
    """Whether the proven-only gate is switched on, fail-open to OFF.

    Env override wins (dry-run side-port test). Otherwise the operator
    flag row, read fresh like `feature_quality_gate` so a flip takes
    effect on the next request with no restart. Any unreadable config
    (missing table/column/row, junk value) answers OFF: this boundary
    protects perfection, not a person, and blanking the catalog over a
    config read is the worse failure.
    """
    override = os.environ.get(ENV_OVERRIDE)
    if override is not None and override.strip() != "":
        return override.strip() not in ("0", "false", "False", "off", "OFF")
    if conn is None:
        return False
    try:
        row = conn.execute(
            f"SELECT {FLAG_COLUMN} FROM app_remote_config WHERE id = 1"
        ).fetchone()
    except Exception:      # noqa: BLE001 — unreadable config means gate off
        return False
    if row is None:
        return False
    try:
        return int(row[0] or 0) == 1
    except (TypeError, ValueError, IndexError, KeyError):
        return False


def _has_column(conn, table: str, column: str) -> bool:
    try:
        return any(r[1] == column for r in conn.execute(
            f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


def proven_link_sql(alias: str = "l") -> str:
    """The proven-link predicate over a `cat_links` alias.

    The caller joins `cat_releases` for the suspect leg (see
    `proven_work_sql`); this fragment is the link half only.
    """
    kinds = ", ".join(f"'{k}'" for k in _PLAYABLE_KINDS_EXCLUDED)
    return (
        f"{alias}.state = 'active'"
        f" AND {alias}.playability IN ('stream', 'both', 'resolve_required')"
        f" AND {alias}.kind NOT IN ({kinds})"
        f" AND {alias}.ledger_link_id IS NOT NULL"
    )


def proven_work_sql(alias: str = "w") -> str:
    """The full proven predicate over a `cat_works` alias (refresh-time).

    This is the definition `refresh_proven` materialises into
    `cat_works.proven`; serve paths read the column, never this EXISTS.
    """
    return (
        f"({alias}.title IS NOT NULL AND TRIM({alias}.title) <> ''"
        f" AND {alias}.year IS NOT NULL"
        f" AND {alias}.poster_url IS NOT NULL AND TRIM({alias}.poster_url) <> ''"
        f" AND {alias}.poster_url NOT IN ("
        f"   SELECT poster_url FROM cat_works"
        f"   WHERE poster_url IS NOT NULL AND TRIM(poster_url) <> ''"
        f"   GROUP BY poster_url"
        f"   HAVING COUNT(DISTINCT id) >= {SHARED_POSTER_MIN_WORKS})"
        f" AND EXISTS (SELECT 1 FROM cat_links l"
        f"   JOIN cat_releases r ON r.id = l.release_id"
        f"   WHERE l.work_id = {alias}.id AND r.identity_suspect = 0"
        f"   AND {proven_link_sql('l')}))"
    )


def refresh_proven(conn, work_ids=None) -> int:
    """Recompute `cat_works.proven`; all works, or just `work_ids`.

    Returns rows updated. A database without the column (pre-migration)
    is a no-op returning 0 — the projection migration adds it, and the
    gate clause stays inert until it exists.
    """
    if not _has_column(conn, "cat_works", "proven"):
        return 0
    sql = f"UPDATE cat_works SET proven = CASE WHEN {proven_work_sql('cat_works')}" \
          " THEN 1 ELSE 0 END"
    if work_ids is not None:
        ids = sorted({int(w) for w in work_ids if w is not None})
        if not ids:
            return 0
        marks = ",".join(str(i) for i in ids)
        sql += f" WHERE id IN ({marks})"
    return conn.execute(sql).rowcount


def work_clause(conn, alias: str = "w", *, include_adult: bool = False) -> str:
    """Serve clause for work listings: `alias.proven = 1`, or `1 = 1`.

    Inert when the gate is off, for operator (`include_adult`) surfaces,
    or before the migration added the column.
    """
    if include_adult or not gate_on(conn):
        return "1 = 1"
    if not _has_column(conn, "cat_works", "proven"):
        return "1 = 1"
    return f"{alias}.proven = 1"


def post_clause(conn, alias: str = "p") -> str:
    """Serve clause for v1 post listings, beside the adult fold leg.

    A post is shown only when a work it is folded into is proven. A post
    with no work mapping is unproven by definition and hidden while the
    gate is on (the adult clause serves it on its own flag; perfection
    does not). Index-backed via `cat_work_sites(post_id)`.
    """
    if not gate_on(conn):
        return "1 = 1"
    if not _has_column(conn, "cat_works", "proven"):
        return "1 = 1"
    if not _has_column(conn, "cat_work_sites", "post_id"):
        return "1 = 1"
    return (
        "EXISTS (SELECT 1 FROM cat_work_sites s"
        " JOIN cat_works w ON w.id = s.work_id"
        f" WHERE s.post_id = {alias}.id AND w.proven = 1)"
    )


def work_is_shown(conn, work_id, *, include_adult: bool = False) -> bool:
    """Detail/play gate for one work: proven, or the gate is off.

    Mirrors the adult detail rule — an unproven work answers the same
    not_found as a work that does not exist.
    """
    if include_adult or not gate_on(conn):
        return True
    if not _has_column(conn, "cat_works", "proven"):
        return True
    try:
        row = conn.execute(
            "SELECT proven FROM cat_works WHERE id = ?", (int(work_id),)
        ).fetchone()
    except (sqlite3.Error, TypeError, ValueError):
        return True
    return bool(row and int(row[0] or 0) == 1)
