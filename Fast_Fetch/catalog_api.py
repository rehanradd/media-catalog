#!/usr/bin/env python3
"""
catalog_api.py — Layer-2 read model over the canonical `cat_*` tables.

`catalog_v2.py` builds Layer 1 (works / seasons / episodes / prints / links /
entitlements / offsets). This module is the only thing allowed to *interpret* those
rows for a client: browse, search, detail, episode manifests, play bundles,
entitlement decisions, and cache state.

Design rules (enforced by `test_catalog_api.py`):

* **Pure functions.** Every entry point takes an already-open
  ``sqlite3.Connection`` (``row_factory = sqlite3.Row``) plus keyword params and
  returns a plain ``dict``. No HTTP, no argv, no printing, no global state, so
  `viewer.py` can call them from any handler and tests can call them directly.
* **Adult content is stored but never displayed.** `cat_works.is_18_plus = 1` is
  filtered at the SQL level in every listing, and asking for a flagged work by
  numeric id, work key or slug returns the *same* not-found result as a work that
  does not exist (no 403-shaped leak, no count skew). `include_adult=True` exists
  for admin surfaces only — the caller (viewer.py) is responsible for having
  checked admin credentials before passing it.
* **Zero data loss.** A dead link is returned with ``state="dead"`` and ranked
  last; a print whose scope could not be resolved is returned in
  ``scope_unresolved_prints`` instead of being silently dropped.
* **Never invent data.** Unknown column -> ``None``/``"unknown"``. Anything the
  projector does not write (tvdb_id, runtime, poster width, measured link speed)
  is reported as null and flagged, never guessed.

Return envelope: every function returns ``{"ok": True, ...payload}`` or
``{"ok": False, "error": {"code": ..., "message": ...}}`` with a stable machine
code from ``ERROR_CODES`` (`API_V2.md` §10.4). Listing endpoints treat "nothing
matched" as a successful empty result, not an error.

Search note / documented limit: the projector provides **no FTS index**, so
`search()` normalises (casefold + diacritic folding + punctuation → spaces) the
query and every candidate haystack (title, original page title, all aliases) and
ANDs a substring test per query token. That is a full scan of `cat_works` —
correct and punctuation-proof, but O(rows); fine for the current ~20k-row catalog,
and it degrades linearly. If a `cat_works_fts` FTS5 table is ever added by the
projector, `search()` automatically narrows candidates with `MATCH` first and
keeps the same ranking.

Standard Library only. Zero external pip packages.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import json
import re
import sqlite3
import time
import unicodedata

import catalog_v2
import did_you_mean
import mood_search
import per_url_headers
import redact
import release_descriptor
import serve_gate
import subtitle_tracks
import tiers
import search_group_fast as title_clean  # Rust grouping when flagged, else title_clean

DEFAULT_LIMIT = 24
MAX_LIMIT = 100
MAX_SEARCH_LIMIT = 100
# 2026-11-15, search speed: a search total above this is reported as the cap
# with total_capped=True (the exact COUNT re-scans the whole match set).
DEFAULT_TOTAL_CAP = 1000
#: 2026-11-23, scale (Lane E): the v2 search/browse deadline, in seconds.
#: The v1 `/api/v1/posts` path has had a 10 s progress-handler deadline
#: since Session 125 (viewer.py `SEARCH_DEADLINE_SECONDS`, 503
#: `search_timeout`), but `/api/v2/search` and `/api/v2/browse` called
#: `_run_listing` bare — a slow query could hold a worker thread past
#: nginx's 15 s read timeout and pile threads up under load. `_run_listing`
#: installs the same 10 s deadline, so a v2 listing can never run longer
#: than a v1 one. A timed-out FTS query does NOT fall back to the LIKE
#: scan (that would be slower, not safer); it answers `search_timeout`.
SEARCH_TIMEOUT_SECONDS = 10.0
SORT_KEYS = ("trending", "newest", "quality", "rating", "title", "updated")
COVERAGE_TYPES = ("whole_work", "season_pack", "episode_range", "single_episode", "parts")
ERROR_CODES = (
    "not_found",
    "invalid_input",
    "cursor_invalid",
    "bad_connection",
    "search_timeout",
)

# Link candidate groups — lower group ranks earlier. Playability decides the group.
# `cat_links.rank_score` already encodes playability, tier, freshness, range support
# and a zero total for a dead/expired link, so it is the within-group tiebreaker.
_GROUP_STREAMABLE = 0
_GROUP_RESOLVE = 1
_GROUP_WEBVIEW = 2
_GROUP_DOWNLOAD = 3
_GROUP_NONE = 4

_PLAYABILITY_GROUP = {
    "stream": _GROUP_STREAMABLE,
    "both": _GROUP_STREAMABLE,
    "resolve_required": _GROUP_RESOLVE,
    "webview": _GROUP_WEBVIEW,
    "download": _GROUP_DOWNLOAD,
    "none": _GROUP_NONE,
}

_CAM_TAGS = {"cam", "telesync", "telecine", "hdtc", "workprint", "hdcam", "mdcam", "rscam"}
_RES_LABEL = {
    "2160p": "4K", "4k": "4K", "uhd": "4K", "1080p": "1080p", "720p": "720p",
    "480p": "480p", "360p": "360p", "unknown": "",
}
_HDR_LABEL = {
    "dolby_vision": "Dolby Vision", "hdr10_plus": "HDR10+", "hdr10plus": "HDR10+",
    "hdr10": "HDR10", "hlg": "HLG",
}
_SOURCE_LABEL = {
    "bluray": "BluRay", "uhd_bluray": "BluRay", "blu_ray": "BluRay", "web_dl": "WEB-DL",
    "webdl": "WEB-DL", "webrip": "WEBRip", "web_rip": "WEBRip", "hdtv": "HDTV",
    "dvdrip": "DVDRip", "telesync": "TS", "hdtc": "TS", "telecine": "Telecine", "cam": "CAM",
    "workprint": "WORKPRINT", "unknown": "",
}
_EDITION_LABEL = {
    "director_cut": "Director's Cut", "extended": "Extended", "unrated": "Unrated",
    "uncut": "Uncut", "remastered": "Remastered", "restored": "Restored",
    "imax": "IMAX", "theatrical": "", "unknown": "",
}

def public_edge(func):
    """Every v2 response leaves this module through here, stripped.

    The builders already refuse to emit provenance; this is the net underneath
    them, so a field added to a view later is denied rather than published, and
    so one decorator covers all twelve entry points instead of twelve reviews.
    The only way to get provenance back is `include_provenance=True`, which an
    operator port sets in code and a request can never ask for.
    """
    @functools.wraps(func)
    def wrapped(*args, **kwargs):
        payload = func(*args, **kwargs)
        if kwargs.get("include_provenance"):
            return payload
        return redact.scrub(payload)
    return wrapped


# `content_type` accepts the v2 `work_type` values and, for compatibility with the
# v1 app, the four legacy v1 `posts.content_type` strings.
_CONTENT_TYPE_ALIASES = {
    "movie": ("movie",),
    "series": ("series",),
    "anime": ("anime",),
    "documentary": ("documentary",),
    "sport": ("sport_event",),
    "sport_event": ("sport_event",),
    "music_video": ("music_video",),
    "miniseries": ("miniseries", "series"),
    "tv_special": ("tv_special", "series"),
    "complete_season": ("series",),
    "ongoing_season": ("series",),
    "unknown": ("unknown",),
}

_QUALITY_ALIASES = {
    "4k": ("2160p",), "2160p": ("2160p",), "uhd": ("2160p",),
    "1080p": ("1080p",), "fullhd": ("1080p",), "fhd": ("1080p",),
    "720p": ("720p",), "hd": ("720p", "1080p"),
    "480p": ("480p",), "sd": ("480p",),
}

_OFFSET_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_PART_RE = re.compile(r"\b(?:part|disc|chapter)\s*(?:no\.?\s*)?(\d{1,2})\b", re.IGNORECASE)
_RANGE_RE = re.compile(r"(\d+)\s*(?:-|–|to)\s*(\d+)")
_NON_WORD_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_MULTI_SPACE_RE = re.compile(r"\s+")

# Search noise that is *not* removed: tokens are matched as substrings of a
# normalised haystack, so a dirty page title such as "Dune (2024) Hindi Dubbed 720p"
# already satisfies the query "dune" without any stop-word stripping. Stripping
# words would silently break searches for "Hindi" or "Dubbed", so we never drop one.


# ── small helpers ────────────────────────────────────────────────────────────

def _bad_input(message: str) -> dict:
    return {"ok": False, "error": {"code": "invalid_input", "message": message}}


def _not_found(message: str = "Not found") -> dict:
    """The single not-found shape. Adult rows and missing rows share it exactly."""
    return {"ok": False, "error": {"code": "not_found", "message": message}}


_NOT_FOUND_WORK = "Work not found"
_NOT_FOUND_RELEASE = "Release not found"


def _require_row_factory(conn) -> None:
    """Every reader below indexes rows by name; enforce it once, loudly."""
    if not isinstance(conn, sqlite3.Connection):
        raise TypeError("catalog_api needs an open sqlite3.Connection")
    if conn.row_factory is not sqlite3.Row:
        raise ValueError("catalog_api requires conn.row_factory = sqlite3.Row")


def _as_dict(row) -> dict:
    if row is None:
        return {}
    return {key: row[key] for key in row.keys()}


def _json_list(value) -> list:
    """Layer 0 writes either a JSON array or a comma list into the same columns."""
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value).strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, list):
            return [str(v).strip() for v in parsed if str(v).strip()]
        if isinstance(parsed, str):
            return [parsed.strip()] if parsed.strip() else []
    parts = re.split(r"[,;|/]", text)
    return [p.strip().strip('"').strip() for p in parts if p and p.strip()]


#: Display placeholders, genre denylist and the helpers that apply
#: them — the single source is redact.py (the v1 projection and the
#: write choke point read the same sets from there, so the rule cannot
#: drift between paths). These names stay as aliases so every existing
#: call site and test keeps working unchanged.
_PLACEHOLDER_VALUES = redact.PLACEHOLDER_VALUES
is_placeholder_value = redact.is_placeholder_value
clean_text_value = redact.clean_text_value
clean_text_list = redact.clean_text_list
_GENRE_DENYLIST = redact.GENRE_DENYLIST
_GENRE_NORMALISATIONS = redact.GENRE_NORMALISATIONS
curate_genres = redact.curate_genres


def _cleaned_work_fields(works) -> list[dict]:
    """genres/languages/country/industry for a page of works, cleaned
    in one batch per kind (Rust meta-clean when flagged, exact Python
    fallback otherwise — see redact._rust_meta)."""
    works = list(works)
    genres = redact.curate_genres_batch([w.get("genres") for w in works])
    languages = redact.clean_text_list_batch(
        [w.get("languages") for w in works])
    places = redact.clean_text_value_batch(
        [w.get("country") for w in works]
        + [w.get("industry") for w in works])
    return [{"genres": genres[i], "languages": languages[i],
             "country": places[i], "industry": places[len(works) + i]}
            for i in range(len(works))]




@functools.lru_cache(maxsize=200000)
def normalize_text(text) -> str:
    """casefold + diacritic folding + punctuation → space, for matching only.

    Parentheses/brackets keep their content so a year inside them stays searchable
    ("Dune (2024)" -> "dune 2024").

    2026-11-23, search speed: memoized. The function is pure (same input ->
    same output, no I/O), and the serve path calls it once per row per
    query — the v2 relevance ORDER BY evaluates it ~4x per matching work
    (85,519 rows for "a": ~5 s of normalization alone at 25 us/call),
    and suggest scans all 192,210 titles per keystroke (1.1-2.5 s cold).
    The titles are the same strings on every request, so the cache is hot
    after the first broad query; 200,000 entries cover every work title
    with headroom, LRU evicts the rest. Thread-safe (functools cache);
    a new title just misses once. `functools` is already imported.
    """
    if text in (None, ""):
        return ""
    folded = unicodedata.normalize("NFKD", str(text))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = folded.casefold()
    folded = folded.replace("&", " and ")
    folded = _NON_WORD_RE.sub(" ", folded)
    return " ".join(_MULTI_SPACE_RE.split(folded.strip()))


def _register_udfs(conn) -> None:
    """Deterministic helpers usable inside SQL. Re-registering is cheap and safe."""
    conn.create_function("radd_norm", 1, lambda v: normalize_text(v), deterministic=True)
    conn.create_function(
        "radd_hay", 4,
        lambda title, original, genres, aliases: " | ".join(
            part for part in (
                normalize_text(title), normalize_text(original),
                normalize_text(genres), normalize_text(aliases)) if part),
        deterministic=True,
    )
    conn.create_function(
        "radd_list_has", 2,
        lambda blob, needle: 1 if _list_has(blob, needle) else 0,
        deterministic=True,
    )


def _list_has(blob, needle) -> bool:
    """Case/diacritic-insensitive membership in a JSON-or-comma list column."""
    wanted = normalize_text(needle)
    if not wanted:
        return False
    for item in _json_list(blob):
        norm = normalize_text(item)
        if norm == wanted or wanted in norm.split():
            return True
    return False


def _clamp_limit(limit, default=DEFAULT_LIMIT, ceiling=MAX_LIMIT) -> int:
    try:
        value = int(limit if limit not in (None, "") else default)
    except (TypeError, ValueError):
        value = default
    return max(1, min(ceiling, value))


def _episode_range_bounds(text) -> tuple[int, int]:
    """(lo, hi) the episode range — or the one episode — the label names.

    One definition of "episode range" for the whole read layer: the
    projector's own parse (`release_descriptor.episode_range_bounds`),
    so the wire can never claim a range the projection did not mint.
    The previous first-two-numbers read took resolution, year and size
    numbers as episodes — "One Piece (2026) 1080P [3.9GB] WEB-DL"
    read (1080, 2026) and minted a phantom episode 1080 in the play
    ladder (`_print_scope`) and in episode matching.
    """
    return release_descriptor.episode_range_bounds(text or "")


def _adult_clause(alias: str) -> str:
    """§13's one predicate, from `redact.adult_work_clause` — the same string
    `api_v2.adult_scope()` uses, so the read layer and the wire cannot drift apart
    into two rules with two blind spots.

    G1.1: work-level only — the denylist leg excludes public works containing a
    flagged folded post. Post paths keep `redact.adult_clause` alone (post ids
    != work ids); see `redact.adult_work_clause`.
    """
    return redact.adult_work_clause(alias)


def _serve_gate_clause(conn, alias: str = "w", *, include_adult: bool = False) -> str:
    """Proven-only serve gate (2026-12-11): `w.proven = 1` while the
    operator flag is on, inert (`1 = 1`) while it is off — the default.
    ANDed beside `_adult_clause`, never a replacement for it."""
    return serve_gate.work_clause(conn, alias, include_adult=include_adult)


def is_denylisted(conn, work_id: int) -> bool:
    """G1.1: is this work on the `adult_denylist`?

    The detail functions (`work_detail`, `episode_detail`, `release_detail`,
    `episode_manifest`, `resolve_entitlement`, `resolve_episode_target`) gate
    on `is_18_plus` in Python, not through `_adult_clause` — they fetch one
    row by id and answer not_found — so the denylist leg reaches them here,
    beside the flag check, instead of in SQL. A missing table raises: the
    same fail-loud contract as the SQL predicate (the gate creates the table
    before the API restarts, and `catalog_v2` DDL creates it on every
    projection, so a missing table means a broken deploy, not a work to
    serve).
    """
    row = conn.execute(
        "SELECT 1 FROM adult_denylist WHERE work_id = ?", (int(work_id),)
    ).fetchone()
    return row is not None


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
        (name,)).fetchone() is not None


def _meta_value(conn, key: str):
    row = conn.execute(
        "SELECT value FROM cat_projection_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _add_bridge_terms(rows, work_id, item) -> None:
    """One bridge row per language item AND one per word inside it.

    `_list_has` matches a needle when it equals the whole normalized item or
    one whole word inside it, so the bridge stores both granularities: the
    item (serves multi-word needles like "Hindi Dubbed") and each word
    (serves single-word needles like "Hindi" against "Hindi Dubbed"). Then
    `bl.language = :lang` is exactly `_list_has` — and strictly narrower
    than the old `instr()` substring, which also matched "Hindistani".
    """
    norm = normalize_text(item)
    if not norm:
        return
    rows.add((work_id, norm))
    for word in norm.split():
        rows.add((work_id, word))


def rebuild_language_bridge(conn) -> int:
    """Rebuild `cat_work_languages` from `cat_works.languages` + every
    release's `audio_languages`, split with `_json_list` (JSON array or
    comma/semicolon/pipe/slash list — the same splitter the facet-equivalence
    test trusts). Runs inside the caller's transaction (the projection calls
    it from `_finalize`); WAL readers see the pre-transaction state, so a
    concurrent browse never sees a half-built bridge. Returns the row count.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cat_work_languages ("
        " work_id INTEGER NOT NULL, language TEXT NOT NULL,"
        " PRIMARY KEY (work_id, language))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_work_languages_lang"
        " ON cat_work_languages (language, work_id)")
    conn.execute("DELETE FROM cat_work_languages")
    rows = set()
    for work_id, languages in conn.execute("SELECT id, languages FROM cat_works"):
        for item in _json_list(languages):
            _add_bridge_terms(rows, work_id, item)
    for work_id, audio in conn.execute(
            "SELECT work_id, audio_languages FROM cat_releases"):
        for item in _json_list(audio):
            _add_bridge_terms(rows, work_id, item)
    conn.executemany(
        "INSERT OR IGNORE INTO cat_work_languages (work_id, language)"
        " VALUES (?, ?)",
        sorted(rows))
    return len(rows)


def _bridge_usable(conn) -> bool:
    """True only when the bridge table exists and its stamp matches the
    projection's `projected_at` — the same stamp discipline as the needle
    snapshot (`redact._snapshot_needle_values`). A merge that ran without
    rebuilding the bridge leaves a stale stamp, and the old shape is the
    honest answer then. Any error means unusable, never a crash.
    """
    try:
        if not _has_table(conn, "cat_work_languages"):
            return False
        stamp = _meta_value(conn, "language_bridge_at")
        return stamp is not None and stamp == _meta_value(conn, "projected_at")
    except Exception:
        return False


# ── cursors ──────────────────────────────────────────────────────────────────

