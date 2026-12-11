#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
link_state.py — propagate ``link_health`` verdicts into the catalog, honestly.

Why this exists
---------------
``link_health.probe()`` has always been able to say *dead* / *expired* /
*resumable* / *http_status* about one URL, and ``fast_fetch.run_health_check()``
can write those three fields for **one post** at a time. Nothing in the repo ever
walked the unified ledger. The result, measured in ``Fast_Fetch/HANDOFF_audit.md``
§5 / defect D7: **every single row** of ``download_sources`` says ``status =
'active'`` (3,070,247 / 3,070,247 in ``merged_catalog.db``, ``last_checked_at``
NULL in all of them, ``http_status`` non-NULL in zero of them).

That blanket claim is not neutral. ``tiers.CANDIDATE_ORDER_SQL`` ranks
``status = 'active'`` above everything, so the projection treats an unprobed row
as a verified winner and the player gets pointed at servers nobody ever knocked
on. And ``/api/v1/stats``'s ``active_sources`` (viewer.py:2583) is
``SELECT COUNT(*) ... WHERE status = 'active'`` — equal to the total by
construction, i.e. meaningless.

What this module adds
---------------------
1. **Five honest ledger statuses.** ``active`` / ``dead`` / ``expired`` (the
   vocabulary ``fast_fetch`` already uses) plus ``unverified`` for "nobody has
   ever knocked on this endpoint" and ``parked`` for "the endpoint answered
   with a domain-parking page" (self-healing Branch 3: a parked domain is a
   migration, never a death). ``classify()`` maps a ``ProbeResult`` to one of
   them with a published table (below). A row that was never probed is *not*
   active, and this module is the only thing that says so.
2. **A batched, resumable, interrupt-safe sweep.** Keyed by an id cursor in
   ``link_state_cursor``; one bounded page of rows per batch; probing happens
   **outside any transaction**; the write is one short ``BEGIN IMMEDIATE`` per
   batch (default 200 rows) so a live crawler never waits behind a 3M-row update
   on a 1-CPU VM. Killed mid-batch, the cursor parks at the last committed row and
   the next run continues there. Without ``--apply`` the CLI is a *plan*: it counts
   the rows that need a verdict and makes no request at all, so pointing it at
   3,070,247 rows is safe.
3. **Zero data loss.** Nothing here deletes or NULLs a row. A dead link keeps its
   URL, its ``resource_id`` and its history, gains ``status='dead'`` + the probe
   evidence, and stays healable (``fast_fetch.heal_post_links`` selects exactly
   ``status IN ('dead','expired')``).
4. **Projection propagation.** The same verdict lands on ``cat_links`` (via the
   new ``cat_links.ledger_link_id`` column, falling back to a URL match for rows
   projected before that column existed) and appends an ``cat_link_evidence`` row,
   so ops see real state without waiting for a multi-hour rebuild.
5. **Honest statistics.** ``status_summary()`` / ``stats_payload()`` count real
   states and report ``unverified_sources`` + ``verification_coverage``, which is
   the number an operator needs and today's SQL cannot produce.
