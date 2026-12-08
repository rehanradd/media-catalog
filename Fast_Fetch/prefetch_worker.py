#!/usr/bin/env python3
"""
Fast_Fetch/prefetch_worker.py — background prefetch pool for Tier-1 stream links.
═════════════════════════════════════════════════════════════════════════════
`resolved_cache.py` says the expensive resolver should run "on a miss (or in
the prefetch pool, later, with source='pool')". This is that pool worker.

The JIT resolver (`fast_fetch.resolve_live_source`) turns a stored bridge URL
into a playable token when a user asks for it. That is correct but cold: the
first viewer of a popular title pays the full unwrap latency (measured ~42 s
solo on this box), and a token that quietly died mid-evening fails in the
player instead of at the desk. This daemon keeps the hottest end of the
catalog warm so the stream route answers from cache:

* It selects the top N (default 200) priority titles. No play-count column
  exists in the ledger (`viewer.py` says the same and refuses to invent one),
  so priority uses the only popularity-adjacent signal we carry: how many
  prints and mirrors the catalog holds for the work, tie-broken by recency —
  identical to the "trending" sort already published by the browse API.
* For each title it finds the Tier-1 link: the single best *playable* winner
  across the title's releases, ranked by `tiers.for_release` (band, then
  playback kind, then live-ness, then measured server preference) — the exact
  link the "Auto" player would start at.
* Warmth is judged by `resolved_cache.lookup_cache` itself, so the pool and
  the request path share one freshness rule: a row counts when its horizon
  (`reverify_after`, already capped and margin-adjusted from the observed
  TTL) still lies at least one hour ahead. Anything else — missing, inside
  the hour, failure-circuited, IP-bound — is re-resolved through the
  production JIT path and written back with `record_resolved_cache(...,
  source='pool')`, which stores the *observed* expiry and only the heuristics
  when the host declared nothing. A row is never written for a failed
  resolve: the table holds accepted URLs only. Failed links are backed off
  in-process (the schema deliberately has no failure row), so a dead Tier-1
  candidate is retried every `--fail-backoff` seconds rather than every
  sweep.

Politeness is part of the contract: one resolve at a time, a fixed delay
between resolves, and a `/proc/loadavg` gate before every single one — this
box also serves the API, and a warm-up that slows down live playback has
failed at its own job. The gate waits at most `--max-wait-seconds` (300 s)
for a quiet slot, then yields the sweep instead of hanging a scheduled run.

RUN MODE (gap A7, 2026-11-11): a systemd timer + oneshot service, shipped
beside this file as `radd-prefetch.timer` / `radd-prefetch.service` and
installed by the landing (see `PREFETCH_RUNBOOK.md`). The timer fires a
`--once` sweep every 6 hours (00:30, 06:30, 12:30, 18:30 PKT) — the shortest
cache horizon — so rows are re-warmed before they go cold. The ceiling is
4.0: measured 2026-11-11 the box idles at load ~0.1 (the 6–8 idle of
2026-11-04 was the five qoder/agy agent lanes, retired since), so 4.0 parks
the worker only under genuine saturation on this 1-vCPU box, and the timer
re-fires a yielded sweep six hours later. The service also runs at Nice=19
with idle IO class, the same deprioritisation as the backup unit. Cron is
not installed on this box; systemd timers are the scheduler here. Until the
units are installed the pool does not run and the request path is the only
resolver — the live `resolved_cache` proves it: 1 JIT row, 0 pool rows.

PRE-PEAK FILL (play-fast §2 (j), 2026-11-16): the same machinery, timed to
the evening instead of the clock. `radd-prefetch-fill.timer` fires a
`--fill` run at 18:00 PKT and `radd-prefetch-topup.timer` a top-100 top-up
at 21:00 — so the titles pressed in the 19:00–23:00 peak were re-resolved
an hour or two earlier instead of paying the 8–14 s cold resolve live.
A fill warms, per title, the START rung the player presses first (480p
when the title has one, else the auto rung) plus the AUTO rung when it
differs — at most two links per title, one per band, so a top-200 fill
cannot quietly become a top-2000 resolve. Hubcloud-family links resolve
LAST (their FSL/FSLv2 URLs live ~5 h, the shortest banked lives). The
pick is the trending/recency order with operator pins (`--pins`, post
ids, at most 20) first. Overlap guard: the fill, the top-up and the
ordinary sweeps share one flock (`/tmp/radd-prefetch.lock`); a run that
finds it held yields at once, and every run waits for the autocrawl
merge's own lock before resolving (the top-up waits up to 45 min for it,
because the 20:01 merge runs until ~21:30). See `PREFETCH_RUNBOOK.md`.

Adult law applies here before anywhere else: the priority query excludes
`is_18_plus=1` posts *and* any post sharing a `canonical_key` with a flagged
one, so this worker never even resolves a link for a flagged work, let alone
caches a playable token for it. The JIT path would refuse too (and answers
`not_found` under v2); refusing earlier is cheaper and leaves nothing to leak.

Stdlib only, like everything else in Fast_Fetch. Run it under systemd or
`nohup`; SIGINT/SIGTERM finish the current wait and exit cleanly.

Usage:
    python3 -S Fast_Fetch/prefetch_worker.py                 # daemon, forever
    python3 -S Fast_Fetch/prefetch_worker.py --once          # single pass
    python3 -S Fast_Fetch/prefetch_worker.py --once --fill   # pre-peak fill, top 200
    python3 -S Fast_Fetch/prefetch_worker.py --once --topup  # evening top-up, top 100
    python3 -S Fast_Fetch/prefetch_worker.py --once --live   # warm-200: the LIVE DB
    python3 -S Fast_Fetch/prefetch_worker.py --dry-run       # show plan only
    python3 -S Fast_Fetch/prefetch_worker.py --limit 3 --db /tmp/scratch.db

Warm-200 (--live, 2026-12-08): the default modes warm the MERGED
catalog, but the live API serves the LIVE DB — only 3 of 132 pool
rows exist in the live download_sources, so the merged warm is ~99%
wasted for live users. --live selects the top 200 LIVE works
(demand first, then link-count/quality/rating/recency, all
available_stream=1) and warms, per work, the best link per band for
play AND a file row per band for download. It yields while a gate
holds the sweep (/tmp/fast-probe-sweep.stop). See the warm200 design
note beside this file.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

try:
    import fcntl  # Unix-only; the overlap guard fails open without it
except ImportError:  # pragma: no cover - the worker runs on Linux
    fcntl = None

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

#: panel_feed is imported lazily (see _load_panel_feed), never at module
#: top: it imports config, and config freezes DB_PATH at import time, so
#: an eager import here would freeze the default DB before main() honours
#: --db (the dry-run CLI test caught it: "no such table: posts" on a
#: scratch DB, because get_db opened the frozen default instead).
_panel_feed = None
_panel_feed_tried = False


def _load_panel_feed():
    """The operator's tuning-knob/pause reader, or None. Never raises.

    Imported on first use — by then main() has already set RADD_DB_PATH
    from --db, so config freezes the right database.
    """
    global _panel_feed, _panel_feed_tried
    if not _panel_feed_tried:
        _panel_feed_tried = True
        try:
            import panel_feed as _pf
            _panel_feed = _pf
        except Exception:  # pragma: no cover - panel_feed is importable in-repo
            _panel_feed = None
    return _panel_feed

#: The pool this worker keeps warm, and the rhythm it keeps it warm with.
#: The shipped pool size (200) and the shipped resolve concurrency (1,
#: serial) are the answers when the panel is unwired; when the panel IS
#: wired, the operator's `prefetch_queue` knob sizes the pool and
#: `prefetch_concurrency` sizes the resolve fan-out (panel bounds 0..500
#: and 1..2). `warmup_count` caps how many links one sweep resolves
#: (panel bound 0..200; 0 means "no cap" in the panel, so an unwired panel
#: answers no cap at all).
TOP_N = 200
RESOLVE_DELAY_SECONDS = 2.0      # between two resolves, never between skips
LOAD_CEILING = 4.0               # 1-minute /proc/loadavg above which we wait
                                 # (gap A7, measured 2026-11-11: the box idles
                                 # at ~0.1 since the agent lanes retired, so
                                 # 4.0 parks the worker only under genuine
                                 # saturation of this 1-vCPU box; the 2.0 it
                                 # replaces parked it permanently while the
                                 # lanes held idle load at 6-8)
LOAD_POLL_SECONDS = 15.0         # how often we re-read loadavg while gated
MAX_WAIT_SECONDS = 300.0         # longest a sweep waits for a quiet slot,
                                 # then it yields and the next timer firing
                                 # retries (a timer-driven oneshot must never
                                 # hang until systemd kills it)
MIN_FRESH_WINDOW_SECONDS = 3600.0  # "warm" = horizon at least this far ahead
SCAN_INTERVAL_SECONDS = 900.0    # pause between full sweeps
FAILURE_BACKOFF_SECONDS = 15 * 60.0  # in-process retry delay for cold links

#: Pre-peak fill (play-fast §2 (j), 2026-11-16): the evening run that warms
#: the top titles before the 19:00–23:00 peak. One fill warms, per title,
#: the START rung the player presses first (480p when the title has one,
#: else the auto rung) plus the AUTO rung (highest playable band) when it
#: differs — at most two links per title, one per band. Two is the cap that
#: keeps a top-200 fill from quietly becoming a top-2000 resolve; the
#: same-band backups stay cold — they only matter when the winner fails,
#: and warming them would triple the fill.
FILL_LINKS_PER_TITLE = 2
FILL_START_BAND = "480p"
#: Evening top-up size (2026-11-17, measured live): 100 titles, up from
#: 50. At 20:25 PKT — 2.4 h after the 18:00 fill, mid-peak — only 66 of
#: the top 200 titles were still warm and 223 of 308 pool rows had already
#: passed reverify_after, so the 18:00 rows for ranks 51–100 are largely
#: cold by 21:00 and the old top-50 top-up left them to rot until the
#: 00:30 sweep. The top-up only resolves cold rows, so the added cost is
#: bounded by its warmup cap (2 links x 100 titles = 200) under the run's
#: own load gate; ranks 201+ stay cold — the next step after this one is
#: measured, not this one. The top-up service passes no --limit, so this
#: constant is what the live 21:00 run actually warms.
FILL_TOPUP_LIMIT = 100
#: Cap on the releases one fill scans per post (E92, 2026-12-03): a series
#: post can hold thousands of releases (One Piece: 8,316) and building a
#: ladder per release took ~90 s on the live box. The fill only needs two
#: links (start rung + auto rung), so scanning past a few hundred releases
#: buys nothing — a post with more warms the best bands among the first
#: ones scanned, and the press re-verifies cold tiers live, so a missed
#: band is a missed warm, never a wrong answer. Small posts (fewer
#: releases than the cap) are unchanged.
FILL_MAX_RELEASES = 200
#: Services whose unwrap can mint the short-lived hubcloud-family URLs
#: (FSL ~5 h, FSLv2 ~5 h — the shortest banked lives in the catalog;
#: corrected 2026-11-24 DOC-01: fresh mints measure 18000s, not 28800s).
#: The fill resolves these LAST so their clock starts as late as possible.
#: The variant (FSL vs FSLv2) is only known AFTER the unwrap — the stored
#: service label cannot distinguish them — so the whole family goes last.
#: Same set the resolver itself dispatches on (fast_fetch.py, the hubcloud
#: branch). A link counts as family when its service is in this set or its
#: stored URL names hubcloud.
HUBCLOUD_FAMILY_SERVICES = ("fsl_r2", "hubcloud_10g", "hubcloud")
#: Overlap guard (1-vCPU box: two heavy jobs share one core, and the
#: 2026-11-11 outage was a backup overlapping a sweep). The fill, the
#: top-up and the ordinary sweeps all take the same lock file with flock;
#: whoever holds it runs, whoever finds it held yields. The file is never
#: deleted — a stale file is harmless, the lock dies with the process
#: (same pattern as the autocrawl's /tmp/radd_autocrawl.lock).
PREFETCH_LOCK_PATH = "/tmp/radd-prefetch.lock"
AUTOCRAWL_LOCK_PATH = "/tmp/radd_autocrawl.lock"

#: Warm-200 (live mode, 2026-12-08): the prefetch worker warms the
#: MERGED catalog by default, but the live API serves the LIVE DB — and
#: only 3 of 132 pool rows exist in the live download_sources (measured
#: live: 130/132 are merged ids the live API never looks up). --live
#: warms the live DB instead (cat_works/cat_releases/cat_links, ids
#: via ledger_link_id, exactly as catalog_api mints them), so the
#: banked rows are the ones a live play/download actually looks up.
#: The live DB is read through the fast_fetch.db symlink
#: (RADD_DB_PATH in the warm200 unit), so it always tracks the current
#: live file across swaps.
#: Bands warmed per title (best first by band rank, capped): the
#: playable bands the ladder returns, at most this many — typically
#: 1080p/720p/480p. A band whose winner resolves to a playlist banks
#: play-only; the download file row comes from the best file-kind
#: backup in the same band (see live_band_links).
WARM_BANDS_PER_TITLE = 3
#: File kinds a download row may be banked from. A 'url' backup is a
#: cloud_page the resolver unwraps: resolved with want="download" it
#: yields a file (or fails and banks nothing), so it qualifies — and
#: it must, because cloud_page is the live catalog's dominant kind.
#: An embed/bridge never qualifies (the player cannot start them).
WARM_FILE_KINDS = ("direct", "download", "url")
#: Failover depth per band: when a band's winner fails to resolve, the
#: warmer walks this many backups (score order, cross-release) before
#: the band stays cold for this sweep. The stored "active" flag is not
#: proof a link resolves — the top-5 proof run had 10 of 15 winners
#: fail — so a winner-only warmer leaves most bands cold.
WARM_FAILOVER_BACKUPS = 2
#: Gate stop file (fast-probe-sweep.stop): a --live run yields when a
#: gate holds the sweep, exactly like g2_daily_backup refuses. The
#: warmer reads the live DB read-only and writes only the ops bank, but
#: a gate is re-projecting/swapping the DB, so rows banked mid-gate
#: could be for links about to change. The merged modes do not check
#: it (unchanged behaviour).
GATE_STOP_FILE = "/tmp/fast-probe-sweep.stop"
#: user_state.db (watch_observations) lives beside the ledger; the
#: demand read derives its path from the ledger dir unless
#: RADD_USER_STATE_DB names it. Missing/unreadable answers "no watch
#: demand" — never an error.
USER_STATE_ENV = "RADD_USER_STATE_DB"


def _tuning_knob(name, default):
    """One operator tuning knob, or `default` when the panel cannot answer.

    A consumer's shipped behaviour is its own default, not the panel's
    seed, so an unwired panel changes nothing. Never raises.
    """
    feed = _load_panel_feed()
    if feed is None:
        return default
    try:
        return feed.tuning_knob(name=name, default=default)
    except Exception:
        return default


def _prefetch_paused():
    """True when the operator paused all prefetching. Never raises."""
    feed = _load_panel_feed()
    if feed is None:
        return False
    try:
        return feed.is_paused(
            target_type="prefetch_global", target_id="all")
    except Exception:
        return False


# ── plan §3.1: the ledger is read-only here; cache state lives in the ──
# ops file. The daemon is the only ledger writer; background workers
# write tap-time state to the ops file and read the ledger read-only.

def _ledger_path(fast_fetch=None):
    """The ledger path this run reads: --db (via RADD_DB_PATH, set by
    main() before fast_fetch is imported), else fast_fetch's frozen
    config value, else config's own default. The env var wins: the
    test harness points it at a scratch ledger after fast_fetch was
    already imported with the default frozen in."""
    env = os.environ.get("RADD_DB_PATH")
    if env:
        return Path(env).expanduser().resolve()
    if fast_fetch is not None:
        return Path(fast_fetch.DB_PATH).expanduser().resolve()
    import config
    return Path(config.DB_PATH).expanduser().resolve()


@contextlib.contextmanager
def _ledger_ro_conn(ledger_path=None, *, fast_fetch=None):
    """A read-only ledger connection (URI mode=ro) for the worker's
    reads. Never opened read-write: opening RW would create the file
    when missing and take a write-capable handle on the daemon's file."""
    if ledger_path is None:
        ledger_path = _ledger_path(fast_fetch)
    conn = sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True,
                           timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _has_table(conn, table) -> bool:
    """True when `conn` carries a table named `table`. Never raises."""
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (str(table),)).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _ledger_has_table(ledger_conn, table) -> bool:
    """True when the ledger connection carries `table`.

    The cache used to live beside the ledger, so code that assumed it
    there must ask first: a ledger with no cache table at all answers a
    miss through the ops file, never an exception.
    """
    return _has_table(ledger_conn, table)