def _fingerprint(where_sql: str, params: dict) -> str:
    payload = where_sql + "|" + json.dumps(
        {k: params[k] for k in sorted(params)}, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def encode_cursor(*, sort_value, work_id: int, sort: str, order: str, fingerprint: str,
                  expr_version: int = 0) -> str:
    # "e" is the sort-expression version: 0 is every `_sort_expr` order,
    # 1 is the relevance expression a text search orders by. A cursor
    # minted under one expression cannot page under the other — its
    # sort value belongs to a different scale — so `_run_listing`
    # rejects a version mismatch exactly as it rejects a fingerprint
    # mismatch. Cursors minted before this field existed carry no "e"
    # and read as 0, which is the version their order still is.
    raw = json.dumps({"v": sort_value, "i": int(work_id), "s": sort, "o": order,
                      "f": fingerprint, "e": int(expr_version)}, sort_keys=True)
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> dict | None:
    """Opaque cursor -> dict, or None when the caller handed us garbage."""
    if not cursor:
        return None
    text = str(cursor).strip()
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or "v" not in data or "i" not in data:
        return None
    if not isinstance(data["v"], (int, float, str)) or isinstance(data["v"], bool):
        return None
    return data


# ── sort keys ────────────────────────────────────────────────────────────────

def _sort_expr(sort: str) -> str:
    """One SQL expression per sort key. Every expression is COALESCEd non-NULL so
    keyset comparison can never be defeated by a NULL, and never references a column
    the projector does not write."""
    return {
        # trending = reach (sites) + depth (prints/episodes) + what actually plays.
        "trending": ("(COALESCE(w.available_stream, 0) * 40"
                     " + COALESCE(w.available_download, 0) * 10"
                     " + COALESCE(w.site_count, 0) * 15"
                     " + MIN(COALESCE(w.release_count, 0), 40) * 2"
                     " + COALESCE(w.best_quality_score, 0) / 10"
                     " + ROUND(COALESCE(w.imdb_rating, 0) * 4, 2)"
                     " + MIN(COALESCE(w.episode_count, 0), 100))"),
        # newest = year first, then the scrape timestamp, so a 2026 title cannot be
        # beaten by a fresh scrape of a 1998 film. The year is clamped the same
        # way the v1 list clamps it: a scraped year outside 1900..next-year is
        # junk ("Cyberpunk 2077" reads as 2077) and counts as unknown, last.
        "newest": ("(CAST(CASE WHEN COALESCE(w.year, 0) BETWEEN 1900"
                   " AND CAST(strftime('%Y', 'now') AS INTEGER) + 1"
                   " THEN COALESCE(w.year, 0) ELSE 0 END AS INTEGER) * 10000000000"
                   " + CAST(COALESCE(w.first_seen_at, 0) AS INTEGER))"),
        "quality": "COALESCE(w.best_quality_score, 0)",
        "rating": "ROUND(COALESCE(w.imdb_rating, 0), 2)",
        "title": "radd_norm(COALESCE(w.title, ''))",
        "updated": "COALESCE(w.updated_at, 0)",
    }[sort]


def _relevance_expr(query_norm: str, tokens: list[str], params: dict) -> str:
    """SQL mirror of `_relevance()`: the sort expression a text search orders by.

    One Piece 21 Nov 2026: the page used to be cut by trending and only
    then re-sorted by relevance in Python, so a same-title work with the
    #2 relevance score but a mid trending score (work 7344: relevance
    126, trending 236) missed a 5-row page that a lower-relevance work
    (relevance 81, trending 237.4) took by 1.4 points — the same query
    returned different top rows at limit 5 and limit 50. Ordering by
    this expression in SQL makes the top-N a prefix of the top-M for
    any N < M, and the Python re-sort below it becomes a re-assertion
    of the same order instead of a second, contradictory one.

    The arms match `_relevance()` term for term: exact title (or title
    + year) 100, prefix 60, containment 40, else 10; +20 when every
    token is in the title; quality capped at 1000 and integer-divided
    by 100; rating doubled and rounded. Two deliberate notes: the
    rating term uses SQLite `ROUND`, which rounds halves away from
    zero while Python's `round` rounds them to even — the two can only
    differ on an exact .5 of rating*2, which a one-decimal IMDb rating
    can never produce; and `radd_norm` is the `normalize_text` UDF,
    so the SQL title is the same string `_relevance()` scores.
    The expression is total and never NULL (every arm COALESCEs), so
    the keyset comparison and the fixed `id ASC` tiebreak still hold.
    """
    params["rqn"] = query_norm
    token_terms = []
    for index, token in enumerate(tokens):
        key = f"rqt{index}"
        params[key] = token
        token_terms.append(f"instr(radd_norm(w.title), :{key}) > 0")
    all_tokens = " AND ".join(token_terms) if token_terms else "1"
    return (
        "(CASE"
        " WHEN radd_norm(w.title) = :rqn"
        " OR TRIM(radd_norm(w.title) || ' '"
        " || COALESCE(CAST(w.year AS TEXT), 'None')) = :rqn THEN 100"
        " WHEN instr(radd_norm(w.title), :rqn) = 1 THEN 60"
        " WHEN instr(radd_norm(w.title), :rqn) > 0 THEN 40"
        " ELSE 10 END"
        f" + CASE WHEN {all_tokens} THEN 20 ELSE 0 END"
        " + CAST(MIN(COALESCE(w.best_quality_score, 0), 1000) AS INTEGER) / 100"
        " + ROUND(COALESCE(w.imdb_rating, 0) * 2))"
    )


# ── facet filters (shared by browse + search) ────────────────────────────────

def _dedupe_search_items(items) -> list:
    """One item per work within a search page, in the page's own order.

    2026-11-15, v2 work dedup: the same film filed by eight sites is one
    search row, not eight (measured: movies-only carry 17.5% extra works by
    exact normalized title). The grouping is `title_clean.group_work_rows`
    — the SAME grouping v1's `_dedupe_search_page` uses, so v1 and v2 agree
    on what "the same film" means: token cores match (one a subset of the
    other) in the same family, years within 1 of each other, so a remake
    twenty years later keeps its own group. The representative is the row
    with the most prints, then the newest id. `total_estimate` is untouched,
    so a deduped page may simply be shorter than `limit` — the count counts
    works, the page shows films. Cross-page repeats are out of scope: the
    trending order is a join, so a whole-catalog grouping would cost the
    scan the search fix just removed. A shape surprise returns the page
    unchanged — dedup must never drop a row it cannot read.
    """
    if len(items) < 2:
        return list(items)
    candidates = []
    try:
        for item in items:
            candidates.append({
                "id": int(item["id"]),
                "title": item.get("title") or "",
                "year": item.get("year"),
                "content_type": item.get("work_type") or "",
                "release_count": int(item.get("prints") or 0),
                "source_count": 0,
            })
    except (KeyError, TypeError, ValueError):
        return list(items)
    if len(candidates) != len(items):
        return list(items)
    position = {int(c["id"]): i for i, c in enumerate(candidates)}
    groups = title_clean.group_work_rows(candidates)
    groups.sort(key=lambda g: min(position[int(c["id"])] for c in g))
    keep = {int(title_clean.representative(g)["id"]) for g in groups}
    return [item for item in items if int(item["id"]) in keep]


def _facet_clauses(content_type, genres, languages, qualities, available,
                   year_from, year_to, min_quality, animated=None,
                   country=(), industry=(),
                   use_language_bridge: bool = False) -> tuple[list[str], dict]:
    clauses: list[str] = []
    params: dict = {}
    types: list[str] = []
    if content_type not in (None, "", "all"):
        values = ([content_type] if isinstance(content_type, str)
                  else [str(v) for v in content_type])
        for value in values:
            key = normalize_text(value)
            types.extend(_CONTENT_TYPE_ALIASES.get(key, (key,)))
    if types:
        placeholders = []
        for index, value in enumerate(sorted(set(types))):
            name = f"wt{index}"
            placeholders.append(f":{name}")
            params[name] = value
        clauses.append(f"w.work_type IN ({', '.join(placeholders)})")
    for index, genre in enumerate(_iter_terms(genres)):
        needle = normalize_text(genre)
        if needle in ("kpop", "k pop"):
            # K-pop is filed by title, not by genre — the same gap as the
            # v1 GENRE_FILTER_SQL entry: the works ledger never writes a
            # k-pop token into genres for the flagship works (KPop Demon
            # Hunters' genres are NULL/empty, KPOPPED's are empty), so
            # the title token is the signal the data actually carries.
            # The genres arms cover the works whose genres DO say "K-Pop"
            # (BTS tour films, Love Class S3) and whose titles don't.
            # Measured live 2026-11-16 on 197,530 works: title '%kpop%'
            # / '%k-pop%' 14 works + genres '%k-pop%' 3 works (disjoint)
            # = 17 works; genres '%kpop%' 0. "k pop" is the normalised
            # form of a client-sent "k-pop" (normalize_text folds the
            # hyphen to a space), so both spellings take this arm.
            clauses.append(
                f"((w.genres IS NOT NULL AND (instr(lower(w.genres), :genre{index}a) > 0"
                f" OR instr(lower(w.genres), :genre{index}b) > 0))"
                f" OR instr(lower(w.title), :genre{index}c) > 0"
                f" OR instr(lower(w.title), :genre{index}d) > 0)")
            params[f"genre{index}a"] = "kpop"
            params[f"genre{index}b"] = "k-pop"
            params[f"genre{index}c"] = "kpop"
            params[f"genre{index}d"] = "k-pop"
            continue
        # 2026-11-15, search speed: instr() is C-level (measured on the live
        # catalog: 0.26s vs 4.62s for the radd_list_has Python UDF, which
        # JSON-parses and normalises every row's list). It matches substrings
        # where the UDF matched whole words — the measured over-match is 8
        # rows in 23,852 for "romance" (0.03%), longer words containing the
        # genre name. The needle is normalised the same way the UDF did.
        clauses.append(f"(w.genres IS NOT NULL AND instr(lower(w.genres), :genre{index}) > 0)")
        params[f"genre{index}"] = normalize_text(genre)
    for index, language in enumerate(_iter_terms(languages)):
        # Work-level declared language OR any print that actually carries that audio
        # track — a Hindi-dubbed print of an English work must be findable in Hindi.
        # 2026-11-15, language bridge: when the projection built cat_work_languages
        # the clause is one indexed EXISTS over it (the bridge stores each language
        # item AND its words, so `bl.language = :lang` is exactly _list_has — the
        # old instr() also matched substrings, e.g. "Hindistani" for "hindi").
        # Without the bridge the old instr() + correlated-EXISTS shape runs unchanged.
        if use_language_bridge:
            clauses.append(
                f"EXISTS (SELECT 1 FROM cat_work_languages bl"
                f" WHERE bl.work_id = w.id AND bl.language = :lang{index})"
            )
        else:
            clauses.append(
                f"(instr(lower(COALESCE(w.languages, '')), :lang{index}) > 0"
                " OR EXISTS (SELECT 1 FROM cat_releases lr"
                f"  WHERE lr.work_id = w.id AND instr(lower(lr.audio_languages), :lang{index}) > 0))"
            )
        params[f"lang{index}"] = normalize_text(language)
    resolutions: list[str] = []
    if qualities not in (None, "", "all"):
        values = ([qualities] if isinstance(qualities, str)
                  else [str(v) for v in qualities])
        for value in values:
            key = normalize_text(value).replace(" ", "")
            resolutions.extend(_QUALITY_ALIASES.get(key, (key,)))
    if resolutions:
        placeholders = []
        for index, value in enumerate(sorted(set(resolutions))):
            name = f"res{index}"
            placeholders.append(f":{name}")
            params[name] = value
        clauses.append(
            "EXISTS (SELECT 1 FROM cat_releases qr"
            f" WHERE qr.work_id = w.id AND qr.resolution IN ({', '.join(placeholders)}))")
    if available in (True, "stream", "download"):
        # Same live-link definition as `_AVAIL_COLS`, so the facet and the availability
        # block of the items it returns can never disagree. The play facets use the
        # unified playable rule (`_AVAIL_PLAY_EXISTS_TEMPLATE`); the download facet
        # keeps the plain template, matching `live_download_links`.
        if available is True:
            clauses.append(_AVAIL_PLAY_EXISTS_TEMPLATE.format(
                alias="av", playability="av.playability IN ('stream', 'both', 'resolve_required')"))
        elif available == "stream":
            clauses.append(_AVAIL_PLAY_EXISTS_TEMPLATE.format(
                alias="av", playability="av.playability IN ('stream', 'both')"))
        else:
            clauses.append(_AVAIL_EXISTS_TEMPLATE.format(
                alias="av", playability="av.playability IN ('download', 'both')"))
    if year_from not in (None, ""):
        clauses.append("COALESCE(w.year, 0) >= :yfrom")
        params["yfrom"] = int(year_from)
    if year_to not in (None, ""):
        clauses.append("COALESCE(w.year, 0) <= :yto")
        params["yto"] = int(year_to)
    if min_quality not in (None, ""):
        clauses.append("COALESCE(w.best_quality_score, 0) >= :minq")
        params["minq"] = int(min_quality)
    if animated is not None:
        # API_V2.md §12 lists `animated` as a browse facet; `cat_works.is_animated`
        # is the projector's own flag, so it filters in SQL like every other facet.
        clauses.append("COALESCE(w.is_animated, 0) = :animated")
        params["animated"] = 1 if animated else 0
    for index, values in enumerate((country, industry)):
        terms = _iter_terms(values)
        if not terms:
            continue
        column = "country" if index == 0 else "industry"
        placeholders = []
        for term_index, term in enumerate(terms):
            name = f"{column}{index}_{term_index}"
            placeholders.append(f":{name}")
            params[name] = normalize_text(term)
        clauses.append(f"LOWER(COALESCE(w.{column}, '')) IN ({', '.join(placeholders)})")
    return clauses, params


def _iter_terms(values) -> list[str]:
    if values in (None, "", []):
        return []
    items = [values] if isinstance(values, str) else list(values)
    out = []
    for item in items:
        text = str(item).strip()
        if text:
            out.append(text)
    return out


# ── item / link shaping ──────────────────────────────────────────────────────

#: How the v2 read model rewrites artwork for whoever we are serving. Deny by
#: default: unconfigured means root-relative handles, so an upstream art host can
#: never escape even if a future mount forgets to configure the boundary.
_PUBLIC_CONTEXT = {"base_url": "", "secret": ""}


def configure_public(base_url: str = "", secret: str = "") -> None:
    """Set the v2 public boundary (called by the HTTP layer, like `redact.set_needles`)."""
    _PUBLIC_CONTEXT["base_url"] = base_url or ""
    _PUBLIC_CONTEXT["secret"] = secret or ""


def _text(value):
    """Display text with known source brands removed, `None` staying `None`.

    A missing title is not an empty title: the app renders one as absent and the
    other as a blank row."""
    return None if value is None else redact.scrub_text(value)


def _missing_art_src(target, key, base) -> str:
    """The art handle for a work with no stored poster.

    Minted exactly as :func:`redact.public_art_value` mints one, so the
    value is indistinguishable in shape from a real poster's handle; the
    art route answers 404 for it because there is no stored URL to redirect
    to. `target` may be None (a hand-built work dict) — id 0 resolves to no
    row, which is the same honest 404."""
    scope = "&t=works"
    if not base:
        return (f"/api/v1/art?id={redact.mint_token(target or 0, key)}"
                f"&k=poster&n=0{scope}")
    return redact.art_ref(target or 0, key, base, kind="poster", index=0,
                          table="works")


def _images(work: dict, *, base_url: str | None = None, secret: str | None = None,
            work_id=None) -> dict:
    poster = work.get("poster_url")
    backdrops = _json_list(work.get("backdrop_urls"))
    base = _PUBLIC_CONTEXT["base_url"] if base_url is None else base_url
    key = _PUBLIC_CONTEXT["secret"] if secret is None else secret
    target = work_id if work_id is not None else work.get("id")

    def art(url, kind, index):
        # A poster on a public CDN names nothing about us and passes straight
        # through; a poster still sitting on the site we scraped it from becomes
        # one of our own handles, so no host name ever reaches a client.
        if not url:
            return None
        value = redact.public_art_value(url, target, key, base, kind, index,
                                        table="works")
        return {"src": value, "kind": kind, "index": index,
                "width": None, "height": None, "locale": None}

    poster_art = art(poster, "poster", 0)
    if poster_art is None:
        # T5 poster guard: a work whose poster was cleared (shared/logo, no
        # alternate on its own pages) still carries a poster dict. The grid
        # shape is a contract — every item has poster.src — and the address
        # of the work's own art slot is the honest placeholder: the art route
        # answers 404 for it until real art exists, and the app draws its own
        # placeholder. Never a fabricated URL, never a null poster. (A missing
        # backdrop stays absent from the list below — only the poster slot is
        # guaranteed.)
        poster_art = {"src": _missing_art_src(target, key, base),
                      "kind": "poster", "index": 0,
                      "width": None, "height": None, "locale": None}

    return {
        "poster": poster_art,
        # The projector stores no poster dimensions or locales: reported as null,
        # never guessed (API_V2.md §9 wants structured images with width).
        # The key is `src`, not `url`: `url` is on the public deny-list (every
        # upstream page column is named `url` somewhere), and artwork is one of
        # our own handles, so it gets a key the deny-list never claims.
        "backdrops": [value for value in
                      (art(url, "backdrop", index) for index, url in enumerate(backdrops))
                      if value],
    }


# State-aware availability. `cat_works.available_stream` / `available_download` are the
# projector's kind-only rollups (they count a dead link as "available"), which is a lie
# a player will discover on the first tap, so the read model recomputes availability
# from the links that are actually alive. A dead link is still *listed* everywhere —
# only the availability claim changes (zero data loss, no false promise).
#
# Playable-unify (Doraemon 2026, 2026-12-01): the play/stream counts are `_link_playable`
# in SQL — group streamable-or-resolve (playability stream/both/resolve_required),
# state alive, a kind the player can start, a ledger id behind the handle. The old
# spelling counted every non-`none` playability with state merely <> 'dead', so an
# embed with playability `resolve_required` lit the "Available to watch" chip for a
# title whose every tier is download_only; measured live, 30,796 works claimed
# availability on zero playable links. The download count keeps its own rule
# (a download is a file to save, and an embed the resolver unwraps still downloads).
_AVAIL_COLS = """
        (SELECT COUNT(*) FROM cat_links la WHERE la.work_id = w.id
          AND COALESCE(la.state, 'active') NOT IN ('dead', 'broken', 'gone', 'expired', 'unreachable')
          AND la.kind NOT IN ('iframe', 'embed', 'external', 'download')
          AND la.ledger_link_id IS NOT NULL
          AND la.playability IN ('stream', 'both')) AS live_stream_links,
        (SELECT COUNT(*) FROM cat_links ld WHERE ld.work_id = w.id
          AND COALESCE(ld.state, 'active') <> 'dead'
          AND ld.playability IN ('download', 'both')) AS live_download_links,
        (SELECT COUNT(*) FROM cat_links lp WHERE lp.work_id = w.id
          AND COALESCE(lp.state, 'active') NOT IN ('dead', 'broken', 'gone', 'expired', 'unreachable')
          AND lp.kind NOT IN ('iframe', 'embed', 'external', 'download')
          AND lp.ledger_link_id IS NOT NULL
          AND lp.playability IN ('stream', 'both', 'resolve_required')) AS live_play_links
"""


_AVAIL_EXISTS_TEMPLATE = (
    "EXISTS (SELECT 1 FROM cat_links {alias} WHERE {alias}.work_id = w.id"
    " AND COALESCE({alias}.state, 'active') <> 'dead' AND {playability})")


# The play/stream browse facets share the unified playable rule with `_AVAIL_COLS`
# (same state/kind/ledger conditions), so the facet and the availability block of
# the items it returns can never disagree. The download facet keeps the plain
# template above — a download is a file to save, not a play.
_AVAIL_PLAY_EXISTS_TEMPLATE = (
    "EXISTS (SELECT 1 FROM cat_links {alias} WHERE {alias}.work_id = w.id"
    " AND COALESCE({alias}.state, 'active') NOT IN ('dead', 'broken', 'gone', 'expired', 'unreachable')"
    " AND {alias}.kind NOT IN ('iframe', 'embed', 'external', 'download')"
    " AND {alias}.ledger_link_id IS NOT NULL AND {playability})")


def _available_view(work: dict) -> dict:
    """The availability block of a grid item, computed from live links when known."""
    if work.get("live_play_links") is not None:
        stream = bool(work.get("live_stream_links"))
        download = bool(work.get("live_download_links"))
        any_playable = bool(work.get("live_play_links"))
    else:                                  # a bare cat_works row: kind-only rollups
        stream = bool(work.get("available_stream"))
        download = bool(work.get("available_download"))
        any_playable = stream or download
    return {
        "stream": stream,
        "download": download,
        "any": any_playable,
        # `state` per API_V2.md §6 row 13: a work whose links are all dead is still
        # listed (we do not hide data) but must not claim availability.
        "state": "available" if any_playable else "unavailable",
    }


def _work_ref_for(work: dict) -> str | None:
    """The account handle for a work, minted like the v1 list rows.

    `viewer._work_ref` puts this same token on every v1 row: it is the only name
    the sync account accepts (favorites, progress), and it is the v1 bridge —
    `GET /api/v1/posts?work_ref=…` turns a v2 work back into its v1 post, which is
    how a v2 detail still reaches cast (the projection carries none). Minted only
    when a secret is configured: `mint_text` with an empty secret would mint a
    token anyone could forge, so an unconfigured mount emits null instead.
    """
    key = work.get("work_key")
    secret = _PUBLIC_CONTEXT.get("secret") or ""
    if not key or not secret:
        return None
    return redact.mint_text(str(key), secret)


def _season_derivation(numbers) -> tuple[int, list[int], list[int]]:
    """Season counts derived from the season NUMBERS a work holds.

    Returns (season_count, season_numbers, seasons_missing).

    Seasons are numbered from 1, so the count a header may print is the
    SPAN of regular seasons, not the number of `cat_seasons` rows: a
    work that holds only season 2 is a two-season show whose first
    season is unlisted, not a one-season show — the split-work case
    (The Elusive Samurai: 2024 S1 and 2026 S2 as separate works) served
    "1 season" above a "Season 2" section. `season_numbers` is the
    sorted regular seasons present; `seasons_missing` is every number
    in 1..span that has no row, so a client can render the gap instead
    of guessing. Season 0 is specials: real rows, but never a season —
    it neither raises the count nor appears in either list. A work
    with no regular season at all (a film files its whole-work prints
    under a season-0 row) keeps its row count, so the pinned film
    shape does not change.
    """
    nums = sorted({int(n) for n in numbers if n is not None})
    regular = [n for n in nums if n >= 1]
    if not regular:
        return len(nums), [], []
    span = regular[-1]
    present = set(regular)
    missing = [n for n in range(1, span + 1) if n not in present]
    return span, regular, missing


def _browse_item(row, cleaned=None) -> dict:
    work = _as_dict(row)
    if cleaned is None:
        cleaned = _cleaned_work_fields([work])[0]
    # Derived, never stored: `season_span` is the highest regular
    # season number, `season_numbers_csv` the regular seasons present,
    # `episode_total` the enumerated `cat_episodes` rows. The stored
    # `cat_works.episode_count` / row-count `season_count` are only the
    # fallback for a row built without those columns (no live path).
    span = work.get("season_span")
    csv = work.get("season_numbers_csv")
    if span is not None or csv is not None:
        numbers = []
        if csv:
            numbers = [int(n) for n in str(csv).split(",") if n.strip()]
        seasons, present, missing = _season_derivation(numbers)
        if span is not None and int(span) > 0 and not present:
            # No regular rows but a span: unreachable in practice, keep
            # the span rather than dropping to the row count.
            seasons, present, missing = int(span), [], list(range(1, int(span) + 1))
        episodes = work.get("episode_total")
    else:
        seasons = work.get("season_count")
        present, missing = [], []
        episodes = work.get("episode_count")
    return {
        "id": work["id"],
        "title": work["title"],
        "work_ref": _work_ref_for(work),
        "year": work.get("year"),
        "work_type": work.get("work_type"),
        "animated": bool(work.get("is_animated")),
        # Only ever true for an admin listing: a default response excludes these rows.
        "adult": bool(work.get("is_18_plus")),
        "poster": _images(work)["poster"],
        "rating": work.get("imdb_rating"),
        # Dev-cleanup (2026-11-18): placeholder language / country /
        # industry are served as null (never the word "Unknown"), and
        # genres are curated — non-genre tokens never reach a chip.
        # Note the public edge's scrub coerces a None country/industry
        # to "" on the wire (they sit in redact.LIST_KEYS): "" is the
        # established encoding for "missing" on these fields, which the
        # app already drops — the word "Unknown" is what must never ship.
        "genres": cleaned["genres"],
        "languages": cleaned["languages"],
        "country": cleaned["country"],
        "industry": cleaned["industry"],
        "site_count": work.get("site_count"),
        "seasons": seasons if seasons is not None else None,
        "season_numbers": present,
        "seasons_missing": missing,
        "episodes": episodes if episodes is not None else work.get("episode_count"),
        "prints": work.get("release_count"),
        "quality_max": work.get("max_resolution") or "unknown",
        "best_quality_score": work.get("best_quality_score"),
        "available": _available_view(work),
        "flags": _work_flags(work),
        "identity_suspect": bool(work.get("identity_suspect")),
        "entitlement": {"model": work.get("entitlement_model") or "free"},
        "first_seen_at": work.get("first_seen_at"),
        "updated_at": work.get("updated_at"),
    }


def _work_flags(work: dict) -> list[str]:
    flags = []
    if work.get("identity_suspect"):
        flags.append("identity_suspect")
    if work.get("open_reviews"):
        flags.append("needs_review")
    if not _available_view(work)["any"]:
        flags.append("no_playable_source")
    return flags


_EVIDENCE_SQL = """
SELECT e.link_id, e.probed_at, e.ok, e.protocol, e.http_status, e.content_type,
       e.size_bytes, e.latency_ms, e.speed_mbps, e.accepts_ranges, e.error
FROM cat_link_evidence e
JOIN (SELECT link_id, MAX(probed_at) AS probed_at FROM cat_link_evidence
      WHERE link_id IN ({marks}) GROUP BY link_id) latest
  ON latest.link_id = e.link_id AND latest.probed_at = e.probed_at
"""


def _latest_evidence(conn, link_ids: list[int]) -> dict[int, dict]:
    if not link_ids or not _has_table(conn, "cat_link_evidence"):
        return {}
    marks = ", ".join(str(int(i)) for i in link_ids)
    try:
        rows = conn.execute(_EVIDENCE_SQL.format(marks=marks)).fetchall()
    except sqlite3.Error:
        return {}
    out: dict[int, dict] = {}
    for row in rows:                      # newest probe wins on ties
        data = _as_dict(row)
        link_id = data.pop("link_id")
        out[link_id] = data
    return out


_SECRET_BY_PATH: dict[str, str] = {}


def signing_secret(conn) -> str:
    """The handle-signing secret for this database, read once per path.

    Layer 1 and the ledger live in the same file, so the public edge and the v2
    read model sign with one key and a handle minted here validates there too."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        path = (row[2] or "") if row else ""
    except sqlite3.Error:
        path = ""
    secret = _SECRET_BY_PATH.get(path)
    if secret is None:
        secret = redact.stream_secret(path or None)
        _SECRET_BY_PATH[path] = secret
    return secret


def _link_group(row) -> int:
    """Candidate group from `playability` (what a client can do with the link).

    A link that only unwraps to a zip/rar archive can never be opened by the player,
    so it is treated as a download even when a scraper labelled it streamable.
    """
    playability = str(row["playability"] or "unknown")
    if str(row["kind"] or "") == "dead_end":
        return _GROUP_NONE
    if _is_static_file(row["final_url"] or row["url"]):
        return _GROUP_DOWNLOAD
    return _PLAYABILITY_GROUP.get(playability, _GROUP_NONE)


_STATIC_EXTS = (".zip", ".rar", ".7z", ".tar", ".gz")


def _is_static_file(url) -> bool:
    path = str(url or "").lower().split("?", 1)[0].split("#", 1)[0]
    return path.endswith(_STATIC_EXTS)


# Kinds our one player can never start, whatever the scraper labelled the
# link's playability: an embed/iframe hands the user to another app's page
# (the surface the owner asked to remove), `external` is the same shape
# under another name, and a `download` kind is a file to save, not a
# stream. `tiers.playable()` already refuses all four — this is the v1
# half of that same rule, so the two halves can no longer disagree.
_UNPLAYABLE_KINDS = ("iframe", "embed", "external", "download")


def _link_playable(row) -> bool:
    """The one playable verdict v1 and v2 serve (Doraemon 2026, 2026-12-01).

    Before this, v1 and v2 asked two different questions: v1 asked the
    group (playability stream/both/resolve_required, state alive, ledger
    id present) while `tiers.playable()` also asked the kind — and an
    embed with playability `resolve_required` answered yes to v1 and no
    to v2. Live: Doraemon 2026's only candidate is a hubdrive embed
    (cat_links 517306, kind embed, playability resolve_required, state
    active, service vidrift) whose handle 302s to a .zip, so /api/v2/play
    returned top-level `playable: true` with every tier `download_only`
    and the app showed a Play button for a title with nothing playable.
    The verdict is now one rule, applied here and read everywhere: group
    streamable-or-resolve AND state alive (dead/broken/gone/expired/
    unreachable/quarantined all refuse) AND a ledger id (a pressable
    handle) AND a kind the player can start. `_AVAIL_COLS` and
    `_AVAIL_PLAY_EXISTS_TEMPLATE` below are this rule in SQL; a link the
    two spellings disagree on is a bug, not a judgement call.

    `unchecked`/`unknown` still count as playable — deliberately
    fail-open: they mean "never probed", not "probed and failed". The
    sweep exists to measure unprobed links, and fail-closed would hide
    playable titles until the sweep reaches them (5,000 rows/batch over
    a 4.7M-row catalog). A press that fails leaves its evidence in the
    negative cache, and the Session 113 walk then stops counting the
    copy — that measured verdict, not this classifier, is what turns a
    dead link's answer to False. (Merge-fix, 2026-12-01.)
    """
    row = row if isinstance(row, dict) else _as_dict(row)
    if _link_group(row) > _GROUP_RESOLVE:
        return False
    state = str(row.get("state") or row.get("status") or "").lower()
    if state in tiers.UNPLAYABLE_STATES or state in tiers.QUARANTINED_STATES:
        return False
    if row.get("ledger_link_id") is None:
        return False
    kind = str(row.get("kind") or row.get("playback_type") or "").lower()
    return kind not in _UNPLAYABLE_KINDS


def _link_view(row, evidence: dict | None, secret: str = "") -> dict:
    """One `cat_links` row as the public may see it.

    The descriptor and the measurement stay; *who* hosts it goes: no site, no
    service, no source name, no upstream URL, no third-party resource id. What a
    client gets instead is our own opaque `stream_id`, and the one neutral word
    a user may ever be told about a server — how fast it behaves, not who runs it.
    """
    link = _as_dict(row)
    measured = evidence or {}
    # Session 111: the handle a client presses is a v1-stream handle, and
    # `/api/v1/stream` parses its token as a `download_sources` id — so it
    # must be minted from `ledger_link_id`, never from this row's own
    # (projected) id. Minting the cat id 404s whenever the projection
    # renumbered the link, which is the norm after a rebuild (live
    # 2026-11-08: work_id 54221's bundle minted cat 1915585, no ledger
    # row 1915585 exists, all five handles 404'd while the copies behind
    # ledger rows 903161+ pressed 302). A row with no ledger id has no
    # pressable stream handle: `None`, and the link is not playable from
    # this bundle — the v2 `/resolve` route can still reach it by URL, but
    # this view's handle cannot, so it must not win a play tier either.
    ledger_id = link.get("ledger_link_id")
    if ledger_id is not None:
        stream_id = (redact.mint_token(int(ledger_id), secret) if secret
                     else str(int(ledger_id)))
    else:
        stream_id = None
    speed = measured.get("speed_mbps")
    if speed is None:
        speed = link.get("speed_mbps")
    latency = measured.get("latency_ms")
    if latency is None:
        latency = link.get("latency_ms")
    status = measured.get("http_status")
    if status is None:
        status = link.get("http_status")
    ranges = link.get("accepts_ranges")
    if measured.get("accepts_ranges") is not None:
        ranges = measured["accepts_ranges"]
    state = link.get("state") or "unknown"
    resumable = bool(link.get("resumable")) or bool(ranges)
    measured_flag = bool(measured) or link.get("latency_ms") is not None
    view = {
        "link_id": link["id"],
        "release_id": link["release_id"],
        "work_id": link["work_id"],
        "stream_id": stream_id,
        "label": "Fast direct" if resumable else "Standard",
        "kind": link.get("kind"),
        "playability": link.get("playability"),
        # Honest behaviour, not provenance: can our one player start this copy
        # itself. `tiers.py` reads it to pick the winner of a quality band, and
        # the app reads it to decide between the player and the download card.
        # Audit critical 10: an expired signed link 403s like a dead one, so one
        # dict may no longer say `playable` here and `dead` below — the verdict
        # shared with the scorer is `tiers.UNPLAYABLE_STATES`.
        # Session 111: a row with no ledger id has no stream handle, so the
        # player cannot start it from this bundle at all — it is not
        # playable here, whatever its group and state claim.
        # Playable-unify (Doraemon 2026, 2026-12-01): this is `_link_playable`,
        # the one verdict v1 and v2 serve — an embed with playability
        # `resolve_required` used to answer yes here and no in the tiers.
        "playable": _link_playable(row),
        "group": _link_group(row),
        "state": state,
        "dead": state not in ("active", "unknown", "unchecked"),
        "tier": link.get("tier"),
        "protocol": link.get("protocol"),
        "content_type": link.get("content_type"),
        "ephemeral": bool(link.get("ephemeral")),
        "expires_at": link.get("expires_at"),
        "resumable": bool(link.get("resumable")),
        "accepts_ranges": bool(ranges),
        "cors_open": bool(link.get("cors_open")),
        "size_bytes": link.get("size_bytes"),
        "rank_score": link.get("rank_score"),
        "http_status": status,
        "latency_ms": latency,
        "speed_mbps": speed,
        # Honest about provenance: `measured` is only true when link_health actually
        # probed this link (cat_links carries no latency of its own until then).
        "measured": measured_flag,
        # §7.1: the two scales of axis 2 are not comparable, so a client that
        # re-ranks offline is told which one this `rank_score` was produced on.
        "score_scale": tiers.scale_of({"measured": measured_flag}),
        "score_range": tiers.score_range({"measured": measured_flag}),
        "last_evidence_at": measured.get("probed_at") if measured else link.get("last_evidence_at"),
        "probe_error": measured.get("error") if measured else None,
        # App fix #1 (server half): the per-URL request headers the player
        # must send for this copy's file (`Referer` / `Origin` / `Cookie`).
        # `{}` when the copy's host needs none, so the key is present on
        # every candidate and the app reads it unconditionally — and the
        # same dict object rides `tiers[].link` (the ladder keeps the view
        # itself, never a copy). Derived from the row's own embed page +
        # service, never from a live resolve: no Cookie is ever present
        # here (no live session value exists at bundle time), and the
        # Referer names the embed page, never the file itself. Deliberate
        # publication — the value names an upstream page — see
        # `per_url_headers.py`; the same headers cover the link's subtitle
        # tracks, which the app fetches with the active rendition's
        # headers, so no per-track field is served.
        "http_headers": per_url_headers.headers_for_link(
            service=link.get("service"), embed_url=link.get("url"),
            final_url=link.get("final_url")),
    }
    if str(link.get("service") or "").strip().lower() == "mega":
        # Client-side decrypt (mega): the only marker the app needs to know
        # this copy plays through its decrypting proxy instead of a plain
        # redirect. Derived from the row's own `service` — no site, no host
        # name, no URL — and only ever the scheme "aes-ctr": a client that
        # does not know the word ignores it, and the copy stays
        # download-only for it. Non-mega views are byte-identical to before.
        view["decrypt"] = "aes-ctr"
    return view


def _stream_live_rank(conn, ledger_link_id, *, now=None) -> int:
    """Live rank for one candidate in the press's failover order (1-19).

    The app plays `stream_candidates` in server order and never re-ranks
    (`V2Wire.toDomain`: the renditions ARE the stream candidates), so this
    order IS the failover order — and `_sort_links` only knows the
    projected state. A copy the ledger already proved dead keeps a stale
    `active` in `cat_links` and still sorts first when its group is
    streamable, while a resolve copy with a servable banked row never
    enters `stream_candidates` at all: live 2026-12-03, Doraemon 1080p
    pressed the dead pixeldrain copy (cat 7977 / ledger 8012663) first
    and the valid dl copy (cat 7974 / ledger 8012660, banked to 20:22
    PKT) only via the tier winner, 63 s after the press — past the
    app's 50 s watchdog. The rank is the same law the stream route
    serves by, so the two cannot disagree:

    * 0 — servable banked: `resolved_cache.lookup_cache` accepts this
      link right now (the stream route would 302 it with no unwrap).
      A resolve copy at rank 0 is already resolved — its group says
      "needs a resolve step", but the step is done.
    * 2 — known-dead: no servable banked row and the ledger carries a
      fresh negative-cache failure at the current resolver version
      (`resolved_cache._ledger_recently_failed`, the same predicate
      `lookup_cache` refuses on). The copy stays in the order — a dead
      link is never hidden — at the tail, after every copy that might
      play.
    * 1 — everything else: cold, unchecked, stale-failure, old-version
      failure. Deliberately fail-open: no evidence of failure means the
      copy keeps its `_sort_links` place, exactly as the
      press-honest-409 fix serves an unchecked copy with a 200.

    Fail-open throughout: no ledger id, a cache fault, or any lookup
    error answers 1 — a ranking hint must never turn a press into an
    error.
    """
    if ledger_link_id is None:
        return 1
    import ops_db
    import resolved_cache
    moment = float(now if now is not None else time.time())
    try:
        # G3 (§3.1): the cache lives in the ops file — the lookup reads
        # ops, with the LEDGER connection for the H4 R7 recently-failed
        # guard (it reads `download_sources`). Without it the guard
        # would fail open on the ops connection and a recently-failed
        # row would rank servable — a dead copy first.
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            hit = resolved_cache.lookup_cache(
                ops_conn, int(ledger_link_id), want="watch", now=moment,
                ledger_conn=conn)
    except Exception:  # noqa: BLE001 — a cache fault is "unknown", rank 1
        hit = None
    if hit:
        return 0
    try:
        if resolved_cache._ledger_recently_failed(
                conn, int(ledger_link_id), now=moment):
            return 2
    except Exception:  # noqa: BLE001 — a lookup fault is "unknown", rank 1
        pass
    return 1


def _sort_links(links: list[dict]) -> list[dict]:
    """Deterministic candidate order: live before dead, then group, then rank_score,
    then measured speed desc, then measured latency asc, then id asc.

    A dead-but-fast link therefore ranks *below* a live-slow one (the dead link is
    still returned, never hidden) and the order is total, so two pages of results can
    never disagree.
    """
    return sorted(links, key=lambda link: (
        1 if link["dead"] else 0,
        link["group"],
        -(link["rank_score"] or 0),
        # An unmeasured link sorts after every measured one at the same rank_score,
        # so a probe result always beats an assumption.
        0 if link["speed_mbps"] is not None else 1,
        -(link["speed_mbps"] or 0),
        link["latency_ms"] if link["latency_ms"] is not None else 10 ** 9,
        link["link_id"],
    ))


def _ordered_links(conn, release_ids: list[int]) -> dict[int, list[dict]]:
    """All links for the given prints, grouped by release and ordered by `rank_score`.

    The Layer-1 `rank_score` already folds playability, tier, ephemerality, range support
    and link state (dead/expired score 0 outright) into one number, so "best print link first" is exactly
    "highest rank_score first"; `play_bundle` re-orders these same views for failover
    with `_sort_links`, which additionally forces live-before-dead by group.

    One query plus one evidence query, so a work with 40 prints stays cheap.
    """
    if not release_ids:
        return {}
    marks = ", ".join(str(int(i)) for i in release_ids)
    rows = conn.execute(
        f"SELECT * FROM cat_links WHERE release_id IN ({marks}) ORDER BY id", tuple()).fetchall()
    evidence = _latest_evidence(conn, [row["id"] for row in rows])
    secret = signing_secret(conn)
    # Gap A3: subtitle tracks are keyed by the ledger link id — one
    # batched read for the whole page, attached to the link view that
    # carries the stream handle for that ledger row. A link with no
    # stored tracks carries `tracks: []`, never a missing key, so the
    # app can read it unconditionally. A subtitle read must never break
    # the bundle: any failure here degrades to no tracks.
    try:
        tracks_by_ledger = subtitle_tracks.tracks_for_links(
            conn, [int(row["ledger_link_id"]) for row in rows
                   if row["ledger_link_id"] is not None])
    except Exception:  # noqa: BLE001 - subtitle read is best-effort
        tracks_by_ledger = {}
    views: dict[int, list[dict]] = {}
    for row in rows:
        view = _link_view(row, evidence.get(row["id"]), secret)
        ledger_id = row["ledger_link_id"]
        view["tracks"] = (tracks_by_ledger.get(int(ledger_id), [])
                          if ledger_id is not None else [])
        views.setdefault(row["release_id"], []).append(view)
    for items in views.values():
        items[:] = sorted(items, key=lambda link: (-(link["rank_score"] or 0), link["link_id"]))
    return views


# ── print label ──────────────────────────────────────────────────────────────

#: A raw print label that is itself a clean episode identifier
#: ("Episode 1", "Part 2", "S02E01") — the only raw labels the human
#: print name may fall back to. Anything else (a scrape fragment, a
#: title) stays out: the pinned rule is that nothing from the raw
#: scrape label leaks into the human label (see the print-label test).
_EPISODE_LABEL_RE = re.compile(
    r"^(?:episode|ep\.?|part|chapter|season)\s+\d+(?:\s*[-–]\s*\d+)?$"
    r"|^E\d+$|^S\d+E\d+$", re.IGNORECASE)


def print_label(release, title=None) -> str:
    """Human print name for the UI: '4K HDR10 BluRay REPACK', '720p CAM — avoid'.

    Built only from columns the projector writes; a CAM-family print always gets the
    explicit ' — avoid' warning so a cam can never look like a distribution print.
    A print with no describable parts returns its clean episode
    identifier when the stored label is one, else the work title when
    the caller passes one, else "" — never "Unknown print": the UI falls
    back to "Episode N" for an empty label. `title` is the work's
    display title (already served scrubbed elsewhere); the raw scrape
    label never leaks in, whatever it says.
    """
    row = _as_dict(release) if not isinstance(release, dict) else release
    res = _RES_LABEL.get(str(row.get("resolution") or "").strip().lower(),
                         str(row.get("resolution") or ""))
    source = _SOURCE_LABEL.get(str(row.get("source_tag") or "").strip().lower(),
                               str(row.get("source_tag") or ""))
    try:
        hdrs = [_HDR_LABEL.get(str(h).strip().lower(), str(h).strip().upper())
                for h in _json_list(row.get("hdr"))]
    except Exception:
        hdrs = []
    edition = _EDITION_LABEL.get(str(row.get("edition") or "").strip().lower(),
                                 str(row.get("edition") or ""))
    label_text = str(row.get("label") or "")
    parts: list[str] = [p for p in (res, *hdrs, source) if p]
    if edition:
        parts.append(edition)
    if "repack" in label_text.lower():
        parts.append("REPACK")
    elif "proper" in label_text.lower():
        parts.append("PROPER")
    try:
        version = int(row.get("print_version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version > 0:
        parts.append(f"v{version}")
    if row.get("bit_depth") and int(row["bit_depth"]) >= 10 and "10bit" not in parts:
        parts.append("10-bit")
    if row.get("watermarked"):
        parts.append("Watermarked")
    if not parts:
        # Dev-cleanup (2026-11-18): never "Unknown print" — the exact
        # label the user saw on every One Piece episode row and quality
        # pill. A clean episode identifier from the stored label is the
        # title ("Episode 1"); anything else leaves the core empty and
        # the UI falls back to "Episode N" (the app already does this).
        # Slices S1 (2026-11-20): a bare print falls back to the work
        # title when the caller passes one — the raw scrape label still
        # never leaks in, whatever it says (pinned by the print-label
        # tests: a fragment label with no title passed still returns "").
        fallback = (label_text or "").strip()
        if fallback and _EPISODE_LABEL_RE.match(fallback):
            parts.append(fallback)
        elif title:
            clean_title = redact.scrub_text(str(title)).strip()
            if clean_title:
                parts.append(clean_title)
    core = " ".join(parts)
    details: list[str] = []
    codec = str(row.get("codec") or "").strip()
    if codec and codec.lower() not in ("unknown",):
        details.append(codec.upper())
    # Dev-cleanup (2026-11-18): an audio language of "Unknown" is not a
    # language — it used to leak into the label as a " + " detail.
    audio = clean_text_list(row.get("audio_languages"))
    if audio:
        details.append(" + ".join(audio))
    if str(row.get("subtitle_mode") or "") == "external":
        details.append("ESubs")
    elif str(row.get("subtitle_mode") or "") == "hardcoded":
        details.append("HardSubs")
    segments = ([core] if core else []) + [d for d in details if d]
    out = " · ".join(segments)
    if out and str(row.get("source_tag") or "").strip().lower() in _CAM_TAGS:
        out = f"{out} — avoid"
    return out


# ── print / episode coverage ─────────────────────────────────────────────────

def _print_view(conn, release_row, links_by_release: dict[int, list[dict]],
                title=None) -> dict:
    release = _as_dict(release_row)
    lo, hi = _episode_range_bounds(release.get("episode_range")
                                   or release.get("label") or "")
    flags = _json_list(release.get("flags"))
    return {
        "release_id": release["id"],
        "work_id": release["work_id"],
        "print_label": print_label(release, title),
        "label": release.get("label"),
        "coverage": {
            "type": release.get("coverage_type"),
            "season_number": release.get("season_number"),
            "part_number": release.get("part_number"),
            "episode_range": release.get("episode_range") or None,
            "episode_first": lo or None,
            "episode_last": hi or None,
            "enumerated": release.get("coverage_type") in ("single_episode", "episode_range",
                                                           "season_pack", "parts"),
        },
        "resolution": release.get("resolution"),
        "quality_label": release.get("quality_label"),
        "source_tag": release.get("source_tag"),
        "codec": release.get("codec"),
        "bit_depth": release.get("bit_depth"),
        "hdr": _json_list(release.get("hdr")),
        "container": release.get("container"),
        "edition": release.get("edition"),
        "print_version": release.get("print_version"),
        "release_group": release.get("release_group") or None,
        "size_bytes": release.get("size_bytes"),
        "size_per_episode_bytes": release.get("size_per_episode_bytes"),
        "audio": {
            # Dev-cleanup (2026-11-18): a release language of "Unknown"
            # is not a language — drop it (S3; 83,864 releases carry it).
            "languages": clean_text_list(release.get("audio_languages")),
            "channels": release.get("audio_channels"),
            "codecs": _json_list(release.get("audio_codecs")),
            "dual_audio": bool(release.get("dual_audio")),
        },
        "subtitles": {
            "mode": release.get("subtitle_mode"),
            "languages": clean_text_list(release.get("subtitle_languages")),
        },
        "watermarked": bool(release.get("watermarked")),
        "official_print": bool(release.get("official_print")),
        "quality_score": release.get("quality_score"),
        "flags": flags,
        "counts": {
            "links": release.get("link_count"),
            "streamable": release.get("streamable_count"),
            "downloadable": release.get("downloadable_count"),
        },
        "created_at": release.get("created_at"),
        "links": links_by_release.get(release["id"], []),
    }


def _release_map(conn, work_id: int) -> dict[int, dict]:
    return {row["id"]: _as_dict(row) for row in conn.execute(
        "SELECT * FROM cat_releases WHERE work_id = ?", (work_id,)).fetchall()}


def _offset_lookup(conn, *, work_key: str, season_number: int, episode_number: int,
                   release_label: str) -> dict | None:
    """Best cat_offsets row for one episode: exact print label first, then the
    label-agnostic ('') rows, most-confirmed and newest winning."""
    if not _has_table(conn, "cat_offsets"):
        return None
    row = conn.execute(
        """
        SELECT offset_seconds, chapter_title, release_label, confirmed_by, updated_at
        FROM cat_offsets
        WHERE work_key = :key AND season_number = :season AND episode_number = :episode
        ORDER BY (release_label = :label) DESC, (release_label = '') DESC,
                 confirmed_by DESC, updated_at DESC
        LIMIT 1
        """,
        {"key": work_key, "season": int(season_number or 0),
         "episode": int(episode_number), "label": release_label or ""},
    ).fetchone()
    return _as_dict(row) if row else None


def _covering_prints(conn, *, work: dict, season_number: int, episode_number: int,
                     episode_id: int | None) -> tuple[list[dict], list[dict]]:
    """Every print that stands for one episode, plus the ones whose scope is unclear.

    Materialised rows (`cat_release_episodes`) are authoritative. Packs and
    over-cap ranges have no rows by design, so they are matched structurally:
      * season_pack / parts  -> same season as the request
      * episode_range        -> parsed bounds contain the episode
      * whole_work           -> the work itself (movies), or the same season when the
                                projector stamped one
    Returns (confident, scope_unresolved).
    """
    work_id = int(work["id"])
    work_key = str(work.get("work_key") or "")
    releases = _release_map(conn, work_id)
    if not releases:
        return [], []
    confident: dict[int, dict] = {}
    unresolved: list[dict] = []
    family = catalog_v2.work_family(str(work.get("work_type") or "unknown"))

    if episode_id is not None:
        rows = conn.execute(
            """
            SELECT re.episode_id, re.ordinal, re.offset_seconds, re.chapter_title,
                   re.release_id
            FROM cat_release_episodes re WHERE re.episode_id = :ep AND re.release_id IN
            (SELECT id FROM cat_releases WHERE work_id = :work)
            ORDER BY re.release_id
            """, {"ep": episode_id, "work": work_id}).fetchall()
        for row in rows:
            entry = dict(confident.get(row["release_id"]) or {})
            entry.update({
                "release_id": row["release_id"],
                "match_kind": "materialised",
                "ordinal": row["ordinal"],
                "offset_seconds": row["offset_seconds"],
                "chapter_title": row["chapter_title"],
            })
            confident[row["release_id"]] = entry

    for release_id, release in releases.items():
        coverage = str(release.get("coverage_type") or "whole_work")
        rel_season = release.get("season_number")
        rel_season = int(rel_season) if rel_season not in (None, "") else 0
        if release_id in confident:
            continue
        if coverage == "single_episode":
            # A per-episode print without its materialised row would be a projector
            # bug; only accept it when the stamped season and range agree.
            lo, hi = _episode_range_bounds(release.get("label") or "")
            if rel_season == int(season_number or 0) and lo == int(episode_number or 0):
                confident[release_id] = {
                    "release_id": release_id, "match_kind": "structural",
                    "ordinal": int(episode_number or 0),
                    "offset_seconds": None, "chapter_title": None}
            continue
        if coverage == "season_pack":
            if rel_season == int(season_number or 0):
                confident[release_id] = {
                    "release_id": release_id, "match_kind": "pack_scope",
                    "ordinal": int(episode_number or 0),
                    "offset_seconds": None, "chapter_title": None}
            elif rel_season == 0 and family != "movie":
                unresolved.append({"release_id": release_id, "reason": "season_unresolved",
                                   "coverage_type": coverage, "label": release.get("label")})
            continue
        if coverage in ("episode_range", "parts"):
            lo, hi = _episode_range_bounds(release.get("episode_range")
                                           or release.get("label") or "")
            same_season = (rel_season == int(season_number or 0))
            if same_season and lo and hi and lo <= int(episode_number or 0) <= hi:
                confident[release_id] = {
                    "release_id": release_id, "match_kind": "range_bounds",
                    "ordinal": int(episode_number or 0),
                    "offset_seconds": None, "chapter_title": None}
            elif rel_season == 0 and family != "movie":
                unresolved.append({"release_id": release_id, "reason": "season_unresolved",
                                   "coverage_type": coverage, "label": release.get("label")})
            continue
        # whole_work
        if rel_season and rel_season == int(season_number or 0):
            confident[release_id] = {
                "release_id": release_id, "match_kind": "whole_work_season",
                "ordinal": int(episode_number or 0),
                "offset_seconds": None, "chapter_title": None}
        elif family == "movie" and not rel_season:
            confident[release_id] = {
                "release_id": release_id, "match_kind": "whole_work",
                "ordinal": int(episode_number or 0),
                "offset_seconds": None, "chapter_title": None}
        elif rel_season == 0:
            unresolved.append({"release_id": release_id, "reason": "scope_unresolved",
                               "coverage_type": coverage, "label": release.get("label")})

    # Overlay learned offsets for the prints that have no materialised row.
    for release_id, entry in confident.items():
        if entry.get("offset_seconds") is not None or entry.get("chapter_title") is not None:
            continue
        release = releases[release_id]
        if str(release.get("coverage_type")) in ("single_episode",):
            continue
        offset = _offset_lookup(conn, work_key=work_key,
                                season_number=release.get("season_number") or season_number or 0,
                                episode_number=episode_number,
                                release_label=str(release.get("label") or ""))
        if offset:
            entry["offset_seconds"] = offset["offset_seconds"]
            entry["chapter_title"] = offset["chapter_title"]
            entry["offset_confirmed_by"] = offset["confirmed_by"]
            entry["offset_source"] = ("cat_offsets:label"
                                      if (offset["release_label"] or "") == str(release.get("label") or "")
                                      else "cat_offsets:any_label")

    ordered = []
    for release_id in sorted(confident, key=lambda rid: (
            -(releases[rid]["quality_score"] or 0), rid)):
        entry = confident[release_id]
        release = releases[release_id]
        coverage = str(release.get("coverage_type") or "whole_work")
        entry["print_label"] = print_label(release, work.get("title"))
        entry["label"] = release.get("label")
        entry["coverage_type"] = coverage
        entry["season_number"] = release.get("season_number")
        entry["resolution"] = release.get("resolution")
        entry["quality_score"] = release.get("quality_score")
        entry["size_bytes"] = release.get("size_bytes")
        entry["needs_offset_calibration"] = coverage in ("season_pack", "parts") and (
            entry.get("offset_seconds") is None)
        if entry["needs_offset_calibration"]:
            entry["pack_warning"] = (
                f"This file contains all of Season {release.get('season_number') or '?'}"
                if coverage == "season_pack" else "This file contains multiple parts")
        ordered.append(entry)
    for entry in unresolved:
        release = releases[entry["release_id"]]
        entry["print_label"] = print_label(release, work.get("title"))
        entry["season_number"] = release.get("season_number")
        entry["quality_score"] = release.get("quality_score")
    return ordered, unresolved


def _find_episode(conn, *, work_id: int, season_number, episode_number, absolute):
    """Resolve one `cat_episodes` row from whichever addressing mode was used."""
    if absolute not in (None, ""):
        return conn.execute(
            "SELECT * FROM cat_episodes WHERE work_id = ? AND absolute_number = ?",
            (work_id, int(absolute))).fetchone()
    if season_number not in (None, "") and episode_number not in (None, ""):
        return conn.execute(
            """
            SELECT e.* FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id
            WHERE e.work_id = ? AND s.number = ? AND e.number = ?
            """, (work_id, int(season_number), int(episode_number))).fetchone()
    return None


# ── browse / search ──────────────────────────────────────────────────────────

def _listing_error(sort, order):
    if sort not in SORT_KEYS:
        return _bad_input(f"sort must be one of {', '.join(SORT_KEYS)}")
    if order not in ("desc", "asc"):
        return _bad_input("order must be 'desc' or 'asc'")
    return None


def _search_timeout_error() -> dict:
    """The listing-deadline answer: a 503 `search_timeout` upstream.

    The v2 HTTP layer maps this code to 503 `unavailable`
    (`api_v2._CODE_ALIASES`); it must never be a LIKE fallback or an
    empty page, or a timed-out query would silently return wrong rows.
    """
    return {"ok": False, "error": {"code": "search_timeout",
                                   "message": "Search took too long; try a more specific query"}}


def _search_deadline(search_timeout_seconds: float | None) -> float | None:
    """One shared deadline for a listing call, or None to disable it.

    `search()` passes the same deadline to its literal, mood and fuzzy
    runs, so a whole search call is bounded by one budget, not three.
    """
    timeout = (SEARCH_TIMEOUT_SECONDS if search_timeout_seconds is None
               else search_timeout_seconds)
    if timeout is None:
        return None
    return time.monotonic() + float(timeout)


def _run_listing(conn, *, sort, order, limit, include_adult, cursor,
                 facet_clauses, facet_params, query_tokens, query_norm,
                 use_fts_match, total_cap: int = DEFAULT_TOTAL_CAP,
                 search_timeout_seconds: float | None = None,
                 _deadline: float | None = None,
                 _timeout_state: dict | None = None) -> dict:
    """Shared engine for `browse` and `search`, under a deadline.

    Installs a `set_progress_handler` deadline (default
    `SEARCH_TIMEOUT_SECONDS`, 10 s — the same bound the v1 posts path
    uses) around `_run_listing_guarded`, then clears the handler, so no
    later statement on this connection inherits the deadline. `search()`
    passes one shared `_deadline` for its literal + mood + fuzzy runs,
    so a whole search call is bounded, not each attempt. A deadline of
    ``None`` (or ``<= 0``) disables the handler; the handler never
    raises — it returns 1 past the deadline, which sqlite3 surfaces as
    `OperationalError("interrupted")`, exactly as viewer.py relies on.
    """
    if _deadline is None:
        timeout = (SEARCH_TIMEOUT_SECONDS if search_timeout_seconds is None
                   else search_timeout_seconds)
        # Only None disables the handler: a 0 s budget is already past,
        # so the handler trips on its first call (the tests patch the
        # constant to 0 to prove the trip, as viewer.py does).
        deadline = (None if timeout is None
                    else time.monotonic() + float(timeout))
    else:
        deadline = _deadline
    state = _timeout_state if _timeout_state is not None else {"interrupted": False}
    if deadline is None:
        return _run_listing_guarded(
            conn, sort=sort, order=order, limit=limit,
            include_adult=include_adult, cursor=cursor,
            facet_clauses=facet_clauses, facet_params=facet_params,
            query_tokens=query_tokens, query_norm=query_norm,
            use_fts_match=use_fts_match, total_cap=total_cap,
            _deadline=None, _timeout_state=state)

    def _handler():
        if time.monotonic() > deadline:
            state["interrupted"] = True
            return 1
        return 0

    conn.set_progress_handler(_handler, 1000)
    try:
        return _run_listing_guarded(
            conn, sort=sort, order=order, limit=limit,
            include_adult=include_adult, cursor=cursor,
            facet_clauses=facet_clauses, facet_params=facet_params,
            query_tokens=query_tokens, query_norm=query_norm,
            use_fts_match=use_fts_match, total_cap=total_cap,
            _deadline=deadline, _timeout_state=state)
    finally:
        conn.set_progress_handler(None, 0)


def _run_listing_guarded(conn, *, sort, order, limit, include_adult, cursor,
                         facet_clauses, facet_params, query_tokens, query_norm,
                         use_fts_match, total_cap: int = DEFAULT_TOTAL_CAP,
                         _deadline: float | None = None,
                         _timeout_state: dict | None = None) -> dict:
    """Shared engine for `browse` and `search` (deadline installed by caller).

    Pagination is keyset (`WHERE (expr, id) > (cursor)`), not OFFSET, because the
    catalog is re-sorted by every ingestion run: an offset page can repeat or skip a
    title, a keyset page cannot, provided the sort expression is total — which is why
    every expression is COALESCEd and the `id` tiebreak is fixed at ASC.

    The page is resolved in two steps: the ids (plus sort keys) from `cat_works`
    alone, then the full rows — including the five correlated subqueries — for
    just those ids. The one-query shape ran those subqueries over every matching
    work before LIMIT, and the `cat_links` COUNTs had no work_id index, so a
    plain browse never answered; see the note at the step-1 query.

    2026-11-15, search speed: when the FTS index exists it IS the text match.
    The per-token LIKEs used to run as well, scanning the whole match set with
    a per-row haystack UDF plus a correlated alias subquery (measured on the
    live catalog: "love" cost 4.38s of LIKEs on top of a 4.3s second COUNT),
    while FTS answers the same tokens from the index in ~0.03s. The FTS table
    indexes the same normalised fields the haystack covers (title,
    original_title, genres, aliases), so the only recall lost is
    substring-inside-a-word matches ("glove" for "love") — token-prefix
    matching is what every other search box does, and the relevance re-sort
    already ranks prefix hits first. Without the index the LIKE scan runs
    exactly as before. The total is capped for a search (see below).
    """
    clauses = ["1 = 1"] if include_adult else [_adult_clause("w")]
    clauses.append(_serve_gate_clause(conn, "w", include_adult=include_adult))
    clauses.extend(facet_clauses)
    params = dict(facet_params)
    expr = _sort_expr(sort)
    # A text search orders by relevance, not by trending: `_relevance_expr`
    # is the SQL mirror of `_relevance()`, applied here so the LIMIT cuts
    # the relevance order instead of cutting trending and re-sorting
    # afterwards (see `_relevance_expr`). A plain browse keeps its
    # `_sort_expr` order and version 0.
    expr_version = 0
    if query_norm:
        expr = _relevance_expr(query_norm, query_tokens, params)
        expr_version = 1

    like_clauses: list[str] = []
    if query_tokens:
        hay = ("radd_hay(w.title, w.original_title, w.genres,"
               " (SELECT group_concat(a.alias, ' | ') FROM cat_work_aliases a"
               "  WHERE a.work_id = w.id))")
        # One ANDed LIKE per query token: every token must appear somewhere in the
        # normalised title/original-title/alias haystack. No token is ever dropped.
        for index, token in enumerate(query_tokens):
            like_clauses.append(f"{hay} LIKE :q{index}")
            params[f"q{index}"] = f"%{token}%"

    where_sql = " AND ".join(clauses + like_clauses)
    fingerprint = _fingerprint(where_sql, dict(sorted(params.items())))
    if cursor is not None and cursor.get("f") not in (None, fingerprint):
        # A cursor minted for a different facet set would silently skip or repeat
        # rows, so it is rejected instead of trusted.
        return {"ok": False, "error": {"code": "cursor_invalid",
                                       "message": "Cursor belongs to a different filter set"}}
    if cursor is not None:
        cursor_expr_version = cursor.get("e", 0)
        if not isinstance(cursor_expr_version, int) or isinstance(cursor_expr_version, bool):
            cursor_expr_version = 0
        if cursor_expr_version != expr_version:
            # A cursor minted under the other sort expression carries a
            # sort value on a different scale; paging from it would skip
            # or repeat rows, so it is rejected instead of trusted.
            return {"ok": False, "error": {"code": "cursor_invalid",
                                           "message": "Cursor belongs to a different sort order"}}

    if query_tokens and use_fts_match:
        # The FTS clause replaces the LIKEs for execution (the fingerprint
        # above is deliberately still computed from the LIKE shape, so a
        # cursor minted before this change keeps paging: the FTS set is a
        # subset of the LIKE set, in the same sort order).
        where_sql = " AND ".join(clauses + [
            "w.id IN (SELECT rowid FROM cat_works_fts"
            " WHERE cat_works_fts MATCH :fts)"])
        params = {k: v for k, v in params.items() if not k.startswith("q")}
        params["fts"] = " ".join(f'"{token}"*' for token in query_tokens)

    direction = "DESC" if order == "desc" else "ASC"
    collate = " COLLATE NOCASE" if sort == "title" else ""
    # Two-step page resolution (2026-11-10, v2-listing hang): the page's ids
    # first, from `cat_works` alone, then the details for just those ids.
    # The one-query shape evaluated the five correlated subqueries in
    # `select_cols` for EVERY matching work before LIMIT — and the three
    # `cat_links` COUNTs have no work_id index, so each is a full scan (or a
    # bad index walk: one work's live_stream COUNT measured 29s) of the
    # 3.8M-row table. A plain browse therefore never answered (504 at the
    # 15s nginx edge; direct calls ran past 90s). Step 1 resolves the page
    # from `cat_works` alone (warm 0.1-0.7s on the live copy); step 2 runs
    # the subqueries for just the page, served by `idx_cat_links_work`.
    # The keyset clause and ORDER BY are byte-identical to the old shape,
    # so cursors minted before this change keep paging the same rows.
    keyset_sql = ""
    if cursor is not None:
        params["cv"] = cursor["v"]
        params["cid"] = int(cursor["i"])
        op = "<" if order == "desc" else ">"
        keyset_sql = f" AND (({expr} {op} :cv) OR ({expr} = :cv AND w.id > :cid))"
    step1_sql = (f"SELECT w.id, {expr} AS __sk FROM cat_works w WHERE {where_sql}"
                 f"{keyset_sql} ORDER BY ({expr}{collate}) {direction}, id ASC"
                 " LIMIT :lim")
    params["lim"] = limit + 1
    try:
        step1_rows = conn.execute(step1_sql, params).fetchall()
    except sqlite3.OperationalError:
        if _timeout_state is not None and _timeout_state.get("interrupted"):
            # The deadline fired: answer `search_timeout`, never the LIKE
            # fallback — the fallback scan is slower than the FTS query
            # that just died, so retrying it would only hold the worker
            # longer. The recursive call below shares the same deadline
            # and state, so a fallback that trips answers the same way.
            return _search_timeout_error()
        if not use_fts_match:
            raise
        # The FTS table exists but cannot serve this query (unsupported syntax or a
        # non-fts5 shim): degrade to the documented LIKE scan rather than 500.
        return _run_listing(conn, sort=sort, order=order, limit=limit,
                            include_adult=include_adult, cursor=cursor,
                            facet_clauses=facet_clauses, facet_params=facet_params,
                            query_tokens=query_tokens, query_norm=query_norm,
                            use_fts_match=False, total_cap=total_cap,
                            _deadline=_deadline, _timeout_state=_timeout_state)
    has_more = len(step1_rows) > limit
    step1_rows = step1_rows[:limit]
    page_ids = [int(r["id"]) for r in step1_rows]
    if not page_ids:
        rows = []
    else:
        # The derived season/episode aggregates read `cat_seasons` /
        # `cat_episodes`; a hand-built DB without one (the identity
        # unit fixtures) gets NULLs, and `_browse_item` falls back to
        # the stored counts for those columns instead of failing.
        season_cols = (
            "(SELECT MAX(s.number) FROM cat_seasons s WHERE s.work_id = w.id"
            " AND s.number >= 1) AS season_span,"
            " (SELECT GROUP_CONCAT(s.number) FROM cat_seasons s WHERE s.work_id = w.id"
            " AND s.number >= 1) AS season_numbers_csv,"
            if _has_table(conn, "cat_seasons") else
            "NULL AS season_span, NULL AS season_numbers_csv,")
        episode_col = (
            "(SELECT COUNT(*) FROM cat_episodes e WHERE e.work_id = w.id) AS episode_total,"
            if _has_table(conn, "cat_episodes") else
            "NULL AS episode_total,")
        select_cols = """
            w.*,
            (SELECT COUNT(*) FROM cat_seasons s WHERE s.work_id = w.id) AS season_count,
        """ + season_cols + episode_col + """
            (SELECT COUNT(*) FROM cat_review_queue q WHERE q.work_id = w.id
              AND q.resolved_at IS NULL) AS open_reviews
        """ + "," + _AVAIL_COLS
        # Named id marks, not "?": the sort expression may itself carry
        # named parameters (the relevance expression binds :rqn/:rqtN),
        # and one statement cannot mix positional with named bindings.
        # The extra keys in `params` (LIKE, FTS, keyset) are ignored
        # here — sqlite3 only binds the names the statement uses.
        marks = ", ".join(f":pid{i}" for i in range(len(page_ids)))
        step2_params = dict(params)
        step2_params.update({f"pid{i}": pid
                             for i, pid in enumerate(page_ids)})
        try:
            rows = conn.execute(
                f"SELECT {select_cols}, {expr} AS __sk FROM cat_works w"
                f" WHERE w.id IN ({marks})", step2_params).fetchall()
        except sqlite3.OperationalError:
            if _timeout_state is not None and _timeout_state.get("interrupted"):
                return _search_timeout_error()
            raise
        # Step 2 has no ORDER BY: impose the step-1 page order in Python.
        by_id = {int(r["id"]): r for r in rows}
        rows = [by_id[pid] for pid in page_ids if pid in by_id]
    items = []
    cleaned_page = _cleaned_work_fields([_as_dict(r) for r in rows])
    for row, cleaned in zip(rows, cleaned_page):
        item = _browse_item(row, cleaned)
        item["sort_value"] = row["__sk"]
        items.append(item)
    if query_norm:
        for item in items:
            item["relevance"] = _relevance(item, query_norm, query_tokens)
        items.sort(key=lambda item: (
            -item["relevance"],
            -(item["sort_value"] if isinstance(item["sort_value"], (int, float)) else 0),
            item["id"]))
    next_cursor = None
    if has_more and rows:
        next_cursor = encode_cursor(sort_value=rows[-1]["__sk"], work_id=rows[-1]["id"],
                                   sort=sort, order=order, fingerprint=fingerprint,
                                   expr_version=expr_version)
    count_params = {key: value for key, value in params.items()
                    if key not in ("lim", "cv", "cid")}
    # 2026-11-15, search speed: the exact COUNT re-scans the whole match set
    # with the same expensive WHERE as the page (measured on the live
    # catalog: "love" cost 4.3s of COUNT on top of 4.4s of page, and a
    # language-faceted browse 2.6s of COUNT — cold, with the page, past the
    # 15 s nginx edge). Any listing with a text query or a facet caps the
    # total: count at most total_cap + 1 rows and report the cap with
    # total_capped=True. A plain unfiltered browse keeps the exact count
    # (its WHERE is cheap, 0.53 s for the whole page). The app renders a
    # capped total as "N+ results".
    total_capped = False
    try:
        if query_tokens or facet_clauses:
            capped_row = conn.execute(
                f"SELECT COUNT(*) AS n FROM (SELECT 1 FROM cat_works w"
                f" WHERE {where_sql} LIMIT :cap)",
                {**count_params, "cap": total_cap + 1}).fetchone()
            total_n = int(capped_row["n"]) if capped_row else 0
            total_capped = total_n > total_cap
            total_n = min(total_n, total_cap)
        else:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS n FROM cat_works w WHERE {where_sql}", count_params).fetchone()
            total_n = int(total_row["n"]) if total_row else 0
    except sqlite3.OperationalError:
        if _timeout_state is not None and _timeout_state.get("interrupted"):
            return _search_timeout_error()
        raise
    return {
        "ok": True,
        "items": items,
        "count": len(items),
        "limit": limit,
        "sort": sort,
        "order": order,
        "next_cursor": next_cursor,
        "has_more": has_more,
        # Same WHERE as the rows, so a total can never advertise hidden adult titles.
        "total_estimate": total_n,
        "total_capped": total_capped,
        "adult_included": bool(include_adult),
        "fingerprint": fingerprint,
    }


def _relevance(item: dict, query_norm: str, tokens: list[str]) -> int:
    """Coarse, documented ranking for search: exact normalised title first,
    then prefix, then containment, then alias-only hits; quality breaks ties."""
    title_norm = normalize_text(item.get("title"))
    year = item.get("year")
    title_with_year = f"{title_norm} {year}".strip()
    score = 0
    if title_norm == query_norm or title_with_year == query_norm:
        score = 100
    elif title_norm.startswith(query_norm):
        score = 60
    elif query_norm in title_norm:
        score = 40
    else:
        score = 10
    if all(token in title_norm for token in tokens):
        score += 20
    score += min(int(item.get("best_quality_score") or 0), 1000) // 100
    score += int(round((item.get("rating") or 0) * 2))
    return score


@public_edge
def browse(conn, *, content_type=None, genres=(), languages=(), qualities=(),
           sort="trending", order="desc", cursor=None, limit=DEFAULT_LIMIT,
           include_adult=False, q=None, available=None, year_from=None, year_to=None,
           min_quality=None, animated=None, country=(), industry=(),
           total_cap: int = DEFAULT_TOTAL_CAP,
           search_timeout_seconds: float | None = None) -> dict:
    """Faceted catalog browse with keyset pagination.

    Returns ``{items[], next_cursor, has_more, total_estimate, ...}``. `total_estimate`
    is computed with the *same* adult filter as the rows, so it can never advertise
    titles the list hides. A search (a `q` is given) or a faceted browse caps the
    total at `total_cap` and reports `total_capped=True` above it; a plain
    unfiltered browse keeps the exact count.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    err = _listing_error(sort, order)
    if err:
        return err
    limit = _clamp_limit(limit)
    facet_clauses, facet_params = _facet_clauses(
        content_type, genres, languages, qualities, available, year_from, year_to,
        min_quality, animated=animated, country=country, industry=industry,
        use_language_bridge=_bridge_usable(conn))
    query_norm = normalize_text(q)
    tokens = query_norm.split()
    decoded = None
    if cursor not in (None, ""):
        decoded = decode_cursor(cursor)
        if not decoded:
            return {"ok": False, "error": {"code": "cursor_invalid",
                                           "message": "Cursor is not valid for this request"}}
        if decoded.get("s") != sort or decoded.get("o") != order:
            return {"ok": False, "error": {"code": "cursor_invalid",
                                           "message": "Cursor belongs to a different sort/order"}}
    return _run_listing(
        conn, sort=sort, order=order, limit=limit, include_adult=bool(include_adult),
        cursor=decoded, facet_clauses=facet_clauses, facet_params=facet_params,
        query_tokens=tokens, query_norm=query_norm, use_fts_match=_has_table(conn, "cat_works_fts"),
        total_cap=total_cap, _deadline=_search_deadline(search_timeout_seconds))


@public_edge
def search(conn, *, q, limit=DEFAULT_LIMIT, include_adult=False, content_type=None,
           genres=(), languages=(), qualities=(), sort="relevance", order="desc",
           cursor=None, fields=None, total_cap: int = DEFAULT_TOTAL_CAP,
           search_timeout_seconds: float | None = None) -> dict:
    """Title search that survives dirty scraped titles.

    Matching is per-token AND over a normalised haystack (casefold, diacritics
    stripped, punctuation → spaces) built from `cat_works.title`, `original_title`
    and every `cat_work_aliases.alias`, so '(2025)' suffixes, ':' in 'Dune: Part
    Two', accents and 'Hindi Dubbed' noise can never make a query return nothing.
    `sort='relevance'` orders by the documented `_relevance()` score; any browse
    sort key is also accepted.

    2026-11-15: when the `cat_works_fts` FTS5 index exists it IS the text match
    (same normalised fields as the haystack); the per-token LIKE scan is the
    fallback when the index is absent. FTS matches token prefixes, so
    substring-inside-a-word hits ("glove" for "love") no longer match — the
    first pages are the prefix hits the relevance sort already ranked first.
    The total is capped at `total_cap` (default 1000) with `total_capped=True`
    above it, because the exact COUNT re-scans the whole match set.
    The page itself is deduped to one row per work (`_dedupe_search_items`,
    the same `title_clean.group_work_rows` grouping v1 uses) — the total
    still counts works, so a deduped page may be shorter than `limit`.

    Gap A4 — forgiving search. A mood or descriptive word in the query
    ("funny", "sad love story", "mazahiya") is not a title token: it maps
    to genre tokens (`mood_search`), and a query with no literal remainder
    ("something funny") is answered as a genre browse. A query WITH a
    literal remainder is searched literally first — a title that happens
    to contain a mood word ("The Comedy of Errors") can never be filtered
    out by the mood; the mood browse is only the fallback when the literal
    search finds nothing. Hindi/Urdu words map to the same English genre
    tokens, so a Hindi query finds English titles. When the literal search
    finds nothing and a typo correction exists, the answer carries
    `"did_you_mean"` with the corrected query, and when the corrected
    query finds rows those rows are served with `"fuzzy": True`.

    Known limit: without an FTS index this is a full scan of `cat_works` (O(rows));
    correct but linear, and it does not use an index. See HANDOFF_api_read.md.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    query_norm = normalize_text(q)
    tokens = query_norm.split()
    # Mood words are genre intent, not title tokens — see the docstring.
    moods = mood_search.moods_for_query(q)
    mood_genres = mood_search.genres_for_query(q)
    remainder = mood_search.strip_mood_words(q) if moods else ""
    literal_tokens = normalize_text(remainder).split() if moods else tokens
    if not literal_tokens and not mood_genres:
        return {"ok": True, "items": [], "count": 0, "query": q, "normalized": query_norm,
                "limit": _clamp_limit(limit, ceiling=MAX_SEARCH_LIMIT), "next_cursor": None,
                "has_more": False, "total_estimate": 0, "total_capped": False,
                "adult_included": bool(include_adult),
                "truncated": False, "fields": fields or None,
                "moods": moods, "mood_genres": mood_genres,
                "note": "empty query returns no results by design"}
    effective_sort = "trending" if sort in ("relevance", "", None) else sort
    err = _listing_error(effective_sort, order)
    if err:
        return err
    limit = _clamp_limit(limit, ceiling=MAX_SEARCH_LIMIT)
    use_fts = _has_table(conn, "cat_works_fts")
    decoded_cursor = decode_cursor(cursor) if cursor else None
    genre_list = [genres] if isinstance(genres, str) else list(genres or ())
    # The mood genres join the facet only on a mood browse (a pure mood
    # query, or the fallback below) — never on the literal run, where
    # they would filter out a title that merely contains a mood word.
    pure_mood = not literal_tokens
    browse_genres = (list(dict.fromkeys([*genre_list, *mood_genres]))
                     if pure_mood else genre_list)
    facet_clauses, facet_params = _facet_clauses(
        content_type, browse_genres, languages, qualities, None, None, None, None,
        use_language_bridge=_bridge_usable(conn))
    # One shared deadline for the literal run and both fallbacks below:
    # a whole search call is bounded by one budget, not three.
    deadline = _search_deadline(search_timeout_seconds)
    result = _run_listing(
        conn, sort=effective_sort, order=order, limit=limit,
        include_adult=bool(include_adult),
        cursor=decoded_cursor,
        facet_clauses=facet_clauses, facet_params=facet_params,
        query_tokens=literal_tokens, query_norm=query_norm,
        use_fts_match=use_fts, total_cap=total_cap, _deadline=deadline)
    if cursor not in (None, "") and not result.get("ok"):
        return result
    if result.get("error", {}).get("code") == "search_timeout":
        # A timed-out literal search must not fall through to the mood /
        # fuzzy fallbacks: with the deadline spent they would answer from
        # a different intent and hide the timeout from the caller.
        result["query"] = q
        result["normalized"] = query_norm
        result["tokens"] = literal_tokens
        result["moods"] = moods
        result["mood_genres"] = mood_genres
        result["sort"] = sort
        result["fields"] = fields or None
        return result
    used_tokens = literal_tokens
    used_normalized = query_norm
    # Fallbacks run only on the first page (a cursor means a previous
    # page already answered) and only when the first run found nothing.
    if cursor in (None, "") and not result.get("items"):
        if mood_genres and literal_tokens:
            # Mixed query, literal missed: answer the mood.
            mood_clauses, mood_params = _facet_clauses(
                content_type, list(dict.fromkeys([*genre_list, *mood_genres])),
                languages, qualities, None, None, None, None,
                use_language_bridge=_bridge_usable(conn))
            mood_result = _run_listing(
                conn, sort=effective_sort, order=order, limit=limit,
                include_adult=bool(include_adult), cursor=None,
                facet_clauses=mood_clauses, facet_params=mood_params,
                query_tokens=[], query_norm=query_norm, use_fts_match=use_fts,
                _deadline=deadline)
            if mood_result.get("ok") and mood_result.get("items"):
                result = mood_result
                used_tokens = []
                result["mood_fallback"] = True
        if not result.get("items") and literal_tokens:
            # "Did you mean": the fuzzy machinery already knew the
            # correction (v1 omnibox); it just never surfaced it. Offer
            # the corrected query and, when it finds rows, serve those.
            correction = did_you_mean.suggest_correction(conn, q)
            if correction is not None:
                corrected_tokens = normalize_text(correction["query"]).split()
                if corrected_tokens and corrected_tokens != literal_tokens:
                    retry = _run_listing(
                        conn, sort=effective_sort, order=order, limit=limit,
                        include_adult=bool(include_adult), cursor=None,
                        facet_clauses=facet_clauses, facet_params=facet_params,
                        query_tokens=corrected_tokens,
                        query_norm=normalize_text(correction["query"]),
                        use_fts_match=use_fts, _deadline=deadline)
                    if retry.get("ok") and retry.get("items"):
                        result = retry
                        used_tokens = corrected_tokens
                        used_normalized = normalize_text(correction["query"])
                        result["fuzzy"] = True
                # Set AFTER the retry: a successful retry REPLACES the
                # result dict, so a key set before it would be discarded
                # with the old dict.
                result["did_you_mean"] = correction["query"]
    result["query"] = q
    result["normalized"] = used_normalized
    result["tokens"] = used_tokens
    result["moods"] = moods
    result["mood_genres"] = mood_genres
    result["sort"] = sort
    result["fields"] = fields or None
    # 2026-11-15, v2 work dedup: one row per film on the page (the same film
    # filed by eight sites is one search row, not eight). Runs after the
    # fallback resolution (a fallback replaces the result dict) and before
    # the fields filter (which strips the prints/year/type the grouping
    # reads). `total_estimate` still counts works — see `_dedupe_search_items`.
    result["items"] = _dedupe_search_items(result.get("items") or [])
    result["count"] = len(result["items"])
    if fields:
        wanted = {str(f).strip() for f in (fields if isinstance(fields, (list, tuple))
                                           else re.split(r"[,\s]+", str(fields))) if str(f).strip()}
        wanted.add("id")
        result["items"] = [{k: v for k, v in item.items() if k in wanted}
                           for item in result["items"]]
    return result


@public_edge
def suggest(conn, *, q, limit=10, include_adult=False) -> dict:
    """Cheap type-ahead: normalised title prefixes only, no aliases, no ranking maths.

    Gap A4 — typo-tolerant: a mistyped prefix still suggests the titles
    it meant, and the answer says so (`"did_you_mean"`). The correction
    comes from the same fuzzy machinery as the v1 omnibox fallback.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    query_norm = normalize_text(q)
    if len(query_norm) < 2:
        return {"ok": True, "items": [], "query": q,
                "note": "suggest requires at least 2 characters"}
    limit = _clamp_limit(limit, default=10, ceiling=20)
    where = "w.title IS NOT NULL" if include_adult else f"{_adult_clause('w')}"
    where += f" AND {_serve_gate_clause(conn, 'w', include_adult=include_adult)}"

    def _prefix_rows_scan(norm):
        # The full-table scan: the fallback when the FTS index is absent
        # or cannot serve the query. Unchanged from before 2026-11-23.
        return conn.execute(
            f"""
            SELECT w.id, w.title, w.year, w.work_type, w.poster_url, w.max_resolution
            FROM cat_works w WHERE {where} AND radd_norm(w.title) LIKE :pfx
            ORDER BY LENGTH(radd_norm(w.title)) ASC, COALESCE(w.year, 0) DESC, w.id ASC
            LIMIT :lim
            """, {"pfx": f"{norm}%", "lim": limit}).fetchall()

    def _prefix_rows(norm):
        # 2026-11-23, search speed: the scan above evaluates radd_norm
        # per row over all 192,210 works on every keystroke (measured
        # 1.1-2.5 s cold for a 2-letter prefix, 0.25 s warm). The FTS
        # table already holds the same normalised titles, so ask it for
        # the candidate rows first: a token-prefix MATCH is a superset
        # of a title prefix (any title starting with `norm` has a first
        # token starting with each of `norm`'s tokens), then apply the
        # exact same prefix test and the exact same order in Python over
        # just the candidates. Same rows, same order — verified identical
        # on the live catalog for lo/lov/love/sa/the/th/in/"a b"/
        # "love st"/sh/aveng — at 0.001-0.2 s instead of 0.25-2.8 s.
        # When the index is absent or the MATCH cannot run, the scan
        # above answers instead, exactly as before.
        if not _has_table(conn, "cat_works_fts"):
            return _prefix_rows_scan(norm)
        tokens = norm.split()
        fts = " ".join(f'"{token}"*' for token in tokens if token)
        if not fts:
            return _prefix_rows_scan(norm)
        try:
            rows = conn.execute(
                f"""
                SELECT w.id, w.title, w.year, w.work_type, w.poster_url, w.max_resolution
                FROM cat_works w JOIN cat_works_fts f ON f.rowid = w.id
                WHERE {where} AND f.cat_works_fts MATCH :fts
                """, {"fts": fts}).fetchall()
        except sqlite3.OperationalError:
            return _prefix_rows_scan(norm)
        keep = []
        for row in rows:
            title_norm = normalize_text(row["title"] or "")
            if title_norm.startswith(norm):
                year = row["year"]
                keep.append((len(title_norm),
                             -(year if isinstance(year, (int, float)) else 0),
                             row["id"], row))
        keep.sort(key=lambda item: (item[0], item[1], item[2]))
        return [item[3] for item in keep[:limit]]

    rows = _prefix_rows(query_norm)
    corrected_query = None
    if not rows:
        correction = did_you_mean.suggest_correction(conn, q)
        if correction is not None:
            corrected_norm = normalize_text(correction["query"])
            if corrected_norm != query_norm and len(corrected_norm) >= 2:
                rows = _prefix_rows(corrected_norm)
                if rows:
                    corrected_query = correction["query"]
    result = {
        "ok": True,
        "query": q,
        "normalized": query_norm,
        "items": [{"id": row["id"], "title": row["title"], "year": row["year"],
                   "work_type": row["work_type"], "poster_url": row["poster_url"],
                   "quality_max": row["max_resolution"]} for row in rows],
        "count": len(rows),
        "adult_included": bool(include_adult),
    }
    if corrected_query is not None:
        result["did_you_mean"] = corrected_query
    return result


# ── work detail ──────────────────────────────────────────────────────────────

def _resolve_work(conn, *, work_id=None, work_key=None, slug=None, url=None):
    """Address a work by numeric id, work_key ('imdb:tt..' / 'tmdb:..' / 'movie:..'),
    page slug or full page URL. Returns the cat_works row or None. Never raises.
    """
    if work_id not in (None, ""):
        text = str(work_id).strip()
        row = conn.execute(
            ("SELECT * FROM cat_works WHERE id = ?" if text.isdigit()
             else "SELECT * FROM cat_works WHERE work_key = ?"),
            (int(text) if text.isdigit() else text,)).fetchone()
        if row:
            return row
    if work_key not in (None, ""):
        row = conn.execute("SELECT * FROM cat_works WHERE work_key = ?",
                           (str(work_key).strip(),)).fetchone()
        if row:
            return row
    for candidate in (slug, url):
        if candidate in (None, ""):
            continue
        text = str(candidate).strip()
        # An exact page URL is the cheap, unambiguous case; a bare slug is matched on
        # the trailing path segment, shortest page URL first, so a category or index
        # page can never shadow the real post. `cat_works` has no slug column, so the
        # only durable place a slug exists is the tail of `cat_work_sites.page_url` —
        # tried with and without the trailing slash production scrapers keep adding.
        row = conn.execute(
            "SELECT w.* FROM cat_works w JOIN cat_work_sites s ON s.work_id = w.id"
            " WHERE s.page_url = ? OR s.page_url = ? LIMIT 1",
            (text, text.rstrip("/") + "/")).fetchone()
        if row is None:
            tail = "/" + text.strip("/")
            row = conn.execute(
                "SELECT w.* FROM cat_works w JOIN cat_work_sites s ON s.work_id = w.id"
                " WHERE s.page_url LIKE ? OR s.page_url LIKE ?"
                " ORDER BY LENGTH(s.page_url) LIMIT 1",
                (f"%{tail}", f"%{tail}/")).fetchone()
        if row:
            return row
        if text.isdigit():
            row = conn.execute("SELECT * FROM cat_works WHERE id = ?",
                               (int(text),)).fetchone()
            if row:
                return row
    return None


#: Detail payload cap (One Piece detail 504, 2026-11-17): a v2 work
#: detail carries at most this many prints. A big work's answer used
#: to ship every print twice — `prints` plus `print_groups` re-prints
#: them with their links — 26.2 MB for One Piece. `release_rows`
#: arrive best-first (quality_score DESC), so the kept prints are the
#: best prints; `print_total` / `prints_truncated` say how many there
#: really are. The route passes the cap; internal callers
#: (`season_detail`, tests) leave it off and keep the whole answer.
DETAIL_MAX_PRINTS = 1000


def _annotate_print_verification(conn, prints, *, now: float | None = None) -> None:
    """R2 (2026-11-18): stamp each print in `prints` with a
    `verification` field — the verified-only top rung, as data.

    Per print: {"state": "verified"|"checking"|"unavailable",
    "verified_at": <epoch float of the freshest banked resolution, or
    None>}. "verified" means at least one playable copy holds a FRESH
    banked resolution (the same rule
    `api_v2._release_has_verified_candidate` answers, batched here over
    the whole work instead of once per print); "checking" means
    playable copies exist but none is fresh — the rung is being
    verified, never hidden; "unavailable" means no playable copy at
    all. `playable` is untouched: a cold title still plays through the
    walk's fallback, exactly as before.

    Two batched reads: cat_links for the print ids (filtered in Python
    with `_link_playable`, the same rule the link view's `playable`
    uses), then resolved_cache for those ledger ids with
    `lookup_cache(want="watch")` acceptance (kind file/playlist,
    fail_count < 3, not ip_bound, reverify_after > now) plus the 600 s
    freshness window on resolved_at. Fail-open: any error leaves the
    prints unannotated (never fabricate a verdict).
    """
    import resolved_cache
    import serve_verify
    if not prints:
        return
    try:
        moment = time.time() if now is None else float(now)
        ids = [int(p["release_id"]) for p in prints]
        marks = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT release_id, ledger_link_id, kind, url, final_url,"
            f" playability, state FROM cat_links"
            f" WHERE release_id IN ({marks})", ids).fetchall()
    except Exception:      # noqa: BLE001 — fail-open: no annotation
        return
    playable_by_release: dict[int, list[int]] = {}
    for row in rows:
        try:
            ledger_id = row["ledger_link_id"]
            if ledger_id is None:
                continue
            # Playable-unify (Doraemon 2026, 2026-12-01): the same one rule
            # the link view's `playable` uses — an embed must not earn a
            # verified stamp for a rung it can never play.
            if not _link_playable(row):
                continue
        except (TypeError, ValueError, KeyError, IndexError):
            continue
        playable_by_release.setdefault(
            int(row["release_id"]), []).append(int(ledger_id))
    # The cache read degrades on its own: a missing or unreadable
    # resolved_cache means "nothing fresh" (checking), never a reason
    # to blank the annotation the ledger read already earned.
    # G3 (§3.1): the cache lives in the ops file — read it through an
    # ops connection derived from this ledger connection.
    fresh_at: dict[int, float] = {}
    try:
        import ops_db

        ledger_ids = [lid for lids in playable_by_release.values()
                      for lid in lids]
        if ledger_ids:
            cache_marks = ", ".join("?" for _ in ledger_ids)
            with ops_db.ops_read(ledger_conn=conn) as ops_conn:
                cache_rows = ops_conn.execute(
                    f"SELECT link_id, resolved_at FROM resolved_cache"
                    f" WHERE link_id IN ({cache_marks})"
                    f" AND reverify_after > ? AND fail_count < ?"
                    f" AND kind IN ('file', 'playlist')"
                    f" AND (ip_bound IS NULL OR ip_bound = 0)",
                    (*ledger_ids, moment,
                     resolved_cache.MAX_FAIL_COUNT)).fetchall()
            for row in cache_rows:
                try:
                    resolved_at = float(row["resolved_at"])
                except (TypeError, ValueError):
                    continue
                if 0 <= moment - resolved_at <= serve_verify.VERIFIED_FRESHNESS_S:
                    lid = int(row["link_id"])
                    if lid not in fresh_at or resolved_at > fresh_at[lid]:
                        fresh_at[lid] = resolved_at
    except Exception:      # noqa: BLE001 — fail-open: nothing fresh
        fresh_at = {}
    for p in prints:
        rid = int(p["release_id"])
        lids = playable_by_release.get(rid, [])
        if not lids:
            p["verification"] = {"state": "unavailable",
                                 "verified_at": None}
            continue
        fresh = [fresh_at[lid] for lid in lids if lid in fresh_at]
        if fresh:
            p["verification"] = {"state": "verified",
                                 "verified_at": max(fresh)}
        else:
            p["verification"] = {"state": "checking",
                                 "verified_at": None}