6. **Host measurement.** Every completed run feeds its verdicts into
   ``host_health`` (``serve_verify``'s table, via its own recorders) — one
   probe outcome per verdict — so the per-host live-rate and the circuit
   breaker are measured by the same sweep that measures the links. Before
   this, only the serve path's live probe wrote that table, and the serve
   path stopped reaching it (banked presses short-circuit before any probe,
   and the live ``_verify_tier_link`` caller passes ``live=False``), so the
   table went 103.5h stale while the sweep ran fine every 6h (2026-11-17).

Status mapping (``classify()``, pure and network-free)
------------------------------------------------------
    ok                                    -> active
    http_401 / http_403 / http_429        -> expired   (a token or throttle, not a gone file)
    http_404 / http_410 / http_451        -> dead      (the resource is gone)
    any 5xx (500/502/503/504/522/524)    -> expired   (a gateway/intermediary
                                           answer, not the link's death;
                                           H4 R10 — the serve side already
                                           calls these "flaky", and expired
                                           is re-resolved, never quarantined)
    any other 4xx                         -> dead
    timeout / dns / tls / conn_reset /
    conn_error                            -> unverified (we never reached an
                                           endpoint, so no verdict is earned;
                                           measured 2026-11-15, transport
                                           killed 4,986 of the live catalog's
                                           10,871 dead rows — 46%)
    redirect_loop / redirect_limit /
    empty_body                            -> dead      (we could not get bytes)
    2xx that answers but is not media
    (not_media, html_page, embed)         -> active    + probe_error recorded
    200 + parking markers in the fetched body
    (parked)                              -> parked    (never dead; re-probeable,
                                           excluded from dead-link deletion)
    blocked_target / blocklisted /
    invalid_url                           -> unverified (we never looked; not a verdict)
    http_status 0 + no protocol +
    an error no vocabulary
    recognises                            -> unverified (nothing knocked on
                                           the endpoint — a client-side
                                           timeout string such as
                                           "Playback did not start" is a
                                           report about the player's
                                           night, not the link; 2026-12-02,
                                           One Piece S04E92)

The ``not_media`` row is deliberate: ``status`` answers *"does this endpoint
answer me?"*, ``playability``/``kind`` answer *"can the player open what it
sent?"*. Bridges and embeds legitimately answer with a page — collapsing those
into ``dead`` would delete 90% of a working catalog on the first sweep, and
marking them ``active`` without a ``probe_error`` would be the same lie we are
removing. Both facts are recorded; ``tiers.score()`` reads ``status`` and the
projection's ``rank_score`` reads ``playability``.

A body that IS a parking page is the one exception to ``not_media`` -> active:
it classifies ``parked``, not ``active`` — the endpoint did not answer with the
file's host at all, it answered with a squatter's page, so calling it active
would be the same lie. ``parked`` is never ``dead``: a parked domain is a
migration (vCloud .lol -> .my, proven 2026-11-24), and the row stays eligible
for re-probe. The projection folds ``parked`` to ``unchecked`` (see
:func:`state_for`): the projection's vocabulary is closed and has no parked
state, and a parked link is not a verified-playable one.

Standard library only. Never imports ``config`` (that would compute, and maybe
create, ``DB_PATH`` while live crawlers hold the catalog).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

try:  # normal package-style import when run as Fast_Fetch/link_state.py
    from Fast_Fetch import link_health
except ImportError:  # running from inside Fast_Fetch/ (the documented way)
    import os

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import link_health  # type: ignore

try:  # serve_verify.classify_failure is the one hard/flaky table (1-10);
    # importing it keeps the ledger run and the fold's strike walk on the
    # same vocabulary instead of a copied one.
    from Fast_Fetch import serve_verify as _serve_verify
except ImportError:  # running from inside Fast_Fetch/ (the documented way)
    try:
        import serve_verify as _serve_verify  # type: ignore
    except ImportError:
        _serve_verify = None  # type: ignore

__all__ = [
    "STATUS_ACTIVE", "STATUS_DEAD", "STATUS_EXPIRED", "STATUS_UNVERIFIED",
    "STATUS_PARKED", "PROJECTED_UNCHECKED",
    "PARKED_BODY_MARKERS", "is_parked_body",
    "ensure_schema", "ensure_projection_schema", "connect",
    "classify", "is_verified", "effective_status", "should_probe",
    "corroborated_dead", "advance_run",
    "propagate", "mark_unverified", "iter_pending",
    "status_summary", "stats_payload", "sync_projection", "candidate_links",
]

# ── vocabulary ───────────────────────────────────────────────────────────────

STATUS_ACTIVE = "active"
STATUS_DEAD = "dead"
STATUS_EXPIRED = "expired"
STATUS_UNVERIFIED = "unverified"
#: The endpoint answered with a domain-parking page (HTTP 200 + parking
#: markers in the fetched body). Never ``dead``: a parked domain is a
#: migration, and the row stays eligible for re-probe.
STATUS_PARKED = "parked"
#: Every status this module will ever write into ``download_sources.status``.
LEDGER_STATUSES = (STATUS_UNVERIFIED, STATUS_ACTIVE, STATUS_DEAD, STATUS_EXPIRED,
                   STATUS_PARKED)
#: Markers that prove a fetched body is a domain-parking page (self-healing
#: Branch 3). A strict subset of ``domain_resolver.PARKED_MARKERS``: the
#: Cloudflare-challenge markers ("just a moment", "attention required",
#: "verify you are human") are deliberately EXCLUDED — a challenge is
#: "blocked", never "parked" (design principle 4, Blocked != dead).
#: Kept in sync by hand; ``test_link_state`` pins that every marker here
#: is also in ``domain_resolver.PARKED_MARKERS``.
PARKED_BODY_MARKERS = (
    "domain for sale", "buy this domain", "this domain is parked",
    "parked domain", "sedo", "afternic", "dan.com", "hugedomains",
    "bodis", "parkingcrew", "is for sale", "domain parking",
    "this domain has expired", "domain expired",
)


def is_parked_body(body) -> str | None:
    """The parking marker in ``body`` (bytes or str), or None.

    Pure: no clock, no network. Only the first 4096 bytes are read — the
    sweep's ranged-GET fallback caps at 1 KiB, and a parking page carries
    its marker in the ``<title>`` up front. Returns the same
    ``"parked-marker:<marker>"`` reason ``domain_resolver._parked_reason``
    returns, so the two surfaces agree on what a parking page looks like.
    A Cloudflare-challenge page is NOT parked (its markers are not in
    :data:`PARKED_BODY_MARKERS`); a generic HTML page is not parked either.
    """
    if body is None:
        return None
    if isinstance(body, (bytes, bytearray)):
        try:
            text = bytes(body[:4096]).decode("utf-8", "ignore")
        except Exception:
            return None
    else:
        text = str(body)[:4096]
    low = text.lower()
    for marker in PARKED_BODY_MARKERS:
        if marker in low:
            return "parked-marker:%s" % marker
    return None
#: A never-checked ledger row projects as ``unchecked``, which is already a legal
#: v2 value (api_v2.py:456) and already scores 0 in the rank ladder
#: (catalog_v2.py). ``unverified`` is the *ledger* word; ``unchecked`` is the
#: *projection*'s word for the same fact — one meaning, two published vocabularies.
PROJECTED_UNCHECKED = "unchecked"

_ERROR_CODES = ("timeout", "dns", "tls", "conn_reset", "conn_error",
                "redirect_loop", "redirect_limit", "empty_body",
                "invalid_url", "head_unsupported")
#: error codes that mean "we refused to look", so the row has no verdict at all.
_NO_VERDICT_ERRORS = ("blocked_target", "blocklisted", "invalid_url")

#: Transport causes — OUR side failing to reach the endpoint (timeout, DNS,
#: TLS, reset). A verdict about our night, not about their link: no verdict
#: is earned, so the row stays unverified and remains eligible for a later
#: run. Must match resolved_cache.TRANSPORT_CAUSES exactly (a test pins the
#: equality) — the two surfaces share one vocabulary so a timeout can never
#: be "dead" in one place and "not a strike" in the other. Measured
#: 2026-11-15 on the live catalog: timeout + conn_reset + dns killed 4,986
#: of the 10,871 rows marked dead (46%), all with http_status=0.
#: NOTE: link_health's "dns" does not distinguish NXDOMAIN (host gone) from
#: a resolver failure on our side, so it earns no verdict either; if the
#: prober ever splits them, NXDOMAIN can go hard (serve_verify already
#: treats dns as hard).
_TRANSPORT_ERRORS = frozenset(("timeout", "dns", "tls", "conn_reset", "conn_error"))

# ── knobs sized for a 1-CPU VM next to a live crawler ────────────────────────

DEFAULT_BATCH_SIZE = 200          # rows per page
MAX_BATCH_SIZE = 5000             # a page this big would hold the write lock too long
DEFAULT_BUSY_TIMEOUT_MS = 5000
#: How far ahead of the cursor a page may reach before a row is probed. Rows whose
#: URL is not probeable (magnet:, empty) are skipped without a write, so the cursor
#: must be able to move past them — that is what this window is for.
_SCAN_WINDOW_MULTIPLIER = 20
#: A verified row is re-probed once its verdict is older than this (30 days).
DEFAULT_STALE_AFTER_SECONDS = 30 * 86400


# ── schema (additive only, never destructive) ────────────────────────────────

#: column name -> DDL type, added to ``download_sources`` by ``ensure_schema``.
#: Everything here is new evidence the ledger has never carried; the columns the
#: old health checker already wrote (``status``, ``http_status``, ``is_resumable``,
#: ``file_size_bytes``, ``mime_type``, ``last_checked_at``) are reused, not cloned.
LEDGER_COLUMNS = {
    "checked_at": "REAL",            # unix epoch of the probe that produced `status`
    "probe_error": "TEXT",           # link_health's stable error code, "" when clean
    "protocol": "TEXT",              # hls|dash|progressive|embed|html_page|unusable
    "latency_ms": "INTEGER",
    "speed_mbps": "REAL",
    "cors_open": "INTEGER DEFAULT 0",
    # 1-10: the trailing failure run, so a link never flips to `dead` on one
    # sample. `fail_hard`/`fail_flaky` mirror `serve_verify.strike_state`'s
    # counts; the days gate is derived from `fail_first_at`/`fail_last_at`
    # (different UTC dates), never stored. A success zeroes all four; a
    # no-verdict probe leaves them untouched; an `expired` probe neither
    # counts toward dead nor resets the run.
    "fail_hard": "INTEGER DEFAULT 0",
    "fail_flaky": "INTEGER DEFAULT 0",
    "fail_first_at": "REAL",
    "fail_last_at": "REAL",
}

CURSOR_DDL = """
CREATE TABLE IF NOT EXISTS link_state_cursor (
    scope TEXT PRIMARY KEY,
    last_id INTEGER NOT NULL DEFAULT 0,
    rows_checked INTEGER NOT NULL DEFAULT 0,
    rows_updated INTEGER NOT NULL DEFAULT 0,
    rows_probed INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'running',
    run_id TEXT,
    started_at REAL,
    updated_at REAL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS link_state_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    rows_checked INTEGER NOT NULL DEFAULT 0,
    rows_updated INTEGER NOT NULL DEFAULT 0,
    by_status TEXT,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS idx_link_state_checked
    ON download_sources(checked_at, id);
"""


def connect(path, *, read_only: bool = False, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
            row_factory: bool = True) -> sqlite3.Connection:
    """Open a catalog. ``read_only`` uses a ``file:...?mode=ro`` URI so an operator
    can inspect a live DB without ever risking a write."""
    text = str(path)
    if read_only:
        uri = f"file:{text}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=busy_timeout_ms / 1000.0)
    else:
        conn = sqlite3.connect(text, timeout=busy_timeout_ms / 1000.0)
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    if row_factory:
        conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table,)).fetchone() is not None


def ensure_schema(conn: sqlite3.Connection) -> dict:
    """Install the ledger columns and cursor tables this module needs.

    Additive and idempotent: existing columns are left exactly as they are, so
    running this against a live catalog is safe. Returns what was added."""
    added = {"columns": [], "tables": []}
    if not _has_table(conn, "download_sources"):
        raise sqlite3.OperationalError(
            "ensure_schema: no download_sources table — is this a ledger catalog?")
    have = _columns(conn, "download_sources")
    for name, ddl in LEDGER_COLUMNS.items():
        if name not in have:
            conn.execute(f"ALTER TABLE download_sources ADD COLUMN {name} {ddl}")
            added["columns"].append(name)
    before = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.executescript(CURSOR_DDL)
    after = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    added["tables"] = sorted(after - before)
    conn.commit()
    return added


def ensure_projection_schema(conn: sqlite3.Connection) -> dict:
    """Give ``cat_links`` the foreign key into the ledger that a projection
    deliberately never had, so a verdict can reach the row the API serves without
    waiting for a rebuild. No-op when the projection is not in this file."""
    added = {"columns": [], "skipped": False}
    if not _has_table(conn, "cat_links"):
        added["skipped"] = True
        return added
    have = _columns(conn, "cat_links")
    if "ledger_link_id" not in have:
        conn.execute("ALTER TABLE cat_links ADD COLUMN ledger_link_id INTEGER")
        added["columns"].append("ledger_link_id")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_links_ledger"
                 " ON cat_links(ledger_link_id)")
    conn.commit()
    return added


# ── the verdict ──────────────────────────────────────────────────────────────

def _field(payload, name, default=None):
    if payload is None:
        return default
    if isinstance(payload, dict):
        value = payload.get(name, default)
    else:
        value = getattr(payload, name, default)
    return default if value is None else value


