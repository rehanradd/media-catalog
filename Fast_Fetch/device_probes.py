"""Device-probe server logic (design `device-probe-ranking-design-20261208.md`).

The pure half of the device-probe system: token hashing, remote-config
resolution, probe-result validation, assignment picking, and the quorum
rule. The HTTP routes in :mod:`api_v2` and the folding job in
:mod:`radd_scheduler` call in here; nothing in this module opens a
socket, touches the live API, or writes the ledger on its own.

Two deliberate deviations from the design's letter, both documented
where they happen:

* §2 says the per-device rate limits are "a token bucket per hash, in
  memory". The limits here are counted from the ops journal instead
  (`device_probe_reports`): the same caps (1 batch / 5 min, N results /
  day) survive a process restart and hold across processes, and the
  journal is the audit trail anyway. A device that floods still gets
  429 + ``Retry-After``; it just cannot reset its budget by waiting
  for a restart.
* §10.4's lease table carries one extra column the design's sketch
  omits: ``link_id`` (the ``cat_links.id``). The design stores only
  the ``stream_id`` handle string, but a handle is minted per call
  (its bytes change every mint), so "is this link held right now?"
  cannot be answered from the handle alone. ``stream_id`` stays the
  handle the device reports; ``link_id`` is the join key.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
import urllib.parse
import uuid

import link_health
import redact

#: Lease length, seconds (design §10.4). A server constant, not a
#: remote-config key: a correctness bound (prevent double-work,
#: reclaim dead work), not a policy dial.
PROBE_LEASE_SECONDS = 900

#: Batch intake caps (design §2). The batch ceiling is also the
#: per-batch result ceiling; the daily cap is the remote-config key
#: `probe_daily_cap` (shipped default below).
PROBE_MAX_RESULTS_PER_BATCH = 100
PROBE_MIN_BATCH_INTERVAL_S = 300

PROBE_FREQUENCIES = ("every_session", "daily", "weekly", "monthly")
PROBE_FREQUENCY_WINDOW_S = {
    "every_session": 0,
    "daily": 86400,
    "weekly": 604800,
    "monthly": 2592000,
}
PROBE_POLICIES = ("hot_first", "oldest_first", "host", "site", "work",
                  "frankfurt")

#: Shipped defaults (design §10.2) — the same numbers the field spec in
#: `admin_panel.MONETIZATION_FIELDS` carries, so a fresh install and an
#: old deployment agree before any publish.
PROBE_DEFAULTS = {
    "probe_enabled": 1,
    "probe_frequency": "daily",
    "probe_batch_size": 10,
    "probe_daily_cap": 100,
    "probe_assign_policy": "hot_first",
    "probe_assign_target": "",
    "probe_min_recheck_interval": 86400,
}
PROBE_CONFIG_KEYS = tuple(PROBE_DEFAULTS)

#: Server-side clamps (design §10.2, app-side resolver rules applied
#: here too, so a bad stored value falls back instead of crashing).
#: `probe_daily_cap` is the exception to the "0 means default" rule:
#: 0 means "no probing" (design §10.2), so its floor is 0, not 1.
PROBE_INT_BOUNDS = {
    "probe_batch_size": (1, 50),
    "probe_daily_cap": (0, 1000),
    "probe_min_recheck_interval": (3600, 2592000),
}

#: Protocols a device may claim to have measured. Anything else is
#: stored as "" (unmeasured) — a device must not invent a protocol.
PROBE_PROTOCOLS = ("hls", "dash", "progressive", "embed", "html_page",
                   "unusable")

#: How many candidates the queue query pulls before policy filtering.
#: Bounded: the assign call is per-device and must stay cheap on a
#: 645k-link catalog. 5000 is still one SELECT with a LIMIT, and the
#: assign still hands out at most 50 per call — but a 500-row pool
#: ordered by tier can fill entirely with already-reported links
#: pending fold, so the assign filters them all out and returns
#: empty while 62k unchecked links sit below the cutoff. 5000 lets
#: the assign reach the truly-unchecked links immediately.
PROBE_CANDIDATE_POOL = 5000

#: How many unfolded journal rows one folding job drains at most.
PROBE_FOLD_BATCH = 500

#: The Frankfurt blitz's identity in the lease/journal tables: the
#: literal string, never a UUID hash, so it can never collide with a
#: phone token (link-priority design §3.4).
FRANKFURT_TOKEN_HASH = "frankfurt"

#: The Frankfurt flood guard (design §3.5): a server, not a phone, so
#: no per-day cap and no 5-minute interval — but at most one report
#: batch per second per token; excess answers 429 + `Retry-After`.
FRANKFURT_MIN_BATCH_INTERVAL_S = 1

#: Kinds Frankfurt may be assigned (worker integration, Dec 2026):
#: only links whose projected kind says the URL itself is a file or a
#: playlist. `kind` is `catalog_v2.classify_link`'s verdict on
#: `final_url or url`, so a bridge/API link (HubCloud, FilePress, ...)
#: classifies as `bridge` / `cloud_page` / `embed` and is never
#: assigned. The worker probes `final_url or url` directly with no
#: resolver, so a page URL would only ever answer `html_page` /
#: `embed` — not evidence the link plays. Links needing resolution
#: stay with the Mumbai sweep and the devices, which own the resolver.
#: `download_only` counts: an archive is a real file, and a HEAD on it
#: is real liveness evidence even though the player cannot play it.
FRANKFURT_DIRECT_KINDS = ("cdn_direct", "hls_manifest", "dash_manifest",
                          "download_only")

#: Hosts Frankfurt must never be assigned (design §3.10,
#: `FRANKFURT_UNRELIABLE_HOSTS`): VidBolt and FilePress need WARP
#: egress, which Frankfurt does not have, and 1fichier serves
#: residential IPs only. The worker skips these, so assigning them
#: would re-lease them every 900 s forever. The sweep and the devices
#: still cover them. Shape: the host substring the queue query
#: excludes from `url` and `final_url` (after `://`).
FRANKFURT_UNRELIABLE_HOSTS = ("vidbolt.xyz", "vidbolt.pro", "1fichier.com",
                              "filepress.", "filebee.")

#: The ranked-work cache for the Frankfurt queue (assign-cache fix,
#: Dec 2026): `select_priority_works_live(1000)` is a ~14-31 s GROUP BY
#: over the whole catalog, and the assign endpoint calls it on every
#: batch — at 15 s the Nginx read timeout 504s the worker, and at
#: ~30 s per assign the blitz runs at a third of its planning rate.
#: The ranked list is a popularity proxy, not a correctness input
#: (a work that is new or newly popular joins the queue at most one
#: TTL late, and the unchecked/stale tiers need no rank at all), so a
#: 10-minute in-process cache is safe. The API is a single long-running
#: process, so a module-level cache is the store; a restart clears it.
#: TTL is a module constant (not a remote-config key): a correctness
#: bound on staleness, not a policy dial. The cache is keyed by the
#: ledger file path (`PRAGMA database_list`), so a test temp DB never
#: shares the live DB's entry.
FRANKFURT_RANK_TTL_S = 600
_FRANKFURT_RANK_CACHE: dict = {}

#: Blitz assign priority (owner order 2026-12-11: every shown title
#: must play + download; prove zero-working titles first, park the
#: proven-dead, never waste checks). Tiers, best first:
#:   1 zero verified-active links, most releases first
#:   2 new titles (first seen within the window) still unproven
#:   3 plays but no verified download path
#:   4 aging verified-active links due a recheck
#:   5 long tail (unchecked / stale)
#: A work whose links are ALL dead/expired is parked: dead/expired
#: links are never assigned, so it leaves the queue until a re-source
#: adds a fresh link. The per-work aggregates are one index-only
#: GROUP BY over `idx_cat_links_work` (work_id, playability, state),
#: cached for the rank TTL — the assign call itself only seeks the
#: top slices by work_id, so it stays cheap on the 1-CPU box.
FRANKFURT_NEW_WORK_WINDOW_S = 14 * 86400
FRANKFURT_PRIORITY_SLICES = {1: 4000, 2: 1000, 3: 1000}
_FRANKFURT_PRIORITY_CACHE: dict = {}
#: One rebuild at a time: on TTL expiry twelve lanes arriving together
#: would otherwise each run the full-catalog GROUP BY at once.
_FRANKFURT_PRIORITY_LOCK = threading.Lock()


def _frankfurt_db_path(ledger_conn) -> str:
    try:
        rows = ledger_conn.execute("PRAGMA database_list").fetchall()
        return next((str(row[2]) for row in rows
                     if row[1] == "main" and row[2]), "")
    except sqlite3.Error:
        return ""


def _frankfurt_priority(ledger_conn, *, now: float) -> dict:
    """Cached priority map; rebuilds are single-flight (see lock)."""
    db_path = _frankfurt_db_path(ledger_conn)
    entry = _FRANKFURT_PRIORITY_CACHE.get(db_path)
    if entry and now - entry["at"] < FRANKFURT_RANK_TTL_S:
        return entry["map"]
    with _FRANKFURT_PRIORITY_LOCK:
        return _frankfurt_priority_rebuild(ledger_conn, now=now)


def _frankfurt_priority_rebuild(ledger_conn, *, now: float) -> dict:
    """{work_id: (tier, rank)} for the top priority slices, cached.

    Rank is the position inside the tier (0 = prove first). On a
    failed aggregate the last good map wins; with none, {} — the
    queue then falls back to aging/long-tail order, never empty.
    """
    db_path = _frankfurt_db_path(ledger_conn)
    entry = _FRANKFURT_PRIORITY_CACHE.get(db_path)
    if entry and now - entry["at"] < FRANKFURT_RANK_TTL_S:
        return entry["map"]
    try:
        rows = ledger_conn.execute(
            # first_seen_at is TEXT 'YYYY-MM-DD HH:MM:SS' in production
            # (both catalogs, measured 2026-12-12); convert to epoch so
            # tier math never compares str with float. Numeric values
            # (fixtures / future migration) pass through unchanged.
            "SELECT w.id, w.release_count,"
            " CASE WHEN typeof(w.first_seen_at) = 'text'"
            " THEN CAST(strftime('%s', w.first_seen_at) AS REAL)"
            " ELSE w.first_seen_at END,"
            " SUM(l.state = 'active'),"
            " SUM(l.state = 'active'"
            "     AND l.playability IN ('download', 'both')),"
            " SUM(l.state IN ('unchecked', 'unknown'))"
            " FROM cat_works w JOIN cat_links l ON l.work_id = w.id"
            " WHERE w.is_18_plus = 0 GROUP BY w.id").fetchall()
    except sqlite3.Error:
        return entry["map"] if entry else {}
    tiers: dict[int, list] = {1: [], 2: [], 3: []}
    new_since = now - FRANKFURT_NEW_WORK_WINDOW_S
    for row in rows:
        work_id, releases, first_seen = int(row[0]), int(row[1] or 0), row[2]
        active, download_active, candidates = (int(row[3] or 0),
                                               int(row[4] or 0),
                                               int(row[5] or 0))
        if candidates == 0:
            continue  # parked (all dead/expired) or fully proven
        if active == 0:
            tiers[1].append((-releases, -(first_seen or 0.0), work_id))
        elif first_seen is not None and first_seen >= new_since:
            tiers[2].append((-(first_seen or 0.0), -releases, work_id))
        elif download_active == 0:
            tiers[3].append((-releases, -(first_seen or 0.0), work_id))
    priority: dict[int, tuple] = {}
    for tier, items in tiers.items():
        items.sort()
        for rank, item in enumerate(
                items[:FRANKFURT_PRIORITY_SLICES[tier]]):
            priority[item[2]] = (tier, rank)
    _FRANKFURT_PRIORITY_CACHE[db_path] = {"at": now, "map": priority}
    return priority


def _frankfurt_ranked_ids(ledger_conn, *, now: float | None = None) -> list[int]:
    """Top-1000 ranked live work ids, cached for `FRANKFURT_RANK_TTL_S`.

    Returns the warmer's own pick (`prefetch_worker.
    select_priority_works_live`, top 1000). On a cache hit the stored
    list is returned (a copy, so callers cannot mutate the cache). On
    a miss the pick runs and the cache is refreshed. A failed pick
    returns the last good list when one exists (stale rank beats no
    rank — the unchecked/stale tiers still work), else [].
    """
    import prefetch_worker

    moment = time.time() if now is None else float(now)
    try:
        rows = ledger_conn.execute("PRAGMA database_list").fetchall()
        db_path = next((str(row[2]) for row in rows
                        if row[1] == "main" and row[2]), "")
    except sqlite3.Error:
        db_path = ""
    entry = _FRANKFURT_RANK_CACHE.get(db_path)
    if entry and entry["ids"] \
            and moment - entry["at"] < FRANKFURT_RANK_TTL_S:
        return list(entry["ids"])
    try:
        ranked = prefetch_worker.select_priority_works_live(ledger_conn, 1000)
        ids = [int(row[0]) for row in ranked]
    except sqlite3.Error:
        return list(entry["ids"]) if entry else []
    if ids:
        _FRANKFURT_RANK_CACHE[db_path] = {"at": moment, "ids": list(ids)}
    return list(ids) if ids else (list(entry["ids"]) if entry else [])


def frankfurt_blocked_host(url: str) -> bool:
    """True when this URL's host needs WARP or a residential IP.

    VidBolt (`vidbolt.xyz` / `vidbolt.pro`, any subdomain), FilePress /
    FileBee (any host carrying a `filepress` or `filebee` label), and
    1fichier (`1fichier.com`, any subdomain) — the hosts the sweep's
    resolvers reach only through WARP (VidBolt, FilePress) or a
    residential IP (1fichier). Exact label matching, so lookalikes
    (`notfilepress.com`, `1fichier.com.evil.com`) stay assignable.
    The queue query pre-filters the same hosts with LIKE; this is the
    precise check on what actually leaves the queue.
    """
    host = host_of_url(url)
    if not host:
        return False
    if host in ("vidbolt.xyz", "vidbolt.pro", "1fichier.com"):
        return True
    if host.endswith((".vidbolt.xyz", ".vidbolt.pro", ".1fichier.com")):
        return True
    return any(part in ("filepress", "filebee") for part in host.split("."))


# ── device token ─────────────────────────────────────────────────────────

def device_token_hash(token) -> str | None:
    """SHA-256 hex of a per-install UUID, or None when it is not one.

    The server stores only the hash — the token itself is never stored,
    and it is not linked to any account, phone number, or identity
    (design §2). A malformed token is refused, never hashed as-is:
    hashing an attacker's free text would mint unlimited identities.
    """
    if token is None:
        return None
    text = str(token).strip()
    if not text:
        return None
    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        return None
    return hashlib.sha256(str(parsed).encode("utf-8")).hexdigest()


# ── remote config ────────────────────────────────────────────────────────

def _as_flag(value):
    """1 / 0 / None, same rule as `admin_panel._as_flag`."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        return value if value in (0, 1) else None
    text = str(value if value is not None else "").strip().lower()
    if text in ("1", "true", "on", "yes"):
        return 1
    if text in ("0", "false", "off", "no", ""):
        return 0
    return None


def _as_int(value, default: int) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return default


def resolve_probe_config(values) -> dict:
    """The live prober config, clamped to the shipped safe shape.

    `values` is the `app_remote_config` row (a dict, a `sqlite3.Row`,
    or None for "no row"). A missing row, a missing key, or an
    out-of-range value all fall back to the shipped default — never a
    crash, never an unbounded batch (design §10.2 / §10.6).
    """
    out = dict(PROBE_DEFAULTS)
    if values is None:
        return out
    get = (values.get if isinstance(values, dict) else
           (lambda key, default=None: _row_get(values, key, default)))
    flag = _as_flag(get("probe_enabled", out["probe_enabled"]))
    out["probe_enabled"] = flag if flag is not None else 1
    frequency = str(get("probe_frequency", out["probe_frequency"]) or "").strip()
    out["probe_frequency"] = (frequency if frequency in PROBE_FREQUENCIES
                              else "daily")
    for key, (low, high) in PROBE_INT_BOUNDS.items():
        number = _as_int(get(key, out[key]), out[key])
        if key == "probe_daily_cap":
            # 0 means "no probing", not "use the default"; a negative
            # paste reads as the shipped 100 (design §10.2).
            out[key] = 0 if number == 0 else (100 if number < 0
                                               else min(number, high))
        elif key == "probe_batch_size":
            out[key] = 10 if number <= 0 or number > high else number
        elif number < low:
            out[key] = low
        elif number > high:
            out[key] = high
        else:
            out[key] = number
    policy = str(get("probe_assign_policy", out["probe_assign_policy"]) or "").strip()
    out["probe_assign_policy"] = (policy if policy in PROBE_POLICIES
                                  else "hot_first")
    target = str(get("probe_assign_target", "") or "").strip()
    out["probe_assign_target"] = target[:128]
    return out


def _row_get(row, key, default=None):
    try:
        keys = row.keys()
    except AttributeError:
        return getattr(row, key, default)
    return row[key] if key in keys else default


def read_probe_config(conn) -> dict:
    """The live prober config, read fresh from `app_remote_config`.

    Fail-open to the shipped defaults on any unreadable table or
    missing row — the same rule `api_v2._gate_is_on` applies to the
    quality gate: refusing every assignment over a config that could
    not be read is an availability failure. The assign endpoint reads
    this on every call, never a cached copy (design §10.3).
    """
    try:
        row = conn.execute(
            "SELECT probe_enabled, probe_frequency, probe_batch_size,"
            " probe_daily_cap, probe_assign_policy, probe_assign_target,"
            " probe_min_recheck_interval FROM app_remote_config WHERE id = 1"
        ).fetchone()
    except Exception:  # noqa: BLE001 — an unreadable ledger means defaults
        return dict(PROBE_DEFAULTS)
    if row is None:
        return dict(PROBE_DEFAULTS)
    return resolve_probe_config(row)


# ── probe results ────────────────────────────────────────────────────────

def _clean_text(value, limit: int) -> str:
    text = str(value or "")
    text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
    return text.strip()[:limit]


def _as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return default


def _as_nonneg_int(value, default: int = 0, cap: int | None = None) -> int:
    try:
        if isinstance(value, bool):
            return default
        number = int(value)
    except (TypeError, ValueError):
        return default
    if number < 0:
        number = 0
    if cap is not None and number > cap:
        number = cap
    return number


def _as_nonneg_float(value, default: float = 0.0,
                     cap: float | None = None) -> float:
    try:
        if isinstance(value, bool):
            return default
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number < 0:
        number = 0.0
    if cap is not None and number > cap:
        number = cap
    return number


def normalize_probe_result(raw, *, now: float | None = None,
                           frankfurt: bool = False) -> dict | None:
    """One batch result -> the stored shape, or None when unusable.

    Only the `ProbeResult` fields the design allows (design §2):
    handle, outcome, latency, speed, stable error code, timestamp, app
    version, phone/tablet. No personal data, no raw URLs. A free-text
    `error` is dropped to "" (never stored) — the same rule
    `link_health` applies to client strings. A result whose `ok` is
    not a boolean is dropped outright: an outcome the caller cannot
    state plainly is not evidence.

    `frankfurt=True` is the server-to-server shape (link-priority
    design §3.5): the result names a real `link_id` instead of a
    minted `stream_id` handle, because Frankfurt was assigned real
    rows, not handles. Every other field is validated exactly the
    same way.
    """
    if not isinstance(raw, dict):
        return None
    link_id = None
    if frankfurt:
        try:
            link_id = int(raw.get("link_id"))
        except (TypeError, ValueError):
            return None
        if link_id <= 0:
            return None
        handle = ""
    else:
        handle = str(raw.get("stream_id") or "").strip()
        if not handle or len(handle) > 512:
            return None
    ok = raw.get("ok")
    if isinstance(ok, bool):
        pass
    elif isinstance(ok, int) and ok in (0, 1):
        ok = bool(ok)
    else:
        return None
    moment = time.time() if now is None else float(now)
    checked_at = raw.get("checked_at")
    try:
        checked_at = float(checked_at) if checked_at is not None else moment
    except (TypeError, ValueError):
        checked_at = moment
    if checked_at < moment - 7 * 86400 or checked_at > moment + 300:
        checked_at = moment
    error = str(raw.get("error") or "").strip()
    http_status = _as_nonneg_int(raw.get("http_status"), 0, cap=999)
    if not http_status and error.startswith("http_") \
            and error[5:].isdigit():
        http_status = _as_nonneg_int(error[5:], 0, cap=999)
    if error and not link_health.is_stable_error_code(error):
        error = ""  # free text is dropped, never stored
    protocol = str(raw.get("protocol") or "").strip().lower()
    if protocol not in PROBE_PROTOCOLS:
        protocol = ""
    device_form = str(raw.get("device_form") or raw.get("form") or "phone")
    device_form = device_form.strip().lower()
    if device_form not in ("phone", "tablet"):
        device_form = "phone"
    return {
        "stream_id": handle,
        "link_id": link_id,
        "ok": bool(ok),
        "http_status": http_status,
        "protocol": protocol,
        "content_type": _clean_text(raw.get("content_type"), 128),
        "size_bytes": _as_nonneg_int(raw.get("size_bytes"), 0),
        "latency_ms": _as_nonneg_int(raw.get("latency_ms"), 0, cap=600000),
        "speed_mbps": _as_nonneg_float(raw.get("speed_mbps"), 0.0, cap=10000.0),
        "accepts_ranges": _as_bool(raw.get("accepts_ranges"), False),
        "resumable": _as_bool(raw.get("resumable"), False),
        "cors_open": _as_bool(raw.get("cors_open"), False),
        "streamable": _as_bool(raw.get("streamable"), False),
        "downloadable": _as_bool(raw.get("downloadable"), False),
        "error": error,
        "checked_at": float(checked_at),
        "app_version": _clean_text(raw.get("app_version"), 64),
        "device_form": device_form,
    }


def probe_result_to_evidence(sample: dict, *, link_id: int,
                             link_url: str = "") -> dict:
    """A normalized device sample -> `catalog_v2.apply_evidence` input.

    The journal row is probe-shaped (an HTTP status, a measured
    protocol, or a stable error code), so `_blend_link()` scores it on
    the measured scale — a bare client-style row (ok + latency only)
    would keep the structural prior. `cors_open` travels as the extra
    key `_result_to_journal` already carries.
    """
    return {
        "link_id": int(link_id),
        "url": str(link_url or ""),
        "probed_at": float(sample["checked_at"]),
        "ok": 1 if sample["ok"] else 0,
        "protocol": sample["protocol"],
        "http_status": int(sample["http_status"]),
        "content_type": sample["content_type"],
        "size_bytes": int(sample["size_bytes"]),
        "latency_ms": int(sample["latency_ms"]),
        "speed_mbps": float(sample["speed_mbps"]),
        "accepts_ranges": 1 if sample["accepts_ranges"] else 0,
        "error": sample["error"] or None,
        "cors_open": bool(sample["cors_open"]),
    }


def host_of_url(url: str) -> str:
    """The lowercased host of a URL, "" when it has none."""
    try:
        host = urllib.parse.urlsplit(str(url or "")).netloc.lower()
    except ValueError:
        return ""
    return host.split(":")[0].strip()


# ── ops journal + leases ─────────────────────────────────────────────────

def live_leased_link_ids(ops_conn, *, now: float | None = None) -> set[int]:
    """Link ids with a live (`held`, unexpired) probe lease right now."""
    moment = time.time() if now is None else float(now)
    try:
        rows = ops_conn.execute(
            "SELECT link_id FROM probe_assignments"
            " WHERE status = 'held' AND expires_at > ?",
            (moment,)).fetchall()
    except sqlite3.Error:
        return set()
    return {int(row[0]) for row in rows if row[0] is not None}


def unfolded_report_link_ids(ops_conn) -> set[int]:
    """Link ids with a report whose evidence has not been folded yet.

    A report releases its lease the moment it lands (`status =
    'reported'`), but the evidence only reaches `cat_links`
    (`last_evidence_at`, `rank_score`) when the fold runs — up to 2
    min later on the blitz timer. In that window the link is
    unleased AND still looks stale, so the next assign re-picks it
    and Frankfurt re-checks a link it just checked. On the live blitz
    that was 85% of all checks (2,050 reports for 303 distinct
    links; the worst link checked 24 times). Excluding unfolded
    links from the assign closes the window: once the fold marks a
    row folded, the link's fresh `last_evidence_at` sorts it last on
    its own. (A link whose report sits unfolded for a long time —
    fold broken — stays excluded; that is the safe side, and the
    fold timer + ops journal are the alarm for it.)
    """
    try:
        rows = ops_conn.execute(
            "SELECT DISTINCT link_id FROM device_probe_reports"
            " WHERE folded = 0").fetchall()
    except sqlite3.Error:
        return set()
    return {int(row[0]) for row in rows if row[0] is not None}


def device_last_assignment_at(ops_conn, token_hash: str) -> float | None:
    """Newest `acquired_at` this device was ever assigned work, or None."""
    try:
        row = ops_conn.execute(
            "SELECT MAX(acquired_at) FROM probe_assignments"
            " WHERE device_token_hash = ?",
            (token_hash,)).fetchone()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def device_reports_today(ops_conn, token_hash: str, *,
                         now: float | None = None) -> int:
    """Device results stored since the start of this UTC day."""
    moment = time.time() if now is None else float(now)
    day_start = moment - (moment % 86400)
    try:
        row = ops_conn.execute(
            "SELECT COUNT(*) FROM device_probe_reports"
            " WHERE device_token_hash = ? AND created_at >= ?",
            (token_hash, day_start)).fetchone()
    except sqlite3.Error:
        return 0
    return int(row[0]) if row else 0


def device_last_batch_at(ops_conn, token_hash: str) -> float | None:
    """Newest `created_at` this device stored a batch, or None."""
    try:
        row = ops_conn.execute(
            "SELECT MAX(created_at) FROM device_probe_reports"
            " WHERE device_token_hash = ?",
            (token_hash,)).fetchone()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def live_lease_for_link(ops_conn, link_id: int, token_hash: str, *,
                        now: float | None = None):
    """This device's live lease row for one link, or None.

    Assignment-only reporting (design §2/§4): a report for a link the
    server did not assign to this device — or whose lease already
    expired — is dropped, because nobody can prove that device
    checked that link when asked.
    """
    moment = time.time() if now is None else float(now)
    try:
        return ops_conn.execute(
            "SELECT lease_id, stream_id FROM probe_assignments"
            " WHERE link_id = ? AND device_token_hash = ?"
            " AND status = 'held' AND expires_at > ?"
            " ORDER BY acquired_at DESC LIMIT 1",
            (int(link_id), token_hash, moment)).fetchone()
    except sqlite3.Error:
        return None


# ── assignment queue ─────────────────────────────────────────────────────

def pick_assignment_candidates(ledger_conn, *, config: dict,
                               now: float | None = None,
                               adult_where: str = "",
                               limit: int = PROBE_CANDIDATE_POOL) -> list[dict]:
    """Links whose last check is older than `probe_min_recheck_interval`.

    The queue is a query, not a table (design §10.4): it is derived
    from the live catalog on each assign call. The pool is ordered
    oldest-check first and capped, so one assign call never scans the
    whole catalog into memory; policy ordering and lease exclusion
    happen in Python over the pool (`issue_assignment`).

    `hot_first` orders the pool by work popularity — the number of
    links the work carries in the pool — because the catalog keeps no
    opens/trending table yet, and the shared core (popular new
    releases) is exactly the works with the most mirrors. `oldest_first`
    is pure oldest-check. `host` / `site` / `work` filter to
    `probe_assign_target`, then oldest.
    """
    moment = time.time() if now is None else float(now)
    cutoff = moment - float(config["probe_min_recheck_interval"])
    where = ["(l.last_evidence_at IS NULL OR l.last_evidence_at < ?)"]
    params: list = [cutoff]
    if adult_where:
        where.append(adult_where)
    policy = config["probe_assign_policy"]
    target = config["probe_assign_target"]
    if policy == "site" and target:
        where.append("l.source_site = ?")
        params.append(target)
    if policy == "work" and target:
        try:
            where.append("l.work_id = ?")
            params.append(int(target))
        except (TypeError, ValueError):
            return []
    rows = ledger_conn.execute(
        "SELECT l.id, l.ledger_link_id, l.work_id, l.url, l.final_url,"
        " l.source_site, l.last_evidence_at FROM cat_links l"
        " JOIN cat_works w ON w.id = l.work_id"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY l.last_evidence_at ASC, l.id ASC LIMIT ?",
        params + [int(limit)]).fetchall()
    out = []
    for row in rows:
        try:
            out.append({
                "link_id": int(row["id"]),
                "ledger_link_id": int(row["ledger_link_id"])
                if row["ledger_link_id"] is not None else None,
                "work_id": int(row["work_id"]),
                "url": str(row["url"] or ""),
                "final_url": str(row["final_url"] or ""),
                "source_site": str(row["source_site"] or ""),
                "last_evidence_at": row["last_evidence_at"],
            })
        except (TypeError, ValueError, KeyError):
            continue
    if policy == "host" and target:
        wanted = target.strip().lower()
        out = [row for row in out
               if host_of_url(row["url"] or row["final_url"]) == wanted
               or host_of_url(row["url"] or row["final_url"]).endswith(
                   "." + wanted)]
    if policy == "hot_first":
        counts: dict[int, int] = {}
        for row in out:
            counts[row["work_id"]] = counts.get(row["work_id"], 0) + 1
        out.sort(key=lambda row: (-counts[row["work_id"]],
                                  row["last_evidence_at"] is not None,
                                  row["last_evidence_at"] or 0.0,
                                  row["link_id"]))
    return out


def issue_assignment(ledger_conn, ops_conn, *, token_hash: str,
                     config: dict, secret: str,
                     now: float | None = None,
                     adult_where: str = "",
                     limit: int | None = None) -> list[dict]:
    """Pick a batch, write its leases, return the minted handles.

    The caller holds the ops write transaction (`ops_db.ops_write`):
    the live-lease re-check runs inside that same transaction, so two
    assign calls racing for the same link cannot both win — SQLite's
    write lock serialises writers on the ops file, and the second
    sees the first's lease and skips that link (design §10.4 step 5).
    A link with no ledger id cannot be reported back (the report
    route resolves handles to ledger ids), so it is never assigned.
    """
    moment = time.time() if now is None else float(now)
    wanted = int(limit) if limit is not None else int(config["probe_batch_size"])
    wanted = max(1, min(wanted, int(config["probe_batch_size"])))
    leased = live_leased_link_ids(ops_conn, now=moment)
    pool = pick_assignment_candidates(
        ledger_conn, config=config, now=moment, adult_where=adult_where,
        limit=max(PROBE_CANDIDATE_POOL, wanted * 4))
    chosen = []
    for row in pool:
        if len(chosen) >= wanted:
            break
        if row["link_id"] in leased:
            continue
        if row["ledger_link_id"] is None:
            continue
        chosen.append(row)
    assignments = []
    for row in chosen:
        # Re-check inside this transaction: a lease written after the
        # pool read still wins over this call.
        held = ops_conn.execute(
            "SELECT 1 FROM probe_assignments WHERE link_id = ?"
            " AND status = 'held' AND expires_at > ? LIMIT 1",
            (row["link_id"], moment)).fetchone()
        if held is not None:
            continue
        handle = redact.mint_token(int(row["ledger_link_id"]), secret)
        lease_id = str(uuid.uuid4())
        ops_conn.execute(
            "INSERT INTO probe_assignments (lease_id, stream_id, link_id,"
            " device_token_hash, acquired_at, expires_at, status)"
            " VALUES (?, ?, ?, ?, ?, ?, 'held')",
            (lease_id, handle, row["link_id"], token_hash, moment,
             moment + PROBE_LEASE_SECONDS))
        assignments.append({
            "stream_id": handle,
            "link_id": row["link_id"],
            "lease_id": lease_id,
            "expires_at": moment + PROBE_LEASE_SECONDS,
        })
    return assignments


def pick_frankfurt_candidates(ledger_conn, *, config: dict,
                              now: float | None = None,
                              limit: int = PROBE_CANDIDATE_POOL) -> list[dict]:
    """The Frankfurt blitz queue, priority-ordered (owner 2026-12-11).

    Prove zero-working titles first: tier 1 = works with no
    verified-active link (most releases first), tier 2 = new titles,
    tier 3 = plays but no verified download, tier 4 = aging
    verified-active recheck, tier 5 = long tail. Tier membership
    comes from the cached `_frankfurt_priority` aggregate; each tier
    is fetched by work_id seeks and the pool is sorted in Python by
    (tier, work rank, link rank_score desc, latency asc, oldest
    evidence) — fastest/most reliable host first inside a work.

    Hard filters unchanged: adult-excluded, only directly-probeable
    kinds (`FRANKFURT_DIRECT_KINDS`), never a WARP/residential-only
    host (LIKE pre-filter + `frankfurt_blocked_host` re-check).
    Dead/expired links are never assigned: an all-dead work is
    parked until re-sourced instead of burning checks forever.
    `band` is the release quality when known, else "".
    """
    moment = time.time() if now is None else float(now)
    cutoff = moment - float(config["probe_min_recheck_interval"])
    priority = _frankfurt_priority(ledger_conn, now=moment)
    kind_in = "l.kind IN (%s)" % ",".join("?" * len(FRANKFURT_DIRECT_KINDS))
    host_clauses = []
    host_params: list = []
    for sub in FRANKFURT_UNRELIABLE_HOSTS:
        pattern = "%://%" + sub + "%"
        host_clauses.append("COALESCE(l.url, '') NOT LIKE ?")
        host_clauses.append("COALESCE(l.final_url, '') NOT LIKE ?")
        host_params.extend([pattern, pattern])
    base_where = (
        "w.is_18_plus = 0 AND " + kind_in +
        " AND " + " AND ".join(host_clauses) +
        " AND l.state NOT IN ('dead', 'expired')"
        " AND (l.last_evidence_at IS NULL OR l.last_evidence_at < ?)")
    select = (
        "SELECT l.id, l.ledger_link_id, l.work_id, l.url, l.final_url,"
        " l.source_site, l.last_evidence_at,"
        " COALESCE(NULLIF(r.quality_label, ''),"
        " NULLIF(r.resolution, ''), '') AS band,"
        " l.rank_score, l.latency_ms, l.state"
        " FROM cat_links l"
        " JOIN cat_works w ON w.id = l.work_id"
        " LEFT JOIN cat_releases r ON r.id = l.release_id WHERE ")

    def fetch(extra_where, extra_params, cap, order="l.work_id ASC,"):
        # Tier fetches order by work_id so a capped pool truncates the
        # lowest-ranked works, never a top work with stale evidence.
        if cap <= 0:
            return []
        params = list(FRANKFURT_DIRECT_KINDS) + host_params + [cutoff]
        params.extend(extra_params)
        params.append(int(cap))
        return ledger_conn.execute(
            select + base_where + extra_where +
            " ORDER BY " + order +
            " l.last_evidence_at ASC, l.id ASC LIMIT ?",
            params).fetchall()

    rows = []
    seen: set = set()
    by_tier: dict[int, list] = {}
    for work_id, (tier, rank) in priority.items():
        by_tier.setdefault(tier, []).append((rank, work_id))
    for tier in (1, 2, 3):
        if len(rows) >= limit:
            break
        ids = [work_id for _, work_id in sorted(by_tier.get(tier, []))]
        if not ids:
            continue
        marks = ",".join("?" * len(ids))
        for row in fetch(" AND l.work_id IN (%s)" % marks, ids,
                         limit - len(rows)):
            if int(row[0]) not in seen:
                seen.add(int(row[0]))
                rows.append(row)
    if len(rows) < limit:  # tier 4: aging verified-active recheck
        for row in fetch(" AND l.state = 'active'", [],
                         limit - len(rows), order=""):
            if int(row[0]) not in seen:
                seen.add(int(row[0]))
                rows.append(row)
    if len(rows) < limit:  # tier 5: long tail, oldest evidence first
        for row in fetch("", [], limit - len(rows), order=""):
            if int(row[0]) not in seen:
                seen.add(int(row[0]))
                rows.append(row)

    out = []
    for row in rows:
        try:
            url = str(row[3] or "")
            final_url = str(row[4] or "")
            if frankfurt_blocked_host(url) \
                    or frankfurt_blocked_host(final_url):
                continue
            work_id = int(row[2])
            tier, rank = priority.get(work_id, (5, 0))
            if tier == 5 and row[10] == "active":
                tier = 4  # aging verified-active recheck
            out.append({
                "link_id": int(row[0]),
                "ledger_link_id": int(row[1])
                if row[1] is not None else None,
                "work_id": work_id,
                "url": url,
                "final_url": final_url,
                "source_site": str(row[5] or ""),
                "last_evidence_at": row[6],
                "band": str(row[7] or ""),
                "tier": tier,
                "_rank": rank,
                "_score": int(row[8] or 0),
                "_latency": row[9],
            })
        except (TypeError, ValueError, IndexError):
            continue
    out.sort(key=lambda r: (
        r["tier"], r["_rank"], -r["_score"],
        r["_latency"] is None, r["_latency"] or 0.0,
        r["last_evidence_at"] is not None, r["last_evidence_at"] or 0.0,
        r["link_id"]))
    for row in out:
        del row["_rank"], row["_score"], row["_latency"]
    return out[:int(limit)]


def issue_frankfurt_assignment(ledger_conn, ops_conn, *, config: dict,
                               now: float | None = None,
                               limit: int | None = None,
                               pool: list[dict] | None = None) -> list[dict]:
    """Lease a blitz batch of REAL link rows to Frankfurt.

    The same lease table and the same exclusion as
    `issue_assignment` — a link leased to Frankfurt cannot be
    assigned to a phone or the sweep at the same time, and vice versa
    (`live_leased_link_ids` is consulted before picking, and the
    lease is re-checked inside this transaction). Two differences,
    both load-bearing for the blitz: the token is the literal
    `FRANKFURT_TOKEN_HASH` (never a UUID hash, so it can never
    collide with a phone token), and the answer carries the rows
    themselves — no minted handle, because Frankfurt probes directly
    and must not pay a redirect round-trip per check. A link with no
    ledger id cannot be reported back, so it is never assigned.
    The caller holds the ops write transaction (`ops_db.ops_write`).
    Limit clamped 1..150. ``pool`` may be pre-picked by the caller
    BEFORE taking the ops flock: candidate picking is a read-only
    catalog scan and holding the flock across it made every other
    lane's assign/report 503 (2026-12-12). Lease exclusion is still
    decided here, inside the transaction, so a stale pool can only
    skip links another lane just leased — never double-assign.
    """
    moment = time.time() if now is None else float(now)
    try:
        wanted = 150 if limit is None else int(limit)
    except (TypeError, ValueError):
        wanted = 50
    wanted = max(1, min(wanted, 150))
    leased = live_leased_link_ids(ops_conn, now=moment)
    pending = unfolded_report_link_ids(ops_conn)
    if pool is None:
        pool = pick_frankfurt_candidates(
            ledger_conn, config=config, now=moment,
            limit=PROBE_CANDIDATE_POOL)
    # One link per (work, host) first: proving a title needs one
    # working host, and five mirrors on one dead host waste four
    # checks. A second pass fills the batch if diversity starves it.
    chosen = []
    chosen_ids: set = set()
    seen_work_host: set = set()
    for diverse in (True, False):
        for row in pool:
            if len(chosen) >= wanted:
                break
            if row["link_id"] in chosen_ids:
                continue
            if row["link_id"] in leased:
                continue
            if row["link_id"] in pending:
                continue
            if row["ledger_link_id"] is None:
                continue
            if diverse:
                key = (row["work_id"],
                       host_of_url(row["final_url"] or row["url"]))
                if key in seen_work_host:
                    continue
                seen_work_host.add(key)
            chosen.append(row)
            chosen_ids.add(row["link_id"])
    assignments = []
    for row in chosen:
        # Re-check inside this transaction: a lease written after the
        # pool read still wins over this call.
        held = ops_conn.execute(
            "SELECT 1 FROM probe_assignments WHERE link_id = ?"
            " AND status = 'held' AND expires_at > ? LIMIT 1",
            (row["link_id"], moment)).fetchone()
        if held is not None:
            continue
        lease_id = str(uuid.uuid4())
        ops_conn.execute(
            "INSERT INTO probe_assignments (lease_id, stream_id, link_id,"
            " device_token_hash, acquired_at, expires_at, status)"
            " VALUES (?, ?, ?, ?, ?, ?, 'held')",
            (lease_id, "frankfurt:%d" % row["link_id"], row["link_id"],
             FRANKFURT_TOKEN_HASH, moment,
             moment + PROBE_LEASE_SECONDS))
        assignments.append({
            "link_id": row["link_id"],
            "lease_id": lease_id,
            "expires_at": moment + PROBE_LEASE_SECONDS,
            "work_id": row["work_id"],
            "url": row["url"],
            "final_url": row["final_url"],
            "source_site": row["source_site"],
            "band": row["band"],
        })
    return assignments


# ── quorum ───────────────────────────────────────────────────────────────

def device_failure_quorum(token_hashes, *, sweep_corroborated: bool) -> bool:
    """May this link's failure run flip its state? (design §3/§4)

    True when the run's failures come from **>=2 distinct device
    tokens**, or when a fresh sweep verdict corroborates it. Ten
    reports from one token are one voice, not ten.
    """
    distinct = {str(token) for token in (token_hashes or ()) if token}
    return len(distinct) >= 2 or bool(sweep_corroborated)