def _print_scope(print_view: dict) -> tuple:
    """The (season, episode) scope one print stands for — the v1 ladder rule.

    A series must not offer S02E05's 1080p copy when the user is playing
    S01E01, so prints merge only inside their own scope, exactly as
    `viewer._option_groups` groups legacy releases by their (season,
    episode). A movie print is whole-work scope (None, None). A range
    print keeps its range as its scope (never a single episode inside
    it); a season pack is its season's scope; a parts print is its own
    part; an unresolvable coverage is its own scope so it can never
    lend its band to another episode.
    """
    coverage = print_view.get("coverage") or {}
    season = coverage.get("season_number")
    kind = str(coverage.get("type") or "")
    first = coverage.get("episode_first")
    last = coverage.get("episode_last")
    if kind == "whole_work":
        return (None, None)
    if kind == "single_episode":
        return (season, first)
    if kind == "episode_range":
        return (season, f"range:{first}-{last}")
    if kind == "season_pack":
        return (season, None)
    if kind == "parts":
        return (season, f"part:{coverage.get('part_number')}")
    return (season, f"unresolved:{print_view.get('release_id')}")


def _fresh_verified_at(conn, ledger_ids, *, now: float | None = None) -> dict:
    """{ledger link id: resolved_at} for fresh banked resolutions only.

    The same acceptance `_annotate_print_verification` applies per print:
    a `resolved_cache` row the re-verify clock still honours
    (`reverify_after` in the future), under the failure cap, for a file
    or playlist, not IP-bound, resolved inside the 600 s freshness
    window. Fail-open: any error answers {} (no stamp), never a guess.
    """
    import ops_db
    import resolved_cache
    import serve_verify
    import time as _time
    moment = _time.time() if now is None else float(now)
    ids = [int(lid) for lid in (ledger_ids or []) if lid is not None]
    if not ids:
        return {}
    try:
        marks = ", ".join("?" for _ in ids)
        # G3 (§3.1): the cache lives in the ops file — read it through
        # an ops connection derived from this ledger connection.
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            rows = ops_conn.execute(
                f"SELECT link_id, resolved_at FROM resolved_cache"
                f" WHERE link_id IN ({marks})"
                f" AND reverify_after > ? AND fail_count < ?"
                f" AND kind IN ('file', 'playlist')"
                f" AND (ip_bound IS NULL OR ip_bound = 0)",
                (*ids, moment, resolved_cache.MAX_FAIL_COUNT)).fetchall()
    except Exception:      # noqa: BLE001 — fail-open: nothing fresh
        return {}
    fresh: dict[int, float] = {}
    for row in rows:
        try:
            resolved_at = float(row["resolved_at"])
        except (TypeError, ValueError):
            continue
        if 0 <= moment - resolved_at <= serve_verify.VERIFIED_FRESHNESS_S:
            lid = int(row["link_id"])
            if lid not in fresh or resolved_at > fresh[lid]:
                fresh[lid] = resolved_at
    return fresh