def classify(payload) -> str:
    """``ProbeResult`` (or an equivalent dict) -> one of ``LEDGER_STATUSES``.

    Pure: no clock, no network, no DB, so a test can table-drive every branch."""
    if payload is None:
        return STATUS_UNVERIFIED
    if bool(_field(payload, "ok", False)):
        return STATUS_ACTIVE
    error = str(_field(payload, "error", "") or "")
    if error == "parked":
        # The probe proved the endpoint is a parking page (HTTP 200 +
        # parking markers in the fetched body). Never dead: a parked
        # domain is a migration, and the row stays eligible for re-probe.
        # Checked before the status branches: a parking page answers 200,
        # so it would otherwise fall through to the not_media -> active
        # branch below, which is exactly the lie this status removes.
        return STATUS_PARKED
    status = int(_field(payload, "http_status", 0) or 0)
    if error in _NO_VERDICT_ERRORS:
        return STATUS_UNVERIFIED
    if status in (401, 403, 429):
        return STATUS_EXPIRED
    if status in (404, 410, 451):
        return STATUS_DEAD
    if status >= 500:
        # H4 R10: a 5xx is an intermediary's answer (gateway, Cloudflare
        # edge, a deploy), not the link's death — the serve side already
        # calls these "flaky" (serve_verify.classify_failure) and quarantine
        # needs repeated failures on separate days. Expired is re-resolved,
        # never quarantined, and the sweep re-probes it when stale, so a
        # later 200 revives it and a later 404 still kills it.
        return STATUS_EXPIRED
    if 400 <= status < 600:
        return STATUS_DEAD
    if error in ("not_media",) or (error == "" and status and status < 400):
        # The endpoint answered; it just did not hand us media. Liveness: true.
        return STATUS_ACTIVE
    if error in _TRANSPORT_ERRORS or error.startswith("conn_error"):
        # Transport failure: we never reached an endpoint (http_status is 0
        # here — any real answer was already handled by the status branches
        # above), so there is no verdict about the link. verdict_for()
        # returns None for it and the sweep leaves the row alone for a
        # later run.
        return STATUS_UNVERIFIED
    if error in _ERROR_CODES:
        return STATUS_DEAD
    if status == 0 and not link_health.has_measured_protocol(
            _field(payload, "protocol", "")):
        # No HTTP answer, no measured protocol, and an error no vocabulary
        # recognises (every recognised code was handled above): nothing was
        # measured about this endpoint, so there is no verdict. A
        # client-side timeout string such as "Playback did not start" is a
        # report about the player's night, not the link — it must never
        # earn "dead" (One Piece S04E92, 2026-12-02).
        return STATUS_UNVERIFIED
    return STATUS_DEAD if error else STATUS_UNVERIFIED


def _utc_day(stamp) -> object:
    """The UTC calendar date of an epoch stamp (None when unparseable)."""
    try:
        return datetime.fromtimestamp(float(stamp), tz=timezone.utc).date()
    except (TypeError, ValueError, OverflowError):
        return None


def corroborated_dead(fail_hard, fail_flaky, fail_first_at, fail_last_at,
                      *, now=None) -> bool:
    """The 1-10 flip rule, pure: is this trailing run proven dead?

    True iff the run holds **2 HARD** failures (404/410/451, other 4xx,
    DNS) **or 3 FLAKY** failures (timeout, 429, 5xx, redirect_loop) **and**
    the run spans at least **2 UTC days** (`fail_first_at` and
    `fail_last_at` on different UTC dates) — the exact thresholds
    `serve_verify` already uses for quarantine (`STRIKE_HARD_MIN = 2`,
    `STRIKE_FLAKY_MIN = 3`, `STRIKE_MIN_DAYS = 2`), so a link flips dead
    exactly when it also qualifies for quarantine. A mixed run (1 hard +
    1 flaky) flips nothing. `now` is accepted for callers that evaluate
    "as of" a time; the days gate is computed from the stored run alone.
    """
    try:
        hard = int(fail_hard or 0)
        flaky = int(fail_flaky or 0)
    except (TypeError, ValueError):
        return False
    if not (hard >= 2 or flaky >= 3):
        return False
    if fail_first_at is None or fail_last_at is None:
        return False
    first = _utc_day(fail_first_at)
    last = _utc_day(fail_last_at)
    if first is None or last is None:
        return False
    return first != last


def _failure_kind(payload) -> str:
    """The run kind of one probe: ``hard`` | ``flaky`` | ``""``.

    The kind comes from `serve_verify.classify_failure` — one table, two
    readers — never a copy of it. A probe `classify` calls UNVERIFIED or
    EXPIRED has no kind here: it never reaches the run at all.
    """
    if _serve_verify is None:
        return ""
    try:
        kind = _serve_verify.classify_failure(
            int(_field(payload, "http_status", 0) or 0),
            str(_field(payload, "error", "") or ""))
    except Exception:
        return ""
    return kind if kind in ("hard", "flaky") else ""


def advance_run(stored_run, new_probe, *, now=None):
    """Fold one new probe into a stored failure run.

    ``stored_run`` is ``(fail_hard, fail_flaky, fail_first_at,
    fail_last_at)``; returns the new run in the same shape. Success
    zeroes the run; a no-verdict probe leaves it untouched; an
    `expired`/`parked` probe neither counts toward dead nor resets it
    (a different verdict about a different property); a verdict-bearing
    failure increments the matching counter and stamps `fail_last_at`
    (and `fail_first_at` when the run was empty). The stamp is the
    probe's own `checked_at`, falling back to `now` or the wall clock.
    Pure: no DB, no network.
    """
    try:
        hard, flaky, first_at, last_at = (int(stored_run[0] or 0),
                                          int(stored_run[1] or 0),
                                          stored_run[2], stored_run[3])
    except (TypeError, ValueError, IndexError):
        hard, flaky, first_at, last_at = 0, 0, None, None
    if new_probe is None:
        return (hard, flaky, first_at, last_at)
    verdict = classify(new_probe)
    if verdict == STATUS_ACTIVE:
        return (0, 0, None, None)
    if verdict != STATUS_DEAD:
        # UNVERIFIED (no verdict earned), EXPIRED (token rot), PARKED
        # (a migration): none of them is evidence about this link's death.
        return (hard, flaky, first_at, last_at)
    kind = _failure_kind(new_probe)
    if kind not in ("hard", "flaky"):
        return (hard, flaky, first_at, last_at)
    stamp = float(_field(new_probe, "checked_at", 0.0) or 0.0) \
        or (float(now) if now is not None else time.time())
    if kind == "hard":
        hard += 1
    else:
        flaky += 1
    if first_at is None:
        first_at = stamp
    return (hard, flaky, first_at, stamp)


def is_verified(row) -> bool:
    """True when something actually knocked on this endpoint.

    ``checked_at`` is this module's timestamp; ``last_checked_at`` / ``http_status``
    are the older health checker's evidence, so a row it measured counts too."""
    checked = _field(row, "checked_at")
    if checked not in (None, "", 0, 0.0):
        return True
    if _field(row, "last_checked_at") not in (None, ""):
        return True
    return _field(row, "http_status") not in (None, 0)


def effective_status(row) -> str:
    """The status a row *means*: an unprobed ``active`` claim is ``unverified``."""
    stored = str(_field(row, "status", "") or "").strip().lower()
    if stored and stored != STATUS_ACTIVE:
        # dead/expired/unverified were written on purpose — never soften them here.
        return stored
    if not is_verified(row):
        return STATUS_UNVERIFIED
    return STATUS_ACTIVE


def projected_state(row) -> str:
    """The projection's word for ``effective_status()``.

    Delegates to :func:`state_for`, so a ledger-only status (``parked``)
    folds to ``unchecked`` exactly as the sync path does — the projection's
    vocabulary is closed, and a parked row is never a verified winner."""
    return state_for(effective_status(row))


def should_probe(row) -> bool:
    """Is there anything worth knocking on? ``magnet:``/empty URLs are not links a
    prober can judge, and they must not be silently re-labelled dead."""
    target = str(_field(row, "final_url", "") or _field(row, "source_url", "") or "").strip()
    if not target:
        return False
    return target.lower().startswith(("http://", "https://"))


#: Smallest byte count a video file may honestly carry; kept in sync with
#: ``current_hosts.MIN_PLAUSIBLE_FILE_BYTES`` (same value, same rule).
MIN_PLAUSIBLE_FILE_BYTES = 1_048_576


def _floor_file_size(size):
    """None for an implausibly small file size, else the size unchanged.

    Data flag 4 (2026-11-29): 26 pixeldrain rows banked 513 for 208 MB–
    2.7 GB files — a Range slice length, not a file size. The sweep's own
    prober is already Range-aware (``link_health._total_size``), but the
    write path floors anyway so no future prober can bank a 513 again.
    """
    if size is None:
        return None
    try:
        size = int(size)
    except (TypeError, ValueError):
        return None
    return size if size >= MIN_PLAUSIBLE_FILE_BYTES else None