def _resolved_cache_conn(ledger_conn, *, write=False):
    """The ops connection for the cache (plan §3.1).

    write=False returns an `ops_db.ops_read` connection (read-only ops
    conn, no flock — the first run bootstraps the schema through one
    short ops_write when the ops file has no cache table yet, so a
    lookup on a fresh deploy is a miss, not an error); write=True
    returns an `ops_db.ops_write` context manager holding the ops flock
    for one short bounded bank. Returns a context manager in both
    cases — the caller uses it with `with`.

    `ops_db` is imported lazily: it imports `config`, and config
    freezes DB_PATH at import time, so an eager import here would
    freeze the default DB before main() honours --db (the same trap as
    panel_feed, above).
    """
    import ops_db
    if write:
        return ops_db.ops_write(ledger_conn)
    return ops_db.ops_read(ledger_conn)

_STOP = False


def _handle_stop(signum, frame):
    global _STOP
    _STOP = True


def log(msg: str) -> None:
    print(f"[prefetch {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def sleep_chunks(seconds: float) -> None:
    """Sleep that reacts to SIGINT/SIGTERM within a fifth of a second.

    `time.sleep` is restarted after a handled signal since PEP 475, so a
    plain 15-minute sleep would ignore the stop flag for its whole duration.
    """
    deadline = time.time() + seconds
    while not _STOP:
        remaining = deadline - time.time()
        if remaining <= 0:
            return
        time.sleep(min(0.2, remaining))


def current_load() -> float:
    """1-minute load average, or 0.0 where /proc/loadavg does not exist.

    On a non-Linux box there is no measured number to gate on and inventing
    one would gate us to a fiction; the resolve delay alone still throttles.
    """
    try:
        with open("/proc/loadavg") as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _try_flock(path):
    """Non-blocking exclusive flock on `path`, or None when held/unavailable.

    Opens (creating) the lock file and tries LOCK_EX|LOCK_NB. Returns the
    open file object — the caller holds it for as long as the lock must
    last and closes it to release. None means another process holds the
    lock, the file cannot be opened, or flock is unavailable on this box
    (fail-open: the load gate still throttles the run). Never raises.
    """
    if fcntl is None:
        return None
    try:
        handle = open(path, "a+b")
    except OSError:
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def wait_for_autocrawl_lock(lock_path, max_wait_seconds):
    """True when no autocrawl merge holds its lock (or it freed in time).

    Probes the merge's own lock file the way the merge's own guard does: a
    held lock means the merge is writing to the live DB, and a fill that
    resolves against it would both slow the merge and bank rows the merge
    may rewrite. Polls every LOAD_POLL_SECONDS up to `max_wait_seconds`,
    then answers False and the caller yields the run. A box without flock
    answers True at once (cannot detect the merge; the load gate still
    applies). The probe takes the lock and releases it immediately — the
    race between release and the first resolve is the same any check has,
    and the per-resolve load gate is the backstop. Never raises.
    """
    if fcntl is None:
        return True
    started = time.time()
    logged = False
    while not _STOP:
        handle = _try_flock(lock_path)
        if handle is not None:
            handle.close()
            return True
        if not logged:
            log("autocrawl merge is running; waiting for its lock")
            logged = True
        if max_wait_seconds is not None:
            remaining = max_wait_seconds - (time.time() - started)
            if remaining <= 0:
                return False
            sleep_chunks(min(LOAD_POLL_SECONDS, remaining))
        else:
            sleep_chunks(LOAD_POLL_SECONDS)
    return False


def wait_for_quiet_machine(load_ceiling: float,
                           max_wait_seconds: float | None = None) -> tuple[bool, bool, bool]:
    """Returns (did_block, stopping, timed_out).

    Blocks until 1-minute loadavg drops to the ceiling. With max_wait_seconds
    set, gives up after that long and reports timed_out — a timer-driven sweep
    must yield and let the next firing retry, not hang the oneshot service
    until systemd kills it. With max_wait_seconds None it waits forever (the
    old behaviour, kept for a hand-run daemon). The sleep never overshoots
    the deadline: it sleeps min(poll, remaining) each round.
    """
    blocked = False
    started = time.time()
    while not _STOP:
        load = current_load()
        if load <= load_ceiling:
            break
        if not blocked:
            log(f"load {load:.2f} > {load_ceiling:.1f}; waiting")
            blocked = True
        if max_wait_seconds is not None:
            remaining = max_wait_seconds - (time.time() - started)
            if remaining <= 0:
                return blocked, False, True
            sleep_chunks(min(LOAD_POLL_SECONDS, remaining))
        else:
            sleep_chunks(LOAD_POLL_SECONDS)
    return blocked, _STOP, False


def select_priority_posts(conn: sqlite3.Connection, limit: int,
                          only_ids: tuple[int, ...] | None = None) -> list[sqlite3.Row]:
    """Top `limit` works by the ledger's only honest popularity proxy.

    The adult exclusion is deliberately two clauses: a flagged row is out, and
    so is every row whose `canonical_key` names a flagged work — 407
    unflagged twin rows across 394 mixed-flag keys (measured on production
    `posts`; the same figure `catalog_exporter.py` pins, and the older
    "442 / 455" pair is stale) are still reachable under an unflagged twin,
    and a prefetcher must not warm the twin of a hidden title. `only_ids`
    restricts the pick to those posts (the fill's pins) under the SAME
    exclusion — a pin is an operator's wish, never a bypass of the adult
    law — returned in priority order; the caller reorders pins itself.
    """
    sql = """
        SELECT p.id AS post_id,
               COALESCE(NULLIF(TRIM(p.clean_title), ''), p.title) AS title,
               COUNT(DISTINCT r.id) + COUNT(DISTINCT s.id) AS priority
        FROM posts p
        LEFT JOIN releases r ON r.post_id = p.id
        LEFT JOIN download_sources s ON s.release_id = r.id
        WHERE p.is_18_plus = 0
          AND (p.canonical_key IS NULL OR NOT EXISTS (
                   SELECT 1 FROM posts f
                   WHERE f.is_18_plus = 1 AND f.canonical_key = p.canonical_key))
        """
    params: list = []
    if only_ids:
        sql += " AND p.id IN (%s)" % ", ".join("?" for _ in only_ids)
        params.extend(int(i) for i in only_ids)
    sql += """
        GROUP BY p.id
        ORDER BY priority DESC, p.id DESC
        LIMIT ?
        """
    params.append(int(limit))
    return conn.execute(sql, params).fetchall()


def tier1_source_id(conn: sqlite3.Connection, tiers, post_id: int) -> int | None:
    """The download_sources id the "Auto" player would pick first for this work.

    Reuses `tiers.for_release` rather than re-ranking, so there is exactly one
    definition of "best copy" in the repo. Winners are compared by band:
    2160p beats 1080p beats … beats unspecified, and only play-mode tiers
    qualify — a download-only title has nothing to warm.
    """
    best: tuple[int, int] | None = None  # (band_index, source_id); lower index wins
    for release in conn.execute("SELECT * FROM releases WHERE post_id = ?", (post_id,)):
        links = [dict(row) for row in conn.execute(
            "SELECT * FROM download_sources WHERE release_id = ?", (release["id"],))]
        if not links:
            continue
        ladder = tiers.for_release(dict(release), links)
        for tier in ladder.get("tiers", []):
            if tier.get("mode") != "play" or not tier.get("link"):
                continue
            band_index = tiers.BANDS.index(tier["band"]) if tier["band"] in tiers.BANDS \
                else len(tiers.BANDS)
            source_id = tier["link"].get("id")
            if source_id is None:
                continue
            if best is None or band_index < best[0]:
                best = (band_index, int(source_id))
    return best[1] if best else None


def fill_links_for_post(conn: sqlite3.Connection, tiers, post_id: int) -> list[int]:
    """The 1–2 links a pre-peak fill warms for one title (fill mode only).

    The first press resolves the START rung — 480p when the title has a
    playable 480p tier (the shipped default start), else the auto rung
    (the highest playable band, which is also the fallback start rung) —
    and the Detail pre-resolve warms the AUTO rung (the best allowed
    print). Warming the single Tier-1 winner, as the ordinary sweep does,
    would leave the rung the player actually presses first cold. At most
    two links, one per band; the same-band backups stay cold (they only
    matter when the winner fails). Download-only titles warm nothing.
    Reuses `tiers.for_release` + `tiers.merge`, so there is still exactly
    one definition of "best copy" in the repo.

    The ladder build is CAPPED at ``FILL_MAX_RELEASES`` releases (E92,
    2026-12-03): a series post can hold thousands of releases and the
    per-release ladder took ~90 s on the live box. A post with more
    releases warms the best bands among the first ones scanned; a missed
    band is a missed warm, never a wrong answer, because the press
    re-verifies cold tiers live. Small posts are unchanged.
    """
    ladders = []
    for release in conn.execute(
            "SELECT * FROM releases WHERE post_id = ? LIMIT ?",
            (post_id, FILL_MAX_RELEASES)):
        links = [dict(row) for row in conn.execute(
            "SELECT * FROM download_sources WHERE release_id = ?", (release["id"],))]
        if not links:
            continue
        ladders.append(tiers.for_release(dict(release), links))
    if not ladders:
        return []
    merged = tiers.merge(ladders)
    playable = [t for t in merged.get("tiers", [])
                if t.get("playable") and t.get("link")]
    if not playable:
        return []
    auto = merged.get("auto") or {}
    auto_tier = next((t for t in playable if t["band"] == auto.get("band")), None)
    start_tier = next(
        (t for t in playable if t["band"] == FILL_START_BAND), None) or auto_tier
    links: list[int] = []
    for tier in (start_tier, auto_tier):
        if tier is None:
            continue
        source_id = tier["link"].get("id")
        if source_id is not None and int(source_id) not in links:
            links.append(int(source_id))
    return links


def _norm_title_for_match(title) -> str:
    """A title reduced to letters/digits for the demand title+year fallback.

    The demand ledger's merged post titles and the live works' titles
    are the same film under different punctuation/case ("Final
    Destination" vs "Final Destination (2000)"), so the fallback
    compares this normalised form plus the year — never a substring
    match, which would happily map a sequel onto its parent.
    """
    import re as _re
    text = str(title or "").lower()
    text = _re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def select_priority_works_live(conn: sqlite3.Connection, limit: int,
                               only_ids: tuple[int, ...] | None = None,
                               ) -> list[sqlite3.Row]:
    """Top `limit` LIVE works by the ledger's only honest popularity proxy.

    The live twin of `select_priority_posts`: priority is how many
    prints and mirrors the live catalog holds for the work
    (COUNT DISTINCT cat_releases + COUNT DISTINCT cat_links),
    tie-broken by quality, rating, then recency — the same shape as
    the "trending" sort the browse API already publishes. Two
    differences from the merged pick, both load-bearing for a live
    warmer: `available_stream = 1` restricts the pool to works that
    CAN be warm (the merged pick wastes 69-78 of 200 slots on posts
    with no playable link at all), and the adult exclusion is the
    live flag (`is_18_plus = 0`) — the live DB already folded twins,
    so there is no unflagged-twin row left to exclude the way the
    merged pick must. `only_ids` restricts the pick to those works
    (the demand pins) under the SAME exclusion.
    """
    sql = """
        SELECT w.id AS work_id,
               w.title AS title,
               COUNT(DISTINCT r.id) + COUNT(DISTINCT l.id) AS priority
        FROM cat_works w
        LEFT JOIN cat_releases r ON r.work_id = w.id
        LEFT JOIN cat_links l ON l.work_id = w.id
        WHERE w.is_18_plus = 0 AND w.available_stream = 1
        """
    params: list = []
    if only_ids:
        sql += " AND w.id IN (%s)" % ", ".join("?" for _ in only_ids)
        params.extend(int(i) for i in only_ids)
    sql += """
        GROUP BY w.id
        ORDER BY priority DESC, w.best_quality_score DESC,
                 w.imdb_rating DESC, w.updated_at DESC, w.id DESC
        LIMIT ?
        """
    params.append(int(limit))
    return conn.execute(sql, params).fetchall()


#: Projection kind -> tiers kind for live cat_links rows. The live
#: projection (catalog_v2.classify_link) speaks its own words
#: (cdn_direct / cloud_page / bridge / embed / download_only); the
#: ranking (tiers) speaks direct / url / download / hls_manifest.
#: The row's `playability` decides whether a cloud_page is a stream
#: to resolve (url) or a download-only page (download). An embed is
#: never playable (Doraemon 2026: the player cannot start it, and
#: catalog_api._link_playable agrees) — it stays `embed` so tiers
#: refuses it, and a bridge stays `bridge` (playability "none").
#: Without this translation the ladder sees kinds it does not know
#: (cloud_page/cdn_direct score the 40-point default and are never
#: playable), so 190 of the 200 selected live works warmed nothing.
_LIVE_KIND_MAP = {
    "cdn_direct": "direct",
    "download_only": "download",
}


def _tiers_kind(row: dict) -> str:
    """The tiers kind for one live cat_links row."""
    kind = str(row.get("kind") or "").lower()
    if kind in _LIVE_KIND_MAP:
        return _LIVE_KIND_MAP[kind]
    if kind == "cloud_page":
        playability = str(row.get("playability") or "").lower()
        if playability in ("stream", "both", "resolve_required"):
            return "url"
        return "download"
    return kind


def live_band_links(conn: sqlite3.Connection, tiers,
                    work_id: int) -> list[dict]:
    """The per-band links a live warm warms for one work (live mode only).

    The live twin of `fill_links_for_post`: builds the merged ladder
    from the work's cat_releases/cat_links (link dicts carry
    id=ledger_link_id, exactly as catalog_api mints the pressable
    handle — never the projected cat id, which 404s after a rebuild)
    and returns, per playable band (best first, at most
    WARM_BANDS_PER_TITLE), the winner's ledger id plus the best
    file-kind backups in the same band. A band whose winner resolves
    to a playlist banks play-only; the download file row comes from
    one of those backups (kind in WARM_FILE_KINDS). It also returns
    `backups`: the full ordered backup list (playable, any kind) for
    the failover pass — a winner on a dead release can never reach a
    working copy on another release through the resolver's own
    per-release failover, so the warmer walks these itself. A work with no
    playable band warms nothing — same as the fill's download-only
    rule. The ladder build is CAPPED at FILL_MAX_RELEASES releases
    (same E92 cap as the fill): a series work can hold thousands of
    releases, and a missed band is a missed warm, never a wrong
    answer, because the press re-verifies cold tiers live.
    """
    ladders = []
    for release in conn.execute(
            "SELECT * FROM cat_releases WHERE work_id = ?"
            " ORDER BY quality_score DESC LIMIT ?",
            (int(work_id), FILL_MAX_RELEASES)):
        links = []
        for row in conn.execute(
                "SELECT * FROM cat_links WHERE release_id = ?"
                " AND ledger_link_id IS NOT NULL", (release["id"],)):
            link = dict(row)
            link["id"] = int(row["ledger_link_id"])
            # Translate the projection kind to the tiers vocabulary
            # (see _tiers_kind): without it the ladder cannot rank or
            # play the live catalog's cloud_page/cdn_direct links.
            link["kind"] = _tiers_kind(link)
            links.append(link)
        if not links:
            continue
        ladders.append(tiers.for_release(
            {"quality": release["resolution"] or release["quality_label"],
             "codec": release["codec"],
             "size_bytes": release["size_bytes"],
             "resolution": release["resolution"],
             "quality_label": release["quality_label"]},
            links))
    if not ladders:
        return []
    merged = tiers.merge(ladders)
    playable = [t for t in merged.get("tiers", [])
                if t.get("playable") and t.get("link")]
    if not playable:
        return []
    playable.sort(key=lambda t: tiers.band_rank(t["band"]))
    out = []
    for tier in playable[:WARM_BANDS_PER_TITLE]:
        winner = tier["link"]
        winner_id = winner.get("id")
        if winner_id is None:
            continue
        file_backups = []
        for backup in tier.get("backups") or []:
            if backup is None:
                continue
            kind = str(backup.get("kind") or "").lower()
            if kind not in WARM_FILE_KINDS:
                continue
            backup_id = backup.get("id")
            if backup_id is None or int(backup_id) == int(winner_id):
                continue
            file_backups.append(int(backup_id))
        # The full ordered backup list (playable, any kind, score order)
        # is the failover ladder: the resolver's own failover is
        # per-release, so a winner on a dead release can never reach a
        # working copy on another release — the warmer must walk the
        # band's backups itself when the winner fails to resolve.
        backups = []
        for backup in tier.get("backups") or []:
            if backup is None:
                continue
            backup_id = backup.get("id")
            if backup_id is None or int(backup_id) == int(winner_id):
                continue
            backups.append(int(backup_id))
        out.append({"band": tier["band"],
                    "winner": int(winner_id),
                    "winner_kind": str(winner.get("kind") or "").lower(),
                    "file_backups": file_backups,
                    "backups": backups[:WARM_FAILOVER_BACKUPS]})
    return out


def _queue_live_download(ops_conn, ledger_conn, resolved_cache, band, now,
                         min_fresh, failure_backoff, todo, title,
                         banked_kind=None, deferred_bands=None):
    """Queue a band's download file row when the winner cannot serve it.

    `banked_kind` is the winner's banked kind when it is already warm
    ('file' or 'playlist'); None when the winner is cold and the
    stored kind (band["winner_kind"]) decides instead. A file winner
    needs nothing — its row serves download too. A playlist winner
    needs the first file backup that is not already warm and not in
    backoff, resolved with want="download". An uncertain stored kind
    ('url'/'resolve') cannot decide yet — the band is recorded in
    `deferred_bands` for the post-Phase-2 pass, once the banked kind
    is known. Never raises: a download row that cannot be decided is
    a cold download, not an error.
    """
    try:
        file_backups = band.get("file_backups") or []
        if not file_backups:
            return
        if banked_kind is not None:
            if banked_kind == "file":
                return
        else:
            stored = str(band.get("winner_kind") or "").lower()
            if stored in WARM_FILE_KINDS:
                return
            if stored not in ("hls_manifest", "dash_manifest"):
                if deferred_bands is not None:
                    deferred_bands.append(
                        (band["winner"], title, list(file_backups)))
                return
        for backup in file_backups:
            if now < failure_backoff.get(backup, 0.0):
                continue
            hit = resolved_cache.lookup_cache(
                ops_conn, backup, want="download", now=now,
                ledger_conn=ledger_conn)
            if hit is not None and horizon_seconds_left(hit, now) >= min_fresh:
                return  # a file row is already warm for this band
            todo.append((backup, title, "download"))
            return
    except Exception:      # noqa: BLE001 — a cold download is not an error
        return


def _live_work_for_post(live_conn, post_row) -> int | None:
    """One merged post row -> its live work id, or None.

    The demand ledger names merged post ids; the live warmer needs
    live work ids. Three tries, most exact first: the post's imdb_id,
    then its tmdb_id, then a normalised title+year match (exact, and
    unique — an ambiguous title maps to nothing rather than to the
    wrong film). A mapped work must be public and streamable, or it
    is not warmable and maps to nothing.
    """
    try:
        imdb_id = (post_row["imdb_id"] or "").strip() if "imdb_id" in post_row.keys() else ""
        tmdb_id = post_row["tmdb_id"] if "tmdb_id" in post_row.keys() else None
        for column, value in (("imdb_id", imdb_id), ("tmdb_id", tmdb_id)):
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            row = live_conn.execute(
                "SELECT id FROM cat_works WHERE %s = ?"
                " AND is_18_plus = 0 AND available_stream = 1" % column,
                (value,)).fetchone()
            if row is not None:
                return int(row[0])
        title = _norm_title_for_match(
            post_row["clean_title"] or post_row["title"])
        year = post_row["year"]
        if title and year:
            rows = live_conn.execute(
                "SELECT id FROM cat_works WHERE is_18_plus = 0"
                " AND available_stream = 1 AND year = ?",
                (int(year),)).fetchall()
            matches = [int(r[0]) for r in rows
                       if _norm_title_for_match(
                           _live_work_title(live_conn, int(r[0]))) == title]
            if len(matches) == 1:
                return matches[0]
    except Exception:      # noqa: BLE001 — an unmappable post is no demand
        return None
    return None


def _live_work_title(live_conn, work_id: int) -> str:
    try:
        row = live_conn.execute(
            "SELECT title FROM cat_works WHERE id = ?",
            (int(work_id),)).fetchone()
        return str(row[0] or "") if row else ""
    except Exception:      # noqa: BLE001 — a missing title is no match
        return ""


def _demand_live_work_ids(ops_conn, live_conn, *, limit: int = 20,
                          user_state_conn=None) -> tuple[int, ...]:
    """Live work ids real demand names, hottest first (live mode only).

    Two real signals, no invented popularity:
    * `shared_warm_demand` (ops): merged post ids with cold presses in
      the last DEMAND_WINDOW_HOURS, hottest first, mapped to live
      works via _live_work_for_post. A post that never entered the
      live DB (or maps to a flagged/unstreamable work) drops out.
    * `watch_observations` (user_state): live work_keys users actually
      watched, most recent first — already live keys, no mapping.
      The connection is opened by the caller when available; None
      means "no watch signal", never an error.
    Capped at `limit` so demand can never crowd out the priority pick.
    Never raises: an unreadable ledger answers ().
    """
    try:
        import resolved_cache
        ids: list[int] = []
        if _has_table(ops_conn, "shared_warm_demand") and \
                _ledger_has_table(live_conn, "posts"):
            hours = resolved_cache.DEMAND_WINDOW_HOURS
            stamp = time.localtime(time.time() - float(hours) * 3600)
            cutoff_day = time.strftime("%Y-%m-%d", stamp)
            rows = ops_conn.execute(
                "SELECT d.work_id, SUM(d.cold_presses) AS presses"
                " FROM shared_warm_demand d"
                " WHERE (d.day, d.hour) >= (?, ?)"
                " GROUP BY d.work_id HAVING presses >= ?"
                " ORDER BY presses DESC, d.work_id ASC LIMIT ?",
                (cutoff_day, stamp.tm_hour,
                 int(resolved_cache.DEMAND_MIN_PRESSES),
                 int(limit))).fetchall()
            for row in rows:
                post = live_conn.execute(
                    "SELECT * FROM posts WHERE id = ?",
                    (int(row[0]),)).fetchone()
                if post is None:
                    continue
                work_id = _live_work_for_post(live_conn, post)
                if work_id is not None and work_id not in ids:
                    ids.append(work_id)
        if user_state_conn is not None:
            try:
                rows = user_state_conn.execute(
                    "SELECT work_key, MAX(last_seen_at) AS last_seen"
                    " FROM watch_observations GROUP BY work_key"
                    " ORDER BY last_seen DESC LIMIT ?",
                    (int(limit),)).fetchall()
                for row in rows:
                    hit = live_conn.execute(
                        "SELECT id FROM cat_works WHERE work_key = ?"
                        " AND is_18_plus = 0 AND available_stream = 1",
                        (str(row[0]),)).fetchone()
                    if hit is not None and int(hit[0]) not in ids:
                        ids.append(int(hit[0]))
            except Exception:      # noqa: BLE001 — no watch signal
                pass
        return tuple(ids[:int(limit)])
    except Exception:      # noqa: BLE001 — an unreadable ledger is no demand
        return ()


def _user_state_conn(ledger_path):
    """A read-only user_state.db connection beside the ledger, or None.

    watch_observations lives in user_state.db, next to the ledger
    file; RADD_USER_STATE_DB names it when it lives elsewhere.
    Fail-open by design: a missing/unreadable file means "no watch
    demand", and the caller must treat None exactly that way.
    """
    try:
        import os as _os
        path = _os.environ.get(USER_STATE_ENV)
        if not path:
            base = Path(ledger_path).expanduser().resolve() \
                if ledger_path else None
            if base is None:
                return None
            path = str(base.parent / "user_state.db")
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                               timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:      # noqa: BLE001 — no watch signal
        return None


def _gate_holds_sweep(stop_file) -> bool:
    """True when a gate owns the sweep (the stop file exists).

    The live warmer yields while a gate is open: the gate is
    re-projecting/swapping the DB, so rows banked mid-gate could be
    for links about to change. A missing/unreadable path answers
    False — a warmer that cannot see the file must not invent a gate.
    """
    try:
        return Path(stop_file).exists()
    except Exception:      # noqa: BLE001 — an unreadable path is no gate
        return False


def _hubcloud_family_ids(conn: sqlite3.Connection, source_ids) -> set[int]:
    """Source ids whose stored link belongs to the hubcloud family.

    The FSLv2 variant is only known AFTER the unwrap — the stored service
    label cannot distinguish FSL from FSLv2 — so the whole family goes
    last in a fill. Same membership the resolver itself dispatches on.
    """
    if not source_ids:
        return set()
    placeholders = ", ".join("?" for _ in source_ids)
    rows = conn.execute(
        "SELECT id, service, source_url FROM download_sources "
        "WHERE id IN (%s)" % placeholders,
        tuple(int(i) for i in source_ids)).fetchall()
    return {int(row["id"]) for row in rows
            if str(row["service"] or "") in HUBCLOUD_FAMILY_SERVICES
            or "hubcloud" in str(row["source_url"] or "").lower()}


def parse_pins(text) -> tuple[int, ...]:
    """Comma-separated post ids from --pins, or (). At most 20, in order,
    deduped; a non-integer or non-positive entry is dropped with a log
    line. A pin is an operator's wish, never a bypass: the adult
    exclusion still applies when the pins are selected.
    """
    if not text:
        return ()
    pins: list[int] = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            pid = int(part)
        except ValueError:
            log(f"ignoring unparseable pin {part!r}")
            continue
        if pid <= 0 or pid in pins:
            continue
        pins.append(pid)
    if len(pins) > 20:
        log(f"keeping the first 20 pins of {len(pins)}")
        pins = pins[:20]
    return tuple(pins)


def horizon_seconds_left(row: dict, now: float) -> float:
    """How long a cache hit stays servable — the same column the request path obeys.

    `lookup_cache` already refused rows past `reverify_after` (and open failure
    circuits / IP-bound tokens), so any row reaching here is servable; the pool
    asks the stricter question: is it servable a full hour from now?
    """
    return row["reverify_after"] - now


def _resolve_one(*, fast_fetch, resolved_cache, source_id, title,
                   load_ceiling, max_wait_seconds: float | None = None,
                   fail_backoff, verbose, _failure_backoff,
                   delay=0.0, ledger_path=None, want: str = "either"):
    """Resolve one source and bank it.

    Returns one of "resolved", "failed", "resolved_gated",
    "failed_gated", "stopping", "timed_out".

    One unit of the pool's work, written so the serial loop and the
    parallel fan-out call the same code: wait for a quiet machine, resolve
    (v2, the honest contract — a failed unwrap answers no_playable_source
    instead of success+stale, and the cache never stores a URL we believe
    is dead), and bank the answer on the caller's own ops connection. A broken
    resolve never kills the daemon; it is a cold link with a backoff.
    `delay` staggers parallel starts so two workers do not hit the same
    host in the same instant. `want` is the resolve contract ("either"
    for the shipped sweep/fill, "watch" for a live play rung,
    "download" for a live file row): a playlist offered to a download
    caller is discarded by the resolver itself, so a download row is
    always a file.
    """
    if delay:
        sleep_chunks(delay)
    blocked, stopping, timed_out = wait_for_quiet_machine(
        load_ceiling, max_wait_seconds)
    if stopping:
        return "stopping"
    if timed_out:
        # The box stayed busy: yield this sweep rather than resolving
        # under load. The timer re-fires in 6h (A7 behaviour, kept).
        wait = (f"{max_wait_seconds:.0f}s" if max_wait_seconds is not None
                else "unbounded")
        log(f"load still above {load_ceiling:.1f} after {wait}; "
            "yielding sweep")
        return "timed_out"
    try:
        # background=True: this is a sweep warm, not a press — slow
        # unwraps (the FilePress prepare poll, ~2 min) may use their
        # long budget here, and the banked answer serves the next press.
        # API-06: this is a background worker, not the request path, so it
        # may mint the filemoon PoW token (allow_pow_solve=True). The mint
        # runs here, off the press path, and the session-scoped token is
        # banked on disk for presses to reuse — a press never waits on a
        # solve. (load-gated above: the sweep yields under load first.)
        result = fast_fetch.resolve_live_source(source_id, v2=True,
                                                want=want,
                                                background=True,
                                                allow_pow_solve=True)
    except Exception as exc:  # a broken resolve must not kill the daemon
        result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
    if result.get("success"):
        _failure_backoff.pop(source_id, None)
        # Each worker banks on its own ops connection: the shared sweep
        # connection is not shared across threads, and the ledger is
        # never written — the daemon is the only ledger writer (plan
        # §3.1). The read-only ledger connection is only the size
        # guard's read half for record_resolved_cache. A bank that
        # fails (ops flock busy, ledger gone mid-sweep) counts as a
        # failed row with the backoff held — a broken bank never kills
        # the daemon, same as a broken resolve.
        try:
            with _ledger_ro_conn(ledger_path,
                                 fast_fetch=fast_fetch) as ledger_conn:
                with _resolved_cache_conn(ledger_conn,
                                          write=True) as ops_conn:
                    stored = resolved_cache.record_resolved_cache(
                        ops_conn, source_id, result, source="pool",
                        ledger_conn=ledger_conn)
        except Exception as exc:  # noqa: BLE001 — a failed bank is a cold link
            _failure_backoff[source_id] = time.time() + fail_backoff
            log(f"bank failed for #{source_id} '{title}': "
                f"{type(exc).__name__}: {exc}")
            return "failed" if not blocked else "failed_gated"
        if stored is False:
            # Branch 2 (self-healing): the bank refused a non-media
            # URL — a resolve that banks nothing counts as a failed
            # row, same as no_playable_source, so the backoff holds
            # it for the rest of the sweep instead of retrying it hot.
            _failure_backoff[source_id] = time.time() + fail_backoff
            log(f"cold #{source_id} '{title}': "
                f"bank refused non-media url")
            return "failed" if not blocked else "failed_gated"
        if verbose:
            remaining = (horizon_seconds_left(stored, time.time())
                         if stored else 0.0)
            log(f"warm #{source_id} '{title}' "
                f"horizon {remaining / 3600.0:.1f}h "
                f"({stored['category']}/{stored['kind']})" if stored else
                f"resolve for #{source_id} returned no cacheable url")
        return "resolved" if not blocked else "resolved_gated"
    _failure_backoff[source_id] = time.time() + fail_backoff
    log(f"cold #{source_id} '{title}': "
        f"{result.get('error') or result.get('code')}")
    return "failed" if not blocked else "failed_gated"


def _demand_pin_ids(ops_conn, ledger_conn, *, limit: int = 20) -> tuple[int, ...]:
    """Post ids the shared demand ledger says are hot, hottest first.

    The pool's demand consumer: a fill/top-up with --demand warms these
    first (after operator pins). Capped at the --pins cap (20) so demand
    can never crowd out the priority pick the way an unbounded list could.
    Never raises: an unreadable ledger answers (), and a candidate whose
    work is flagged — or twins a flagged work — is dropped, the same
    exclusion as `select_priority_posts`.

    Split-file shape (plan §3.1): the demand rows live in the ops file
    (`shared_warm_demand`) while the adult exclusion reads the ledger
    (`posts`), so the aggregate runs on the ops connection and each
    candidate is checked against the ledger. `hot_works` cannot do
    this itself — it joins both tables in one connection, and post-G3
    they live in different files — so the window math and the
    presses-ordering here mirror it exactly.
    """
    try:
        import resolved_cache
        if not _ledger_has_table(ledger_conn, "posts"):
            return ()
        if not _has_table(ops_conn, "shared_warm_demand"):
            return ()
        hours = resolved_cache.DEMAND_WINDOW_HOURS
        stamp = time.localtime(time.time() - float(hours) * 3600)
        cutoff_day = time.strftime("%Y-%m-%d", stamp)
        rows = ops_conn.execute(
            "SELECT d.work_id, SUM(d.cold_presses) AS presses"
            " FROM shared_warm_demand d"
            " WHERE (d.day, d.hour) >= (?, ?)"
            " GROUP BY d.work_id HAVING presses >= ?"
            " ORDER BY presses DESC, d.work_id ASC LIMIT ?",
            (cutoff_day, stamp.tm_hour,
             int(resolved_cache.DEMAND_MIN_PRESSES),
             int(limit))).fetchall()
        ids: list[int] = []
        for row in rows:
            work_id = int(row[0])
            post = ledger_conn.execute(
                "SELECT canonical_key FROM posts WHERE id = ?"
                " AND is_18_plus = 0", (work_id,)).fetchone()
            if post is None:
                continue
            key = post[0]
            if key is not None:
                twin = ledger_conn.execute(
                    "SELECT 1 FROM posts WHERE is_18_plus = 1"
                    " AND canonical_key = ? LIMIT 1", (key,)).fetchone()
                if twin is not None:
                    continue
            ids.append(work_id)
        return tuple(ids)
    except Exception:      # noqa: BLE001 — an unreadable ledger is no demand
        return ()


def prefetch_once(*, limit: int, min_fresh: float, load_ceiling: float,
                  fail_backoff: float, dry_run: bool, verbose: bool,
                  max_wait_seconds: float = MAX_WAIT_SECONDS,
                  _failure_backoff: dict[int, float],
                  workers: int = 1, warmup_count: int | None = None,
                  mode: str = "sweep", pins: tuple[int, ...] = (),
                  demand: bool = False,
                  ledger_path: str | Path | None = None,
                  live: bool = False,
                  gate_stop_file: str | Path | None = None) -> dict:
    """One sweep: select the priority titles, resolve the cold ones.

    `ledger_path` is the ledger to read (None: --db / RADD_DB_PATH /
    fast_fetch's config value). The ledger is opened mode=ro for the
    whole sweep and never written; cache lookups read the ops file and
    banks go through `ops_write` inside `_resolve_one` (plan §3.1).

    `workers` is the resolve fan-out — the operator's `prefetch_concurrency`
    knob (panel, clamped 1..2); 1 is the shipped serial loop, and anything
    above it fans the resolves out across a ThreadPoolExecutor, each worker
    banking on its own connection. `warmup_count` caps how many links one
    sweep resolves — the operator's `warmup_count` knob; None means no cap
    (the shipped behaviour: resolve everything selected). A sweep the
    operator paused (`prefetch_global`) resolves nothing and answers
    zeroed stats.

    `mode="fill"` is the pre-peak fill: pins first (operator's post ids,
    under the same adult exclusion), then the priority pick; up to two
    links per title (start rung + auto rung) instead of the one Tier-1
    winner; hubcloud-family links resolve last. `stats` gains "pins"
    (pinned titles selected) and "links" (distinct links to resolve).

    `demand=True` (fill only) promotes the shared-warm demand ledger's hot
    works to pins — after the operator's own pins, before the priority
    pick — so a title that went hot between runs is warm by the next fill
    instead of cold for every press until the next run. `stats` gains
    "demand" (hot works that survived selection). A sweep ignores it: the
    sweeps exist to keep the pool fresh, not to chase the evening peak.

    `live=True` (warm-200) warms the LIVE DB instead of the merged
    catalog: the selection is the top `limit` live works (demand
    first, then link-count/quality/rating/recency, all
    available_stream=1), and each work warms its best link per band
    for play plus a file row per band for download (see
    `live_band_links`). `stats` gains "bands" (bands warmed) and
    "download_rows" (file rows banked for download). A live run yields
    at once when the gate stop file exists (`gate_stop_file`, default
    GATE_STOP_FILE) — a gate is re-projecting/swapping the DB, so
    rows banked mid-gate could be for links about to change.
    """
    import fast_fetch
    import resolved_cache
    import tiers

    stats = {"posts": 0, "pins": 0, "tier1": 0, "links": 0, "warm": 0,
             "resolved": 0, "failed": 0, "skipped_no_link": 0, "gated": 0,
             "demand": 0, "bands": 0, "download_rows": 0, "failover": 0}
    if _prefetch_paused():
        log("prefetching is paused by the operator (panel pause "
            "prefetch_global); sweep skipped.")
        return stats
    if live and _gate_holds_sweep(
            gate_stop_file if gate_stop_file is not None else GATE_STOP_FILE):
        log("gate holds the sweep (stop file exists); warm-200 yields.")
        return stats
    workers = max(1, int(workers or 1))
    now = time.time()
    if ledger_path is None:
        ledger_path = _ledger_path(fast_fetch)
    # The ledger is read-only for the whole sweep (mode=ro): the daemon
    # is the only ledger writer (plan §3.1), so no init/commit runs on
    # it here — the cache table it used to carry lives in the ops file.
    with _ledger_ro_conn(ledger_path) as conn:
        deferred_bands: list[tuple[int, str, list[int]]] = []
        if live:
            # Warm-200: demand pins first (live work ids), then the
            # live priority pick to fill the pool. The user_state
            # connection is opened here (fail-open: None means no
            # watch signal) and closed with the sweep.
            user_state_conn = _user_state_conn(ledger_path)
            try:
                with _resolved_cache_conn(conn) as ops_conn:
                    demand_ids = _demand_live_work_ids(
                        ops_conn, conn, user_state_conn=user_state_conn)
                pins = tuple(dict.fromkeys((*pins, *demand_ids)))
                if pins:
                    pinned = select_priority_works_live(
                        conn, len(pins), only_ids=pins)
                    order = {wid: idx for idx, wid in enumerate(pins)}
                    pinned = sorted(
                        pinned,
                        key=lambda r: order.get(r["work_id"], len(order)))
                    stats["pins"] = len(pinned)
                    stats["demand"] = len(
                        [p for p in pinned
                         if p["work_id"] in set(demand_ids)])
                    pinned_ids = {r["work_id"] for r in pinned}
                    rest = [w for w in select_priority_works_live(
                        conn, limit + len(pinned))
                        if w["work_id"] not in pinned_ids]
                    works = pinned + rest[:max(0, limit - len(pinned))]
                else:
                    works = select_priority_works_live(conn, limit)
            finally:
                if user_state_conn is not None:
                    user_state_conn.close()
            stats["posts"] = len(works)
            if verbose or dry_run:
                log(f"selected {len(works)} priority live titles")
        else:
            if mode == "fill" and demand:
                with _resolved_cache_conn(conn) as ops_conn:
                    demand_ids = _demand_pin_ids(ops_conn, conn)
                pins = tuple(dict.fromkeys((*pins, *demand_ids)))
            if mode == "fill" and pins:
                pinned = select_priority_posts(conn, len(pins), only_ids=pins)
                order = {pid: idx for idx, pid in enumerate(pins)}
                pinned = sorted(pinned,
                                key=lambda r: order.get(r["post_id"], len(order)))
                stats["pins"] = len(pinned)
                if demand:
                    stats["demand"] = len(
                        [p for p in pinned if p["post_id"] in set(demand_ids)])
                pinned_ids = {r["post_id"] for r in pinned}
                rest = [p for p in
                        select_priority_posts(conn, limit + len(pinned))
                        if p["post_id"] not in pinned_ids]
                posts = pinned + rest[:max(0, limit - len(pinned))]
            else:
                posts = select_priority_posts(conn, limit)
            stats["posts"] = len(posts)
            if verbose or dry_run:
                log(f"selected {len(posts)} priority titles")
        # Phase 1 (serial, cheap): which titles need a resolve at all. A
        # fill warms up to two links per title (start rung + auto rung);
        # a sweep warms the one Tier-1 winner; a live run warms the best
        # link per band for play plus a file row per band for download.
        # Lookups run on one short ops_read, closed before Phase 2 so its
        # read snapshot cannot pin the ops WAL while the resolves run. A
        # ledger with no cache table at all is a miss here, never an
        # exception — the table lives in the ops file, and ops_read
        # bootstraps it on first run.
        todo = []
        # Live only: one state row per band, so the failover pass after
        # Phase 2 knows which bands stayed cold and which backups are
        # still untried. The winner is tried in Phase 2; a cold band
        # walks its backups (cross-release) until one banks.
        live_bands: list[dict] = []
        with _resolved_cache_conn(conn) as ops_conn:
            if live:
                for work in works:
                    if _STOP:
                        break
                    bands = live_band_links(conn, tiers, work["work_id"])
                    if not bands:
                        stats["skipped_no_link"] += 1
                        continue
                    stats["tier1"] += 1
                    for band in bands:
                        stats["bands"] += 1
                        winner = band["winner"]
                        hit = resolved_cache.lookup_cache(
                            ops_conn, winner, want="watch", now=now,
                            ledger_conn=conn)
                        if hit is not None and horizon_seconds_left(
                                hit, now) >= min_fresh:
                            stats["warm"] += 1
                            _queue_live_download(
                                ops_conn, conn, resolved_cache, band,
                                now, min_fresh, _failure_backoff, todo,
                                work["title"],
                                banked_kind=str(
                                    hit.get("kind") or "").lower())
                            live_bands.append({
                                "work_id": work["work_id"],
                                "title": work["title"],
                                "band": band["band"], "winner": winner,
                                "backups": list(band.get("backups") or []),
                                "file_backups": list(
                                    band.get("file_backups") or []),
                                "warm": True})
                            continue
                        if now < _failure_backoff.get(winner, 0.0):
                            continue
                        todo.append((winner, work["title"], "watch"))
                        live_bands.append({
                            "work_id": work["work_id"],
                            "title": work["title"],
                            "band": band["band"], "winner": winner,
                            "backups": list(band.get("backups") or []),
                            "file_backups": list(
                                band.get("file_backups") or []),
                            "warm": False})
                        _queue_live_download(
                            ops_conn, conn, resolved_cache, band,
                            now, min_fresh, _failure_backoff, todo,
                            work["title"],
                            deferred_bands=deferred_bands)
                # Bands whose winner's stored kind cannot say whether
                # the resolve will be a file or a playlist are decided
                # after Phase 2, once the banked kind is known.
                stats["deferred_bands"] = len(deferred_bands)
            else:
                for post in posts:
                    if _STOP:
                        break
                    if mode == "fill":
                        source_ids = fill_links_for_post(conn, tiers, post["post_id"])
                    else:
                        one = tier1_source_id(conn, tiers, post["post_id"])
                        source_ids = [one] if one is not None else []
                    if not source_ids:
                        stats["skipped_no_link"] += 1
                        continue
                    stats["tier1"] += 1
                    for source_id in source_ids:
                        hit = resolved_cache.lookup_cache(
                            ops_conn, source_id, now=now, ledger_conn=conn)
                        if hit is not None and horizon_seconds_left(hit, now) >= min_fresh:
                            stats["warm"] += 1
                            continue
                        if now < _failure_backoff.get(source_id, 0.0):
                            continue
                        todo.append((source_id, post["title"], "either"))
        # A fill resolves hubcloud-family links last: their FSL/FSLv2 URLs
        # live ~5 h, the shortest banked lives, so their clock must start
        # as late as possible. Stable sort keeps pick order inside each group.
        if mode == "fill" and todo:
            family = _hubcloud_family_ids(conn, [sid for sid, _, _ in todo])
            todo = sorted(todo, key=lambda item: 1 if item[0] in family else 0)
        # The warmup cap bounds one sweep's resolves; the rest wait for
        # the next sweep. None (unwired panel) means no cap.
        if warmup_count is not None:
            todo = todo[:max(0, int(warmup_count))]
        stats["links"] = len(todo)
        if dry_run:
            for source_id, title, want in todo:
                log(f"would resolve source #{source_id} for '{title}'")
                stats["resolved"] += 1
            return stats
        # Phase 2: resolve. Serial keeps the shipped delay between
        # resolves; parallel staggers starts across the workers.
        if workers <= 1:
            resolved_any = False
            for source_id, title, want in todo:
                if _STOP:
                    break
                if resolved_any:
                    sleep_chunks(RESOLVE_DELAY_SECONDS)
                if _STOP:
                    break
                resolved_any = True
                outcome = _resolve_one(
                    fast_fetch=fast_fetch, resolved_cache=resolved_cache,
                    source_id=source_id, title=title,
                    load_ceiling=load_ceiling,
                    max_wait_seconds=max_wait_seconds,
                    fail_backoff=fail_backoff,
                    verbose=verbose, _failure_backoff=_failure_backoff,
                    ledger_path=ledger_path, want=want)
                if outcome == "stopping":
                    break
                if outcome == "timed_out":
                    stats["gated"] += 1
                    break
                # "resolved" counts every attempted resolve (A7's pinned
                # meaning: a failed attempt is resolved=1 AND failed=1);
                # "failed" counts the failures among them.
                if outcome in ("resolved", "resolved_gated",
                               "failed", "failed_gated"):
                    stats["resolved"] += 1
                    if want == "download" and outcome in (
                            "resolved", "resolved_gated"):
                        stats["download_rows"] += 1
                if outcome in ("failed", "failed_gated"):
                    stats["failed"] += 1
                if outcome.endswith("_gated"):
                    stats["gated"] += 1
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        _resolve_one, fast_fetch=fast_fetch,
                        resolved_cache=resolved_cache,
                        source_id=source_id, title=title,
                        load_ceiling=load_ceiling,
                        max_wait_seconds=max_wait_seconds,
                        fail_backoff=fail_backoff, verbose=verbose,
                        _failure_backoff=_failure_backoff,
                        ledger_path=ledger_path, want=want,
                        delay=RESOLVE_DELAY_SECONDS * (i % workers)): want
                    for i, (source_id, title, want) in enumerate(todo)}
                for fut in as_completed(futures):
                    if _STOP:
                        break
                    outcome = fut.result()
                    want = futures[fut]
                    if outcome == "stopping":
                        break
                    if outcome == "timed_out":
                        stats["gated"] += 1
                        break
                    if outcome in ("resolved", "resolved_gated",
                                   "failed", "failed_gated"):
                        stats["resolved"] += 1
                        if want == "download" and outcome in (
                                "resolved", "resolved_gated"):
                            stats["download_rows"] += 1
                    if outcome in ("failed", "failed_gated"):
                        stats["failed"] += 1
                    if outcome.endswith("_gated"):
                        stats["gated"] += 1
        # Live failover pass: a band whose winner failed to resolve in
        # Phase 2 walks its backups (score order, cross-release) until
        # one banks, up to WARM_FAILOVER_BACKUPS tries. The resolver's
        # own failover is per-release, so a winner on a dead release
        # can never reach a working copy on another release — the
        # warmer must walk the band itself. A band that banks as a
        # playlist gets its file backup resolved here too (the same
        # rule as the deferred pass, applied to the backup that won).
        # Runs serially, one band at a time, under the same load gate
        # and backoff as Phase 2. Bands already warm are skipped.
        if live and live_bands and not _STOP:
            with _resolved_cache_conn(conn) as ops_conn:
                for bs in live_bands:
                    if _STOP:
                        break
                    if bs["warm"]:
                        continue
                    now2 = time.time()
                    hit = resolved_cache.lookup_cache(
                        ops_conn, bs["winner"], want="watch", now=now2,
                        ledger_conn=conn)
                    banked_kind = None
                    banked_id = None
                    if hit is not None and horizon_seconds_left(
                            hit, now2) >= min_fresh:
                        banked_kind = str(hit.get("kind") or "").lower()
                        banked_id = bs["winner"]
                    else:
                        for backup in bs["backups"][:WARM_FAILOVER_BACKUPS]:
                            if _STOP:
                                break
                            if now2 < _failure_backoff.get(backup, 0.0):
                                continue
                            outcome = _resolve_one(
                                fast_fetch=fast_fetch,
                                resolved_cache=resolved_cache,
                                source_id=backup, title=bs["title"],
                                load_ceiling=load_ceiling,
                                max_wait_seconds=max_wait_seconds,
                                fail_backoff=fail_backoff,
                                verbose=verbose,
                                _failure_backoff=_failure_backoff,
                                ledger_path=ledger_path, want="watch")
                            if outcome in ("resolved", "resolved_gated",
                                           "failed", "failed_gated"):
                                stats["resolved"] += 1
                                stats["failover"] += 1
                            if outcome in ("failed", "failed_gated"):
                                stats["failed"] += 1
                            if outcome.endswith("_gated"):
                                stats["gated"] += 1
                            if outcome == "stopping":
                                break
                            if outcome not in ("resolved", "resolved_gated"):
                                continue
                            hit = resolved_cache.lookup_cache(
                                ops_conn, backup, want="watch",
                                now=time.time(), ledger_conn=conn)
                            if hit is not None:
                                banked_kind = str(
                                    hit.get("kind") or "").lower()
                                banked_id = backup
                                break
                    if banked_kind == "playlist" and bs["file_backups"]:
                        band = {"winner": banked_id,
                                "winner_kind": "playlist",
                                "file_backups": bs["file_backups"]}
                        extra: list = []
                        _queue_live_download(
                            ops_conn, conn, resolved_cache, band,
                            time.time(), min_fresh, _failure_backoff,
                            extra, bs["title"], banked_kind="playlist")
                        for source_id, _t, want in extra:
                            if _STOP:
                                break
                            outcome = _resolve_one(
                                fast_fetch=fast_fetch,
                                resolved_cache=resolved_cache,
                                source_id=source_id, title=bs["title"],
                                load_ceiling=load_ceiling,
                                max_wait_seconds=max_wait_seconds,
                                fail_backoff=fail_backoff,
                                verbose=verbose,
                                _failure_backoff=_failure_backoff,
                                ledger_path=ledger_path, want=want)
                            if outcome in ("resolved", "resolved_gated",
                                           "failed", "failed_gated"):
                                stats["resolved"] += 1
                                if want == "download" and outcome in (
                                        "resolved", "resolved_gated"):
                                    stats["download_rows"] += 1
                            if outcome in ("failed", "failed_gated"):
                                stats["failed"] += 1
                            if outcome.endswith("_gated"):
                                stats["gated"] += 1
                            if outcome == "stopping":
                                break
        # Live second pass: bands whose winner's stored kind could not
        # say whether the resolve would be a file or a playlist. Now
        # that the winner is banked, its kind is known — a playlist
        # winner needs its file backup resolved for download. A file
        # winner needs nothing (its row serves download too). This runs
        # serially, one band at a time, under the same load gate and
        # backoff as Phase 2; a band whose winner failed to resolve is
        # skipped (its download stays cold, and the next sweep retries).
        if live and deferred_bands and not _STOP:
            with _resolved_cache_conn(conn) as ops_conn:
                for winner, title, file_backups in deferred_bands:
                    if _STOP:
                        break
                    hit = resolved_cache.lookup_cache(
                        ops_conn, winner, want="watch", now=time.time(),
                        ledger_conn=conn)
                    if hit is None:
                        continue
                    if str(hit.get("kind") or "").lower() == "file":
                        continue
                    band = {"winner": winner, "winner_kind": "playlist",
                            "file_backups": file_backups}
                    extra: list = []
                    _queue_live_download(
                        ops_conn, conn, resolved_cache, band,
                        time.time(), min_fresh, _failure_backoff, extra,
                        title, banked_kind="playlist")
                    for source_id, _t, want in extra:
                        if _STOP:
                            break
                        outcome = _resolve_one(
                            fast_fetch=fast_fetch,
                            resolved_cache=resolved_cache,
                            source_id=source_id, title=title,
                            load_ceiling=load_ceiling,
                            max_wait_seconds=max_wait_seconds,
                            fail_backoff=fail_backoff,
                            verbose=verbose,
                            _failure_backoff=_failure_backoff,
                            ledger_path=ledger_path, want=want)
                        if outcome in ("resolved", "resolved_gated",
                                       "failed", "failed_gated"):
                            stats["resolved"] += 1
                            if want == "download" and outcome in (
                                    "resolved", "resolved_gated"):
                                stats["download_rows"] += 1
                        if outcome in ("failed", "failed_gated"):
                            stats["failed"] += 1
                        if outcome.endswith("_gated"):
                            stats["gated"] += 1
                        if outcome == "stopping":
                            break
    return stats