def _annotate_tier_verified_at(conn, tiers, *, now: float | None = None) -> None:
    """Stamp each merged tier's winner link with its own `verified_at`.

    The stamp is the v1 ladder's meaning (redact `ladder_link`): the epoch
    second the SERVED link was last verified playable — a fresh banked
    resolution for that link's ledger id, never its print's freshest copy.
    A winner with no fresh banked resolution carries None (the app treats
    a missing stamp as unverified and re-asks); a winner with no ledger id
    has no pressable handle and likewise carries None. The winner dicts
    are copied first, so the stamp never leaks into the print's own link
    list or the play bundle's candidate list.
    """
    winners = [tier.get("link") for tier in tiers if tier.get("link")]
    cat_ids = [link.get("link_id") for link in winners
               if link.get("link_id") is not None]
    ledger_by_cat: dict[int, int] = {}
    if cat_ids:
        try:
            marks = ", ".join("?" for _ in cat_ids)
            for row in conn.execute(
                    f"SELECT id, ledger_link_id FROM cat_links"
                    f" WHERE id IN ({marks})", cat_ids).fetchall():
                if row["ledger_link_id"] is not None:
                    ledger_by_cat[int(row["id"])] = int(row["ledger_link_id"])
        except Exception:      # noqa: BLE001 — fail-open: no stamps
            ledger_by_cat = {}
    fresh = _fresh_verified_at(
        conn, list(ledger_by_cat.values()), now=now) if ledger_by_cat else {}
    for link in winners:
        ledger_id = ledger_by_cat.get(int(link["link_id"])) \
            if link.get("link_id") is not None else None
        link["verified_at"] = fresh.get(ledger_id) if ledger_id else None