def verdict_for(row, payload) -> dict | None:
    """Column values to write for one row + one probe. ``None`` = leave the row alone.

    ``checked_at`` is only stamped when the probe really produced a verdict, so a
    row we refused to look at (``blocked_target``) stays ``unverified`` and remains
    eligible for a future run that has a legitimate reason to check it.

    1-10 — facts move, state doesn't: a `dead`-verdict failure flips `status`
    to ``dead`` only when the advanced run is corroborated
    (:func:`corroborated_dead` — 2 HARD or 3 FLAKY on separate UTC days).
    On a first, uncorroborated failure the dict carries the probe facts and
    the advanced run counters, but `status` is the row's previous value, so
    the row keeps its state and stays serveable until the run resolves. The
    dict also carries ``verdict`` — the probe's own single-sample verdict —
    so the projection sync and the host-health feed can record what the probe
    actually saw even while the written `status` is held. A success zeroes
    the run; an `expired`/`parked` probe writes its verdict with the run
    untouched (it neither counts toward dead nor resets it).
    """
    if payload is None:
        return None
    error = str(_field(payload, "error", "") or "")
    status = classify(payload)
    if status == STATUS_UNVERIFIED:
        return None
    now = float(_field(payload, "checked_at", 0.0) or 0.0) or time.time()
    stored_run = (int(_field(row, "fail_hard", 0) or 0),
                  int(_field(row, "fail_flaky", 0) or 0),
                  _field(row, "fail_first_at", None),
                  _field(row, "fail_last_at", None))
    new_run = advance_run(stored_run, payload, now=now)
    verdict = status
    if status == STATUS_DEAD and not corroborated_dead(*new_run):
        # Hold: the failure is recorded, the state is not moved.
        status = _field(row, "status", None)
        if status is None or str(status).strip() == "":
            status = STATUS_UNVERIFIED
    return {
        "id": int(_field(row, "id", 0) or 0),
        "status": status,
        "verdict": verdict,
        "http_status": int(_field(payload, "http_status", 0) or 0),
        "is_resumable": 1 if bool(_field(payload, "accepts_ranges", False)) else 0,
        "resumable": 1 if bool(_field(payload, "resumable", False)) else 0,
        "file_size_bytes": _floor_file_size(
            int(_field(payload, "size_bytes", 0) or 0) or None),
        "mime_type": _field(payload, "content_type", "") or None,
        "protocol": str(_field(payload, "protocol", "") or ""),
        "probe_error": error,
        "cors_open": 1 if bool(_field(payload, "cors_open", False)) else 0,
        "latency_ms": int(_field(payload, "latency_ms", 0) or 0),
        "speed_mbps": float(_field(payload, "download_speed_mbps", 0.0) or 0.0),
        "checked_at": now,
        # The legacy text stamp, in the exact format fast_fetch writes with
        # CURRENT_TIMESTAMP, because tiers._seconds_since() parses that shape.
        "last_checked_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)),
        "source_url": _field(row, "source_url", "") or "",
        "final_url": _field(row, "final_url", "") or "",
        "fail_hard": int(new_run[0]),
        "fail_flaky": int(new_run[1]),
        "fail_first_at": new_run[2],
        "fail_last_at": new_run[3],
    }


# ── the sweep ────────────────────────────────────────────────────────────────

_UPDATE_LEDGER_SQL = """
    UPDATE download_sources
       SET status = :status,
           http_status = :http_status,
           is_resumable = :is_resumable,
           file_size_bytes = COALESCE(:file_size_bytes, file_size_bytes),
           mime_type = COALESCE(:mime_type, mime_type),
           last_checked_at = :last_checked_at,
           checked_at = :checked_at,
           probe_error = :probe_error,
           protocol = :protocol,
           latency_ms = :latency_ms,
           speed_mbps = :speed_mbps,
           cors_open = :cors_open,
           fail_hard = :fail_hard,
           fail_flaky = :fail_flaky,
           fail_first_at = :fail_first_at,
           fail_last_at = :fail_last_at
     WHERE id = :id
"""

_SELECT_PENDING_SQL = """
    SELECT id, release_id, source_url, final_url, service, source_name,
           playback_type, is_temporary, status, http_status, is_resumable,
           last_checked_at{extra}
      FROM download_sources
     WHERE id > :after
       {predicate}
     ORDER BY id
     LIMIT :limit
"""

_BASE_EVIDENCE = ("http_status", "last_checked_at")

#: The 1-10 run columns, read back by the pending-select so `verdict_for`
#: sees the stored run without a second query. Only the ones the table
#: actually has are selected: a catalog whose schema predates them still
#: answers, with an empty run.
_RUN_COLUMNS = ("fail_hard", "fail_flaky", "fail_first_at", "fail_last_at")


def _available_run_columns(conn: sqlite3.Connection) -> list[str]:
    """Which 1-10 run columns this ledger really has."""
    have = _columns(conn, "download_sources")
    return [name for name in _RUN_COLUMNS if name in have]


def _extra_columns(evidence: list[str], run_columns: list[str]) -> str:
    """The ``{extra}`` fragment for the pending-select column lists."""
    extra = ", checked_at" if "checked_at" in evidence else ""
    if run_columns:
        extra += ", " + ", ".join(run_columns)
    return extra


def _available_evidence(conn: sqlite3.Connection) -> list[str]:
    """Which evidence columns this ledger really has.

    A read-only inspection of an *uninstalled* catalog (no ``--apply``) must still
    answer, so every query in this module is built from what the table actually
    carries instead of assuming ``ensure_schema()`` already ran."""
    if not _has_table(conn, "download_sources"):
        return []
    have = _columns(conn, "download_sources")
    return [name for name in ("checked_at", *_BASE_EVIDENCE) if name in have]


def _pending_where(*, only_unchecked: bool, stale_after_seconds: float | None,
                   site: str | None, evidence: list[str]) -> tuple[str, dict]:
    """Which rows still need a knock, as (SQL fragment, params it actually uses).

    Index-friendly (`id > cursor` walks the PK) and never re-selects a row this sweep
    answered: a row needs work when *no* evidence column is filled (a legacy
    ``last_checked_at`` from ``fast_fetch.run_health_check`` counts as evidence, so an
    already-measured catalog is not re-probed from zero) or when the verdict is older
    than ``stale_after_seconds``."""
    sql, params = "", {}
    if only_unchecked and evidence:
        empty = []
        for name in evidence:
            if name == "http_status":
                empty.append("(http_status IS NULL OR http_status = 0)")
            else:
                empty.append(f"{name} IS NULL")
        unverified = " AND ".join(empty)
        if stale_after_seconds and "checked_at" in evidence:
            now = time.time()
            stale = "checked_at < :stale_before"
            if "last_checked_at" in evidence:
                stale += " OR datetime(last_checked_at) < datetime(:stale_text)"
                params["stale_text"] = time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.gmtime(now - float(stale_after_seconds)))
            params["stale_before"] = now - float(stale_after_seconds)
            sql = f"AND (({unverified}) OR {stale})"
        else:
            sql = f"AND ({unverified})"
    if site:
        sql += (" AND EXISTS (SELECT 1 FROM releases r"
                " WHERE r.id = download_sources.release_id AND r.source_site = :site)")
        params["site"] = site
    return sql, params


def iter_pending(conn: sqlite3.Connection, *, after_id: int = 0, batch_size: int = DEFAULT_BATCH_SIZE,
                 only_unchecked: bool = True, stale_after_seconds: float | None = None,
                 site: str | None = None, evidence: list[str] | None = None):
    """One bounded page of rows needing a verdict, ordered by rowid.

    Returns ``(rows, page_end_id)``: at most ``batch_size`` *probeable* rows, but the
    scan may reach past them so un-probeable URLs (magnet:, empty) cannot wedge the
    cursor forever. The caller advances to ``page_end_id``, the highest id actually
    seen, probed or not."""
    batch_size = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    evidence = _available_evidence(conn) if evidence is None else list(evidence)
    where, params = _pending_where(only_unchecked=only_unchecked,
                                   stale_after_seconds=stale_after_seconds, site=site,
                                   evidence=evidence)
    sql = _SELECT_PENDING_SQL.format(
        predicate=where,
        extra=_extra_columns(evidence, _available_run_columns(conn)))
    params = dict(params, after=int(after_id), limit=batch_size * _SCAN_WINDOW_MULTIPLIER)
    rows = [dict(row) for row in conn.execute(sql, params)]
    selected, seen = [], int(after_id)
    for row in rows:
        seen = int(row["id"])
        if should_probe(row):
            selected.append(row)
            if len(selected) >= batch_size:
                break
    return selected, seen


#: The column list of :data:`_SELECT_PENDING_SQL`, repeated for the ids walk:
#: keep the two in step — a column added to one belongs in the other.
_IDS_PAGE_SQL = """
    SELECT id, release_id, source_url, final_url, service, source_name,
           playback_type, is_temporary, status, http_status, is_resumable,
           last_checked_at{extra}
      FROM download_sources
     WHERE id IN ({placeholders})
     ORDER BY id
"""


