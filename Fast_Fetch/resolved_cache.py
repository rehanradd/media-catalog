#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""resolved_cache — the Phase-1 pre-resolve cache (design: /tmp/resolved_cache_design.md).

Every play request today runs ``resolve_live_source`` inside the request path: a
refresh decision tree plus a live probe, measured at ~42s solo and ~130s under
8-way concurrency on this 1-CPU VM. This table moves that cost off the request
path: a fresh, probe-accepted row here answers the stream route with an instant
302, and the expensive resolver only runs on a miss (or in the prefetch pool,
later, with ``source='pool'``).

What a row means
--------------
A row exists only because some URL was *accepted* — written here after a
``resolve_live_source`` success (which has already passed the stage-2 strict
gate) or after a pool worker probes it.  Unprobed scraper defaults never enter
this table; that is the whole point (see the 4.0M-`active`-vs-21-probed audit).

Category / kind are ORTHOGONAL, deliberately:
  * ``category`` — who minted the URL: ``'A'`` a direct-CDN file host that
    ``host_classifier.is_direct_file`` recognizes by BOTH service label and
    URL host (pixeldrain, r2/google_cdn, fastdl.beer — never hubcloud, whose
    unwrap fails open onto an HTML page), ``'B'`` everything the classifier
    does not vouch for as a direct file. It chooses the freshness cap.
  * ``kind`` — what the answer *is*: ``'file'``, ``'playlist'``, or
    ``'viewer'``. mxdrop and pkembed are category B but sign category-A-shaped
    *file* URLs, and the stage-2 rule "a playlist is never a download" is
    enforced on ``kind``. ``'viewer'`` (task #24) is the HTML page / player
    surface — a Google Drive ``/view`` page, a mega client-side-encrypted
    share, an ``.html`` path: banked for audit, but it must NEVER carry
    ``'file'`` weight, because ``/api/v1/download`` gates on exactly
    ``kind='file'``. A URL with a ``#`` fragment (mega's AES key lives after
    the ``#``) has the fragment stripped at banking AND at read: it is never
    banked and never handed out in a public play_url.

Freshness is epoch REAL everywhere — never a localized timestamp string. The
v1 staleness check (``fast_fetch.py`` ``resolve_live_source``, the
``time.strptime``+``time.mktime`` branch) over-ages every link by the host's
UTC offset (5h on this PKT box); this module must not inherit that bug.

``ip_bound`` (NULL=untested / 0=no / 1=yes) guards the one thing a shared cache
gets wrong: a CDN token bound to the *requesting* IP must not be replayed to
another client.  ``lookup_cache`` refuses ``ip_bound=1`` rows unless the caller
opts in with the minting IP (same-IP serving) — the press path does, via
``viewer._servable_banked_hit``; every other caller keeps the default refusal.
API-01 (2026-11-24) makes the guard real: ``record_resolved_cache`` stamps
``ip_bound=1`` at bank time from ``host_classifier``'s proven-IP-bound table
(the 6 hosts of the final-origin map — mixdrop, vidhide, streamtape, voe,
1xplayer, mega — by final-URL host first, service label second), or from an
explicit ``ip_bound`` in the resolve answer when an unwrapper's probe proved
it. ``minted_ip`` records the client IP the row was minted for (press path
only; pool/warm mints leave it NULL), and ``lookup_cache`` serves an
``ip_bound=1`` row only to that IP (VOE: same /16) — any other client reads
a miss and re-resolves. A client-less bank never clobbers a minted IP a
same-IP row already holds (the upsert keeps it); a row banked before the
guard has ``minted_ip`` NULL and is never served while bound.
"""

from __future__ import annotations

import re
import sqlite3
import sys
import time
import urllib.parse

try:
    import panel_feed  # the operator's tuning knobs (cache_ttl_h, warmup_interval_h)
except Exception:  # pragma: no cover - panel_feed is always importable in-repo
    panel_feed = None


def _self_healing_log():
    """The Branch 6 audit log module, or None when it cannot be
    imported. Lazy: the log module imports this module's siblings
    lazily, and a top-level import here would close a loop for
    package-style imports. Never raises."""
    try:
        import self_healing_log
        return self_healing_log
    except ImportError:
        try:
            from Fast_Fetch import self_healing_log as _shl
            return _shl
        except ImportError:
            return None


def _log_bank_event(kind, url, *, source, old="", new="", reason="",
                    verified_by=""):
    """One audit-log line for a bank-time event (Branch 6, design
    §4.1). The channel is the bank source: the pool is warmed by the
    sweep, a JIT bank is a recheck. Never raises — a log failure
    must never break a bank."""
    try:
        _shl = _self_healing_log()
        if _shl is not None:
            _shl.log_event(
                kind, host=_host_of(url), old=old, new=new,
                discovered_by="sweep" if source == "pool" else "recheck",
                reason=reason, verified_by=verified_by)
    except Exception:
        pass

__all__ = [
    "init_resolved_cache",
    "lookup_cache",
    "record_resolved_cache",
    "note_failure",
    "note_serve_outcome",
    "serve_share",
    "prune_resolved_cache",
    "clear_host_negative_cache",
    "REVERIFY_MARGIN_SECONDS",
    "MAX_FAIL_COUNT",
]

#: A cache row is refused inside this margin of its measured death, so a token
#: never dies in flight between our 302 and the player's first byte.
REVERIFY_MARGIN_SECONDS = 60.0
#: The shortest window a banked row is ever trusted for. A URL whose measured
#: expiry is already at/past the resolve instant would otherwise bank a
#: stillborn row (reverify_after <= resolved_at) that the cache can never
#: serve. 120 s: an immediate second press hits, a genuinely short window
#: still ends when it should (see _compute_reverify_after).
MIN_USABLE_REVERIFY_SECONDS = 120.0
#: Consecutive client failure reports (POST /links/{id}/report "failed") after
#: which a nominally fresh row stops being served, until a fresh resolve resets
#: it. This is the circuit that keeps a poisoned or revoked URL out of service.
MAX_FAIL_COUNT = 3
#: No-measurement trust ceilings (seconds): the resolver's 6h temporary-token
#: heuristic for temporaries, and a full day for permanent direct files.
#: The temporary ceiling is the operator's `cache_ttl_h` tuning knob
#: (panel_feed), clamped to the panel's own bounds (1..24h); the shipped 6h
#: is the answer when the panel is unwired. The permanent ceiling is not a
#: knob — a direct file the classifier vouches for keeps its full day.
HEURISTIC_CAP_TEMPORARY_SECONDS = 6 * 3600.0
HEURISTIC_CAP_PERMANENT_SECONDS = 24 * 3600.0
#: A measured window longer than this still gets re-verified by this clock, so
#: a "permanent" signed URL cannot sit in the cache forever (the hoster can
#: revoke mid-window; only the pool re-probe refreshes it). The interval is
#: the operator's `warmup_interval_h` tuning knob (panel_feed), clamped to
#: the panel's own bounds (6..168h); the shipped 24h is the answer when the
#: panel is unwired.
POOL_RECHECK_SECONDS = 24 * 3600.0


def _temporary_cap_seconds():
    """The temporary-token trust ceiling, in seconds.

    The operator's `cache_ttl_h` knob (hours). An unwired panel answers
    the shipped 6h. Never raises.
    """
    if panel_feed is None:
        return HEURISTIC_CAP_TEMPORARY_SECONDS
    try:
        return float(panel_feed.tuning_knob(
            name="cache_ttl_h",
            default=int(HEURISTIC_CAP_TEMPORARY_SECONDS // 3600)) * 3600)
    except Exception:
        return HEURISTIC_CAP_TEMPORARY_SECONDS


def _pool_recheck_seconds():
    """The pool re-verify interval, in seconds.

    The operator's `warmup_interval_h` knob (hours). An unwired panel
    answers the shipped 24h. Never raises.
    """
    if panel_feed is None:
        return POOL_RECHECK_SECONDS
    try:
        return float(panel_feed.tuning_knob(
            name="warmup_interval_h",
            default=int(POOL_RECHECK_SECONDS // 3600)) * 3600)
    except Exception:
        return POOL_RECHECK_SECONDS

#: Playlist media types — kind derivation only.
_PLAYLIST_MIMES = ("application/vnd.apple.mpegurl", "application/x-mpegurl",
                   "audio/mpegurl", "application/dash+xml")

#: One statement per entry — NEVER conn.executescript(): it issues an
#: implicit COMMIT first, which would hijack whatever the calling transaction
#: had pending on this shared connection (crown order qoder12_addendum,
#: defect 1; the record path's "the caller's transaction owns it" contract
#: depends on every statement here running WITHOUT committing).
_DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS resolved_cache (
        link_id           INTEGER PRIMARY KEY,        -- download_sources.id
        url               TEXT NOT NULL,
        category          TEXT NOT NULL CHECK (category IN ('A','B')),
        kind              TEXT NOT NULL CHECK (kind IN ('file','playlist','viewer')),
        mime_type         TEXT,
        file_size_bytes   INTEGER,
        resolved_at       REAL NOT NULL,              -- epoch seconds (time.time)
        expires_at        REAL,                       -- epoch; NULL = never measured
        reverify_after    REAL NOT NULL,              -- hit is valid while now < this
        is_resumable      INTEGER NOT NULL DEFAULT 0 CHECK (is_resumable IN (0,1)),
        http_status       INTEGER,
        source            TEXT NOT NULL DEFAULT 'jit'
                              CHECK (source IN ('pool','jit')),
        ip_bound          INTEGER CHECK (ip_bound IN (0,1)),   -- NULL = untested
        minted_ip         TEXT,   -- API-01: the client IP this row was minted
                                  -- for; NULL = pool/warm mint, or a row
                                  -- banked before the guard existed. Only
                                  -- ever set on ip_bound=1 rows, and never
                                  -- emitted in a response (lookup_cache pops
                                  -- it before returning the hit).
        r2_bucket         TEXT,                       -- HubCDN R2 bucket label (API-11); NULL = not an R2 URL / unrecorded
        fail_count        INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rc_reverify ON resolved_cache(reverify_after)",
    ("CREATE INDEX IF NOT EXISTS idx_rc_expiry "
     "ON resolved_cache(expires_at) WHERE expires_at IS NOT NULL"),
)

# A missing table is the common case (fresh DB), a present table the hot case;
# probe with a prepared no-op read rather than running DDL on every request.
_SCHEMA_OK = "resolved_cache"


def _is_concurrent_create(exc: sqlite3.OperationalError) -> bool:
    """True only for ``already exists`` — the signature of another connection
    having run the same DDL between our existence-check and our create.
    A typo'd column or a broken statement is NOT this failure and must never
    be tolerated the same way (crown order qoder12_night, Step 0)."""
    return "already exists" in str(exc).lower()


def init_resolved_cache(conn: sqlite3.Connection) -> None:
    """Create the table and its indexes, one statement per ``execute``.

    Deliberately NOT ``executescript`` — that commits the caller's pending
    transaction first (addendum defect 1). Every statement is IF NOT EXISTS,
    so a creator that lost the race is recognised from its error text and
    treated as success; any other OperationalError re-raises unchanged.
    Idempotent; safe to call per request; never commits anything by itself.
    """
    for statement in _DDL_STATEMENTS:
        try:
            conn.execute(statement)
        except sqlite3.OperationalError as exc:
            if not _is_concurrent_create(exc):
                raise


def _ensure_r2_bucket_column(conn: sqlite3.Connection) -> None:
    """Add the ``r2_bucket`` column to a pre-existing table (API-11).

    Tables created after this change already carry the column (see the
    DDL above); a table created by an older build gains it here, on
    first use, with one cheap PRAGMA read per call and an ALTER only
    when the column is missing. Never raises for a missing table: the
    caller ensures the schema first, and a table that is still absent
    simply has no columns to migrate.
    """
    try:
        cols = {row[1]
                for row in conn.execute("PRAGMA table_info(resolved_cache)")}
    except sqlite3.Error:
        return
    if "r2_bucket" not in cols:
        try:
            conn.execute(
                "ALTER TABLE resolved_cache ADD COLUMN r2_bucket TEXT")
        except sqlite3.OperationalError:
            # Lost a race with another connection adding it first.
            pass


def _ensure_schema(conn: sqlite3.Connection) -> None:
    global _SCHEMA_OK
    if _SCHEMA_OK is None:
        init_resolved_cache(conn)
    else:
        try:
            conn.execute("SELECT 1 FROM resolved_cache LIMIT 0")
        except sqlite3.OperationalError:
            init_resolved_cache(conn)
    # Both migrations run on first use too (API-11's old-schema test sets
    # _SCHEMA_OK to None): a pre-existing table gains minted_ip (API-01)
    # and r2_bucket (API-11); a fresh table already carries both columns,
    # so the PRAGMA checks inside the helpers are no-ops there.
    _ensure_minted_ip_column(conn)
    _ensure_r2_bucket_column(conn)


def _ensure_minted_ip_column(conn: sqlite3.Connection) -> None:
    """API-01 migration: a table created before the IP-bound guard has no
    ``minted_ip`` column. ADD COLUMN is idempotent-safe (a concurrent
    creator's duplicate-column error reads as success); a live DB keeps
    its rows, which read back as minted_ip NULL — never served to any
    client while ip_bound, exactly the fail-closed direction. Runs one
    statement, never commits (the caller's transaction owns that)."""
    try:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(resolved_cache)").fetchall()}
    except sqlite3.Error:
        return
    if "minted_ip" in columns:
        return
    try:
        conn.execute("ALTER TABLE resolved_cache ADD COLUMN minted_ip TEXT")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise


def _strip_fragment(url: str) -> str:
    """Law (b) of task #24: a ``#`` fragment is never sent to a server, so it
    is never part of a replayable byte GET — and mega hides its AES key in
    one. Whatever survives the ``#`` is what we bank and what we hand out."""
    try:
        split = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if not split.fragment:
        return url
    return urllib.parse.urlunsplit(
        (split.scheme, split.netloc, split.path, split.query, ""))


def _viewer_shaped(url: str) -> bool:
    """Does this URL name an HTML page / player surface rather than a
    replayable byte GET? The HOST knowledge (every mega path needs the
    fragment key; drive/docs ``view``-like segments are player pages) lives
    in ``host_classifier`` — this module keeps no host list of its own.
    ``_direct_file_shape_ok`` is the authority's pure-SHAPE gate; the public
    ``is_direct_file`` ANDs host trust onto it, which would misclassify a
    real ``.mp4`` from an unknown host as non-file, so the shape half is
    what kind derivation needs. (Boundary note: host_classifier.py is
    qoder14's file — if they prefer, promoting that helper to a public name
    is their call, not this module's.)

    Two rules wrap it without host knowledge: an ``.html``/``.htm`` path is
    a page on ANY host, and if the authority cannot be imported we trust
    NOTHING about file-ness — the same degraded direction as
    ``_derive_category``'s cap-to-B: a wrongly-viewer row just re-resolves,
    a wrongly-file row answers /api/v1/download with an HTML page.
    """
    if not url:
        return False
    try:
        path = urllib.parse.urlsplit(_strip_fragment(url)).path.lower()
    except ValueError:
        return True
    if path.endswith((".html", ".htm")):
        return True
    try:
        import host_classifier
    except Exception:      # noqa: BLE001 — degraded: name it nothing, not file
        return True
    return not host_classifier._direct_file_shape_ok(_strip_fragment(url))


def _derive_kind(data: dict, url: str) -> str:
    kind = data.get("kind")
    if kind == "playlist":
        return kind
    mime = (data.get("mime_type") or "").lower().split(";")[0].strip()
    if mime in _PLAYLIST_MIMES or "mpegurl" in mime or "dash+xml" in mime:
        return "playlist"
    path = urllib.parse.urlsplit(url).path.lower()
    if path.endswith(".m3u8") or path.endswith(".mpd") or path.endswith(".m3u"):
        return "playlist"
    if _viewer_shaped(url):
        # Task #24, the shape law: an HTML viewer page or fragment-bearing
        # packer URL is NOT a single-file download candidate, and a declared
        # kind='file' cannot outvote it — labels lie, shapes don't.
        return "viewer"
    if kind == "file":
        return kind
    return "file"


def _derive_category(data: dict, url: str) -> str:
    """Cache horizon A only when BOTH hold — this is the Crown-Prince HIGH-fix:

      1. the service label is itself a trusted direct-file kind, per
         ``host_classifier`` (the single authority — this module keeps no host
         list of its own; the taxonomy-collision ruling says kind letters and
         horizon letters are decided by predicates, not by duplicated tables);
      2. the resolved URL's HOST names a direct-file host (``is_direct_file``).

    A service name alone no longer mints A. That was the defect: the HubCloud
    unwrap (``fast_fetch.unwrap_hubcloud``) fails open — it hands back the
    HTML landing page with ``service="hubcloud", is_temporary=0`` — and the
    old marker list gave that bridge 24h of permanent-file trust. A bridge,
    a drive-viewer page, or an unrecognised host now caps at the 6h
    temporary horizon, the safe direction.
    """
    service = (data.get("service") or "").strip().lower()
    if not service:
        return "B"
    try:
        import host_classifier
    except Exception:      # noqa: BLE001 — degraded: trust nothing, cap B
        return "B"
    if not host_classifier.is_direct_file("", service):
        return "B"
    return "A" if host_classifier.is_direct_file(url) else "B"


def _epoch(value) -> float | None:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    return stamp


def _compute_reverify_after(*, resolved_at: float, expires_at: float | None,
                           category: str, is_temporary: bool,
                           now: float) -> float:
    """The one-column freshness horizon: a hit is served while now < this."""
    cap = (_temporary_cap_seconds() if is_temporary or category == "B"
           else HEURISTIC_CAP_PERMANENT_SECONDS)
    if expires_at is not None:
        # A measured (or packer-signed) window beats every heuristic — but it
        # is still capped, so a hoster promise of "7 days" cannot go a week
        # without re-verification.
        horizon = min(expires_at, resolved_at + max(cap, _pool_recheck_seconds()))
    else:
        horizon = resolved_at + cap
    # Live 2026-11-15: a googleusercontent URL banked with expires_at ==
    # resolved_at, so this returned resolved_at - 60 s and the row was
    # stillborn — the cache could never serve it and every press re-resolved
    # live forever. A resolve that just proved the URL plays earns a short
    # usable window instead of a row that is dead on arrival; 120 s covers
    # an immediate second press and the failover ladder, and stays below the
    # 60 s death margin the measured-expiry test pins (240 s for a 300 s
    # expiry), so a genuinely short window still ends when it should.
    return max(horizon - REVERIFY_MARGIN_SECONDS,
               resolved_at + MIN_USABLE_REVERIFY_SECONDS)


def _normalize_ip(value) -> str | None:
    """A client IP as stored, or None when there is nothing storable.

    Only a parseable address is ever kept (``ipaddress`` normalises IPv6
    spellings to one form); anything else — empty, loopback-unknown,
    garbage — reads as "no IP on record", which the lookup gate treats as
    "cannot prove same IP" and refuses. Never raises.
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        import ipaddress
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def _derive_ip_bound(data: dict, url: str) -> int | None:
    """API-01: 1 when this resolve minted an IP-bound token, else None.

    An explicit ``ip_bound`` in the answer wins — the unwrapper's probe is
    fresher than any table. Otherwise the proven-IP-bound table in
    ``host_classifier`` decides (final-URL host first, service label
    second). A host the table does not know stays NULL (untested), never 0:
    stamping 0 would claim a measurement nobody made.
    """
    explicit = data.get("ip_bound")
    if explicit is not None:
        return 1 if explicit else 0
    try:
        import host_classifier
    except Exception:      # noqa: BLE001 — degraded: stamp nothing
        return None
    try:
        scope = host_classifier.ip_binding_scope(
            url, data.get("service") or "")
    except Exception:      # noqa: BLE001 — degraded: stamp nothing
        return None
    return 1 if scope is not None else None


def _media_probe(url):
    """Bank-time media check (seam: tests patch this to avoid network).

    The real check is ``fast_fetch.probe_media_bytes`` — a Range probe
    plus the shared media-bytes checker. Kept behind this indirection
    (and imported lazily, as elsewhere in this module: fast_fetch does
    not import resolved_cache at module level, and a top-level import
    would close the loop) so the offline suite can fake the boundary
    without importing fast_fetch.
    """
    from fast_fetch import probe_media_bytes
    return probe_media_bytes(url, timeout=10)


def _derive_expiry_from_url(url: str, *, now: float | None = None
                            ) -> dict | None:
    """Expiry derived off a banked URL, or None (self-healing Branch 5).

    ``expiry_bank.derive_expiry`` reads the signed lifetime off the URL
    itself (R2 SigV4, s+e, absolute e/exp) or banks the measured window
    for a token-bound origin with no parsable expiry (Google usercontent,
    900 s). Permanent hosts and hosts with no measured death derive
    nothing — None, never a made-up number. Imported lazily, as
    elsewhere in this module; expiry_bank is stdlib-only and never
    raises on a malformed URL, and this wrapper never raises either.
    """
    try:
        import expiry_bank
        return expiry_bank.derive_expiry(url, now=now)
    except Exception:
        return None


def _host_of(url) -> str:
    """Lowercased hostname of a URL, or "" when it has none."""
    try:
        return (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def clear_host_negative_cache(conn: sqlite3.Connection,
                              old_host: str, *,
                              ledger_conn: sqlite3.Connection | None = None) -> dict:
    """Clear the failure circuits for one moved host (Branch 5, §3 row 5).

    When a host move is applied, the new domain deserves a fresh verdict:
    the old domain's failures are not the new domain's. Clears, for rows
    whose stored URL lives on ``old_host``:
    * the ledger negative cache (``download_sources.last_failed_at`` /
      ``failure_class`` / ``failure_resolver_v`` — the Session 101
      12 h refusal), and
    * the resolved-cache circuit (``resolved_cache.fail_count`` → 0).
    Scoped to the moved host only — every other host's records are
    untouched. A row matches on either its banked ``final_url`` (a file
    host that died) or its source ``url`` (a page host that moved), and
    only rows that actually carry a failure record are touched, so the
    scan stays small. Returns {"ledger": n, "cache": m}. Never raises
    and does NOT commit — the caller's transaction owns that, matching
    ``record_resolved_cache`` / ``note_failure``.

    G3: ``conn`` is the ops connection (the cache half); ``ledger_conn``
    is the ledger connection for the ledger half. When ``ledger_conn``
    is None the ledger half runs on ``conn`` itself — the pre-G3 shape,
    where one connection held both tables.
    """
    host = (old_host or "").lower().strip()
    cleared = {"ledger": 0, "cache": 0}
    if not host:
        return cleared
    try:
        _ensure_schema(conn)
        for row in conn.execute(
                "SELECT link_id, url FROM resolved_cache "
                "WHERE fail_count > 0").fetchall():
            if _host_of(row[1]) == host:
                conn.execute(
                    "UPDATE resolved_cache SET fail_count = 0 "
                    "WHERE link_id = ?", (row[0],))
                cleared["cache"] += 1
    except Exception:
        pass
    ledger = ledger_conn if ledger_conn is not None else conn
    try:
        rows = ledger.execute(
            "SELECT id, url, final_url FROM download_sources "
            "WHERE last_failed_at IS NOT NULL").fetchall()
        for row_id, url, final_url in rows:
            if _host_of(final_url) == host or _host_of(url) == host:
                ledger.execute(
                    "UPDATE download_sources SET last_failed_at = NULL, "
                    "failure_class = NULL, failure_resolver_v = NULL "
                    "WHERE id = ?", (row_id,))
                cleared["ledger"] += 1
    except Exception:
        # No download_sources table (a cache-only test DB) — the
        # resolved_cache half above is still the clearing that counts.
        pass
    return cleared


#: A measured file size this many times the release's labeled size is a
#: wrong-variant bank (4-31): the resolver measured a different encode
#: than the release promises. Live evidence (2026-12-04): 648 banked rows
#: carry a parseable label and only 3 exceed 5x (6.4x, 7.2x, 7.7x), so
#: the guard catches the class with margin on both sides.
_SIZE_GUARD_RATIO = 5.0
_SIZE_LABEL_RE = re.compile(r"""^\s*(\d+(?:\.\d+)?)\s*(KB|MB|GB|TB)\s*$""",
                            re.IGNORECASE)


def _parse_label_size_bytes(label) -> float | None:
    """Decimal bytes for a release size label like "1.72 GB", or None.

    Strict on purpose: per-episode labels ("200MB/E"), ranges, empty and
    non-strings are not sizes and must fail open (bank as before).
    """
    if not isinstance(label, str):
        return None
    match = _SIZE_LABEL_RE.match(label)
    if match is None:
        return None
    return float(match.group(1)) * {
        "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
    }[match.group(2).upper()]


def _measured_size_exceeds_label(conn: sqlite3.Connection, link_id: int,
                                 measured) -> bool:
    """True when a measured size wildly exceeds the release's label.

    The label comes from the ledger: download_sources.release_id ->
    releases.size. Never raises: a missing table, a missing row, a bad
    value or any error answers False (bank as before).
    """
    try:
        if measured is None:
            return False
        measured = float(measured)
        if measured <= 0:
            return False
        row = conn.execute(
            "SELECT r.size FROM download_sources ds "
            "JOIN releases r ON r.id = ds.release_id "
            "WHERE ds.id = ?", (int(link_id),)).fetchone()
        if row is None:
            return False
        labeled = _parse_label_size_bytes(row[0])
        if labeled is None or labeled <= 0:
            return False
        return measured > _SIZE_GUARD_RATIO * labeled
    except Exception:  # noqa: BLE001 — fail-open, never break a bank
        return False


def record_resolved_cache(conn: sqlite3.Connection, link_id: int,
                          data: dict, *, source: str = "jit",
                          now: float | None = None,
                          ledger_conn: sqlite3.Connection | None = None
                          ) -> dict | bool | None:
    """Upsert the cache row for ``link_id`` from a successful resolve answer.

    ``data`` is the dict ``resolve_live_source`` returns (``url`` required;
    ``mime_type``, ``file_size_bytes``, ``is_resumable``, ``http_status``,
    ``expires_at``/``expires_in``, ``is_temporary``, ``service``, ``ip_bound``,
    ``r2_bucket`` used where present). ``minted_ip`` (the pressing client's IP) is stored
    only on ``ip_bound=1`` rows — a client IP is never kept where the guard
    does not need it. Returns the stored row summary, None when there was
    nothing to cache (no url), or False when the URL failed the media-bytes
    check and was refused (Branch 2: the row is not banked and nothing is
    written). Does NOT commit — the caller's transaction owns
    that, matching ``fast_fetch.get_db`` and ``viewer.get_db`` semantics.

    G3: ``conn`` is the ops connection (the cache lives in the ops file);
    ``ledger_conn`` is the ledger connection, used only by the 4-31
    banked-size guard (it reads ``download_sources``/``releases``).
    When ``ledger_conn`` is None the guard is skipped (fail-open, bank
    as before) — the pre-G3 callers pass one connection for both.
    """
    url = data.get("url")
    if not url:
        return None
    if str(data.get("decrypt") or "").strip().lower() == "aes-ctr":
        # Client-side decrypt (mega): the copy has no playable URL to bank —
        # the ciphertext URL is useless without the key, and the key must
        # never be stored. A mega resolve carries no `url` today so the
        # check above already refuses it; this guard makes the law
        # independent of that, so a future shape cannot bank it by accident.
        return None
    if data.get("stale"):
        # v1's frozen-URL envelope (success+stale): a URL we could NOT
        # re-resolve is never bankable, whoever the caller is. The pool's
        # v2 contract already refuses it; this makes the cache independent
        # of the caller remembering (emperor order, pool healing).
        return None
    # Task #24 law (b): the fragment is stripped AT BANKING, so every derived
    # decision below (shape, category, horizon) judges the URL that is
    # actually stored and can actually be replayed — and no row, summary or
    # later play_url ever carries the part after the '#'.
    url = _strip_fragment(url)
    # Branch 2 (self-healing): a banked URL must be real media, not an
    # HTML shell a resolver believed. The stage-2 gate already refuses
    # non-media at resolve time; this is the bank-time backstop, so a
    # caller that banks a resolve answer (pool warm, JIT warm, press)
    # cannot persist a text/HTML payload by accident — and a refused
    # bank is not an error: the caller still serves the press from the
    # resolve answer, it just does not cache it. A transport failure
    # also refuses the bank (the URL is unproven, not proven-dead):
    # refusing only skips the cache, it never poisons it. Always
    # probed — no skip flag: a caller may hand in a different URL
    # than the one it resolved (serve_verify re-banks under
    # final_url), so a flag from the resolve step cannot be trusted
    # here.
    _media_ok, _media_total = _media_probe(url)
    if not _media_ok:
        print(f"resolved_cache: refusing to bank non-media url "
              f"{url} for link {link_id}", file=sys.stderr)
        # Branch 6 (design §4.1): every refused bank writes exactly
        # one audit-log line — the refusal is the auto-change.
        _log_bank_event("cache-refusal", url, source=source, old=url,
                        new="",
                        reason="non-media url refused by media-bytes check",
                        verified_by="verify_media_bytes")
        return False
    _ensure_schema(conn)
    # 4-31 (banked-size guard): a measured size wildly above the release's
    # labeled size is a wrong-variant bank, not the file the release
    # promises — the live case banked 13.2 GB under a "1.72 GB" label
    # (link 5001383, a 13 GB x264 file under a 1.72 GB HEVC release).
    # Refusing only skips the cache — the press still serves from the
    # resolve answer — exactly like the non-media refusal above.
    if ledger_conn is not None and _measured_size_exceeds_label(
            ledger_conn, int(link_id), data.get("file_size_bytes")):
        _log_bank_event("cache-refusal", url, source=source, old=url,
                        new="",
                        reason="measured size exceeds release label by >5x",
                        verified_by="resolved_cache.size-guard")
        return False
    if source not in ("pool", "jit"):
        raise ValueError(f"invalid source {source!r}")
    resolved_at = _epoch(data.get("resolved_at")) or now or time.time()
    expires_at = _epoch(data.get("expires_at"))
    if expires_at is None:
        remaining = _epoch(data.get("expires_in"))
        if remaining is not None:
            expires_at = resolved_at + max(0.0, remaining)
    if expires_at is None:
        # Branch 5 (self-healing): a resolve answer that carries no
        # expiry still banks a URL whose signed lifetime (or measured
        # origin window) is readable off the URL itself — derive it
        # here, the one bank seam every caller shares (pool, JIT,
        # press, serve re-bank), so a signed URL never banks NULL.
        # A stillborn derived expiry is dropped (the bank-time media
        # probe just proved the URL plays NOW — a past instant is a
        # stale parse, same rule as fast_fetch's bank defect (b));
        # a URL with no lifetime derives nothing. Never raises.
        _ref = now if now is not None else time.time()
        _derived = _derive_expiry_from_url(url, now=_ref)
        if _derived is not None and _derived["expires_at"] > _ref:
            expires_at = float(_derived["expires_at"])
            # Branch 6 (design §4.1): a measured expiry derived off
            # the URL and banked writes exactly one audit-log line.
            # (An explicit expiry carried by the resolve answer is
            # the resolver's own data, not a derivation — it is not
            # logged here.)
            _log_bank_event("expiry-banked", url, source=source, old=url,
                            new=str(expires_at),
                            reason="derived expiry banked from url",
                            verified_by="expiry_bank.derive_expiry")
    kind = _derive_kind(data, url)
    category = _derive_category(data, url)
    is_temporary = bool(data.get("is_temporary"))
    if expires_at is None and is_temporary:
        # Stream-404 fix (2026-12-02): a temporary row with no measured
        # expiry and no derivable one banks the conservative ceiling the
        # descriptor already quotes — the temporary-token trust ceiling
        # (operator `cache_ttl_h`, 6 h) — instead of NULL. NULL made the
        # recheck 403 carve-out dead (it needs a stored window to serve
        # on), so a signed URL banked blind could never survive a 403
        # re-probe. The gate is `is_temporary` ALONE, not the category:
        # category "B" is the default for any unrecognised host, and a
        # permanent link on one (pixeldrain.dev is not in the
        # direct-file table, so it derives "B" while is_temporary=0)
        # must still bank NULL — a ceiling there would make a permanent
        # link look expiring and let the 403 carve-out serve it on a
        # genuine endpoint 403. Permanent rows stay NULL: inventing a
        # window for a link with no measured death would be wrong. The
        # ceiling is the same bound `stream_expires_in` quotes for such
        # a row, so the bank and the descriptor agree. One audit-log
        # line, like the derived-expiry bank above.
        expires_at = resolved_at + _temporary_cap_seconds()
        _log_bank_event("expiry-banked", url, source=source, old=url,
                        new=str(expires_at),
                        reason="temporary ceiling banked as expiry — "
                               "no measured window",
                        verified_by="expiry_bank.temporary_ceiling")
    reverify_after = _compute_reverify_after(
        resolved_at=resolved_at, expires_at=expires_at, category=category,
        is_temporary=is_temporary, now=now or time.time())
    ip_bound = _derive_ip_bound(data, url)
    minted_ip = _normalize_ip(data.get("minted_ip")) if ip_bound == 1 else None
    conn.execute(
        """
        INSERT INTO resolved_cache (link_id, url, category, kind, mime_type,
            file_size_bytes, resolved_at, expires_at, reverify_after,
            is_resumable, http_status, source, ip_bound, minted_ip, r2_bucket, fail_count)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
        ON CONFLICT(link_id) DO UPDATE SET
            url=excluded.url, category=excluded.category, kind=excluded.kind,
            mime_type=excluded.mime_type,
            file_size_bytes=excluded.file_size_bytes,
            resolved_at=excluded.resolved_at, expires_at=excluded.expires_at,
            reverify_after=excluded.reverify_after,
            is_resumable=excluded.is_resumable,
            http_status=excluded.http_status, source=excluded.source,
            ip_bound=excluded.ip_bound,
            minted_ip=CASE
                WHEN excluded.ip_bound = 1
                THEN COALESCE(excluded.minted_ip, resolved_cache.minted_ip)
                ELSE NULL END,
            r2_bucket=excluded.r2_bucket,
            fail_count=0
        """,
        (int(link_id), url, category, kind, data.get("mime_type"),
         data.get("file_size_bytes"), resolved_at, expires_at, reverify_after,
         1 if data.get("is_resumable") else 0, data.get("http_status"),
         source, ip_bound, minted_ip, data.get("r2_bucket")))
    return {"link_id": int(link_id), "url": url, "category": category,
            "kind": kind, "expires_at": expires_at, "source": source,
            "reverify_after": reverify_after, "ip_bound": ip_bound,
            "r2_bucket": data.get("r2_bucket")}


#: Fill-hit measurement (play-fast §2 (j), 2026-11-16): one aggregate row
#: per (day, hour, route) counting how presses were served — from a
#: pool-banked row, from a JIT-banked row, or from a cold resolve. No link
#: id, no user, no URL, no identity: aggregates only, the same shape as
#: `usage_stats`. The pre-peak fill banks with source='pool', and it is the
#: only pool run in the evening (sweeps 00:30/06:30/12:30, fill 18:00,
#: top-up 21:00), so the 19:00–23:00 pool share IS the fill's measured
#: effect — with one documented over-count: a 12:30 sweep row on a
#: permanent direct file (24 h cap) can still serve at 19:00. In practice
#: the evening pool is FSL/FSLv2/temporary rows, dead long before then.
_FILL_SERVE_DDL = (
    "CREATE TABLE IF NOT EXISTS fill_serve_stats ("
    " day TEXT NOT NULL, hour INTEGER NOT NULL, route TEXT NOT NULL,"
    " pool_hits INTEGER NOT NULL DEFAULT 0,"
    " jit_hits INTEGER NOT NULL DEFAULT 0,"
    " cold_resolves INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (day, hour, route))"
)

_SERVE_COLUMNS = {"pool": "pool_hits", "jit": "jit_hits", "cold": "cold_resolves"}


def _ensure_fill_serve_stats(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("SELECT 1 FROM fill_serve_stats LIMIT 0")
    except sqlite3.Error:
        conn.execute(_FILL_SERVE_DDL)


def note_serve_outcome(conn: sqlite3.Connection, *, route: str,
                       served_from: str) -> None:
    """Count one served press by how it was served. Never raises.

    ``route`` is 'stream' or 'download'; ``served_from`` is 'pool' (a
    pool-banked row answered it), 'jit' (a JIT-banked row answered it) or
    'cold' (the request path just paid for a full resolve). Anything else
    is ignored, not counted. The caller owns the transaction (same
    contract as `record_resolved_cache`); a failure here must never change
    the answer the user gets, so every error is swallowed. The write is
    one upsert per serve on a connection the caller already holds — and
    the caller sets a short busy_timeout first (see viewer.py): a counter
    must never make a 302 wait on a merge's write lock.
    """
    column = _SERVE_COLUMNS.get(served_from)
    if column is None or route not in ("stream", "download"):
        return
    try:
        _ensure_fill_serve_stats(conn)
        now = time.localtime()
        day = time.strftime("%Y-%m-%d", now)
        conn.execute(
            "INSERT INTO fill_serve_stats "
            "(day, hour, route, pool_hits, jit_hits, cold_resolves) "
            "VALUES (?, ?, ?, 0, 0, 0) "
            "ON CONFLICT(day, hour, route) DO NOTHING",
            (day, now.tm_hour, route))
        conn.execute(
            "UPDATE fill_serve_stats SET %s = %s + 1 "
            "WHERE day = ? AND hour = ? AND route = ?" % (column, column),
            (day, now.tm_hour, route))
    except Exception:      # noqa: BLE001 — a counter must never break playback
        return


def serve_share(conn: sqlite3.Connection, *, day: str, hour_lo: int = 19,
                hour_hi: int = 22, route: str | None = None) -> dict:
    """Pool-served share over one day's hour window (the fill-hit number).

    Returns {"pool_hits", "jit_hits", "cold_resolves", "total",
    "pool_share"} for hours hour_lo..hour_hi inclusive (local time — the
    box runs PKT, so 19..22 IS the evening peak). `route` narrows to
    'stream' or 'download'; None sums both. `pool_share` is None when
    nothing was served in the window. Read-only; never raises.
    """
    try:
        _ensure_fill_serve_stats(conn)
        sql = ("SELECT COALESCE(SUM(pool_hits), 0), "
               "COALESCE(SUM(jit_hits), 0), COALESCE(SUM(cold_resolves), 0) "
               "FROM fill_serve_stats WHERE day = ? AND hour >= ? AND hour <= ?")
        params: list = [day, int(hour_lo), int(hour_hi)]
        if route is not None:
            sql += " AND route = ?"
            params.append(route)
        pool, jit, cold = conn.execute(sql, params).fetchone()
        total = int(pool) + int(jit) + int(cold)
        return {"pool_hits": int(pool), "jit_hits": int(jit),
                "cold_resolves": int(cold), "total": total,
                "pool_share": (int(pool) / total) if total else None}
    except Exception:      # noqa: BLE001 — a read helper answers empty, never raises
        return {"pool_hits": 0, "jit_hits": 0, "cold_resolves": 0,
                "total": 0, "pool_share": None}


#: Shared-warm demand ledger (H4 R5): aggregates only. A cold press — one
#: user paying a full live resolve — is the only honest popularity signal
#: the pool has (its top-200 pick ranks by catalog size, not presses).
#: One row per (day, hour, work, band) counting cold presses. No link id,
#: no user, no device, no URL: nothing here can name who pressed what, and
#: nothing here can be served to a player — it only tells the pool which
#: titles to warm first.
_DEMAND_DDL = (
    "CREATE TABLE IF NOT EXISTS shared_warm_demand ("
    " day TEXT NOT NULL, hour INTEGER NOT NULL, work_id INTEGER NOT NULL,"
    " band TEXT NOT NULL, cold_presses INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (day, hour, work_id, band))"
)

#: Demand window the pool reads, the press count that makes a work hot, and
#: the most works one --demand run may promote (the --pins cap: demand can
#: never crowd out the priority pick the way an unbounded list could).
DEMAND_WINDOW_HOURS = 6
DEMAND_MIN_PRESSES = 2
DEMAND_MAX_WORKS = 20


def _ensure_demand_table(conn) -> None:
    conn.execute(_DEMAND_DDL)


def note_cold_press(conn, *, work_id, band, now=None):
    """Count one cold press for (work, band). Never raises.

    Returns the new count for the (day, hour, work, band) cell, or None
    when the input is unusable or the write failed. The caller owns the
    transaction (same contract as `note_serve_outcome`): a press that is
    already being banked records its demand in the same write. `band` is
    the pressed link's tier band; anything unusable falls back to
    "unspecified" rather than inventing a band.
    """
    try:
        work_id = int(work_id)
    except (TypeError, ValueError):
        return None
    if work_id <= 0:
        return None
    band = (str(band or "").strip() or "unspecified")[:16]
    try:
        _ensure_demand_table(conn)
        stamp = time.localtime(now if now is not None else time.time())
        day = time.strftime("%Y-%m-%d", stamp)
        conn.execute(
            "INSERT INTO shared_warm_demand (day, hour, work_id, band,"
            " cold_presses) VALUES (?, ?, ?, ?, 1)"
            " ON CONFLICT(day, hour, work_id, band)"
            " DO UPDATE SET cold_presses = cold_presses + 1",
            (day, stamp.tm_hour, work_id, band))
        row = conn.execute(
            "SELECT cold_presses FROM shared_warm_demand"
            " WHERE day = ? AND hour = ? AND work_id = ? AND band = ?",
            (day, stamp.tm_hour, work_id, band)).fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


def hot_works(conn, *, hours=DEMAND_WINDOW_HOURS,
              min_presses=DEMAND_MIN_PRESSES, limit=DEMAND_MAX_WORKS,
              now=None):
    """Works with the most cold presses in the last `hours` hours, hottest first.

    Returns [{"work_id", "presses"}]. A flagged work — or an unflagged twin
    of one — never appears: the pool must not warm the twin of a hidden
    title (same exclusion as `prefetch_worker.select_priority_posts`).
    Read-only; never raises; [] when the ledger or the catalog is absent.
    The (day, hour) lower bound is a row comparison on ISO days, so the
    window spans midnight correctly.
    """
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        if "shared_warm_demand" not in tables or "posts" not in tables:
            return []
        stamp = time.localtime(
            (now if now is not None else time.time()) - float(hours) * 3600)
        cutoff_day = time.strftime("%Y-%m-%d", stamp)
        rows = conn.execute(
            "SELECT d.work_id, SUM(d.cold_presses) AS presses"
            " FROM shared_warm_demand d JOIN posts p ON p.id = d.work_id"
            " WHERE (d.day, d.hour) >= (?, ?)"
            " AND p.is_18_plus = 0"
            " AND (p.canonical_key IS NULL OR NOT EXISTS ("
            "  SELECT 1 FROM posts f WHERE f.is_18_plus = 1"
            "  AND f.canonical_key = p.canonical_key))"
            " GROUP BY d.work_id HAVING presses >= ?"
            " ORDER BY presses DESC, d.work_id ASC LIMIT ?",
            (cutoff_day, stamp.tm_hour, int(min_presses),
             int(limit))).fetchall()
        return [{"work_id": int(r[0]), "presses": int(r[1])} for r in rows]
    except Exception:
        return []


def note_failure(conn: sqlite3.Connection, link_id: int) -> int:
    """Close the circuit for one link whose URL was just probed and found dead.

    This is the incrementer the guard in ``lookup_cache`` reads — without it
    ``fail_count`` stays 0 forever and a known-dead URL is re-served and
    re-probed indefinitely (addendum defect 2). The request path calls it
    exactly where a dead URL is *measured*, not assumed: after
    ``resolve_live_source`` has run its probes and answered without a playable
    URL (or with a stale one). The request path calls ``note_failure_from_probe``,
    which enforces that rule against the envelope; call this directly only with
    a measured probe failure in hand. Returns the number of rows touched (0 when
    the link has no cache row — a failure of an uncached link is not circuit
    evidence). Like ``record_resolved_cache`` this does NOT commit; the
    caller's transaction owns it."""
    _ensure_schema(conn)
    cur = conn.execute(
        "UPDATE resolved_cache SET fail_count = fail_count + 1 "
        "WHERE link_id = ?", (int(link_id),))
    return cur.rowcount


#: Transport causes — OUR side failing to reach the endpoint (timeout, DNS,
#: TLS, resets, connection errors). Words reused from ``link_state._ERROR_CODES``
#: so the two surfaces can never invent divergent vocabularies; the test suite
#: pins this set as a subset of link_state's. A cause in here is a verdict
#: about our night, not about their link, and the circuit must not strike on it
#: (crown order qoder12_transport_evidence).
TRANSPORT_CAUSES = frozenset(("timeout", "dns", "tls", "conn_reset", "conn_error"))


def note_failure_from_probe(conn: sqlite3.Connection, link_id: int,
                            res: dict) -> int:
    """Increment the circuit for a resolve answer — ONLY on an affirmative
    verdict ABOUT THE ENDPOINT.

    Two exclusions, same contract, one per class of non-evidence:
      * ``unprobed`` (crown order qoder12_unprobed): the dispatch chain
        matched no unpacker — nothing was contacted, nothing measured.
      * transport ``fail_cause`` (crown order qoder12_transport_evidence):
        the probe contacted the target and OUR side failed — timeout, DNS,
        TLS, reset. Three of our bad nights must not open the circuit on a
        link that may be perfectly alive, on a box whose load makes exactly
        this class most likely when the cache matters most.

    What may strike is an AFFIRMATIVE endpoint-answered verdict: an HTTP
    status we actually received (``fail_cause`` an int) or an endpoint word
    from link_state's own vocabulary (``"not_media"`` today, and any further
    answered-verdict word it grows — the refusals below are the exact,
    enumerated exceptions, so a new *endpoint* cause stays strikable without
    touching this function). What may never strike is non-evidence: an
    absent cause, or any word in ``TRANSPORT_CAUSES``.

    ABSENT ``fail_cause`` is deliberately NOT treated as probed-dead. That
    was the old documented direction ("absent = probed") and it is RETIRED
    here, in writing, per the order: once transport causes exist, an absent
    field no longer means "there was a probe and it was dead" — it means
    "we cannot tell which side failed", and a strike is an accusation about
    a third party's link. Ambiguity accrues nothing. The circuit stays
    real, not weakened: every current resolver failure path names its cause
    affirmatively (``fast_fetch.resolve_live_source`` sets ``fail_cause`` on
    the envelope in ALL three outcomes — status int, transport word, or
    ``not_media``), and an endpoint genuinely answering dead accrues
    MAX_FAIL_COUNT strikes exactly as before. If strikes ever stopped
    accumulating at all, that would be a disabled circuit, not a fixed one —
    the companion tests assert the accrual side, not only the refusal side.
    Returns rows touched (0 for every refused answer). The request path must
    call THIS, not bare ``note_failure``."""
    if res.get("unprobed"):
        return 0
    cause = res.get("fail_cause")
    if cause is None:
        return 0          # ambiguous: absent cause never strikes (see above)
    if isinstance(cause, str) and cause in TRANSPORT_CAUSES:
        return 0          # our transport failed — not evidence about the link
    if cause == 429 or cause == "429" or cause == "rate_limited":
        # PL-14 (2026-12-07): an upstream 429 is "ask again shortly",
        # not evidence the link is dead. Three rate-limited presses
        # must not park a live copy behind MAX_FAIL_COUNT the way three
        # dead probes do — the Retry the user already taps is the
        # recovery, and a struck circuit would refuse it.
        return 0
    return note_failure(conn, link_id)


def prune_resolved_cache(conn: sqlite3.Connection, *,
                         now: float | None = None) -> dict:
    """Delete cache rows that can never serve again (DB checkup fix #8).

    Two exact statements from the checkup report: rows whose ``link_id``
    points at a ``download_sources`` row that no longer exists (1,802 of
    3,237 on the live catalog — orphans accumulate whenever a source row is
    deleted, because nothing cascades), and rows past their measured
    ``expires_at`` (765). A fresh row, an unexpired row and a row whose link
    still exists are all kept. Returns {"orphans_deleted",
    "expired_deleted"}. Like ``record_resolved_cache`` this does NOT commit
    — the caller's transaction owns that. A missing ``download_sources``
    table (fresh DB) skips the orphan delete rather than erroring: there is
    nothing to join against, and the cache table is empty there anyway.
    """
    _ensure_schema(conn)
    now = now if now is not None else time.time()
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    orphans = 0
    if "download_sources" in tables:
        cur = conn.execute(
            "DELETE FROM resolved_cache WHERE link_id NOT IN "
            "(SELECT id FROM download_sources)")
        orphans = cur.rowcount
    cur = conn.execute(
        "DELETE FROM resolved_cache WHERE expires_at IS NOT NULL "
        "AND expires_at < ?",
        (now,))
    return {"orphans_deleted": orphans, "expired_deleted": cur.rowcount}


def _negative_cache_terms() -> tuple:
    """(TTL seconds, resolver version) for the negative cache — owned by
    `fast_fetch` (`NEGATIVE_CACHE_TTL_SECONDS`, `RESOLVER_VERSION`).

    Read lazily, the `api_v2` way: `resolved_cache` must not import the
    resolver at module level. The literals are the fallback when the import
    fails (a bare-cache test DB with no resolver on the path) — they match
    today's values and the tests pin them against the live constants.
    """
    try:
        import fast_fetch
        return (float(fast_fetch.NEGATIVE_CACHE_TTL_SECONDS),
                int(fast_fetch.RESOLVER_VERSION))
    except Exception:      # noqa: BLE001 — fall back to the pinned literals
        return (12 * 3600, 5)


def _ledger_recently_failed(conn: sqlite3.Connection, link_id: int, *,
                            now: float) -> bool:
    """True when `download_sources` carries a FRESH negative-cache record for
    this link — the resolver or a dead-handle client report proved it dead
    within the TTL, at the current resolver version.

    The freshness law mirrors `_release_has_unfailed_candidate` (`api_v2.py`)
    exactly — same TTL, same version comparison, NULL version counting as 0 —
    so the stream hit path and the /play walk agree on what "known dead" means.
    Fail-open throughout: no `download_sources` table (a bare-cache test DB),
    no row, a NULL `last_failed_at`, a stale record, or an old-version record
    all answer False, and the banked row serves as before. A lookup fault is
    neutral, never an error: the banked row's own evidence still decides it.
    """
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    except sqlite3.Error:
        return False
    if "download_sources" not in tables:
        return False
    try:
        rec = conn.execute(
            "SELECT last_failed_at, failure_resolver_v FROM download_sources "
            "WHERE id = ?", (int(link_id),)).fetchone()
    except sqlite3.Error:
        return False
    if rec is None or rec[0] is None:
        return False
    try:
        failed_age = float(now) - float(rec[0])
    except (TypeError, ValueError):
        return False
    ttl, version = _negative_cache_terms()
    if failed_age >= ttl:
        return False
    try:
        failed_v = int(rec[1]) if rec[1] is not None else 0
    except (TypeError, ValueError):
        failed_v = 0
    return failed_v >= version


def _ip_bound_servable(hit: dict, *, allow_ip_bound: bool,
                       client_ip=None) -> bool:
    """API-01: the same-IP rule for a banked row that may be IP-bound.

    Bound means the stored flag says so (``ip_bound=1``), or — for rows
    banked before the guard, whose flag is NULL (untested) — the final-URL
    host proves it. A stored ``ip_bound=0`` is an explicit probe verdict
    for *this* URL and outvotes the host table: the table generalises a
    host, the probe measured the URL. A bound row serves only when the
    caller opted in AND passes the IP the row was minted for (VOE: same
    /16); a missing ``minted_ip`` (pool/warm mint, pre-guard row) can prove
    no IP, so it is refused and the press re-resolves. Anything that cannot
    be proven is a miss, never a serve — the fail-closed direction. A row
    no evidence binds serves exactly as before.
    """
    try:
        import host_classifier
    except Exception:      # noqa: BLE001 — degraded: a stored flag still binds
        return hit.get("ip_bound") != 1
    stored = hit.get("ip_bound")
    if stored == 0:
        return True
    scope = host_classifier.ip_binding_scope(hit.get("url") or "")
    if stored != 1 and scope is None:
        return True
    if not allow_ip_bound:
        return False
    if scope is None:
        # Stored flag, host rotated off the table: exact-IP only.
        scope = "ip"
    minted = hit.get("minted_ip")
    if not minted or not client_ip:
        return False
    return host_classifier.ip_matches_scope(scope, minted, client_ip)


def _diagnose_lookup_miss(conn, link_id, *, want, allow_ip_bound, now):
    """The reason a ``lookup_cache`` SQL miss refused the row (diagnostics).

    The main SELECT filters no-row / expired / fail_count / kind /
    ip_bound indistinguishably, so a miss carries no reason of its own.
    This runs one diagnostic SELECT by PK and re-applies the predicates
    in order, so the stream-404 log line can name the step that refused
    the row. Never raises — a diagnostic fault answers "lookup_error"
    and the caller still misses. ``want`` is the normalised want.
    """
    try:
        row = conn.execute(
            "SELECT link_id, url, category, kind, mime_type, file_size_bytes, "
            "resolved_at, expires_at, reverify_after, is_resumable, http_status, "
            "source, ip_bound, minted_ip, fail_count, r2_bucket FROM resolved_cache "
            "WHERE link_id = ?", (int(link_id),)).fetchone()
    except sqlite3.Error:
        return "lookup_error"
    if row is None:
        return "no_row"
    hit = dict(zip((c for c in _ROW_COLUMNS), tuple(row)))
    if not (hit.get("reverify_after") or 0) > now:
        return "expired"
    if (hit.get("fail_count") or 0) >= MAX_FAIL_COUNT:
        return "fail_count"
    if want == "download":
        if hit.get("kind") != "file":
            return "kind"
    elif hit.get("kind") not in ("file", "playlist"):
        return "kind"
    if not allow_ip_bound and hit.get("ip_bound") == 1:
        return "ip_bound"
    return "miss"


def lookup_cache(conn: sqlite3.Connection, link_id: int, want: str = "watch", *,
                 allow_ip_bound: bool = False,
                 client_ip=None,
                 now: float | None = None,
                 diagnosis=None,
                 ledger_conn: sqlite3.Connection | None = None) -> dict | None:
    """Return a servable cache row for ``link_id``, or None (miss).

    ``want`` mirrors the stage-2 gate: ``"download"`` accepts a single file
    only — a playlist is segments, not a file — ``"watch"`` accepts playlist or
    file. A banked viewer-kind row (an HTML page / Drive /view / mega share,
    banked "for audit") is never playable media and is refused for every
    want — §6 fix 1: watch and the "either" fallback accept file or
    playlist only, exactly as this docstring promises. A row is refused
    when its horizon has passed, when the failure circuit is open, when its
    ledger row carries a fresh negative-cache record (H4 R7 — a link the
    resolver or a dead-handle client report just proved dead is not served
    again from the bank while that record is fresh), or when it is IP-bound
    and the caller cannot prove the request comes from the IP the row was
    minted for (API-01 — see ``_ip_bound_servable``). Opting in with
    ``allow_ip_bound=True`` alone no longer serves a bound row: the old
    opt-in replayed one client's token to any caller, which is the hole
    this closes. ``client_ip`` is the pressing client's address; it is
    used only for that comparison and is never returned in the hit.
    This is the only check the cache path adds over the request route's own
    adult/18+ gate, which must ALWAYS run before this function.
    ``diagnosis`` is an optional out-param dict (stream-404 logging): when
    given, ``diagnosis["lookup"]`` is filled with the miss reason —
    ``no_row`` / ``expired`` / ``fail_count`` / ``kind`` / ``ip_bound`` /
    ``recently_failed`` / ``viewer_shape`` / ``lookup_error`` — or
    ``hit`` when a row is returned. Passing nothing changes nothing.

    G3: ``conn`` is the ops connection (the cache lives in the ops file);
    ``ledger_conn`` is the ledger connection, used only by the H4 R7
    recently-failed guard (it reads ``download_sources``). When
    ``ledger_conn`` is None the guard reads ``conn`` itself — the pre-G3
    shape, where one connection held both tables.
    """
    if want not in ("watch", "download", "either"):
        want = "either"
    _ensure_schema(conn)
    now = now if now is not None else time.time()
    sql = ("SELECT link_id, url, category, kind, mime_type, file_size_bytes, "
           "resolved_at, expires_at, reverify_after, is_resumable, http_status, "
           "source, ip_bound, minted_ip, fail_count, r2_bucket FROM resolved_cache "
           "WHERE link_id = ? AND reverify_after > ? AND fail_count < ?")
    params: list = [int(link_id), now, MAX_FAIL_COUNT]
    if want == "download":
        sql += " AND kind = 'file'"
    else:
        # §6 fix 1: a banked viewer-kind row is never playable media, so no
        # want may serve it — watch and the "either" fallback accept file
        # or playlist only, exactly as the docstring promises.
        sql += " AND kind IN ('file', 'playlist')"
    if not allow_ip_bound:
        sql += " AND (ip_bound IS NULL OR ip_bound = 0)"
    row = conn.execute(sql, params).fetchone()
    if row is None:
        if diagnosis is not None:
            diagnosis["lookup"] = _diagnose_lookup_miss(
                conn, int(link_id), want=want, allow_ip_bound=allow_ip_bound,
                now=now)
        return None
    hit = dict(zip((c for c in _ROW_COLUMNS), tuple(row)))
    if not _ip_bound_servable(hit, allow_ip_bound=allow_ip_bound,
                              client_ip=client_ip):
        # A bound row for another IP reads as a cache miss — the caller
        # falls through to the live resolver, which re-resolves (and fails
        # over) instead of 302-ing a token that 403s on this client.
        if diagnosis is not None:
            diagnosis["lookup"] = "ip_bound"
        return None
    if _ledger_recently_failed(
            ledger_conn if ledger_conn is not None else conn,
            int(link_id), now=now):
        # H4 R7: the banked row is fresh and its circuit is closed, but the
        # ledger just proved this link dead (a probe failure, or one dead-handle
        # client report) — serving it would hand the next press the same dead
        # winner. Refuse it so the press misses the cache and re-resolves onto
        # the next verified candidate.
        if diagnosis is not None:
            diagnosis["lookup"] = "recently_failed"
        return None
    # Task #24 law (c), the legacy-row defence: rows banked with kind='file'
    # BEFORE the shape law existed may carry viewer shapes, so the stored
    # kind is not evidence for them. The download gate re-checks the URL
    # shape at read time, and law (b) is re-applied on the way out: a
    # fragment banked by an older build never reaches a public play_url either.
    if isinstance(hit.get("url"), str):
        if "#" in hit["url"]:
            hit["url"] = _strip_fragment(hit["url"])
        if want == "download" and _viewer_shaped(hit["url"]):
            if diagnosis is not None:
                diagnosis["lookup"] = "viewer_shape"
            return None
    hit["expires_in"] = (max(0.0, round(hit["expires_at"] - now, 3))
                         if hit["expires_at"] is not None else None)
    # The minting IP never leaves the cache layer: no response, log line or
    # downstream dict carries it (provenance rule, Fast_Fetch/AGENTS.md §6).
    hit.pop("minted_ip", None)
    if diagnosis is not None:
        diagnosis["lookup"] = "hit"
    return hit


_ROW_COLUMNS = ("link_id", "url", "category", "kind", "mime_type",
                "file_size_bytes", "resolved_at", "expires_at",
                "reverify_after", "is_resumable", "http_status", "source",
                "ip_bound", "minted_ip", "fail_count", "r2_bucket")