def _repair_dead_ladder_winners(conn, tier_list, *, now: float | None = None) -> None:
    """Promote an unfailed copy over a negative-cached band winner.

    The merged ladder picks each band's winner by static rank/score
    (`tiers.for_release` / `tiers.merge`) and never consults the
    negative cache, so a link the resolver just failed can win its
    band while an unfailed copy of the same band sits in the tier's
    backups. The play route then 409s (`_press_has_live_tier` only
    validates the winner's release) even though the walk already
    found a print that plays — live 2026-12-08: Inception's 1080p
    winner was a dl link fresh-failed at 00:17 PKT while the
    themoviebox copy of a sibling 1080p print was unfailed, so
    /play answered 409 while /prepare served 1080p.

    This runs on the merged tiers, after `tiers.merge` and before
    the annotate loop that pops `backups` into `backup_handles`:
    a tier whose winner is known-dead (a fresh failure at the
    current resolver version — the same law
    `api_v2._release_has_unfailed_candidate` applies) hands its
    crown to the best-scoring unfailed backup in the same band,
    and the backups re-order so known-dead copies sort last (the
    same "known-dead last" order `play_bundle` uses for its
    failover list). A tier with no unfailed backup is left exactly
    as it is — the band really is dead, and the 409 stays honest.
    The tier's `playable`/`mode` never changes: a play tier's
    backups are already playable-only, and a download_only tier
    has no playable copy to promote, so the swap is winner-only.

    Why here and not in `tiers`: the ladder functions are pure
    and static — they rank projected link dicts with no database
    behind them — while the negative cache lives in the ledger
    (`download_sources.last_failed_at` / `failure_resolver_v`),
    which only this module's connection can read. v1's
    `_option_groups` calls `tiers` directly and is intentionally
    untouched: the v2 merged ladder (play + detail Quality Sheet)
    is the surface this repairs.

    Fail-open throughout: a link with no ledger id, an unreadable
    ledger, or any read error leaves the tiers exactly as merged —
    a cold title (no evidence anywhere) behaves as before.
    """
    # Imported where it is used, like `fast_fetch` in `api_v2`:
    # `catalog_api` must not import the resolver at module level, and
    # the TTL/version are the resolver's constants to own.
    import fast_fetch
    moment = now if now is not None else time.time()
    links = []
    for tier in tier_list or []:
        link = tier.get("link")
        if link is not None:
            links.append(link)
        for backup in tier.get("backups") or []:
            if backup is not None:
                links.append(backup)
    cat_ids = [link.get("link_id") for link in links
               if link.get("link_id") is not None]
    if not cat_ids:
        return
    try:
        marks = ", ".join("?" for _ in cat_ids)
        ledger_by_cat: dict[int, int] = {}
        for row in conn.execute(
                f"SELECT id, ledger_link_id FROM cat_links"
                f" WHERE id IN ({marks})", cat_ids).fetchall():
            if row["ledger_link_id"] is not None:
                ledger_by_cat[int(row["id"])] = int(row["ledger_link_id"])
    except Exception:      # noqa: BLE001 — fail-open: no repair
        return
    if not ledger_by_cat:
        return
    try:
        marks = ", ".join("?" for _ in ledger_by_cat.values())
        failures = {}
        for row in conn.execute(
                f"SELECT id, last_failed_at, failure_resolver_v"
                f" FROM download_sources WHERE id IN ({marks})",
                list(ledger_by_cat.values())).fetchall():
            failures[int(row["id"])] = row
    except Exception:      # noqa: BLE001 — fail-open: no repair
        return

    def _known_dead(link) -> bool:
        ledger_id = ledger_by_cat.get(int(link["link_id"])) \
            if link.get("link_id") is not None else None
        if ledger_id is None:
            return False
        row = failures.get(ledger_id)
        if row is None:
            return False
        failed_at = row["last_failed_at"]
        if failed_at is None:
            return False
        try:
            failed_age = moment - float(failed_at)
        except (TypeError, ValueError):
            return False
        if failed_age >= fast_fetch.NEGATIVE_CACHE_TTL_SECONDS:
            return False
        failed_v = row["failure_resolver_v"]
        try:
            failed_v = int(failed_v) if failed_v is not None else 0
        except (TypeError, ValueError):
            failed_v = 0
        return failed_v >= fast_fetch.RESOLVER_VERSION

    for tier in tier_list or []:
        winner = tier.get("link")
        if winner is None or not _known_dead(winner):
            continue
        backups = [item for item in (tier.get("backups") or [])
                   if item is not None]
        unfailed = [item for item in backups if not _known_dead(item)]
        if not unfailed:
            continue
        promoted = unfailed[0]
        rest = unfailed[1:] + [item for item in backups if _known_dead(item)] + [winner]
        rest_scores = tiers.score_batch(rest, tier["band"])
        rest = [item for _value, item in sorted(
            zip(rest_scores, rest),
            key=lambda pair: (_known_dead(pair[1]), -pair[0],
                              str(pair[1].get("stream_id") or "")))]
        tier["link"] = promoted
        tier["backups"] = rest