def _iter_ids_page(conn: sqlite3.Connection, ids: list[int], offset: int,
                   batch_size: int, evidence: list[str] | None = None):
    """One page of an explicit id list, mirroring :func:`iter_pending`.

    Returns ``(rows, page_end_id, new_offset, exhausted)``: at most
    ``batch_size`` *probeable* rows from ``ids[offset:]``. ``page_end_id`` is
    the highest id in the slice, probed or not, so un-probeable ids
    (magnet:, empty) cannot wedge the walk; ``exhausted`` is true when the
    slice consumed the list.
    """
    batch_size = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    evidence = _available_evidence(conn) if evidence is None else list(evidence)
    page = [int(i) for i in ids[offset:offset + batch_size]]
    if not page:
        return [], int(ids[-1]) if ids else 0, offset, True
    extra = _extra_columns(evidence, _available_run_columns(conn))
    sql = _IDS_PAGE_SQL.format(
        extra=extra, placeholders=", ".join("?" for _ in page))
    rows = [dict(row) for row in conn.execute(sql, page)]
    selected, seen = [], int(page[-1])
    for row in rows:
        if should_probe(row):
            selected.append(row)
    return selected, seen, offset + len(page), offset + len(page) >= len(ids)


def _clearance_for_conn(conn):
    """A :class:`host_clearance.HostClearance` for ``conn``'s file, or None.

    Never raises and never touches the filesystem beyond opening the
    store's own short-lived connections: an in-memory connection (no
    path) or an absent module means "no store", and the sweep probes
    exactly as before. The lazy two-form import mirrors the rest of
    this module (``config`` is never imported here).
    """
    try:
        try:
            from Fast_Fetch.host_clearance import HostClearance
        except ImportError:
            from host_clearance import HostClearance  # type: ignore
        row = conn.execute("PRAGMA database_list").fetchone()
        path = row[2] if row else ""
        if not path:
            return None
        return HostClearance(path)
    except Exception:
        return None


def default_prober(rows, *, workers: int = 4, timeout: float | None = None,
                   sample_bytes: int | None = None, clearance=None):
    """Knock on every row through ``link_health.probe_many`` (ordered like input).

    ``allow_private`` is never set: production probing must not touch internal
    addresses (link_health's SSRF guard). Non-media rows come back with a
    ``blocked_target``/transport error and are recorded as such.

    ``clearance`` (H4 R8) is a ``host_clearance.HostClearance``: a host's
    stored clearance rides on its rows (with the UA that earned it) and
    each result is recorded back — a challenged probe invalidates the
    host at once, a clean 200/206 that sets a clearance cookie captures
    it. ``None`` (the default) probes exactly as before; a store failure
    never breaks a verdict.
    """
    items = []
    for row in rows:
        item = {"url": row.get("final_url") or row.get("source_url") or "",
                "allow_private": False}
        if row.get("source_url"):
            item["final_url"] = row["source_url"]
        if row.get("service"):
            item["service"] = row["service"]
        if clearance is not None:
            try:
                header, ua = clearance.header_for(
                    link_health._host_of(item["url"]))
            except Exception:
                header, ua = None, None
            if header:
                hdrs = dict(item.get("headers") or {})
                hdrs.setdefault("Cookie", header)
                if ua:
                    hdrs["User-Agent"] = ua
                item["headers"] = hdrs
        items.append(item)
    kwargs = {"workers": max(1, int(workers))}
    if timeout is not None:
        kwargs["timeout"] = timeout
    if sample_bytes is not None:
        kwargs["sample_bytes"] = sample_bytes
    results = link_health.probe_many(items, **kwargs)
    if clearance is not None:
        for item, result in zip(items, results):
            try:
                ua = (item.get("headers") or {}).get("User-Agent") \
                    or link_health.USER_AGENT
                clearance.note_probe(item["url"], result, user_agent=ua)
            except Exception:
                pass
    return results