def _run_one_sweep(*, args, limit, workers, warmup_count, failure_backoff,
                   pins, fill, demand=False, live=False):
    """One sweep under the overlap guard, or None when this run yields.

    The guard has two halves: our own family's lock (fail fast — a second
    prefetch job never queues behind the first; the timer re-fires) and
    the autocrawl merge's lock (wait up to --max-autocrawl-wait-seconds,
    then yield — the top-up waits up to 45 min for it, because the 20:01
    merge runs until ~21:30). Dry runs skip both: they touch nothing
    remote. A box without flock fails open — the load gate still
    throttles the run. The lock is held only for this sweep, so a daemon's
    next sweep re-checks instead of starving the timer.
    """
    lock_handle = None
    if not args.dry_run and fcntl is not None:
        lock_handle = _try_flock(args.lock_path)
        if lock_handle is None:
            log("another prefetch job holds the lock; yielding this run")
            return None
    try:
        if not args.dry_run and not wait_for_autocrawl_lock(
                args.autocrawl_lock_path, args.max_autocrawl_wait_seconds):
            log("autocrawl merge still running after "
                f"{args.max_autocrawl_wait_seconds:.0f}s; yielding this run")
            return None
        return prefetch_once(limit=limit, min_fresh=args.min_fresh,
                             load_ceiling=args.load_ceiling,
                             fail_backoff=args.fail_backoff,
                             dry_run=args.dry_run, verbose=args.verbose,
                             max_wait_seconds=args.max_wait_seconds,
                             _failure_backoff=failure_backoff,
                             workers=workers, warmup_count=warmup_count,
                             mode="fill" if fill else "sweep", pins=pins,
                             demand=demand, live=live,
                             ledger_path=getattr(args, "db", None),
                             gate_stop_file=getattr(
                                 args, "gate_stop_file", None))
    finally:
        if lock_handle is not None:
            lock_handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Background prefetch pool keeping Tier-1 links warm in resolved_cache.")
    # The pool size is the operator's `prefetch_queue` knob (panel,
    # clamped 0..500); an unwired panel answers the shipped TOP_N. An
    # explicit --limit wins over the knob.
    parser.add_argument("--limit", type=int, default=None,
                        help="priority titles per sweep (default: the "
                             "operator's prefetch_queue knob, else %d)" % TOP_N)
    parser.add_argument("--workers", type=int, default=None,
                        help="parallel resolve workers (default: the "
                             "operator's prefetch_concurrency knob, else 1)")
    parser.add_argument("--warmup-count", type=int, default=None,
                        help="max links resolved per sweep (default: the "
                             "operator's warmup_count knob; no cap unwired)")
    parser.add_argument("--db", default=None,
                        help="ledger path (default: config DB_PATH / RADD_DB_PATH)")
    parser.add_argument("--interval", type=float, default=SCAN_INTERVAL_SECONDS,
                        help="seconds between sweeps (default 900)")
    parser.add_argument("--min-fresh", type=float, default=MIN_FRESH_WINDOW_SECONDS,
                        help="cache horizon must outlive this many seconds (3600)")
    parser.add_argument("--load-ceiling", type=float, default=LOAD_CEILING,
                        help="max 1-minute loadavg before resolving (4.0)")
    parser.add_argument("--max-wait-seconds", type=float, default=MAX_WAIT_SECONDS,
                        help="longest a sweep waits for a quiet slot, then yields (300)")
    parser.add_argument("--fail-backoff", type=float, default=FAILURE_BACKOFF_SECONDS,
                        help="seconds before retrying a failed link (900)")
    parser.add_argument("--once", action="store_true", help="single sweep, then exit")
    parser.add_argument("--fill", action="store_true",
                        help="pre-peak fill: start rung + auto rung per title, "
                             "pins first, hubcloud-family links last")
    parser.add_argument("--topup", action="store_true",
                        help="evening top-up: a --fill of the top 100 titles")
    parser.add_argument("--live", action="store_true",
                        help="warm-200: warm the LIVE DB (cat_works) instead "
                             "of the merged catalog — the top 200 live works, "
                             "best link per band for play plus a file row per "
                             "band for download. Yields while a gate holds "
                             "the sweep.")
    parser.add_argument("--gate-stop-file", default=None,
                        help="gate stop file a --live run yields on "
                             "(default /tmp/fast-probe-sweep.stop)")
    parser.add_argument("--pins", default=None,
                        help="comma-separated post ids warmed first in a fill "
                             "(at most 20; a flagged or missing pin is dropped)")
    parser.add_argument("--demand", action="store_true",
                        help="fill/topup only: warm the titles with the most "
                             "recent cold presses first (shared demand ledger, "
                             "H4 R5), after --pins and before the priority pick")
    parser.add_argument("--lock-path", default=PREFETCH_LOCK_PATH,
                        help="shared flock between fill, top-up and sweeps "
                             "(default /tmp/radd-prefetch.lock)")
    parser.add_argument("--autocrawl-lock-path", default=AUTOCRAWL_LOCK_PATH,
                        help="the autocrawl merge's lock file "
                             "(default /tmp/radd_autocrawl.lock)")
    parser.add_argument("--max-autocrawl-wait-seconds", type=float,
                        default=MAX_WAIT_SECONDS,
                        help="longest a run waits for the autocrawl merge to "
                             "finish, then yields (300; the top-up passes 2700)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be resolved; touch nothing remote")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.db:
        # Must precede the fast_fetch import: config.py freezes DB_PATH at
        # import time, and fast_fetch.resolve_live_source writes through it.
        os.environ["RADD_DB_PATH"] = str(Path(args.db).resolve())

    if _prefetch_paused():
        log("prefetching is paused by the operator (panel pause "
            "prefetch_global); not starting.")
        return 0

    live = bool(args.live)
    if live and _gate_holds_sweep(
            args.gate_stop_file if args.gate_stop_file is not None
            else GATE_STOP_FILE):
        log("gate holds the sweep (stop file exists); warm-200 yields.")
        return 0

    # A fill is its own scale, not the panel's sweep knobs: the panel's
    # `prefetch_queue` seed is 100 and its `warmup_count` bound is 200,
    # and a fill warms up to two links per title — consulting them here
    # would silently halve the fill. So a fill takes TOP_N (200, or 50
    # for a top-up) and a warmup cap of two links per title; an explicit
    # --limit / --warmup-count still wins over both. The sweep keeps the
    # knob behaviour exactly as shipped. A live run is its own scale
    # too: TOP_N titles, up to WARM_BANDS_PER_TITLE links each.
    fill = bool(args.fill or args.topup)
    if args.topup:
        limit = (args.limit if args.limit is not None else FILL_TOPUP_LIMIT)
    elif fill:
        limit = (args.limit if args.limit is not None else TOP_N)
    elif live:
        limit = (args.limit if args.limit is not None else TOP_N)
    else:
        limit = (args.limit if args.limit is not None
                 else _tuning_knob("prefetch_queue", TOP_N))
    workers = (args.workers if args.workers is not None
               else _tuning_knob("prefetch_concurrency", 1))
    if args.warmup_count is not None:
        warmup_count = args.warmup_count
    elif fill:
        warmup_count = FILL_LINKS_PER_TITLE * limit
    elif live:
        warmup_count = WARM_BANDS_PER_TITLE * limit
    else:
        warmup_count = _tuning_knob("warmup_count", None)
    # None (unwired panel) means no cap; a stored 0 means "warm up
    # nothing" and is honoured as an empty todo list by prefetch_once.
    pins = parse_pins(args.pins) if fill else ()
    # --demand is a fill/top-up knob only: the sweeps keep the pool fresh,
    # they do not chase the evening peak. A live run always reads demand
    # (its selection is demand-first by construction).
    demand = bool(args.demand and fill)

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    log(f"starting ({'live' if live else 'fill' if fill else 'sweep'}): "
        f"top {limit}, "
        f"workers {workers}, "
        f"warmup cap {warmup_count if warmup_count is not None else 'none'}, "
        f"pins {len(pins)}, "
        f"demand {'on' if demand or live else 'off'}, "
        f"fresh window {args.min_fresh:.0f}s, "
        f"load ceiling {args.load_ceiling:.1f}, "
        f"db {os.environ.get('RADD_DB_PATH', 'default')}")
    failure_backoff: dict[int, float] = {}
    while True:
        started = time.time()
        try:
            stats = _run_one_sweep(
                args=args, limit=limit, workers=workers,
                warmup_count=warmup_count, failure_backoff=failure_backoff,
                pins=pins, fill=fill, demand=demand, live=live)
            if stats is not None:
                log("sweep: " + " ".join(f"{k}={v}" for k, v in stats.items()) +
                    f" in {time.time() - started:.1f}s")
        except Exception as exc:
            log(f"sweep failed: {type(exc).__name__}: {exc}")
            if args.dry_run:
                return 1
        if args.once or _STOP:
            return 0
        sleep_chunks(max(1.0, args.interval - (time.time() - started)))
        if _STOP:
            return 0


if __name__ == "__main__":
    sys.exit(main())