def merged_ladder_for_prints(conn, prints, *, mega_decrypt: bool = False,
                             gated_bands=(), preferred_audio=(),
                             now: float | None = None) -> dict:
    """One merged quality ladder for exactly these prints (2-button Phase 2).

    Each print's copies collapse to one winner per band through
    `tiers.for_release`, then `tiers.merge` folds same-band prints into
    one row per quality — the same two calls v1's `_option_groups`
    makes, so the v2 ladder and the v1 ladder cannot disagree about a
    band. The caller names the prints: the /play route passes the walk's
    candidate prints (capped at 5); the detail builder passes one scope's
    prints (see `merged_ladders_by_scope`).

    Every tier carries what the detail Quality Sheet and the in-player
    switch need, and nothing the client must not see: `gated` (this
    band is premium for this caller — the band list is the caller's, so
    a VIP or operator caller passes () and nothing is gated),
    `alternates_count` (copies folded into the row, minus the winner —
    the silent failover pool stays handles-only in `backup_handles`),
    `download_url` (our own `/api/v1/download` template for the winner
    handle, None when the winner has no pressable handle), and
    `verified_at` on the winner link (a fresh banked resolution for
    that link, else None). Tiers sort free before gated, preferred
    audio first inside each class, best band first; `auto` is the best
    playable free tier, in the `play_bundle` shape
    (`{"band", "playable"}`), or None when no free tier plays.
    """
    wanted_audio = {str(a).strip().lower()
                    for a in (preferred_audio or []) if str(a).strip()}
    gated = set(gated_bands or ())
    ladders = []
    for print_view in prints or []:
        ladder = tiers.for_release(
            {"quality": print_view.get("resolution")
             or print_view.get("quality_label"),
             "codec": print_view.get("codec"),
             "size": print_view.get("size_bytes")},
            _sort_links(list(print_view.get("links") or [])),
            mega_decrypt=mega_decrypt)
        if ladder["tiers"]:
            ladders.append(ladder)
    if not ladders:
        return {"tiers": [], "auto": None, "download_only_bands": []}
    merged = tiers.merge(ladders, mega_decrypt=mega_decrypt)
    # A known-dead link must never win a band while an unfailed copy of
    # the same band exists (see `_repair_dead_ladder_winners`): the
    # static merge cannot see the negative cache, so the repair runs
    # here, before the annotate loop pops `backups` into handles.
    _repair_dead_ladder_winners(conn, merged["tiers"], now=now)
    for tier in merged["tiers"]:
        # Copy the winner: the stamp below must not mutate the print's
        # own link list or the play bundle's candidates, which share
        # this dict.
        if tier.get("link") is not None:
            tier["link"] = dict(tier["link"])
        tier["gated"] = tier["band"] in gated
        tier["preferred_audio"] = bool(
            wanted_audio and any(
                str(lang).strip().lower() in wanted_audio
                for lang in tier.get("audio_languages") or []))
        tier["alternates_count"] = max(int(tier.get("copies") or 0) - 1, 0)
        stream_id = (tier.get("link") or {}).get("stream_id")
        tier["download_url"] = (
            f"/api/v1/download?id={stream_id}" if stream_id else None)
        backups = tier.pop("backups", None) or []
        tier["backup_handles"] = [str(item["stream_id"]) for item in backups
                                  if item.get("stream_id")]
    _annotate_tier_verified_at(conn, merged["tiers"], now=now)
    merged["tiers"].sort(key=lambda tier: (
        bool(tier.get("gated")), not bool(tier.get("preferred_audio")),
        tiers.band_rank(tier["band"])))
    playable_free = [tier for tier in merged["tiers"]
                     if tier.get("playable") and not tier.get("gated")]
    if playable_free:
        best = max(playable_free, key=lambda tier: (
            bool(tier.get("preferred_audio")),
            tiers.score_batch([tier["link"]], tier["band"])[0],
            -tiers.band_rank(tier["band"])))
        auto = {"band": best["band"], "playable": True}
    else:
        auto = None
    return {"tiers": merged["tiers"], "auto": auto,
            "download_only_bands": merged["download_only_bands"]}


def merged_ladders_by_scope(conn, prints, *, mega_decrypt: bool = False,
                            gated_bands=(), preferred_audio=(),
                            now: float | None = None) -> list:
    """One merged ladder per (season, episode) scope (2-button Phase 2).

    The v2 detail answer: a movie is one scope, a series episode is its
    own scope, a season pack is its season's scope — the same grouping
    v1's `_option_groups` returns, so the app reads one shape on both
    paths. Groups sort in viewing order (`tiers.scope_sort_key`).
    Scopes whose prints hold no ladder (every copy quarantined) are
    skipped, never served empty.
    """
    by_scope: dict[tuple, list] = {}
    for print_view in prints or []:
        by_scope.setdefault(_print_scope(print_view), []).append(print_view)
    groups = []
    for (season, episode), scope_prints in by_scope.items():
        ladder = merged_ladder_for_prints(
            conn, scope_prints, mega_decrypt=mega_decrypt,
            gated_bands=gated_bands, preferred_audio=preferred_audio,
            now=now)
        if not ladder["tiers"]:
            continue
        groups.append({"season": season, "episode": episode, **ladder})
    groups.sort(key=lambda group: tiers.scope_sort_key(
        group["season"], group["episode"]))
    return groups


def _season_artwork_for_post(conn, post_id: int) -> list:
    """Season posters and episode stills for one v1 post, as the app consumes them.

    The same rows `viewer._season_artwork` serves on the v1 detail, read the
    same way: only URLs that already sit on a third-party art CDN are
    emitted (`redact.public_image_value` — these rows are never routed
    through `/api/v1/art`, so a scraped-site image URL is dropped rather
    than leaked). A missing table is an honest empty list. Kept separate
    from the viewer copy because this module cannot import it (`viewer`
    imports this module).

    One shape difference from the v1 rows: the image rides under `src`,
    not `url` — `url` is in `redact.PROVENANCE`, so the `@public_edge`
    net on `work_detail` would strip it from the answer before it left
    the box. `src` is the v2 image vocabulary already (`_images` serves
    `{src, kind, index}`), so the app reads it the same way.
    """
    try:
        rows = conn.execute(
            "SELECT kind, season_number, episode_number, url FROM post_artwork "
            "WHERE post_id = ? "
            "ORDER BY season_number, CASE kind WHEN 'season_poster' THEN 0 ELSE 1 END, "
            "episode_number",
            (post_id,),
        ).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for row in rows:
        url = redact.public_image_value(row["url"])
        if url is None:
            continue
        out.append({
            "kind": row["kind"],
            "season": int(row["season_number"] or 0),
            "episode": int(row["episode_number"] or 0),
            "src": url,
        })
    return out


def _v1_bridge_for_work(conn, work: dict, *, include_adult: bool = False) -> dict:
    """The v1 post behind one work: its id, cast list and season artwork.

    Fix 7 (detail v2, 3 calls -> 1, Dec 2026): the app used to pay two
    extra round-trips per v2 detail open — `GET /api/v1/posts?work_ref=…`
    to name the work's v1 post, then `GET /api/v1/posts/{id}` to read the
    cast + season artwork off it — because the v2 projection carries
    neither. Both answers are already on this connection (the v2 route
    serves the same database the v1 routes read), so the detail embeds
    them and the app skips the bridge when they are present.

    `v1_post_id` mirrors the bridge's pick (`viewer._resolve_work_ref`:
    the highest-id post the work key names), with one cheap substitution:
    the family-key branch (`movie|series:title:year`) would need a
    normalized-title UDF scan of `posts` (~1.4 s on a 225k catalog), so
    it reads the folded posts from `cat_work_sites` instead — the highest
    post id folded into this work. The `imdb:` / `tmdb:` branches are the
    bridge's own indexed lookups, with the same public-visibility clause
    the bridge applies (an operator call passes `include_adult=True` and
    skips it, exactly as the v2 detail's own adult gate does). A work
    with no post behind it — or a database without the tables — answers
    nulls, and the app falls back to the bridge: this never fails the
    detail. `cast_names` is `posts.cast_names` verbatim, the same string
    the v1 detail serves.
    """
    post_id = None
    cast_names = None
    season_artwork: list = []
    try:
        key = str(work.get("work_key") or "")
        if key.startswith("imdb:") or key.startswith("tmdb:"):
            column = "imdb_id" if key.startswith("imdb:") else "tmdb_id"
            value = key.split(":", 1)[1]
            if value:
                if include_adult:
                    row = conn.execute(
                        f"SELECT id FROM posts WHERE {column} = ?"
                        " ORDER BY id DESC LIMIT 1",
                        (value,)).fetchone()
                else:
                    vis = redact.post_visibility_clause(conn, "p")
                    row = conn.execute(
                        f"SELECT p.id FROM posts p WHERE {vis}"
                        f" AND p.{column} = ? ORDER BY p.id DESC LIMIT 1",
                        (value,)).fetchone()
                post_id = int(row[0]) if row is not None else None
        elif _has_table(conn, "cat_work_sites"):
            row = conn.execute(
                "SELECT MAX(post_id) FROM cat_work_sites WHERE work_id = ?",
                (int(work["id"]),)).fetchone()
            post_id = int(row[0]) if row is not None and row[0] is not None else None
        if post_id:
            row = conn.execute(
                "SELECT cast_names FROM posts WHERE id = ?", (post_id,)).fetchone()
            cast_names = row[0] if row is not None else None
            season_artwork = _season_artwork_for_post(conn, post_id)
    except sqlite3.Error:
        return {"v1_post_id": None, "cast_names": None, "season_artwork": []}
    return {"v1_post_id": post_id, "cast_names": cast_names,
            "season_artwork": season_artwork}