def _cursor_row(conn, scope: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM link_state_cursor WHERE scope = ?", (scope,)).fetchone()


def _write_cursor(conn, scope: str, *, last_id: int, rows_checked: int, rows_updated: int,
                  rows_probed: int, state: str, run_id: str, started_at: float,
                  detail: str) -> None:
    conn.execute(
        """
        INSERT INTO link_state_cursor (scope, last_id, rows_checked, rows_updated,
            rows_probed, state, run_id, started_at, updated_at, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(scope) DO UPDATE SET
            last_id = excluded.last_id,
            rows_checked = link_state_cursor.rows_checked + excluded.rows_checked,
            rows_updated = link_state_cursor.rows_updated + excluded.rows_updated,
            rows_probed = link_state_cursor.rows_probed + excluded.rows_probed,
            state = excluded.state,
            run_id = excluded.run_id,
            updated_at = excluded.updated_at,
            detail = excluded.detail
        """,
        (scope, int(last_id), int(rows_checked), int(rows_updated), int(rows_probed),
         state, run_id, started_at, time.time(), detail))


def _apply_batch(conn, scope: str, run_id: str, started_at: float, updates: list,
                 cursor_to: int, *, sync_proj: bool, evidence: bool,
                 batch_rows: int) -> int:
    """One short write transaction: verdicts + cursor, then release the lock.

    Everything the batch needed from the network happened before this function was
    called, so the exclusive lock lives only for the microseconds an ``executemany``
    of <= ``MAX_BATCH_SIZE`` updates needs. That is the whole reason a 2.3M-row sweep
    can share a database with a live crawler."""
    if not updates:
        with conn:  # BEGIN/COMMIT around the cursor move only
            _write_cursor(conn, scope, last_id=cursor_to, rows_checked=batch_rows,
                          rows_updated=0, rows_probed=0, state="running",
                          run_id=run_id, started_at=started_at, detail="")
        return 0
    params = [
        {key: value for key, value in item.items()
         if key in ("id", "status", "http_status", "is_resumable", "file_size_bytes",
                    "mime_type", "last_checked_at", "checked_at", "probe_error",
                    "protocol", "latency_ms", "speed_mbps", "cors_open",
                    "fail_hard", "fail_flaky", "fail_first_at", "fail_last_at")}
        for item in updates
    ]
    by_status: dict[str, int] = {}
    for item in updates:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(_UPDATE_LEDGER_SQL, params)
        if sync_proj:
            _sync_updates(conn, updates, evidence=evidence)
        _write_cursor(conn, scope, last_id=cursor_to, rows_checked=batch_rows,
                      rows_updated=len(params), rows_probed=len(params),
                      state="running", run_id=run_id, started_at=started_at,
                      detail=json.dumps(by_status, sort_keys=True))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(params)


def _sync_updates(conn, updates: list, *, evidence: bool = True) -> None:
    """Mirror verdicts onto ``cat_links`` (and append ``cat_link_evidence``).

    Matched by the new ``ledger_link_id`` first; when that is NULL (a row projected
    before the column existed) fall back to the URL the projection was built from and
    backfill the key, so the next sweep is index-fast. A link that is not in the
    projection is simply not synced — the rebuild picks it up; we never insert
    catalog rows behind the projector's back."""
    touched: list[int] = []
    for item in updates:
        row = conn.execute(
            "SELECT id, ledger_link_id FROM cat_links WHERE ledger_link_id = ? LIMIT 1",
            (item["id"],)).fetchone()
        if row is None and item.get("source_url"):
            row = conn.execute(
                "SELECT id, ledger_link_id FROM cat_links"
                " WHERE url = ? OR url = ? ORDER BY id DESC LIMIT 1",
                (item.get("source_url"), item.get("final_url"))).fetchone()
            if row is not None:
                conn.execute("UPDATE cat_links SET ledger_link_id = ? WHERE id = ?",
                             (item["id"], row["id"]))
        if row is None:
            continue
        link_id = int(row["id"])
        touched.append(link_id)
        conn.execute(
            """
            UPDATE cat_links
               SET state = ?, resumable = ?, accepts_ranges = ?, cors_open = ?,
                   http_status = ?, protocol = ?,
                   content_type = COALESCE(?, content_type),
                   size_bytes = COALESCE(?, size_bytes),
                   latency_ms = ?, speed_mbps = ?, last_evidence_at = ?
             WHERE id = ?
            """,
            (state_for(item["status"]), item["resumable"], item["is_resumable"],
             item["cors_open"], item["http_status"], item["protocol"], item["mime_type"],
             item["file_size_bytes"], item["latency_ms"], item["speed_mbps"],
             item["checked_at"], link_id))
        if evidence and _has_table(conn, "cat_link_evidence"):
            # The journal records what the probe saw (`verdict`), not the
            # written `status`: a held 404 is still a failed sample, so the
            # fold's strike walk sees it even while the state stays put.
            conn.execute(
                """
                INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,
                    content_type, size_bytes, latency_ms, speed_mbps, accepts_ranges, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (link_id, item["checked_at"],
                 1 if item.get("verdict", item["status"]) == STATUS_ACTIVE else 0,
                 item["protocol"], item["http_status"], item["mime_type"],
                 item["file_size_bytes"], item["latency_ms"], item["speed_mbps"],
                 item["is_resumable"], item["probe_error"] or None))
    if touched:
        # One scoped rank refresh per batch, AFTER the new columns landed, so the
        # ladder is computed from this probe and not from the values it replaced.
        marks = ",".join(str(int(value)) for value in touched)
        conn.execute(f"UPDATE cat_links SET rank_score = {RANK_SCORE_EXPR}"
                     f" WHERE id IN ({marks})")
        # Serve gate (2026-12-11): a fresh verdict can prove (or un-prove)
        # its work. Refresh just the touched works so a title appears the
        # moment its first link is proven — no re-projection needed. The
        # gate is OFF by default; this only maintains the column.
        try:
            try:
                import serve_gate
            except ImportError:  # pragma: no cover - package fallback
                from Fast_Fetch import serve_gate  # type: ignore
            work_ids = [row[0] for row in conn.execute(
                f"SELECT DISTINCT work_id FROM cat_links WHERE id IN ({marks})")]
            serve_gate.refresh_proven(conn, work_ids)
        except Exception:      # noqa: BLE001 — verdicts already landed
            pass


def state_for(status: str) -> str:
    """Ledger status -> projected ``cat_links.state``.

    ``parked`` folds to ``unchecked``: the projection's vocabulary is closed
    (``unchecked|active|dead|expired|unknown`` — ``validate_catalog_full``
    enforces it, and ``catalog_v2._link_state_of`` folds an out-of-vocabulary
    ledger status the same way), and a parked link is not a verified-playable
    one. The ledger keeps the truth (``parked``); the projection only ever
    claims what it can score. A parked row is therefore never served as a
    verified winner, and never counted as dead."""
    if not status or status == STATUS_UNVERIFIED:
        return PROJECTED_UNCHECKED
    if status == STATUS_PARKED:
        return PROJECTED_UNCHECKED
    if status in (STATUS_ACTIVE, STATUS_DEAD, STATUS_EXPIRED):
        return status
    return PROJECTED_UNCHECKED


#: The rank ladder, imported once so the projection and this sync cannot drift.
def _rank_expr() -> str:
    try:
        try:
            from Fast_Fetch import catalog_v2
        except ImportError:
            import catalog_v2  # type: ignore
        return catalog_v2.RANK_SCORE_EXPR
    except Exception:
        return "rank_score"


RANK_SCORE_EXPR = _rank_expr()


def _host_of_url(url: str) -> str:
    """Hostname of a verdict's URL, lowercased; "" when there is none.

    Identical to ``serve_verify._host_of`` (netloc, not hostname) so the
    sweep and the serve path key the same host the same way: the host is the
    authority that answered (or failed to), never the path or the query.
    """
    try:
        return urllib.parse.urlsplit(str(url or "")).netloc.lower()
    except ValueError:
        return ""


#: Statuses in which the endpoint *answered*: the host is alive even when the
#: link itself is unusable — 401/403/429 is an expired signature or a
#: throttle, not a dead host (see ``classify()`` and
#: ``serve_verify.verify_candidate``). ``dead`` is the only failure: the
#: endpoint gave no usable answer.
_HOST_OK_STATUSES = (STATUS_ACTIVE, STATUS_EXPIRED)


def _host_outcomes(updates: list) -> list[tuple[str, bool]]:
    """(host, answered?) pairs for one batch of verdicts.

    Keyed by the link's own host (``source_url`` — the bridge/download host
    ``circuit_open`` and ``host_rank_score`` are keyed by), not the resolved
    file's host: a dead file on a shared CDN says nothing about the CDN, and
    the existing ``host_health`` rows are all bridge hosts.
    """
    outcomes: list[tuple[str, bool]] = []
    for item in updates or []:
        host = _host_of_url(item.get("source_url") or item.get("final_url") or "")
        if not host:
            continue
        # The host feed records what the probe saw (`verdict`), not the
        # written `status`: a held 404 still proves the host failed to
        # answer usefully, exactly as a flipped one does.
        outcomes.append((host, item.get("verdict", item["status"]) in _HOST_OK_STATUSES))
    return outcomes


def _record_host_health(conn: sqlite3.Connection,
                        outcomes: list[tuple[str, bool]]) -> dict:
    """Feed one run's verdicts into ``host_health`` (best-effort, never fatal).

    Uses ``serve_verify``'s own recorders, so the circuit-breaker semantics
    (consecutive failures, doubling back-off, ``measured_at``) cannot drift
    from the serve path's. Failures replay first, then successes, so a host
    that answered at least once in this run ends with a closed circuit and
    ``consecutive_failures = 0``; a host that answered nothing keeps its
    failure streak. Returns {"hosts", "successes", "failures"}.
    """
    counts = {"hosts": 0, "successes": 0, "failures": 0}
    if not outcomes:
        return counts
    try:
        try:
            from Fast_Fetch import serve_verify
        except ImportError:
            import serve_verify  # type: ignore
    except ImportError:
        return counts
    counts["hosts"] = len({host for host, _ in outcomes})
    try:
        for host, answered in outcomes:
            if not answered:
                serve_verify.record_host_failure(conn, host)
                counts["failures"] += 1
        for host, answered in outcomes:
            if answered:
                serve_verify.record_host_success(conn, host)
                counts["successes"] += 1
    except sqlite3.Error:
        pass
    return counts


def propagate(conn: sqlite3.Connection, *, scope: str = "default", prober=None,
              batch_size: int = DEFAULT_BATCH_SIZE, max_batches: int | None = None,
              workers: int = 4, only_unchecked: bool = True,
              stale_after_seconds: float | None = DEFAULT_STALE_AFTER_SECONDS,
              site: str | None = None, sync_projection: bool | None = None,
              resume: bool = True, progress=None, dry_run: bool = False,
              max_rows: int | None = None, timeout: float | None = None,
              ids: list[int] | None = None) -> dict:
    """Walk the ledger in bounded pages and write real verdicts. resumable by design.

    Args:
        scope: names one independent cursor, so two sweeps (e.g. per site) never
            fight over one position.
        prober: ``fn(rows) -> sequence of ProbeResult/dict/None``. Defaults to
            :func:`default_prober` (real network, SSRF-guarded). Tests inject a fake.
        batch_size: rows per page (clamped to ``MAX_BATCH_SIZE``).
        max_batches: stop after this many pages — how a cron job takes a slice of a
            3M-row catalog without ever holding the DB.
        only_unchecked: skip rows that already carry a verdict. False re-probes
            everything (idempotent: the same truth written twice changes nothing).
        stale_after_seconds: re-probe a verdict older than this (default 30 days).
        sync_projection: mirror verdicts into ``cat_links``. Auto-detects by default.
        resume: start where the cursor stopped. False rewinds to id 0.
        dry_run: write nothing. Without an explicit ``prober`` it is a *plan*: it
            counts the rows that need a verdict and makes no request at all, so an
            operator can point it at 3M rows and read the number safely. Pass a
            ``prober`` with ``dry_run`` only when knocking is intended.
        ids: an explicit row list to walk instead of the id-ordered pending
            scan (2026-11-15, link sweep: the demand-first phase probes the
            pressed rows from ``resolved_cache``). The list is deduped and
            sorted; the stored cursor is ignored for this walk — the list IS
            the work — and an exhausted list reports ``complete``. Pages of
            only un-probeable ids advance the offset without counting a batch.

    Returns a summary dict: rows_checked / rows_updated / batches / by_status /
    last_id / state ('complete' or 'running') / host_health (hosts measured,
    successes, failures — only on a real, non-dry run).
    """
    if not dry_run:
        ensure_schema(conn)
    if sync_projection is None:
        sync_projection = _has_table(conn, "cat_links")
    if sync_projection and not dry_run:
        ensure_projection_schema(conn)
    evidence = _available_evidence(conn)
    # A plan must not reach the network: a dry run over this catalog would else
    # issue three million HTTP requests. Probing only happens when asked for.
    plan_only = bool(dry_run) and prober is None
    # H4 R8: the live sweep reads the shared clearance store (and feeds it
    # back) when it probes for real. A fake prober, a plan-only dry run, or
    # an unavailable store keeps the old behaviour — clearance=None.
    _clearance = _clearance_for_conn(conn) if (prober is None and not plan_only) else None
    prober = prober or (lambda rows: default_prober(
        rows, workers=workers, timeout=timeout, clearance=_clearance))

    cursor_row_exists = _has_table(conn, "link_state_cursor")
    existing = _cursor_row(conn, scope) if cursor_row_exists else None
    cursor = 0
    started = float(existing["started_at"] or time.time()) if existing else time.time()
    if resume and existing is not None and str(existing["state"]) != "complete":
        cursor = int(existing["last_id"] or 0)
    # An explicit id list is its own work: the stored cursor is ignored, and
    # the walk starts at the head of the (deduped, sorted) list.
    ids_list: list[int] | None = None
    ids_offset = 0
    if ids is not None:
        cursor = 0
        ids_list = sorted({int(i) for i in ids if int(i) > 0})
    run_id = f"{int(time.time() * 1000)}-{scope}"
    if not dry_run:
        conn.execute(
            "INSERT INTO link_state_runs (run_id, scope, started_at) VALUES (?, ?, ?)",
            (run_id, scope, started))
        conn.commit()

    summary = {"scope": scope, "run_id": run_id, "batches": 0, "rows_checked": 0,
               "rows_updated": 0, "rows_probed": 0, "by_status": {}, "last_id": cursor,
               "state": "running", "dry_run": bool(dry_run), "plan_only": plan_only,
               "schema_ready": "checked_at" in evidence}
    # Per-host outcomes for this run; fed into host_health when the run
    # finalises (normal completion) or parks its cursor (interrupted) — never
    # on a dry run, which writes nothing.
    host_outcomes: list[tuple[str, bool]] = []
    if plan_only:
        summary["note"] = ("plan: counted the rows that need a verdict, made no request,"
                           " wrote nothing. Pass --apply to work through them.")
    if not evidence:
        summary["note"] = ("no evidence columns and no cursor table: this connection is "
                           "read-only on an uninstalled catalog; every row is pending")
    try:
        while True:
            if max_batches is not None and summary["batches"] >= int(max_batches):
                break
            if max_rows is not None and summary["rows_checked"] >= int(max_rows):
                break
            if ids_list is not None:
                rows, page_end, ids_offset, exhausted = _iter_ids_page(
                    conn, ids_list, ids_offset, batch_size, evidence)
                if not rows and exhausted:
                    summary["state"] = "complete"
                    break
                if not rows:
                    # A page of only un-probeable ids: advance past it
                    # without counting a batch or a probe.
                    cursor = int(page_end)
                    summary["last_id"] = cursor
                    continue
            else:
                rows, page_end = iter_pending(conn, after_id=cursor, batch_size=batch_size,
                                              only_unchecked=only_unchecked,
                                              stale_after_seconds=stale_after_seconds, site=site,
                                              evidence=evidence)
                if not rows:
                    summary["state"] = "complete"
                    break
            if plan_only:
                summary["rows_pending"] = summary.get("rows_pending", 0) + len(rows)
                summary["rows_checked"] += len(rows)
                summary["batches"] += 1
                cursor = int(page_end)
                summary["last_id"] = cursor
                if progress:
                    progress(summary)
                continue
            verdicts = list(prober(rows) or [])
            updates = []
            for index, row in enumerate(rows):
                payload = verdicts[index] if index < len(verdicts) else None
                item = verdict_for(row, payload)
                if item is not None:
                    updates.append(item)
            for item in updates:
                summary["by_status"][item["status"]] = \
                    summary["by_status"].get(item["status"], 0) + 1
            host_outcomes.extend(_host_outcomes(updates))
            summary["rows_checked"] += len(rows)
            summary["rows_updated"] += 0 if dry_run else len(updates)
            summary["rows_probed"] += len(rows)
            summary["batches"] += 1
            cursor = int(page_end)
            summary["last_id"] = cursor
            if dry_run:
                summary["state"] = "running"
            else:
                _apply_batch(conn, scope, run_id, started, updates, cursor,
                             sync_proj=sync_projection, evidence=True, batch_rows=len(rows))
            if progress:
                progress(summary)
        if not dry_run:
            with conn:
                # A complete walk rewinds to 0 so the next scheduled run (or the
                # stale re-probe) starts from the top; an unfinished one parks the
                # cursor exactly where we stopped, which is the resume point.
                _write_cursor(conn, scope, last_id=0 if summary["state"] == "complete" else cursor,
                              rows_checked=0, rows_updated=0, rows_probed=0,
                              state=summary["state"], run_id=run_id, started_at=started,
                              detail=json.dumps(summary["by_status"], sort_keys=True))
                conn.execute(
                    "UPDATE link_state_runs SET finished_at = ?, rows_checked = ?,"
                    " rows_updated = ?, by_status = ?, detail = 'end' WHERE run_id = ?",
                    (time.time(), summary["rows_checked"], summary["rows_updated"],
                     json.dumps(summary["by_status"], sort_keys=True), run_id))
                # The sweep is the only scheduled measurement job left: feed
                # its verdicts into host_health in the same transaction, so a
                # run either records its links and its hosts, or neither.
                summary["host_health"] = _record_host_health(conn, host_outcomes)
    except BaseException as exc:  # interrupted, killed, network blowup: keep the cursor
        if not dry_run:
            try:
                with conn:
                    _write_cursor(conn, scope, last_id=cursor, rows_checked=0,
                                  rows_updated=0, rows_probed=0, state="interrupted",
                                  run_id=run_id, started_at=started,
                                  detail=f"{type(exc).__name__}: {exc}"[:400])
                    conn.execute(
                        "UPDATE link_state_runs SET finished_at = ?, rows_checked = ?,"
                        " rows_updated = ?, detail = ? WHERE run_id = ?",
                        (time.time(), summary["rows_checked"], summary["rows_updated"],
                         f"interrupted {type(exc).__name__}"[:200], run_id))
                    # Committed batches still measured their hosts.
                    summary["host_health"] = _record_host_health(conn, host_outcomes)
            except sqlite3.Error:
                pass
        raise
    return summary


def mark_unverified(conn: sqlite3.Connection, *, batch_size: int = 1000,
                    max_batches: int | None = None, scope: str = "honesty-backfill",
                    dry_run: bool = False, resume: bool = True) -> dict:
    """Downgrade the *inherited lie*: rows that still say ``active`` but carry no
    evidence of ever being checked become ``unverified``.

    This is what makes ``viewer.py``'s existing
    ``WHERE status = 'active'`` count honest without editing viewer.py. Batched the
    same way as the sweep (bounded page, cursor, one short transaction), because a
    single ``UPDATE`` over 3M rows would lock the catalog against the crawler for
    minutes. Nothing is deleted, and a row re-acquires a real status the moment the
    prober reaches it."""
    ensure_schema(conn)
    cursor_row = _cursor_row(conn, scope)
    cursor = 0 if cursor_row is None or not resume else int(cursor_row["last_id"] or 0)
    if cursor_row is not None and not resume:
        cursor = 0
    batch_size = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    moved = 0
    batches = 0
    while True:
        if max_batches is not None and batches >= int(max_batches):
            break
        ids = [int(row[0]) for row in conn.execute(
            """
            SELECT id FROM download_sources
             WHERE id > ? AND (status IS NULL OR status = '' OR status = 'active')
               AND checked_at IS NULL AND last_checked_at IS NULL
               AND (http_status IS NULL OR http_status = 0)
             ORDER BY id LIMIT ?
            """, (cursor, batch_size)).fetchall()]
        if not ids:
            break
        cursor = ids[-1]
        batches += 1
        if not dry_run:
            marks = ",".join(str(value) for value in ids)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    f"UPDATE download_sources SET status = '{STATUS_UNVERIFIED}'"
                    f" WHERE id IN ({marks})")
                _write_cursor(conn, scope, last_id=cursor, rows_checked=len(ids),
                              rows_updated=len(ids), rows_probed=0, state="running",
                              run_id=scope, started_at=time.time(), detail="unverified")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        moved += len(ids)
        if len(ids) < batch_size:
            break
    if not dry_run:
        with conn:
            _write_cursor(conn, scope, last_id=0 if max_batches is None else cursor,
                          rows_checked=0, rows_updated=0, rows_probed=0,
                          state="complete" if max_batches is None else "running",
                          run_id=scope, started_at=time.time(), detail="backfill end")
    return {"scope": scope, "batches": batches, "rows_moved": moved,
            "last_id": cursor, "dry_run": bool(dry_run)}


# ── honest statistics ────────────────────────────────────────────────────────

#: Counts keyed by the status a row *means*, so an unprobed ``active`` never
#: inflates ``active_sources``. Built per connection from the columns that exist, so
#: it answers on an uninstalled catalog too (``--stats`` with no ``--apply``).
def _summary_sql(evidence: list[str]) -> str:
    unprobed = " AND ".join(
        "(http_status IS NULL OR http_status = 0)" if name == "http_status"
        else f"{name} IS NULL" for name in evidence) or "1"
    return f"""
    SELECT CASE
             WHEN status IS NULL OR status = '' THEN '{STATUS_UNVERIFIED}'
             WHEN status <> '{STATUS_ACTIVE}' THEN status
             WHEN {unprobed} THEN '{STATUS_UNVERIFIED}'
             ELSE '{STATUS_ACTIVE}'
           END AS state,
           COUNT(*) AS n,
           SUM(CASE WHEN is_resumable = 1 THEN 1 ELSE 0 END) AS resumable,
           SUM(CASE WHEN is_temporary = 1 THEN 1 ELSE 0 END) AS temporary
      FROM download_sources
     GROUP BY state
     ORDER BY n DESC
    """


_PROJECTION_SUMMARY_SQL = """
    SELECT COALESCE(NULLIF(state, ''), 'unverified') AS state, COUNT(*) AS n,
           SUM(CASE WHEN resumable = 1 OR accepts_ranges = 1 THEN 1 ELSE 0 END) AS resumable,
           SUM(CASE WHEN ephemeral = 1 THEN 1 ELSE 0 END) AS temporary
      FROM cat_links
     GROUP BY state
"""


def status_summary(conn: sqlite3.Connection, *, projection: bool = False) -> dict:
    """Real status distribution + verification coverage, or an honest zero.

    ``coverage`` is the number today's dashboard cannot show: how much of the
    catalog we have actually knocked on. An empty catalog reports
    ``{"total": 0, "coverage": 0.0}``, never ``active``."""
    table = "cat_links" if projection else "download_sources"
    if not _has_table(conn, table):
        return {"total": 0, "by_status": {}, "resumable": 0, "temporary": 0,
                 "checked": 0, "coverage": 0.0, "unavailable": table}
    if projection:
        sql = _PROJECTION_SUMMARY_SQL
        unknown = (PROJECTED_UNCHECKED, "unknown", STATUS_UNVERIFIED)
    else:
        sql = _summary_sql(_available_evidence(conn))
        unknown = (STATUS_UNVERIFIED,)
    by_status, resumable = {}, 0
    temporary, checked, total = 0, 0, 0
    for row in conn.execute(sql):
        name = str(row["state"] or STATUS_UNVERIFIED)
        count = int(row["n"] or 0)
        by_status[name] = by_status.get(name, 0) + count
        total += count
        resumable += int(row["resumable"] or 0)
        temporary += int(row["temporary"] or 0)
        if name not in unknown:
            checked += count
    return {
        "total": total,
        "by_status": by_status,
        "resumable": resumable,
        "temporary": temporary,
        "checked": checked,
        "coverage": round(checked / total, 4) if total else 0.0,
    }


def stats_payload(conn: sqlite3.Connection, *, posts_table: str = "posts",
                  releases_table: str = "releases") -> dict:
    """The body ``/api/v1/stats`` should serve.

    Same keys viewer.py returns today (so the shipped Android app keeps working)
    plus the honest extras. ``active_sources`` here counts *verified* liveness:
    an unprobed catalog reports 0 active and ``verification_coverage: 0.0``
    instead of the current 100%-by-construction claim.

    viewer.py:2577-2593 still runs its own SQL
    (``SELECT COUNT(*) FROM download_sources WHERE status = 'active'``), which is
    why ``mark_unverified()`` exists: after that backfill viewer's number is
    honest too, with viewer.py untouched.
    """
    summary = status_summary(conn)
    by_status = summary["by_status"]
    counts = {}
    for name, table in (("posts", posts_table), ("releases", releases_table),
                        ("sources", "download_sources")):
        counts[name] = (int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                        if _has_table(conn, table) else 0)
    return {
        "posts": counts["posts"],
        "releases": counts["releases"],
        "sources": counts["sources"],
        "active_sources": by_status.get(STATUS_ACTIVE, 0),
        "resumable_sources": summary["resumable"],
        "temporary_sources": summary["temporary"],
        "unverified_sources": by_status.get(STATUS_UNVERIFIED, 0),
        "dead_sources": by_status.get(STATUS_DEAD, 0),
        "expired_sources": by_status.get(STATUS_EXPIRED, 0),
        "checked_sources": summary["checked"],
        "verification_coverage": summary["coverage"],
        "by_status": by_status,
    }


# ── read helpers the tier ladder uses ────────────────────────────────────────

def candidate_links(conn: sqlite3.Connection, release_id: int, *, ledger: bool = True) -> list[dict]:
    """One print's links as plain dicts carrying *real* state, ready for
    ``tiers.for_release``.

    A ledger row's ``status`` is deliberately rewritten through
    :func:`effective_status`, so the tier ladder sees ``unverified`` rather than
    the inherited ``active`` claim and refuses to reward it with the +40 liveness
    bonus (tiers.score) it cannot back up."""
    if ledger:
        rows = conn.execute(
            "SELECT * FROM download_sources WHERE release_id = ? ORDER BY id",
            (int(release_id),)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM cat_links WHERE release_id = ? ORDER BY id",
                            (int(release_id),)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["status"] = effective_status(item)
        item.setdefault("is_temporary", item.get("is_temporary") or 0)
        out.append(item)
    return out


# ── CLI ──────────────────────────────────────────────────────────────────────

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="link_state.py",
        description="Propagate link_health verdicts into the catalog ledger, in "
                    "bounded resumable batches.")
    parser.add_argument("--db", required=True, help="catalog SQLite file to work on")
    parser.add_argument("--scope", default="default",
                        help="cursor name (use one per catalog/site slice)")
    parser.add_argument("--apply", action="store_true",
                        help="actually write; without it this is a read-only plan")
    parser.add_argument("--stats", action="store_true",
                        help="print honest status_summary / stats_payload and exit")
    parser.add_argument("--mark-unverified", action="store_true",
                        help="first downgrade evidence-free 'active' rows to 'unverified'")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-batches", type=int, default=None,
                        help="stop after N pages (how a cron job takes a slice)")
    parser.add_argument("--max-rows", type=int, default=None)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--site", default=None, help="only links under one source_site")
    parser.add_argument("--all-rows", action="store_true",
                        help="re-probe rows that already carry a verdict")
    parser.add_argument("--stale-hours", type=float,
                        default=DEFAULT_STALE_AFTER_SECONDS / 3600.0,
                        help="re-probe a verdict older than this (0 = never)")
    parser.add_argument("--restart", action="store_true", help="ignore the saved cursor")
    parser.add_argument("--projection", action="store_true",
                        help="summarise cat_links instead of download_sources for --stats")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    path = Path(args.db)
    if not path.exists():
        print(f"[!] no such database: {path}", file=sys.stderr)
        return 2
    if not args.apply:
        conn = connect(path, read_only=True)
        try:
            if args.stats:
                print(json.dumps(status_summary(conn, projection=args.projection),
                                 indent=2, sort_keys=True))
                return 0
            summary = propagate(
                conn, scope=args.scope, batch_size=args.batch_size,
                max_batches=args.max_batches, max_rows=args.max_rows,
                stale_after_seconds=(args.stale_hours * 3600) if args.stale_hours else None,
                only_unchecked=not args.all_rows, site=args.site,
                resume=not args.restart, dry_run=True)
            summary["plan"] = "read-only connection: nothing was written"
            print(json.dumps(summary, indent=2, sort_keys=True))
            print("[i] pass --apply to probe and write. (Production catalog deploy is the "
                  "operator's call.)", file=sys.stderr)
        finally:
            conn.close()
        return 0

    conn = connect(path)
    try:
        print(f"[i] schema: {ensure_schema(conn)}")
        if args.stats:
            print(json.dumps(stats_payload(conn), indent=2, sort_keys=True))
            return 0
        if args.mark_unverified:
            moved = mark_unverified(conn, batch_size=max(args.batch_size, 1000),
                                    resume=not args.restart)
            print(f"[✓] honesty backfill: {moved['rows_moved']} rows -> '{STATUS_UNVERIFIED}'"
                  f" in {moved['batches']} batches")
        result = propagate(
            conn, scope=args.scope, batch_size=args.batch_size,
            max_batches=args.max_batches, max_rows=args.max_rows, workers=args.workers,
            stale_after_seconds=(args.stale_hours * 3600) if args.stale_hours else None,
            only_unchecked=not args.all_rows, site=args.site, resume=not args.restart,
            progress=lambda done: print(
                f"  [{done['last_id']:>10}] batches={done['batches']}"
                f" checked={done['rows_checked']} updated={done['rows_updated']}"
                f" {done['by_status']}", flush=True))
        result["after"] = status_summary(conn)
        print(json.dumps(result, indent=2, sort_keys=True))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