@public_edge
def work_detail(conn, *, work_id=None, work_key=None, slug=None, url=None,
                include_adult=False, fields=None, include_provenance=False,
                max_prints: int | None = None, gated_bands=(),
                include_v1_bridge: bool = True) -> dict:
    """The full nested catalog answer for one work.

    Shape: identity (imdb/tmdb/tvdb + aliases), seasons -> episodes
    (each with `absolute_number`, `best_release_id`, `quality_options`, covering
    prints), `episode_guide` (one totals-only row per season — season number
    + episode total, from `cat_episodes`, never an enumeration past the
    120-episode guard), parts (from `cat_parts` when the projector fills it,
    otherwise inferred from print labels and explicitly marked `inferred`),
    `print_groups` with `coverage_type` and every print's links ordered by
    `rank_score`, entitlement, availability, and flags (`identity_suspect` is
    surfaced, never silently merged).

    2-button Phase 2: `quality_ladder` (also under the v1 name
    `option_groups`) is one merged ladder per (season, episode) scope —
    the same shape v1's `_option_groups` returns, so the app reads one
    shape on both paths — and `work.best_quality` is the work's best
    band, derived from `max_resolution` via `tiers.band_of` (a derived
    field, never a stored column). `gated_bands` names the bands that
    are premium for this caller (the route passes the gate bands when
    the gate is on and the caller is neither VIP nor operator, else
    ()); a gated tier still travels, marked, so the sheet can offer the
    VIP upsell instead of hiding the band.

    Which site a title came from, and the page it was scraped from, are not part of
    this shape: `include_provenance=True` (operator port only) puts them back under
    `provenance`. A public caller has no way to ask for that key.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    work_row = _resolve_work(conn, work_id=work_id, work_key=work_key, slug=slug, url=url)
    if work_row is None:
        return _not_found(_NOT_FOUND_WORK)
    work = _as_dict(work_row)
    wid = int(work["id"])
    if not include_adult and (int(work.get("is_18_plus") or 0)
                              or is_denylisted(conn, wid)):
        return _not_found(_NOT_FOUND_WORK)
    if not serve_gate.work_is_shown(conn, wid, include_adult=include_adult):
        return _not_found(_NOT_FOUND_WORK)

    release_rows = conn.execute(
        "SELECT * FROM cat_releases WHERE work_id = ?"
        " ORDER BY quality_score DESC, official_print DESC, id ASC", (wid,)).fetchall()
    print_total = len(release_rows)
    prints_truncated = bool(max_prints is not None
                            and len(release_rows) > max_prints)
    if prints_truncated:
        # Cap before the link fetch: `_ordered_links` reads every link
        # of every release handed to it, so capping here is what bounds
        # the work, not just the bytes.
        release_rows = release_rows[:max_prints]
    release_ids = [row["id"] for row in release_rows]
    links_by_release = _ordered_links(conn, release_ids)
    prints = [_print_view(conn, row, links_by_release, work.get("title"))
              for row in release_rows]
    # R2 (2026-11-18): the verified-only top rung, as data — each print
    # carries whether a copy was just verified live. Fail-open: the
    # annotation never breaks the detail answer.
    _annotate_print_verification(conn, prints)
    # 2-button Phase 2: one merged ladder per scope, over the same capped
    # prints the detail already ships.
    quality_ladder = merged_ladders_by_scope(
        conn, prints, gated_bands=gated_bands)
    print_index = {p["release_id"]: p for p in prints}
    if prints_truncated:
        link_total = conn.execute(
            "SELECT COUNT(*) FROM cat_links WHERE release_id IN "
            "(SELECT id FROM cat_releases WHERE work_id = ?)",
            (wid,)).fetchone()[0]
    else:
        link_total = None

    episodes_by_season: dict[int, list[dict]] = {}
    covering_by_episode: dict[int, list[int]] = {}
    ep_rows = conn.execute(
        """
        SELECT e.*, s.number AS season_number FROM cat_episodes e
        JOIN cat_seasons s ON s.id = e.season_id WHERE e.work_id = ?
        ORDER BY s.number, e.number
        """, (wid,)).fetchall()
    materialised = conn.execute(
        """
        SELECT re.episode_id, re.release_id, re.ordinal, re.offset_seconds, re.chapter_title
        FROM cat_release_episodes re JOIN cat_episodes e ON e.id = re.episode_id
        WHERE e.work_id = ? ORDER BY re.episode_id, re.ordinal
        """, (wid,)).fetchall()
    for row in materialised:
        covering_by_episode.setdefault(row["episode_id"], []).append(row["release_id"])

    for row in ep_rows:
        ep = _as_dict(row)
        covers = covering_by_episode.get(ep["id"], [])
        quality_options = sorted({print_index[cid]["resolution"] for cid in covers
                                  if cid in print_index}, reverse=True)
        episodes_by_season.setdefault(int(ep.get("season_number") or 0), []).append({
            "id": ep["id"],
            "number": ep["number"],
            "absolute_number": ep["absolute_number"],
            "season_number": ep.get("season_number"),
            "title": ep.get("title"),
            "air_date": ep.get("air_date"),
            "runtime_minutes": ep.get("runtime_minutes"),
            "best_release_id": ep.get("best_release_id"),
            "print_ids": sorted(set(covers)),
            "print_labels": [print_index[cid]["print_label"] for cid in sorted(set(covers))
                             if cid in print_index],
            "quality_options": quality_options,
            "print_count": len(set(covers)),
        })

    season_rows = conn.execute(
        "SELECT * FROM cat_seasons WHERE work_id = ? ORDER BY number", (wid,)).fetchall()
    seasons = []
    for row in season_rows:
        season = _as_dict(row)
        number = int(season["number"])
        # Derived, never stored: the served per-season total is the
        # enumerated `cat_episodes` rows. The stored `cat_seasons`
        # value is a projector cache that can go stale; the guide's own
        # comment and the work_detail docstring already promise the
        # `cat_episodes` total, and this is what makes that true.
        enumerated = len(episodes_by_season.get(number, []))
        seasons.append({
            "id": season["id"],
            "number": number,
            "season_type": season.get("season_type"),
            "title": season.get("title"),
            "episode_count": enumerated,
            "enumerated_episode_count": enumerated,
            "episodes": episodes_by_season.get(number, []),
            "print_ids": sorted({p["release_id"] for p in prints
                                 if p["coverage"]["season_number"] == number}),
            # A season with no enumerated episodes but a season_pack print is real
            # and playable — do not report it as empty.
            "pack_only": (not episodes_by_season.get(number, [])) and any(
                p["coverage"]["season_number"] == number
                and p["coverage"]["type"] in ("season_pack", "episode_range") for p in prints),
        })

    # B2 (2026-11-19): the per-season guide — a totals-only projection of
    # `seasons` above, one row per season: its number and its episode total
    # from `cat_episodes`. The detail caps prints at `max_prints` (1,000)
    # but never seasons, so a capped title's later seasons are already in
    # `seasons` — the guide is the light view of them the app renders
    # from, so the screen shows the true season count and true per-season
    # totals instead of whatever the first 1,000 releases imply. The
    # total is a number, never an enumeration: spans past
    # MAX_ENUMERATED_EPISODES materialise nothing, so such a season
    # reports 0 with `pack_only` true and its pack print still stands for
    # it. Purely additive — no existing key changes shape.
    #
    # `pack_only` here reads the whole release list, not the capped
    # `prints` the `seasons[]` entry reads: a season whose pack fell past
    # the cap is still a pack season, and the guide is the one place that
    # must say so (the app renders it as "Full season", not "0 episodes").
    pack_seasons = {row[0] for row in conn.execute(
        "SELECT DISTINCT season_number FROM cat_releases WHERE work_id = ?"
        " AND coverage_type IN ('season_pack', 'episode_range')"
        " AND season_number IS NOT NULL", (wid,)).fetchall()}
    episode_guide = [{
        "season": season["number"],
        "episode_count": season.get("episode_count") or 0,
        "enumerated_episode_count": season.get("enumerated_episode_count") or 0,
        "pack_only": (not season["episodes"]) and season["number"] in pack_seasons,
    } for season in seasons]

    # Derived season counts for the work header (see `_season_derivation`):
    # the regular-season span, the seasons present, and the gaps in 1..span.
    derived_season_count, season_numbers, seasons_missing = _season_derivation(
        [s["number"] for s in seasons])

    parts = _parts_for_work(conn, work, prints)
    alias_rows = conn.execute(
        "SELECT alias, locale, source_site, kind FROM cat_work_aliases WHERE work_id = ?"
        " ORDER BY alias", (wid,)).fetchall()
    aliases = [{"alias": redact.scrub_text(row["alias"]), "locale": row["locale"],
                "kind": row["kind"]} for row in alias_rows]
    reviews = conn.execute(
        "SELECT id, kind, release_id, page_url, detail, raised_at FROM cat_review_queue"
        " WHERE work_id = ? AND resolved_at IS NULL ORDER BY id", (wid,)).fetchall()
    entitlements = conn.execute(
        "SELECT * FROM cat_entitlements WHERE work_id = ?"
        " ORDER BY (release_id IS NOT NULL), id", (wid,)).fetchall()

    streamable = [p for p in prints if (p["counts"]["streamable"] or 0) > 0]
    downloadable = [p for p in prints if (p["counts"]["downloadable"] or 0) > 0]
    # `unavailable` means "every link we recorded is dead", never "hide it": the work
    # stays listed with its prints and dead links so healing is auditable (§6 row 13).
    all_links = [link for p in prints for link in p["links"]]
    dead_only = bool(all_links) and all(link["dead"] for link in all_links)

    # Fix 7 (detail v2, 3 calls -> 1): the v1 bridge, embedded — the v1 post
    # id (what Room favorites/history and the adult ledger key on), the
    # cast list and the season artwork the app used to fetch with two extra
    # calls. Fail-open: nulls here only cost the app its old bridge calls.
    # `season_detail` reuses this builder and drops the bridge, so it opts
    # out rather than paying the two lookups for keys it never serves.
    v1_bridge = (_v1_bridge_for_work(conn, work, include_adult=include_adult)
                 if include_v1_bridge else
                 {"v1_post_id": None, "cast_names": None, "season_artwork": []})

    payload = {
        "ok": True,
        "work": {
            "id": work["id"],
            "work_ref": _work_ref_for(work),
            "title": redact.scrub_text(work["title"]),
            "original_title": _text(work.get("original_title")),
            "year": work.get("year"),
            "work_type": work.get("work_type"),
            "animated": bool(work.get("is_animated")),
            "synopsis": work.get("synopsis"),
            # Dev-cleanup (2026-11-18): same placeholder / genre rules as
            # the browse item above — one rule for every work view.
            **_cleaned_work_fields([work])[0],
            "rating": work.get("imdb_rating"),
            "runtime_minutes": work.get("runtime_minutes"),
            "images": _images(work),
            "site_count": work.get("site_count"),
            # True total before the cap: a capped work still reports how
            # many prints it really has.
            "print_count": print_total,
            # Derived, never stored: the episode total is the enumerated
            # `cat_episodes` rows across every season row (specials
            # included — the projector's stored total counts them the
            # same way), and the season count is the regular-season span
            # from `_season_derivation`, so a work holding only season 2
            # reports 2 seasons with season 1 missing instead of "1
            # season" above a "Season 2" section. The stored
            # `cat_works.episode_count` is a projector cache that can go
            # stale; it is never served any more.
            "episode_count": sum(s["enumerated_episode_count"] for s in seasons),
            "season_count": derived_season_count,
            "season_numbers": season_numbers,
            "seasons_missing": seasons_missing,
            "quality_max": work.get("max_resolution") or "unknown",
            "best_quality": tiers.band_of(work.get("max_resolution")),
            "best_quality_score": work.get("best_quality_score"),
            "first_seen_at": work.get("first_seen_at"),
            "updated_at": work.get("updated_at"),
            "source_rev": work.get("source_rev"),
        },
        "identity": {
            "imdb_id": work.get("imdb_id"),
            "tmdb_id": work.get("tmdb_id"),
            "tvdb_id": work.get("tvdb_id"),
            "work_type": work.get("work_type"),
            "title_variants": aliases,
        },
        "seasons": seasons,
        "episode_guide": episode_guide,
        "parts": parts,
        "prints": prints,
        "print_groups": _group_prints(prints, parts, seasons),
        "quality_ladder": quality_ladder,
        "option_groups": quality_ladder,
        "availability": {
            "stream": bool(streamable),
            "download": bool(downloadable),
            "any": bool(streamable or downloadable),
            "state": "unavailable" if (dead_only or not (streamable or downloadable)) else "available",
            "print_count": print_total,
            "streamable_print_count": len(streamable),
            "downloadable_print_count": len(downloadable),
            # `link_total` is the true total (COUNT query on the capped
            # path); `dead_link_total` counts dead links among the prints
            # actually returned.
            "link_total": (link_total if link_total is not None else
                           sum(p["counts"]["links"] or 0 for p in prints)),
            "dead_link_total": sum(1 for p in prints for link in p["links"] if link["dead"]),
        },
        "entitlements": [_entitlement_view(row) for row in entitlements],
        "flags": _detail_flags(work, prints, reviews, dead_only),
        "identity_suspect": bool(work.get("identity_suspect")),
        # Fix 7 (detail v2, 3 calls -> 1): the v1 bridge, embedded — the
        # app reads these instead of `GET /api/v1/posts?work_ref=…` +
        # `GET /api/v1/posts/{id}`. Purely additive: old clients ignore
        # unknown keys, and a `fields=` projection that does not name
        # them simply drops them (the app then falls back to the bridge).
        "v1_post_id": v1_bridge["v1_post_id"],
        "cast_names": v1_bridge["cast_names"],
        "season_artwork": v1_bridge["season_artwork"],
        "review_queue": [{"id": row["id"], "kind": row["kind"], "release_id": row["release_id"],
                          "detail": _text(row["detail"]), "raised_at": row["raised_at"]}
                         for row in reviews],
        "scope_unresolved_prints": [
            {"release_id": p["release_id"], "label": _text(p["label"]),
             "coverage_type": p["coverage"]["type"], "print_label": p["print_label"],
             "quality_score": p["quality_score"],
             "reason": ("unknown_coverage_type"
                        if p["coverage"]["type"] not in COVERAGE_TYPES
                        else "season_unresolved")}
            for p in prints
            if p["coverage"]["type"] not in COVERAGE_TYPES
            or (str(work.get("work_type")) in ("series", "anime")
                and p["coverage"]["type"] in ("season_pack", "episode_range", "parts")
                and p["coverage"]["season_number"] is None)
        ],
    }
    if max_prints is not None:
        payload["print_total"] = print_total
        payload["prints_truncated"] = prints_truncated
    if include_provenance:
        # Operator surface only (loopback port): which site, which page, which title
        # we scraped it from. Never reachable from a public response, because the
        # public server does not set the operator flag.
        sites = conn.execute(
            """
            SELECT source_site, post_id, page_url, page_title, page_content_type, last_seen_at
            FROM cat_work_sites WHERE work_id = ? ORDER BY source_site, page_url
            """, (wid,)).fetchall()
        payload["provenance"] = {
            "work_key": work["work_key"],
            "canonical_key": work["work_key"],
            "sites": [_as_dict(row) for row in sites],
            "title_variant_sources": [{"alias": row["alias"], "source_site": row["source_site"]}
                                       for row in alias_rows],
            "review_page_urls": [{"id": row["id"], "page_url": row["page_url"]}
                                 for row in reviews],
        }
    if fields:
        payload = _project_fields(payload, fields)
    return payload


def _detail_flags(work: dict, prints: list[dict], reviews, dead_only: bool) -> list[str]:
    flags: list[str] = []
    if work.get("identity_suspect"):
        flags.append("identity_suspect")
    if reviews:
        flags.append("needs_review")
    if any(p["watermarked"] for p in prints):
        flags.append("watermarked_print")
    if any(not p["official_print"] for p in prints):
        flags.append("unofficial_print")
    if any(not p["official_print"] and str(p["source_tag"]).lower() in _CAM_TAGS
           for p in prints):
        flags.append("cam_print_present")
    if dead_only:
        flags.append("all_links_dead")
    if not any((p["counts"]["streamable"] or 0) > 0 for p in prints):
        flags.append("no_streamable_print")
    if not any((p["counts"]["downloadable"] or 0) > 0 for p in prints):
        flags.append("no_downloadable_print")
    return flags


def _parts_for_work(conn, work: dict, prints: list[dict]) -> list[dict]:
    """Multi-part films. `cat_parts` is the authoritative source — the projector fills
    it from one work's prints whose labels name two or more distinct parts — so rows
    there are reported with `inferred: false`. Only when the table has nothing for the
    work does this fall back to re-inferring parts from sibling whole_work print
    labels, which are reported `inferred: true` instead of merged into one item.
    """
    out: list[dict] = []
    if _has_table(conn, "cat_parts"):
        rows = conn.execute(
            "SELECT id, number, title FROM cat_parts WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()
        for row in rows:
            linked = [p["release_id"] for p in prints
                      if p["coverage"].get("part_number") == row["number"]]
            out.append({"id": row["id"], "number": row["number"], "title": row["title"],
                        "inferred": False, "source": "cat_parts", "print_ids": linked})
    if out:
        return out
    seen: dict[int, dict] = {}
    for p in prints:
        match = _PART_RE.search(str(p.get("label") or ""))
        if not match:
            continue
        number = int(match.group(1))
        entry = seen.setdefault(number, {"number": number, "title": None,
                                        "inferred": True, "source": "print_label",
                                        "print_ids": []})
        entry["print_ids"].append(p["release_id"])
        if entry["title"] is None:
            entry["title"] = str(p.get("label") or "").strip() or None
    if len(seen) > 1:
        return [seen[key] for key in sorted(seen)]
    return out


def _group_prints(prints: list[dict], parts: list[dict], seasons: list[dict]) -> list[dict]:
    """Editions/scope are grouped, never interleaved (API_V2.md §3 rule 3)."""
    groups: dict[tuple, dict] = {}
    for entry in prints:
        cov = entry["coverage"]
        key = (str(cov["type"]), int(cov["season_number"] or 0),
               int(cov["part_number"] or 0), str(entry["edition"] or "unknown"))
        group = groups.setdefault(key, {
            "scope": {"coverage_type": cov["type"],
                      "season_number": cov["season_number"],
                      "part_number": cov["part_number"],
                      "edition": entry["edition"]},
            "print_ids": [], "prints": [],
        })
        group["print_ids"].append(entry["release_id"])
        group["prints"].append(entry)
    ordered = []
    for key in sorted(groups, key=lambda k: (k[1], k[2], k[0], k[3])):
        group = groups[key]
        group["prints"].sort(key=lambda p: (-(p["quality_score"] or 0), p["release_id"]))
        group["print_ids"] = [p["release_id"] for p in group["prints"]]
        group["best_release_id"] = group["print_ids"][0] if group["print_ids"] else None
        ordered.append(group)
    return ordered


def _project_fields(payload: dict, fields) -> dict:
    wanted = set()
    items = (fields if isinstance(fields, (list, tuple))
             else [f for f in re.split(r"[,\s]+", str(fields)) if f])
    for item in items:
        text = str(item).strip()
        if text:
            wanted.add(text)
    if not wanted:
        return payload
    out = {"ok": True, "meta": {k: v for k, v in payload.items()
                                if k in ("id", "updated_at", "source_rev")}}
    for key in wanted:
        if key == "prints":
            out["prints"] = [{f: p[f] for f in p
                              if f in wanted | {"release_id", "print_label", "quality_score",
                                                "coverage", "links"}} for p in payload["prints"]]
        elif key in payload:
            out[key] = payload[key]
    out.setdefault("id", payload["work"]["id"])
    return out


# ── season / episode / release singletons ────────────────────────────────────

@public_edge
def season_detail(conn, *, work_id, season_number, include_adult=False) -> dict:
    """One season plus its episodes with the per-episode best print."""
    detail = work_detail(conn, work_id=work_id, include_adult=include_adult,
                         include_v1_bridge=False)
    if not detail.get("ok"):
        return detail
    for season in detail["seasons"]:
        if season["number"] == int(season_number):
            return {"ok": True, "work_id": detail["work"]["id"],
                    "work_title": detail["work"]["title"], "season": season,
                    "prints": [p for p in detail["prints"]
                               if (p["coverage"]["season_number"] or 0) == int(season_number)]}
    return _not_found("Season not found")


@public_edge
def episode_detail(conn, *, episode_id, include_adult=False) -> dict:
    """One episode: prints, coverage, offsets, links (Layer-1 view)."""
    _require_row_factory(conn)
    _register_udfs(conn)
    try:
        target_id = int(episode_id)
    except (TypeError, ValueError):
        return _bad_input("episode_id must be an integer")
    row = conn.execute(
        """
        SELECT e.*, s.number AS season_number, w.is_18_plus, w.work_key,
               w.title AS work_title, w.work_type, w.year
        FROM cat_episodes e
        JOIN cat_seasons s ON s.id = e.season_id
        JOIN cat_works w ON w.id = e.work_id WHERE e.id = ?
        """, (target_id,)).fetchone()
    if row is None or (not include_adult and ((row["is_18_plus"] or 0)
                                               or is_denylisted(conn, row["work_id"]))):
        return _not_found("Episode not found")
    if not serve_gate.work_is_shown(conn, row["work_id"],
                                     include_adult=include_adult):
        return _not_found("Episode not found")
    episode = _as_dict(row)
    work = {"id": episode["work_id"], "work_key": episode["work_key"],
            "title": episode["work_title"], "work_type": episode["work_type"]}
    prints, unresolved = _covering_prints(
        conn, work=work, season_number=episode["season_number"],
        episode_number=episode["number"], episode_id=episode["id"])
    release_ids = [p["release_id"] for p in prints + unresolved]
    links_by_release = _ordered_links(conn, release_ids)
    releases = _release_map(conn, int(work["id"]))
    served = []
    for entry in prints:
        release = releases.get(entry["release_id"])
        if release is None:
            continue
        served.append(_merge_print(
            entry, _print_view(conn, release, links_by_release,
                               work.get("title"))))
    return {
        "ok": True,
        "episode": {
            "id": episode["id"], "work_id": episode["work_id"],
            "work_title": episode["work_title"],
            "season_number": episode["season_number"], "number": episode["number"],
            "absolute_number": episode["absolute_number"], "title": episode.get("title"),
            "air_date": episode.get("air_date"), "runtime_minutes": episode.get("runtime_minutes"),
            "best_release_id": episode.get("best_release_id"),
        },
        "prints": served,
        "print_count": len(served),
        "scope_unresolved_prints": unresolved,
    }


def _merge_print(coverage_entry: dict, print_view: dict) -> dict:
    """Coverage facts (which episode, at what offset) over the full print shape."""
    out = dict(print_view)
    for key in ("match_kind", "ordinal", "offset_seconds", "chapter_title",
                "needs_offset_calibration", "pack_warning", "offset_confirmed_by",
                "offset_source", "coverage_type", "season_number"):
        out[key] = coverage_entry.get(key)
    return out


def translate_legacy_release_id(conn, release_id):
    """Legacy `releases.id` -> `cat_releases.id` via cat_id_map (read-only).

    The app persists ledger release ids (v1 detail hands them out), but the
    v2 play path speaks cat ids. Without this, a legacy id presses whatever
    cat print happens to hold that number today — legacy 500000 is
    "Arthur's Whisky" (post 55458) while cat release 500000 is
    "Last Night in Soho". The projector writes the pair as kind
    'ledger_release' at each rebuild (catalog_v2._project_pages); this
    lookup reads the newest rev's row. It falls back to the id as given
    when there is no row (an unchanged id needs none — identity), when
    the map table is absent (a pre-rev-4 catalog), or when the target no
    longer exists (a stale row must not 404 a valid id). Session 120
    (2026-12-02) adds one more fallback: when the mapped target has
    zero playable links and the id as-given is itself a real cat
    release, the id was pressed as a cat id with the default legacy
    flag, so the id as given wins (live: 2146 -> Stranger Things 5153,
    zero links, while cat 2146 is Doraemon; 22928 -> Arthur Christmas
    47703, two dead links, while cat 22928 is One Piece S4 E92).
    It never raises: a translation failure degrades to the old
    behaviour, it never breaks a play press outright. Map-first has one known collision: a genuine
    cat id that also exists as a legacy id would be redirected — and a
    cat-id caller did arrive, inside the server itself: `route_play`
    resolves a work/episode target into a cat id, so `play_bundle` takes
    `legacy_release_id=False` for a derived id (Session 108, live
    2026-11-08: The Chalk Line's cat release 1430243 mapped to 1381940,
    a different title). The direct `release_id` path stays map-first
    because the app, the only live caller there, sends legacy ids.
    """
    try:
        target = int(release_id)
    except (TypeError, ValueError):
        return release_id
    try:
        row = conn.execute(
            "SELECT new_id FROM cat_id_map WHERE kind = 'ledger_release' "
            "AND old_id = ? ORDER BY rev DESC LIMIT 1",
            (target,)).fetchone()
    except Exception:
        return target
    if row is None:
        return target
    try:
        new_id = int(row[0])
    except (TypeError, ValueError):
        return target
    try:
        exists = conn.execute(
            "SELECT 1 FROM cat_releases WHERE id = ?", (new_id,)).fetchone()
    except Exception:
        return target
    if not exists:
        return target
    # Session 120 (2026-12-02): a stale map row must not press a print
    # with nothing playable. When the mapped target has zero playable
    # links — the SQL spelling of `_link_playable` (state alive, a kind
    # the player can start, a ledger id behind the handle, playability
    # stream/both/resolve_required) — and the id as-given is itself a
    # real cat release, the id was almost certainly pressed as a cat id
    # with the default legacy flag, so fall back to the id as given.
    # Live: legacy 2146 mapped to Stranger Things print 5153 (zero
    # links) while cat 2146 is Doraemon; legacy 22928 mapped to Arthur
    # Christmas 47703 (two dead links) while cat 22928 is One Piece
    # S4 E92. A genuine legacy id whose target plays is untouched, and
    # a genuine legacy id with no cat row of the same number keeps the
    # old behaviour. Residual collision (documented, not new): a
    # correct map to a genuinely linkless print whose number also
    # exists as a cat row would press that row instead of 409ing —
    # the map is the authority there, and the projector's
    # `ledger_release` derivation is the separate fix for a stale map.
    try:
        playable = conn.execute(
            "SELECT 1 FROM cat_links WHERE release_id = ? "
            "AND COALESCE(state, 'active') NOT IN ('dead', 'broken', "
            "'gone', 'expired', 'unreachable', 'quarantined') "
            "AND kind NOT IN ('iframe', 'embed', 'external', 'download') "
            "AND ledger_link_id IS NOT NULL "
            "AND playability IN ('stream', 'both', 'resolve_required') "
            "LIMIT 1",
            (new_id,)).fetchone()
    except Exception:
        return new_id
    if playable:
        return new_id
    try:
        as_given = conn.execute(
            "SELECT 1 FROM cat_releases WHERE id = ?", (target,)).fetchone()
    except Exception:
        return new_id
    return target if as_given else new_id


@public_edge
def release_detail(conn, *, release_id, include_adult=False) -> dict:
    """One print: descriptor, ranked links, coverage."""
    _require_row_factory(conn)
    _register_udfs(conn)
    rid = int(release_id) if str(release_id).strip().lstrip("-").isdigit() else -1
    row = conn.execute(
        """
        SELECT r.*, w.is_18_plus, w.work_key, w.title AS work_title, w.work_type,
               w.year FROM cat_releases r JOIN cat_works w ON w.id = r.work_id
        WHERE r.id = ?
        """, (rid,)).fetchone()
    if row is None or (not include_adult and ((row["is_18_plus"] or 0)
                                               or is_denylisted(conn, row["work_id"]))):
        return _not_found(_NOT_FOUND_RELEASE)
    # Serve gate: play_bundle/prepare flow through here, so an unproven
    # work's prints answer the same not_found as a missing print.
    if not serve_gate.work_is_shown(conn, row["work_id"],
                                     include_adult=include_adult):
        return _not_found(_NOT_FOUND_RELEASE)
    release = _as_dict(row)
    links_by_release = _ordered_links(conn, [release["id"]])
    print_view = _print_view(conn, row, links_by_release,
                             release.get("work_title"))
    episodes = conn.execute(
        """
        SELECT e.id, e.number, e.absolute_number, re.ordinal, re.offset_seconds,
               re.chapter_title, s.number AS season_number
        FROM cat_release_episodes re JOIN cat_episodes e ON e.id = re.episode_id
        JOIN cat_seasons s ON s.id = e.season_id
        WHERE re.release_id = ? ORDER BY re.ordinal, e.number
        """, (release["id"],)).fetchall()
    lo, hi = _episode_range_bounds(release.get("episode_range") or release.get("label") or "")
    return {
        "ok": True,
        "print": print_view,
        "print_label": print_view["print_label"],
        "work": {"id": release["work_id"],
                 "title": release["work_title"], "work_type": release["work_type"],
                 "year": release["year"]},
        "coverage": {
            "type": release.get("coverage_type"),
            "season_number": release.get("season_number"),
            "part_number": release.get("part_number"),
            "episode_range": release.get("episode_range") or None,
            "episode_first": lo or None,
            "episode_last": hi or None,
            "enumerated_episodes": [
                {"episode_id": row["id"], "number": row["number"],
                 "absolute_number": row["absolute_number"],
                 "season_number": row["season_number"], "ordinal": row["ordinal"],
                 "offset_seconds": row["offset_seconds"], "chapter_title": row["chapter_title"]}
                for row in episodes],
        },
        "descriptor_json": _maybe_json(release.get("descriptor_json")),
    }


def _maybe_json(value):
    if value in (None, ""):
        return None
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return value


# ── episode manifest ─────────────────────────────────────────────────────────

@public_edge
def episode_manifest(conn, *, work_id=None, work_key=None, slug=None, season=None,
                     episode=None, absolute=None, include_adult=False) -> dict:
    """Every print that covers one episode, with the offset a client needs.

    Addressing modes (the mode actually used is echoed back in `target.resolved_by`):
      * `season=S` + `episode=E` -> the `cat_episodes` row for that pair
      * `absolute=N`            -> `cat_episodes.absolute_number` (dubbed/anime order)
      * `episode=E` only         -> allowed when the work has exactly one season
      * `season=S` only          -> the whole-season prints (packs and season-stamped
                                    `whole_work` files), not every per-episode print
      * nothing, on a movie      -> the whole work itself
    A `season_pack` print is enumerated by design with **no** `cat_release_episodes`
    rows, so an episode that lives only inside a pack still resolves: the pack comes
    back with `needs_offset_calibration` and `pack_warning` instead of a false
    "not found", with `offset_seconds`/`chapter_title` taken from `cat_offsets` when an
    operator or client has already calibrated it.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    row = _resolve_work(conn, work_id=work_id, work_key=work_key, slug=slug)
    if row is None:
        return _not_found(_NOT_FOUND_WORK)
    work = _as_dict(row)
    if not include_adult and (int(work.get("is_18_plus") or 0)
                              or is_denylisted(conn, int(work["id"]))):
        return _not_found(_NOT_FOUND_WORK)

    family = catalog_v2.work_family(str(work.get("work_type") or "unknown"))
    season_given = season not in (None, "")
    episode_given = episode not in (None, "")
    absolute_given = absolute not in (None, "")
    episode_row = None

    if absolute_given:
        resolved_by = "absolute"
        episode_row = conn.execute(
            "SELECT * FROM cat_episodes WHERE work_id = ? AND absolute_number = ?",
            (int(work["id"]), int(absolute))).fetchone()
        if episode_row is not None:
            srow = conn.execute("SELECT number FROM cat_seasons WHERE id = ?",
                                (episode_row["season_id"],)).fetchone()
            season_number = int(srow["number"]) if srow else 0
            episode_number = int(episode_row["number"])
        else:
            # An absolute index the projector never enumerated still has to be
            # answerable: a season pack covering it is a legitimate rendition, so we
            # resolve at season 0 and let pack/whole_work prints match structurally.
            season_number, episode_number = int(season or 0), int(absolute)
    elif episode_given:
        resolved_by = "season_episode"
        if season_given:
            season_number = int(season)
        else:
            # "Episode 25 of this show" is only unambiguous when the work has one
            # season. Season membership comes from `cat_seasons`, not from the
            # enumerated episodes: a season that exists only as a pack, or one the
            # projector refused to enumerate past the cap, still has exactly one season.
            season_rows = conn.execute(
                "SELECT number FROM cat_seasons WHERE work_id = ? ORDER BY number",
                (int(work["id"]),)).fetchall()
            numbers = sorted({int(row["number"]) for row in season_rows})
            if len(numbers) == 1:
                season_number = numbers[0]
            elif not numbers and family == "movie":
                season_number = 0
            else:
                return _bad_input("season is required when the work has more than one season")
        episode_number = int(episode)
        episode_row = _find_episode(conn, work_id=int(work["id"]),
                                    season_number=season_number,
                                    episode_number=episode_number, absolute=None)
    elif season_given:
        resolved_by = "season"
        season_number, episode_number = int(season), 0
    else:
        if family != "movie":
            return _bad_input("episode_manifest needs season+episode, absolute, or season")
        resolved_by = "whole_work"
        season_number, episode_number = 0, 1
        episode_row = _find_episode(conn, work_id=int(work["id"]), season_number=0,
                                    episode_number=1, absolute=None)

    episode_id = int(episode_row["id"]) if episode_row is not None else None
    prints, unresolved = _covering_prints(
        conn, work=work, season_number=season_number, episode_number=episode_number,
        episode_id=episode_id)
    release_ids = [p["release_id"] for p in prints]
    links_by_release = _ordered_links(conn, release_ids + [p["release_id"] for p in unresolved])
    releases = _release_map(conn, int(work["id"]))
    served = []
    for entry in prints:
        release = releases.get(entry["release_id"])
        if release is None:
            continue
        view = _print_view(conn, release, links_by_release,
                           work.get("title"))
        best_link = view["links"][0] if view["links"] else None
        served.append({
            **_merge_print(entry, view),
            "rank": len(served) + 1,
            "best_link_id": best_link["link_id"] if best_link else None,
            # Playable-unify (Doraemon 2026, 2026-12-01): the per-print verdict is
            # the link view's verdict (`_link_playable`), not the group restated —
            # an embed with playability `resolve_required` used to count here
            # while every tier said download_only.
            "playable": bool(best_link and best_link["playable"]),
            "streamable_count": view["counts"]["streamable"],
            "downloadable_count": view["counts"]["downloadable"],
            "dead_links": sum(1 for link in view["links"] if link["dead"]),
        })
    for entry in unresolved:
        entry["scope_note"] = ("Kept visible per the zero-data-loss rule, but the"
                               " projector could not resolve which season this print is in.")
    return {
        "ok": True,
        "work_id": work["id"],
        "work_title": work["title"],
        "work_type": work.get("work_type"),
        "target": {
            "resolved_by": resolved_by,
            "season": season_number,
            "episode": episode_number,
            "absolute": (episode_row["absolute_number"] if episode_row and
                         episode_row["absolute_number"] is not None
                         else (int(absolute) if absolute not in (None, "") else None)),
            "episode_id": episode_id,
            "enumerated": episode_id is not None,
        },
        "prints": served,
        "print_count": len(served),
        "scope_unresolved_prints": unresolved,
        "identity_suspect": bool(work.get("identity_suspect")),
        "needs_offset_calibration": any(p["needs_offset_calibration"] for p in served),
        "playable": any(p["playable"] for p in served),
    }


# ── play bundle ──────────────────────────────────────────────────────────────

# Skip Intro / Skip Recap (MX #4, 2026-11-19): the segment types TheIntroDB
# serves, and the only ones `play_bundle` ever emits. Anything else a row
# carries is ignored at serve time, never shown to a viewer.
_SEGMENT_TYPES = ("intro", "recap", "credits", "preview")
# Coverage types whose file holds more than one episode, so an episode's
# window inside the file is only known once its offset is calibrated.
# (`whole_work` is multi-episode for a show; for a movie the episode
# branch never runs.) Deliberately wider than the `needs_offset_calibration`
# flag, which only names season_pack/parts: an episode_range file with an
# unknown offset misplaces a window exactly the same way.
_MULTI_EPISODE_COVERAGE = ("season_pack", "episode_range", "parts", "whole_work")
# Movies have no season/episode; the segments table stores them under this
# sentinel (see the `cat_media_segments` DDL in catalog_v2.py) because NULL
# would defeat the UNIQUE constraint and 0 is a real season (specials).
_MOVIE_SEASON = -1
_MOVIE_EPISODE = -1


def _segments_for_play(conn, *, work_id, season, episode, is_movie, coverage_type,
                       offset_seconds) -> list:
    """TheIntroDB segments for one play, shifted into file coordinates.

    Timings are per-episode, but a multi-episode file starts at its own
    beginning, so every window shifts by the episode's `offset_seconds`
    inside the file. When the file holds more than one episode and that
    offset is unknown the segments are omitted outright — a wrongly
    placed Skip button is worse than none. A target with no episode is
    only servable for a movie (one file, one set of windows); a pack
    with no episode chosen has no meaningful window at all. `end_ms`
    None survives as None: credits usually run to the end of the file,
    and the client treats that as "to the end". The wire carries only
    type + window — no source/provenance: the client never needs to
    know where a timing came from, only where it is.
    """
    if episode is not None:
        season_no, episode_no = season, episode
        # The episode branch only: a movie's "whole_work" file is one
        # file with one set of windows, so the multi-episode omit below
        # must not apply to it.
        if str(coverage_type or "") in _MULTI_EPISODE_COVERAGE and offset_seconds is None:
            return []
    elif is_movie:
        season_no, episode_no = _MOVIE_SEASON, _MOVIE_EPISODE
    else:
        return []
    shift_ms = int(offset_seconds or 0) * 1000
    rows = conn.execute(
        "SELECT segment_type, start_ms, end_ms FROM cat_media_segments"
        " WHERE work_id = ? AND season_number = ? AND episode_number = ?"
        " ORDER BY start_ms",
        (int(work_id), season_no, episode_no)).fetchall()
    out = []
    for row in rows:
        seg_type = str(row["segment_type"])
        if seg_type not in _SEGMENT_TYPES:
            continue
        end = row["end_ms"]
        out.append({"type": seg_type,
                    "start_ms": int(row["start_ms"]) + shift_ms,
                    "end_ms": (int(end) + shift_ms) if end is not None else None})
    return out


@public_edge
def play_bundle(conn, *, release_id, episode_id=None, include_adult=False,
                legacy_release_id=True, mega_decrypt: bool = False) -> dict:
    """Ordered failover candidates for one print (optionally for one episode of it).

    Order: streamable best-first (rank_score), then alternates, then links needing a
    resolve step, then webview-only embeds, then downloads, then bridges/dead ends —
    a dead link is never hidden, it is ranked last with `state` set so the client can
    still see it (zero data loss). Every candidate carries the measured
    speed/latency/status when `cat_link_evidence` has a probe for it.

    `legacy_release_id` names the id's universe: True (default) means the
    id arrived as a legacy `releases.id` and is translated through the
    map first; False means it is already a `cat_releases.id` and must
    be used as-is. The distinction matters because the two universes
    share numbers — a genuine cat id that also exists as a legacy id
    would be redirected to a different print.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    # Session 107: the app sends legacy `releases.id`; the projection
    # speaks `cat_releases.id`. Translate once here, at the public entry
    # point — release_detail itself stays cat-native, so internal callers
    # that already hold a cat id are never redirected.
    #
    # Session 108: that "once here" is only safe for an id that ARRIVED
    # as legacy. `route_play` resolves a work/episode target into a cat
    # id itself, so it passes `legacy_release_id=False` for the derived
    # id — translating it would press whatever legacy print happens to
    # hold that number (live 2026-11-08: work 116859, The Chalk Line,
    # resolves to cat release 1430243, which the rev-4 map redirects to
    # 1381940, a different title). The default stays True: a v1 detail
    # sends legacy release ids. A v2 detail sends cat ids and marks them
    # (`legacy_release_id=false` in the body, Salaar 2026-11-12: cat
    # 1318138 translated as legacy became 1353016, another title).
    if legacy_release_id:
        release_id = translate_legacy_release_id(conn, release_id)
    detail = release_detail(conn, release_id=release_id, include_adult=include_adult)
    if not detail.get("ok"):
        return detail
    print_view = detail["print"]
    work = detail["work"]
    # The offset tables are keyed by our own work_key, which is deliberately not a
    # public field any more, so the ladder reads it straight from the row.
    key_row = conn.execute("SELECT work_key FROM cat_works WHERE id = ?",
                           (int(work["id"]),)).fetchone()
    work_key = str(key_row["work_key"]) if key_row else ""
    candidates = _sort_links(print_view["links"])
    for index, link in enumerate(candidates, start=1):
        link["rank"] = index
    coverage = detail["coverage"]
    offset_block = {"offset_seconds": None, "chapter_title": None, "ordinal": None,
                    "source": None, "needs_offset_calibration": False, "pack_warning": None}
    target = None
    if episode_id not in (None, ""):
        row = conn.execute(
            """
            SELECT e.id, e.number, e.absolute_number, s.number AS season_number, e.work_id
            FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id WHERE e.id = ?
            """, (int(episode_id),)).fetchone()
        if row is None or int(row["work_id"]) != int(work["id"]):
            return _not_found("Episode not found for this release")
        episode = _as_dict(row)
        material = conn.execute(
            "SELECT ordinal, offset_seconds, chapter_title FROM cat_release_episodes"
            " WHERE release_id = ? AND episode_id = ?",
            (int(print_view["release_id"]), int(episode["id"]))).fetchone()
        if material is not None:
            offset_block.update({
                "ordinal": material["ordinal"],
                "offset_seconds": material["offset_seconds"],
                "chapter_title": material["chapter_title"],
                "source": "cat_release_episodes",
            })
        if offset_block["offset_seconds"] is None:
            learned = _offset_lookup(conn, work_key=work_key,
                                     season_number=episode["season_number"],
                                     episode_number=episode["number"],
                                     release_label=str(print_view["label"] or ""))
            if learned:
                offset_block.update({
                    "offset_seconds": learned["offset_seconds"],
                    "chapter_title": learned["chapter_title"],
                    "ordinal": offset_block["ordinal"] or episode["number"],
                    "source": "cat_offsets",
                    "confirmed_by": learned["confirmed_by"],
                })
        if str(print_view["coverage"]["type"]) in ("season_pack", "parts") and (
                offset_block["offset_seconds"] is None):
            offset_block["needs_offset_calibration"] = True
            # The warning is about *this file*, so it names the season the print itself
            # was stamped with, not the season of the episode being asked for.
            pack_season = (print_view["coverage"]["season_number"]
                           or coverage["season_number"] or episode["season_number"])
            offset_block["pack_warning"] = (
                f"This file contains all of Season {pack_season}"
                if str(print_view["coverage"]["type"]) == "season_pack"
                else "This file contains multiple parts")
        target = {
            "kind": "episode", "episode_id": episode["id"],
            "work_id": work["id"], "release_id": print_view["release_id"],
            "work_type": work.get("work_type"), "season": episode["season_number"],
            "episode": episode["number"], "absolute": episode["absolute_number"],
        }
    else:
        target = {"kind": "release", "work_id": work["id"],
                  "release_id": print_view["release_id"], "season": coverage["season_number"],
                  "episode": None, "absolute": None}
        if coverage["type"] in ("season_pack", "parts"):
            offset_block["needs_offset_calibration"] = True
            offset_block["pack_warning"] = "This print covers more than one episode"

    # 1-19: the app plays `stream_candidates` in server order and never
    # re-ranks, so this order IS the failover order — and `_sort_links`
    # above only knows the projected state. Rank by live evidence
    # (`_stream_live_rank`): a servable banked copy first (its resolve
    # step is already done, so a resolve copy with a banked row joins
    # the streamable set), then the unfailed/cold copies in their
    # `_sort_links` order, then the known-dead copies last. A dead link
    # is never hidden — it is ranked last, with `state` set, so the
    # client can still see it. `candidates` keeps the `_sort_links`
    # order: only the failover order changes, not the list itself.
    # The views carry no ledger id (provenance stops at the edge), so
    # the ledger ids come from one indexed read over this print's links.
    now = time.time()
    try:
        ledger_by_link = {
            row["id"]: row["ledger_link_id"]
            for row in conn.execute(
                "SELECT id, ledger_link_id FROM cat_links WHERE release_id = ?",
                (int(print_view["release_id"]),)).fetchall()
        }
    except Exception:  # noqa: BLE001 — an unreadable ledger means "unknown"
        ledger_by_link = {}
    live_rank = {
        link["link_id"]: _stream_live_rank(
            conn, ledger_by_link.get(link["link_id"]), now=now)
        for link in candidates
    }
    # Revyl 3424: cold resolve_required playable copies belong in the
    # failover order too (banked live_rank 0 first, cold 1, dead 2 last) — excluding them left app renditions empty and Play
    # pressed one cold handle with no ranked runner-ups (~60s start).
    stream_candidates = [
        link for link in candidates
        if link["group"] == _GROUP_STREAMABLE
        or (link["group"] == _GROUP_RESOLVE and link.get("playable"))
    ]
    stream_candidates.sort(key=lambda link: (live_rank[link["link_id"]], link["rank"]))
    alternates = [l for l in candidates if l["group"] in (_GROUP_RESOLVE, _GROUP_WEBVIEW)]
    download_options = [l for l in candidates
                        if l["group"] == _GROUP_DOWNLOAD or l["playability"] == "download"]
    protocol = None
    if stream_candidates:
        protocol = stream_candidates[0]["protocol"]
    # The quality switch and the download card: this print's copies collapsed to
    # one winner. The full ranked `candidates` stay for silent failover, which is
    # what makes showing the user a single option honest rather than fragile.
    ladder = tiers.for_release(
        {"quality": print_view.get("resolution") or print_view.get("quality_label"),
         "codec": print_view.get("codec"), "size": print_view.get("size_bytes")},
        candidates, mega_decrypt=mega_decrypt)
    # Playable-unify (Doraemon 2026, 2026-12-01): the top-level verdict IS the
    # tiers' verdict, not a second rule restated from the group. A print whose
    # every tier is download_only has no playable link, even when a candidate's
    # group claims otherwise — Doraemon 2026's only candidate is an embed with
    # playability `resolve_required`, which the old group rule counted as
    # playable while every tier said download_only, so /api/v2/play answered
    # `playable: true` for a title with nothing playable. The ladder already
    # applies the mega_decrypt rule, so a mega-only print still plays for a
    # client that declared it can decrypt.
    playable = [tier["link"] for tier in ladder["tiers"]
                if tier.get("playable") and tier.get("link") is not None]
    for tier in ladder["tiers"]:
        # Same rule as the v1 ladder: the runner-ups leave as handles only, so a
        # silent failover never widens what one response discloses.
        backups = tier.pop("backups", None) or []
        tier["backup_handles"] = [str(item["stream_id"]) for item in backups
                                  if item.get("stream_id")]
    # MX #4 (Skip Intro, 2026-11-19): segments for the episode (or the movie)
    # being played, shifted into this file's coordinates — see
    # `_segments_for_play`. Empty when nothing is stored: the app shows no
    # Skip button rather than a guessed one.
    segments = _segments_for_play(
        conn, work_id=int(work["id"]),
        season=target.get("season"), episode=target.get("episode"),
        is_movie=str(work.get("work_type") or "").lower() == "movie",
        coverage_type=coverage.get("type"),
        offset_seconds=offset_block.get("offset_seconds"),
    )
    return {
        "ok": True,
        "target": target,
        "work_id": work["id"],
        "release_id": print_view["release_id"],
        "print_label": print_view["print_label"],
        "print": print_view,
        "tiers": ladder["tiers"],
        "auto": ladder["auto"],
        "coverage": {**coverage, **offset_block},
        "segments": segments,
        "candidates": candidates,
        "stream_candidates": stream_candidates,
        "alternates": alternates,
        "download_options": download_options,
        "recommended_link_id": stream_candidates[0]["link_id"] if stream_candidates
        else (playable[0]["link_id"] if playable else None),
        "playable": bool(playable),
        "available": bool(candidates),
        # Explicit, non-404 shape when nothing plays (API_V2.md §6 row 13).
        "reason": None if playable else ("no_playable_source" if candidates else "no_source_recorded"),
        "tried": [{"link_id": link["link_id"], "state": link["state"],
                   "group": link["group"], "reason": (
                       "dead" if link["dead"] else f"playability_{link['playability']}")}
                  for link in candidates if link["dead"] or link["group"] > _GROUP_RESOLVE],
        "protocol": protocol,
        "ephemeral": bool(candidates and candidates[0]["ephemeral"]),
        "candidate_count": len(candidates),
        "dead_candidate_count": sum(1 for link in candidates if link["dead"]),
    }


# ── entitlements ─────────────────────────────────────────────────────────────

def _entitlement_view(row) -> dict:
    data = _as_dict(row) if not isinstance(row, dict) else dict(row)
    return {
        "id": data.get("id"),
        "work_id": data.get("work_id"),
        "release_id": data.get("release_id"),
        "model": data.get("model") or "unknown",
        "price": {"minor": data.get("price_minor"), "currency": data.get("currency")},
        "region": data.get("region"),
        "geo_allow": _json_list(data.get("geo_allow")),
        "geo_deny": _json_list(data.get("geo_deny")),
        "valid_from": data.get("valid_from"),
        "valid_until": data.get("valid_until"),
        "rental_hours": data.get("rental_hours"),
        "ownership": data.get("ownership") or "unknown",
        "requires_account": bool(data.get("requires_account")),
        "requires_age_gate": bool(data.get("requires_age_gate")),
        "updated_at": data.get("updated_at"),
    }


_PAID_MODELS = {"paid", "purchase", "rental", "subscription", "tvod", "ppv"}


@public_edge
def resolve_entitlement(conn, *, work_id=None, work_key=None, release_id=None,
                        principal=None, now=None, include_adult=False) -> dict:
    """Explicit licence decision from `cat_entitlements` — never allow-by-absence.

    `principal` may be None (anonymous), a string id, or a dict:
    ``{"id", "account": bool, "owns": bool|iterable_of_release_ids,
      "adult_ok": bool, "region": "IN"}``.
    The most specific applicable row wins (a release-scoped row beats a work-scoped
    one, `region`-specific beats global). When no row applies the decision is an
    explicit ``deny`` with reason ``no_entitlement_record`` — the caller must not
    treat a missing row as free.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    work_row = _resolve_work(conn, work_id=work_id, work_key=work_key)
    if work_row is None:
        return _not_found(_NOT_FOUND_WORK)
    work = _as_dict(work_row)
    if not include_adult and (int(work.get("is_18_plus") or 0)
                              or is_denylisted(conn, int(work["id"]))):
        return _not_found(_NOT_FOUND_WORK)
    moment = float(now if now not in (None, "") else time.time())
    # Copied, never mutated: `principal` belongs to the caller (viewer.py holds it).
    who = dict(principal) if isinstance(principal, dict) else (
        {"id": str(principal), "account": True} if principal else {})
    who.setdefault("account", bool(who.get("id")))

    scoped = conn.execute(
        "SELECT * FROM cat_entitlements WHERE work_id = :work"
        " AND (release_id IS NULL OR release_id = :rel)",
        {"work": int(work["id"]),
         "rel": (int(release_id) if release_id not in (None, "") else None)}).fetchall()
    rows = [_entitlement_view(row) for row in scoped]
    rows.sort(key=lambda item: (0 if item["release_id"] is not None else 1,
                                0 if (item["region"] or "") == str(who.get("region") or "") else 1,
                                item["id"] or 0))
    if not rows:
        return {
            "ok": True, "allowed": False, "decision": "deny",
            "reason": "no_entitlement_record",
            "message": "No entitlement row exists, so playback is not granted.",
            "work_id": work["id"], "release_id": release_id,
            "entitlement": None, "candidates": [], "checked_at": moment,
            "implicit": False,
        }

    for entry in rows:
        result = _evaluate(entry, who, work, moment, release_id)
        if result is not None:
            return result
    entry = rows[0]
    return {
        "ok": True, "allowed": False, "decision": "deny",
        "reason": "unknown_model", "work_id": work["id"],
        "release_id": entry["release_id"], "entitlement": entry,
        "candidates": rows, "checked_at": moment, "implicit": False,
        "message": f"Entitlement model '{entry['model']}' is not understood by this build",
    }


def _evaluate(entry: dict, who: dict, work: dict, moment: float, release_id) -> dict | None:
    base = {
        "ok": True, "work_id": work["id"], "release_id": entry["release_id"],
        "entitlement": entry, "checked_at": moment, "implicit": False,
        "requires_account": entry["requires_account"],
        "requires_age_gate": entry["requires_age_gate"],
    }
    model = str(entry.get("model") or "").strip().lower()
    if entry["release_id"] is not None:
        release_row_specified = release_id in (None, "", entry["release_id"])
        if not release_row_specified:
            return None
    if entry["requires_age_gate"] and not who.get("adult_ok"):
        return {**base, "allowed": False, "decision": "deny", "reason": "age_gate_required",
                "message": "This title requires an age gate before it may be played."}
    if entry["valid_from"] not in (None, "") and float(entry["valid_from"]) > moment:
        return {**base, "allowed": False, "decision": "deny", "reason": "not_yet_valid"}
    if entry["valid_until"] not in (None, "") and float(entry["valid_until"]) < moment:
        return {**base, "allowed": False, "decision": "deny", "reason": "expired",
                "message": "The licence window for this entitlement has closed."}
    region = str(who.get("region") or "").strip().upper()
    geo_allow = [str(g).strip().upper() for g in entry["geo_allow"]]
    geo_deny = [str(g).strip().upper() for g in entry["geo_deny"]]
    if geo_deny and region and region in geo_deny:
        return {**base, "allowed": False, "decision": "deny", "reason": "geo_denied"}
    if geo_allow and (not region or region not in geo_allow):
        return {**base, "allowed": False, "decision": "deny", "reason": "geo_required"}
    if entry["requires_account"] and not who.get("account"):
        return {**base, "allowed": False, "decision": "deny", "reason": "account_required"}
    if model in ("free", "ad_supported", "avod", ""):
        return {**base, "allowed": True, "decision": "allow",
                "reason": "free" if model != "" else "free_by_explicit_row",
                "ownership": entry["ownership"]}
    if model == "subscription":
        owned = who.get("subscription") or who.get("active_subscription")
        if owned:
            return {**base, "allowed": True, "decision": "allow", "reason": "subscribed",
                    "ownership": "until_expiry"}
        return {**base, "allowed": False, "decision": "licence_required",
                "reason": "subscription_required",
                "message": "A subscription is required before this title may be played."}
    if model in _PAID_MODELS:
        owns = who.get("owns")
        if owns is True:
            return {**base, "allowed": True, "decision": "allow", "reason": "purchased",
                    "ownership": entry["ownership"]}
        if isinstance(owns, (list, tuple, set, dict)) and entry["release_id"] is None:
            if int(work["id"]) in [int(v) for v in owns]:
                return {**base, "allowed": True, "decision": "allow", "reason": "purchased",
                        "ownership": entry["ownership"]}
        if isinstance(owns, (list, tuple, set, dict)):
            try:
                wanted = int(entry["release_id"] or 0)
            except (TypeError, ValueError):
                wanted = 0
            if wanted and wanted in [int(v) for v in owns]:
                return {**base, "allowed": True, "decision": "allow", "reason": "purchased",
                        "ownership": entry["ownership"]}
        return {**base, "allowed": False, "decision": "licence_required",
                "reason": "purchase_required",
                "price": entry["price"], "currency": entry["price"]["currency"],
                "rental_hours": entry["rental_hours"],
                "message": "This title is not free and no licence is held for it."}
    return None


# ── continue-watching target ─────────────────────────────────────────────────

@public_edge
def resolve_episode_target(conn, *, work_id=None, work_key=None, season=0, episode=None,
                           release_label="", include_adult=False) -> dict:
    """Where to seek when resuming episode N of the print used for episode N-1.

    The print label is the only stable handle a client has (release ids are rebuilt on
    every projection), so the lookup goes through `cat_offsets` keyed by
    (work_key, season_number, episode_number, release_label). An exact label match
    wins over a label-agnostic ('') offset; ties break on `confirmed_by` then recency.
    Falls back to the materialised `cat_release_episodes` row when the projector
    already carries a chapter for this print/episode pair.
    """
    _require_row_factory(conn)
    _register_udfs(conn)
    row = _resolve_work(conn, work_id=work_id, work_key=work_key)
    if row is None:
        return _not_found(_NOT_FOUND_WORK)
    work = _as_dict(row)
    if not include_adult and (int(work.get("is_18_plus") or 0)
                              or is_denylisted(conn, int(work["id"]))):
        return _not_found(_NOT_FOUND_WORK)
    if episode in (None, ""):
        return _bad_input("episode is required")
    season_number = int(season or 0)
    episode_number = int(episode)
    label = str(release_label or "")

    episode_row = _find_episode(conn, work_id=int(work["id"]), season_number=season_number,
                                episode_number=episode_number, absolute=None)
    release_row = None
    if label:
        release_row = conn.execute(
            "SELECT * FROM cat_releases WHERE work_id = ? AND label = ?"
            " ORDER BY quality_score DESC, id LIMIT 1",
            (int(work["id"]), label)).fetchone()
        if release_row is None:
            release_row = conn.execute(
                "SELECT * FROM cat_releases WHERE work_id = ? AND label LIKE ? ESCAPE '\\'"
                " ORDER BY quality_score DESC, id LIMIT 1",
                (int(work["id"]), "%" + label.replace("\\", "\\\\").replace("%", "\\%")
                 .replace("_", "\\_") + "%")).fetchone()
    materialised = None
    if episode_row is not None and release_row is not None:
        materialised = conn.execute(
            "SELECT ordinal, offset_seconds, chapter_title FROM cat_release_episodes"
            " WHERE release_id = ? AND episode_id = ?",
            (release_row["id"], episode_row["id"])).fetchone()
    learned = _offset_lookup(conn, work_key=str(work["work_key"]),
                             season_number=season_number, episode_number=episode_number,
                             release_label=label)
    offset_seconds = None
    chapter_title = None
    source = None
    if materialised is not None and (materialised["offset_seconds"] is not None
                                     or materialised["chapter_title"] is not None):
        offset_seconds = materialised["offset_seconds"]
        chapter_title = materialised["chapter_title"]
        source = "cat_release_episodes"
    elif learned is not None:
        offset_seconds = learned["offset_seconds"]
        chapter_title = learned["chapter_title"]
        source = ("cat_offsets:exact_label" if (learned["release_label"] or "") == label
                  else "cat_offsets:any_label")
        if label and (learned["release_label"] or "") != label:
            source = "cat_offsets:fallback_any_label"
    exact = bool(learned and (learned["release_label"] or "") == label)
    return {
        "ok": True,
        "work_id": work["id"],
        "target": {
            "season": season_number,
            "episode": episode_number,
            "episode_id": episode_row["id"] if episode_row is not None else None,
            "absolute_number": episode_row["absolute_number"] if episode_row is not None else None,
            "release_id": release_row["id"] if release_row is not None else None,
            "release_label": release_row["label"] if release_row is not None else (label or None),
            "coverage_type": release_row["coverage_type"] if release_row is not None else None,
        },
        "offset_seconds": offset_seconds,
        "chapter_title": chapter_title,
        "source": source,
        "confirmed_by": learned["confirmed_by"] if (learned and exact) else (
            learned["confirmed_by"] if learned else 0),
        "label_matched": exact,
        "found": offset_seconds is not None or chapter_title is not None,
        "needs_calibration": (offset_seconds is None
                              and (release_row is None or str(release_row["coverage_type"])
                                   in ("season_pack", "parts"))),
    }


# ── catalog state / cache ────────────────────────────────────────────────────

@public_edge
def catalog_state(conn) -> dict:
    """Revision + counts + projector version for ETag / cache validation.

    Every count excludes adult works, so an ETag can never hint at hidden rows and a
    cached `browse` response is invalidated exactly when its own visible rows change.

    G1.1: the count predicate is the same one `_adult_clause` returns, so
    denylisted works are excluded from the counts exactly as they are from
    the listings — otherwise the totals would advertise hidden rows.
    """
    _require_row_factory(conn)
    adult_sql = f"{_adult_clause('w')} AND {_serve_gate_clause(conn, 'w')}"
    rev_row = conn.execute("SELECT COALESCE(MAX(source_rev), 0) AS v FROM cat_works").fetchone()
    works = conn.execute(
        f"SELECT COUNT(*) AS n FROM cat_works w WHERE {adult_sql}").fetchone()["n"]
    releases = conn.execute(
        f"SELECT COUNT(*) AS n FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
        f" WHERE {adult_sql}").fetchone()["n"]
    links = conn.execute(
        f"SELECT COUNT(*) AS n FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
        f" WHERE {adult_sql}").fetchone()["n"]
    episodes = conn.execute(
        f"SELECT COUNT(*) AS n FROM cat_episodes e JOIN cat_works w ON w.id = e.work_id"
        f" WHERE {adult_sql}").fetchone()["n"]
    seasons = conn.execute(
        f"SELECT COUNT(*) AS n FROM cat_seasons s JOIN cat_works w ON w.id = s.work_id"
        f" WHERE {adult_sql}").fetchone()["n"]
    states = {row["state"]: row["n"] for row in conn.execute(
        "SELECT COALESCE(state, 'unknown') AS state, COUNT(*) AS n FROM cat_links GROUP BY state")}
    open_reviews = conn.execute(
        "SELECT COUNT(*) AS n FROM cat_review_queue WHERE resolved_at IS NULL").fetchone()["n"]
    offsets = conn.execute("SELECT COUNT(*) AS n FROM cat_offsets").fetchone()["n"] if _has_table(
        conn, "cat_offsets") else 0
    counts = {
        "works": works, "prints": releases, "links": links, "episodes": episodes,
        "seasons": seasons, "link_states": states, "open_review_queue": open_reviews,
        "offsets": offsets,
        "last_projection": {key: _meta_value(conn, key) for key in
                            ("works", "releases", "links", "episodes", "posts",
                             "identity_suspect", "release_dups", "unattributed_links")},
    }
    projector_version = _meta_value(conn, "schema_version")
    projected_at = _meta_value(conn, "projected_at")
    payload = json.dumps({"rev": int(rev_row["v"]), "counts": counts,
                          "projector_version": projector_version,
                          "projected_at": projected_at}, sort_keys=True, default=str)
    return {
        "ok": True,
        "rev": int(rev_row["v"]),
        "counts": counts,
        "projector_version": int(projector_version) if (projector_version or "").isdigit() else None,
        "schema_version": catalog_v2.SCHEMA_VERSION,
        "projected_at": float(projected_at) if projected_at else None,
        "etag": '"' + hashlib.sha1(payload.encode("utf-8")).hexdigest() + '"',
        "adult_hidden_by_policy": True,
        "generated_at": time.time(),
    }


__all__ = [
    "browse", "search", "suggest", "work_detail", "season_detail", "episode_detail",
    "release_detail", "episode_manifest", "play_bundle", "resolve_entitlement",
    "resolve_episode_target", "catalog_state", "print_label", "normalize_text",
    "is_placeholder_value", "clean_text_value", "clean_text_list", "curate_genres",
    "encode_cursor", "decode_cursor", "SORT_KEYS", "COVERAGE_TYPES", "DEFAULT_LIMIT",
    "MAX_LIMIT",
]
