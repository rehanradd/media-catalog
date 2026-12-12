#!/usr/bin/env python3
"""api_v2.py — the v2 wire layer (API_V2.md §12), mounted by viewer.py.

Layer 1 is the `cat_*` projection (`catalog_v2.py`). Layer 2 is the read model
(`catalog_api.py`), which already applies the single adult scope and already
refuses to build provenance into any shape. What was missing was the HTTP edge:
every route in §12 existed as a Python function and none of it was reachable.
This module is that edge, and it invents no vocabulary — it moves Layer 2's
payloads onto a socket under the cross-cutting rules of §16:

  * RFC 9457 `application/problem+json` with the closed code list of §16.4;
    a route never invents a code, and a body never carries a stack trace or a
    reason that names a site.
  * One `adult_scope()` where-clause for every query written here, plus a
    wire-level key denial (`deny_flag_keys`) so the flag itself can never appear
    in a public body — §13's "not even as false". `redact.VIEWS` legitimately
    carries the key for an admin listing, and `redact.py` is the owner's file, so
    the denial lives at the wire.
  * `ETag` / `If-None-Match` → 304 and per-route-class `Cache-Control` (§16.2).
  * `RateLimit-Limit/Remaining/Reset` on every response and `Retry-After` on 429
    (§16.5), served by the *existing* `redact.limiter` token buckets — this
    module keeps no counter of its own.
  * Provenance stays denied: Layer-2 payloads leave through its `@public_edge`
    (`redact.scrub`), and the handful of shapes built here (manifest, stats,
    sync, feed) are scrubbed explicitly.

`operator=True` (the loopback port) is the only caller that may see unlisted
rows at all, and it is set on the server instance, never on a request.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from email.utils import formatdate

import accounts
import catalog_api
import catalog_v2
import db_pragmas  # serve-path SQLite pragmas (Session 125)
import panel_feed  # the operator's tuning knobs (candidate_cap)
import per_url_headers
import recipe_engine
import redact
import serve_gate
import release_descriptor
import serve_verify
import tiers

CONTRACT_VERSION = "2.1.0"
BASE_PATH = "/api/v2"

#: §16.4 — the complete, closed enumeration. Adding a code is additive; renaming
#: one is a v3 decision. Clients switch on `code`; `title` is human copy.
PROBLEM_CODES: dict[str, tuple[int, str]] = {
    "invalid_params": (400, "Invalid request parameters"),
    "cursor_invalid": (400, "The pagination cursor is not valid for this request"),
    "unauthorised": (401, "Authentication required"),
    "licence_required": (402, "A licence is required before this can be played"),
    "forbidden": (403, "This action is not allowed"),
    "not_found": (404, "The requested resource does not exist"),
    "no_playable_source": (409, "No source for this target can currently play"),
    "gone": (410, "This resource has been withdrawn from the catalog"),
    "bundle_expired": (410, "This play bundle has expired"),
    "licence_expired": (410, "The licence window for this item has passed"),
    "rate_limited": (429, "Too many requests"),
    "target_unresolvable": (422, "The requested target cannot be assembled"),
    "internal": (500, "Internal error"),
    "unavailable": (503, "The catalog is not ready"),
}

#: Layer 2's internal words → the public enumeration. Nothing else maps: an
#: unrecognised code collapses to `not_found`, never to a new public code.
_CODE_ALIASES = {
    "invalid_input": "invalid_params",
    "bad_input": "invalid_params",
    "bad_connection": "unavailable",
    "no_source_recorded": "no_playable_source",
    "no_playable_source": "no_playable_source",
    # 2026-11-23, scale (Lane E): a v2 listing that hits its 10 s
    # deadline answers 503, the same status the v1 posts path uses —
    # without this the unknown code would collapse to `not_found`.
    "search_timeout": "unavailable",
}

#: §13: the flag, and any synonym of it, is never a public key — not even as
#: `false`, because a field that appears only for hidden rows is itself the leak.
_FLAG_KEY_RE = re.compile(r"adult|18[_+]?plus|restricted|nsfw|x18", re.IGNORECASE)

#: The same vocabulary as a *value*. `_FLAG_KEY_RE` deletes a field called `adult`;
#: this one deletes the word from a sentence, so a diagnostic that quotes a
#: upstream refusal cannot publish §13's vocabulary either. `restricted` is matched
#: only beside the rest of the phrase (a plain "Access restricted" from a hoster is
#: a transport fact, `18+`/`adult` is the flag), but `adult`, `18+`, `nsfw` and
#: `x18` are never legitimate public words in any position.
_FLAG_VALUE_RE = re.compile(
    r"\b(?:18\s*\+|18[\s_]?plus|adult(?:\s+[a-z]{2,12})?|nsfw|x18|restricted\s+"
    r"\(?\s*(?:18\s*\+|adult)[^)]*\)?|[(\[]\s*18\s*\+\s*[)\]])\b",
    re.IGNORECASE)

#: §16.9 is a deny-*list*, so a field added to a Layer-2 shape later is published
#: until somebody remembers to add its name to `redact.PROVENANCE`. `suggest`
#: proved the hole: `poster_url` is a stored image URL of the site we scraped it
#: from, no key on that list ends in `_url` that Layer 2 hands out, and the wire
#: forwarded it verbatim. The wire therefore also refuses any key whose *name*
#: announces an upstream image URL; routes that legitimately have artwork rewrite
#: it into our own handle first (`_public_art`), which is what every other shape
#: already carries.
_RAW_URL_KEY_RE = re.compile(
    r"^(?:poster|backdrop|banner|og|thumb|thumbnail|preview|image|artwork|cover)"
    r"_?urls?$", re.IGNORECASE)

#: §16.2 cache classes.
CACHE_BROWSE = "public, max-age=60"
CACHE_DETAIL = "public, max-age=300, stale-while-revalidate=3600"
CACHE_MANIFEST = "public, max-age=3600"
CACHE_NO_STORE = "no-store"

MAX_SYNC_LIMIT = 200
MAX_FEED_ITEMS = 2000
MAX_BODY_BYTES = 64 * 1024
MAX_OFFSET_SECONDS = 24 * 3600
REPORT_EVENTS = ("played", "stalled", "failed", "resolved")

#: H4 R7: the failure classes a client may name on a "failed" report. Only
#: `dead_handle` — a 404/403/410 from OUR redirector, the resolver's own verdict
#: that the source is gone — strikes the negative cache. The rest record evidence
#: only: a network blip is transport, a decode failure is a decoder problem, a
#: gate refusal and a rate limit are our own decisions, none of them evidence
#: about the link. An unknown value is ignored (treated as no class).
REPORT_FAILURE_CLASSES = ("dead_handle", "network", "decode", "gate", "rate_limited")
PREFER_VALUES = ("quality", "speed", "data_saver")

#: §7.1 — the link axis published as data. These are the exact weights
#: `catalog_v2.project()` writes into `cat_links.rank_score`; the test suite
#: recomputes a projected row from this table, so editing one side without the
#: other fails a test instead of drifting silently. Dead or expired short-
#: circuits the whole sum to 0 (backend-loop item 14): a -450 state penalty
#: could not do that job, because the bonuses above it stack to +800 and a
#: dead tier-1 stream still outranked a live unchecked link. The "otherwise"
#: -450 survives only as the safety net for an out-of-vocabulary state.
LINK_RANK_WEIGHTS = {
    "playability": {"stream": 500, "both": 500, "download": 250,
                    "resolve_required": 120, "webview": 80, "none": 0},
    "tier1_bonus": 150,
    "non_ephemeral_bonus": 100,
    "accepts_ranges_bonus": 50,
    "state": {"active": 100, "unknown": 0, "unchecked": 0, "otherwise": -450},
    "zero_total_states": ("dead", "expired"),
    "range": [0, 900],
}
#: The measured half of axis 2, published as the arithmetic it actually is: the
#: test suite recomputes `link_health.score_link()` from this table, so a weight
#: changed on one side without the other fails a test instead of making the
#: manifest a document a client has to take on faith. `tiers.score()` is a separate
#: thing (it picks the winner *inside* a quality band from the public link view) and
#: is published under `band_collapse`, never confused with this.
LINK_MEASURED = {
    "scale": tiers.MEASURED_SCALE,
    "field": "candidates[].rank_score",
    "range": [0, 1000],
    "ceiling": tiers.MEASURED_CEILING,
    "producer": "link_health.score_link()",
    "applied_by": "catalog_v2._blend_link() / apply_evidence()",
    "requires": "a cat_link_evidence row naming a protocol (§6.2)",
    "weights": {
        "not_ok": 0,
        "streamable": 300,
        "downloadable": 150,
        "accepts_ranges": 100,
        "cors_open": 80,
        "speed": {"points": 100, "saturates_at_mbps": 20},
        "latency": {"points": 100, "full_at_ms": 150, "zero_at_ms": 3000},
        "tier_weights": {1: 1.0, 2: 0.7, 3: 0.4},
        "is_temporary": -150,
        "protocol_embed": -100,
    },
    "clamped": [0, 1000],
}
#: §7.1 asks the manifest to say *which scale a given link's `rank_score` is on*.
#: That is a per-link fact, not a global one, so it is published as the field a
#: client reads and the rule that fills it — Layer 1 decides it in `_blend_link()`,
#: and `tiers.scale_of()` is the same decision re-read from the wire shape.
LINK_SCALE_SELECTOR = {
    "field": "score_scale",
    "carried_by": ["candidates[]", "stream_candidates[]", "alternates[]",
                   "download_options[]", "tiers[].link", "/sync?scope=health items[]"],
    "values": {tiers.PRIOR_SCALE: list(tiers.SCALE_RANGES[tiers.PRIOR_SCALE]),
               tiers.MEASURED_SCALE: list(tiers.SCALE_RANGES[tiers.MEASURED_SCALE])},
    "rule": ("measured when the projector folded a probe into rank_score "
             "(cat_links carries a measured verdict), else projection_prior"),
    "decided_by": "tiers.scale_of()",
    "never_comparable": True,
}
#: The band-collapse score, which ranks the copies *inside* one quality band.
BAND_COLLAPSE = {
    "field": "tiers[].link score (presentation order only)",
    "formula": "tiers.score(link, band)",
    "inputs": ["kind", "state", "http_status", "resumable", "rank_score",
               "speed_mbps", "latency_ms", "ephemeral", "last_evidence_at",
               "size_bytes"],
    "note": ("a sort key, never a published number: it adds `rank_score`/4 rather "
             "than trusting either axis alone, so it is deliberately on neither scale"),
}

#: The print axis, read out of the module that computes it — never re-typed.
PRINT_FORMULA = {
    "field": "print.quality_score",
    "range": [0, 1000],
    "cam_ceiling": release_descriptor.CAM_FAMILY_CEILING,
    "cam_family": sorted(release_descriptor.CAM_FAMILY),
    "weights": {
        "resolution": dict(sorted(release_descriptor.RESOLUTION_WEIGHTS.items())),
        "source_tag": dict(sorted(release_descriptor.SOURCE_TAG_WEIGHTS.items())),
        "bonuses": {
            "hdr_at_1080p_plus": 60, "bit_depth_12": 30, "bit_depth_10": 20,
            "codec_h265_av1": 30, "official_print": 40, "subs_external": 20,
            "subs_hardcoded": 5, "dual_audio": 25, "layout_5_1": 15,
            "edition_alternate": 15, "watermarked": -60,
        },
    },
    "clamped": True,
}

#: §16.5 buckets, expressed against the buckets `redact.py` already defines. The
#: doc asks for a separate `/sync` budget of 120/min; no such bucket exists in the
#: shared config, and standing up a second limiter would fork the policy, so sync
#: rides `browse` (60/min) and `/manifest` publishes the number actually enforced.
ROUTE_BUCKETS = {
    "play": "play",
    "resolve": "play",
    "download": "play",
    "report": "reports",
    "offset": "reports",
    "enrich": "reports",
    "browse": "browse",
    "search": "browse",
    "suggest": "browse",
    "works": "browse",
    "episodes": "browse",
    "releases": "browse",
    "manifest": "browse",
    "stats": "browse",
    "sync": "browse",
    "collections": "browse",
    "health": "browse",
    "probes": "reports",
    "frankfurt": "reports",
    "feed.m3u": "browse",
}

#: How many path segments each route head may carry (§12). A head that ignores its
#: extra segments answers the *wrong* route's payload for a URL that does not exist:
#: `/api/v2/sync/catalog` returned a 200 catalog page, so a client that mistyped a
#: path cached an answer it could never reproduce, and a route added later at that
#: same address would silently change meaning. Only the documented shapes answer.
ROUTE_ARITY = {
    "GET": {"manifest": (1,), "browse": (1,), "search": (1,), "suggest": (1,),
            "sync": (1,), "stats": (1,), "health": (1,), "feed.m3u": (1,),
            "works": (2, 4), "episodes": (2,), "releases": (2,), "resolve": (2,),
            "collections": (1, 2), "probes": (2,), "frankfurt": (2,)},
    "POST": {"play": (1,), "links": (3,), "episodes": (3,), "enrich": (1,),
             "download": (2,), "probes": (2,), "frankfurt": (2,),
             "recipe": (2,)},
}


# ── request session ──────────────────────────────────────────────────────────

@contextmanager
def session(db_path):
    """One connection per request, committed on success — the same contract
    `viewer.get_db` runs for v1, kept local so this module mounts without the
    viewer having to hand a connection to every route.

    G3 (§3.1): the daemon is the only ledger writer, so this opens the
    ledger read-only (`mode=ro`). Every write the API used to do on this
    connection moved out: tap-time state goes to the ops file
    (`ops_db.ops_write`), ledger changes go through the spool
    (`radd_scheduler.submit_job`). `db_pragmas.apply_serve_pragmas` is
    already safe on a read-only handle (its one write-needing pragma is
    guarded). A `commit` on a read-only handle with no writes is a no-op,
    so the success path is unchanged. `:memory:` cannot be opened
    `mode=ro` (there is no file to open read-only), so it keeps the plain
    connect — a test-only shape; every real caller passes a file."""
    if str(db_path) == ":memory:":
        conn = sqlite3.connect(db_path)
    else:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # Session 125: serve-path pragmas via the shared helper (same
        # values as viewer.get_db / fast_fetch.get_db).
        db_pragmas.apply_serve_pragmas(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── the one adult rule, and the wire denial of the flag ──────────────────────

def adult_scope(alias: str = "w", conn=None) -> str:
    """The single adult where-clause (§13), shared with every public emitter.

    Every query this module writes starts from here. A route that forgot it still
    could not *display* a row — the shapes are built by `catalog_api`, which
    scopes them — but the counts it reports would skew, and §13 forbids count
    skew as a signal.

    G1.1: this is `redact.adult_work_clause`, not `redact.adult_clause` — the
    public-visibility predicate for works also excludes the `adult_denylist`
    (public works containing a flagged folded post). See `redact.py`.

    Serve gate (2026-12-11): with `conn`, the proven-only clause rides
    along (`serve_gate.work_clause`) so listings, rails, counts, sync and
    play ladders all hide unproven works together while the operator
    flag is on. Flag off (the default) the clause is `1 = 1`.
    """
    clause = redact.adult_work_clause(alias)
    if conn is not None:
        clause += f" AND {serve_gate.work_clause(conn, alias)}"
    return clause


def deny_flag_keys(obj):
    """Drop every key that names the flag, recursively."""
    if isinstance(obj, dict):
        return {key: deny_flag_keys(value) for key, value in obj.items()
                if not _FLAG_KEY_RE.search(str(key))}
    if isinstance(obj, (list, tuple)):
        return [deny_flag_keys(value) for value in obj]
    return obj


def deny_raw_urls(obj):
    """Drop every key that names an upstream image URL, recursively.

    Runs once, in `json_response`, so it covers every route built here and every
    route added later — the denial is structural, not a review of one shape."""
    if isinstance(obj, dict):
        return {key: deny_raw_urls(value) for key, value in obj.items()
                if not _RAW_URL_KEY_RE.search(str(key))}
    if isinstance(obj, (list, tuple)):
        return [deny_raw_urls(value) for value in obj]
    return obj


#: §16.9 rewrites the *value* of every field a user reads (`redact.TEXT_KEYS`), and
#: Layer 2 owns that list. Diagnostics are the second family of free text that
#: leaves this wire: `cat_link_evidence.error` holds whatever a probe or a client
#: said about a server — "hubcloud refused the range request" — and it reaches the
#: public play bundle as `probe_error`, under a key that is not a display key, so
#: nothing upstream of here ever cleaned it. A diagnosis that names a hoster is
#: still provenance, so the wire cleans the family.
_DIAGNOSTIC_KEY_RE = re.compile(
    r"^(?:[a-z0-9]+_)*(?:error|reason|detail|message|note|notes|warning|diagnostic"
    r"|summary)$", re.IGNORECASE)


def clean_diagnostic_text(obj):
    """Run every diagnostic string through `redact.scrub_text`, recursively."""
    if isinstance(obj, dict):
        return {key: (_flag_value_deny(redact.scrub_text(value))
                      if isinstance(value, str) and _DIAGNOSTIC_KEY_RE.match(str(key))
                      else clean_diagnostic_text(value))
                for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_diagnostic_text(value) for value in obj]
    return obj


def scrub_public(obj):
    """One pass over a public payload: drop flag keys, drop raw-URL keys, and
    scrub diagnostic strings — the three walks `json_response` used to make.

    Identical output to
    `clean_diagnostic_text(deny_raw_urls(deny_flag_keys(obj)))`: a key dropped
    by either deny-list is gone before its value is ever examined, and only a
    string value under a diagnostic key is scrubbed; anything else is recursed
    into. One walk instead of three, and one fresh tree instead of three — the
    difference that matters on a ~1.3 MB detail payload, where each walk was a
    full deep copy.
    """
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if _FLAG_KEY_RE.search(str(key)) or _RAW_URL_KEY_RE.search(str(key)):
                continue
            if isinstance(value, str) and _DIAGNOSTIC_KEY_RE.match(str(key)):
                out[key] = _flag_value_deny(redact.scrub_text(value))
            else:
                out[key] = scrub_public(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub_public(value) for value in obj]
    return obj


# ── parameter parsing ────────────────────────────────────────────────────────

def _q(query: dict, name: str, default: str = "") -> str:
    values = query.get(name)
    if not values:
        return default
    return str(values[0]).strip()


def _q_list(query: dict, *names) -> list[str]:
    out: list[str] = []
    for name in names:
        for raw in query.get(name) or []:
            for piece in str(raw).split(","):
                piece = piece.strip()
                if piece:
                    out.append(piece)
    return out


def _int_or_none(value):
    text = str(value if value is not None else "").strip()
    if not text or not text.lstrip("-").isdigit():
        return None
    return int(text)


def _bool_or(value, default: bool = False) -> bool:
    text = str(value if value is not None else "").strip().lower()
    if text in ("", "any"):
        return default
    return text in ("1", "true", "yes", "on")


def _available(query: dict):
    text = _q(query, "available")
    if text in ("", "any"):
        return None
    if text in ("1", "true"):
        return True
    return text if text in ("stream", "download") else None


def _tri_state(query: dict, name: str):
    text = _q(query, name)
    if text in ("", "any"):
        return None
    return _bool_or(text)


# ── response primitives ──────────────────────────────────────────────────────

def request_id() -> str:
    return "req_" + uuid.uuid4().hex[:16]


def etag_for(seed, rev) -> str:
    """Weak validator (§16.2). Byte-equivalence is not promised, so `W/"…"`, and
    the version vector is folded in so a health sweep cannot invalidate a catalog
    cache and a projection invalidates exactly the caches whose rows moved.

    `rev` is either one group (an int, the legacy single-catalog form) or the whole
    `version_vector()` dict; both render through `rev_token`, so a validator and a
    `/sync` body built from the same vector carry the same digits."""
    digest = hashlib.sha1(str(seed).encode("utf-8")).hexdigest()[:16]
    return f'W/"cat-{rev_token(rev)}-{digest}"'


def etag_matches(header: str, etag: str) -> bool:
    text = str(header or "").strip()
    if not text:
        return False
    if text == "*":
        return True
    wanted = etag.strip().lstrip("W/").strip('"')
    return any(candidate.strip().lstrip("W/").strip('"') == wanted
               for candidate in text.split(","))


def _cache_headers(*, cache: str, etag: str = "", rid: str = "",
                   last_modified=None) -> list[tuple[str, str]]:
    headers = [("Cache-Control", cache), ("Vary", "Accept-Encoding")]
    if etag:
        headers.append(("ETag", etag))
    if last_modified:
        headers.append(("Last-Modified", formatdate(float(last_modified), usegmt=True)))
    if rid:
        headers.append(("X-Request-Id", rid))
    return headers


def not_modified(handler, *, cache: str, etag: str, rid: str = "",
                 last_modified=None) -> None:
    """304 carries validators and nothing else — no body, no Content-Length."""
    try:
        handler.send_response(304)
        for key, value in _cache_headers(cache=cache, etag=etag, rid=rid,
                                         last_modified=last_modified):
            handler.send_header(key, value)
        # A headerless reply is still a reply: §16.5 puts the triple on the `304`s
        # too, and this path bypasses `send_bytes`, where the mount attaches it.
        for key, value in (getattr(handler, "rate_headers", []) or []):
            handler.send_header(key, value)
        handler.send_header("Connection", "close")
        handler.end_headers()
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
        pass


def attach_rate_headers(handler, path: str, method: str = "GET",
                        warm: bool = False) -> None:
    """Guarantee this reply carries the §16.5 triple, whoever mounted us.

    The HTTP host's gate spends one token per request and attaches its own copy;
    when it has, these exact numbers are reused rather than a second contradictory
    triple. `redact.limiter.peek` never spends, so a bare mount still publishes the
    budget the *one* shared bucket holds instead of halving every limit — and no
    route here keeps a counter of its own.
    """
    if getattr(handler, "rate_headers", None):
        return
    verdict = redact.limiter.peek(bucket_for(path, method, warm=warm),
                                  redact.client_ip(handler))
    handler.rate_headers = redact.limiter.headers(verdict)


def retry_after(handler, path: str, method: str = "GET") -> str:
    """Seconds until this route's bucket reopens, for a caller already over it."""
    _, opened, _limit, window = redact.limiter.state(
        bucket_for(path, method), redact.client_ip(handler))
    return str(max(1, int(round(window - (time.time() - opened)))))


def _flag_value_deny(text: str) -> str:
    """Strip §13's vocabulary out of a value, not just out of a key.

    `deny_flag_keys` removes a field named `adult`; it cannot remove the word from
    a sentence. A diagnosis is the one family of strings here that quotes somebody
    else's failure, and v1's resolver answers an 18+ source with
    `"Source restricted (18+ content)"` — served verbatim, that sentence would tell
    a caller the title exists *and* why we hide it, which is the exact inference
    §13 exists to forbid."""
    if not isinstance(text, str) or not text:
        return text
    return re.sub(r"\s{2,}", " ", _FLAG_VALUE_RE.sub("", text)).strip(" ()[]·,-")


def problem(handler, *, code: str, rid: str, instance: str, detail: str = "",
            extra: dict | None = None, headers: list[tuple[str, str]] | None = None,
            cache: str = CACHE_NO_STORE) -> None:
    """RFC 9457 problem body (`application/problem+json`), §16.4.

    `type` is a per-code URI under our own API root; `instance` is the route that
    answered; `code` is the stable machine code. `details` is scrubbed and
    flag-denied like every other payload, because a diagnostic field is still a
    public field.

    A code outside §16.4's closed list answers `not_found`, never `internal`: a
    typo, a retired code (`adult_restricted` is the one that matters) or a Layer-2
    word nobody mapped must not become a new public code, and it must not become a
    500 that says "this route knows something it will not tell you".
    """
    given = str(code or "")
    resolved = _CODE_ALIASES.get(given, given)
    if resolved not in PROBLEM_CODES or _FLAG_KEY_RE.search(resolved):
        resolved = "not_found"
    status, title = PROBLEM_CODES[resolved]
    body = {
        "type": f"/api/v2/problems/{resolved}",
        "title": title,
        "status": status,
        "instance": instance,
        "code": resolved,
        "request_id": rid,
    }
    if detail:
        body["detail"] = _flag_value_deny(redact.scrub_text(detail))
    if extra:
        body["details"] = clean_diagnostic_text(redact.scrub(deny_flag_keys(extra)))
    stamp = list(_cache_headers(cache=cache, rid=rid))
    stamp.extend(headers or [])
    if resolved == "rate_limited" and not any(
            name.lower() == "retry-after" for name, _ in stamp):
        # §16.5: a 429 without `Retry-After` makes a mobile client retry blind.
        stamp.append(("Retry-After", retry_after(handler, instance,
                                                 getattr(handler, "v2_method", "GET"))))
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    handler.send_bytes(payload, content_type="application/problem+json; charset=utf-8",
                       status=status, extra_headers=stamp)


def json_response(handler, payload, *, rid: str, status: int = 200,
                  cache: str = CACHE_BROWSE, etag: str = "", last_modified=None,
                  operator: bool = False, headers: list[tuple[str, str]] | None = None
                  ) -> None:
    body = payload if operator else scrub_public(payload)
    extra = list(_cache_headers(cache=cache, etag=etag, rid=rid,
                                last_modified=last_modified))
    extra.extend(headers or [])
    handler.send_json(body, status=status, extra_headers=extra)


def _from_layer2(result: dict) -> tuple[bool, str, str]:
    """Translate a Layer-2 envelope into a §16.4 code: ``(ok, code, message)``."""
    if result.get("ok"):
        return True, "", ""
    error = result.get("error") or {}
    raw = str(error.get("code") or "not_found")
    code = _CODE_ALIASES.get(raw, raw)
    if code not in PROBLEM_CODES:
        code = "not_found"
    return False, code, str(error.get("message") or "")


# ── detail-body memo (one process, many threads) ─────────────────────────────
#
# GET /api/v2/works/{id} used to pay five full passes over its ~1.3 MB payload
# on every hit (build + two serializations + three scrub walks). The nginx 60 s
# micro-cache hides the second hit inside its window, but the first hit after
# expiry paid the whole cost again — a cold 2.25 s for the biggest work, on a
# 1-vCPU box. The payload is a pure function of (database, work, revision
# vector, fields), so the wire bytes are memoized here: a repeat hit at the
# same revision sends the stored bytes without rebuilding, re-scrubbing or
# re-serializing. The revision vector is part of the key, so a projection, a
# health sweep or an entitlement change invalidates exactly the entries whose
# rows moved; the database path is part of the key too, so two fixtures (or a
# swapped database) can never share an entry. Operator answers are never
# memoized — they carry provenance the public vector does not cover.
#
# One bound the vector cannot give: every `stream_id` in the body is minted
# with `redact.mint_token`'s 24 h expiry, stamped to the second — two builds
# a second apart already mint different tokens, which is why a revalidation
# can answer 200 with nothing else changed. An entry that outlived its
# tokens would serve handles the play route refuses, so entries also die by
# age: one hour, a 23 h margin inside the token life, and long enough to
# cover the repeat taps the 60 s nginx window misses (retry loop, back and
# re-open). A tap past the hour pays the reduced cold build again — never a
# stale handle.

_DETAIL_BODY_CACHE_MAX_ENTRIES = 16
_DETAIL_BODY_CACHE_MAX_BYTES = 8 * 1024 * 1024
_DETAIL_BODY_CACHE_TTL_SECONDS = 3600.0
_DETAIL_BODY_CACHE: dict = {}
_DETAIL_BODY_CACHE_BYTES = 0
_DETAIL_BODY_CACHE_LOCK = threading.Lock()


def _detail_body_get(key):
    global _DETAIL_BODY_CACHE_BYTES
    with _DETAIL_BODY_CACHE_LOCK:
        hit = _DETAIL_BODY_CACHE.get(key)
        if hit is None:
            return None
        body, etag, stored_at = hit
        if time.monotonic() - stored_at > _DETAIL_BODY_CACHE_TTL_SECONDS:
            del _DETAIL_BODY_CACHE[key]
            _DETAIL_BODY_CACHE_BYTES -= len(body)
            return None
        return body, etag


def _detail_body_put(key, body: bytes, etag: str) -> None:
    """Store wire bytes under `key`, FIFO-evicting past the caps.

    A body bigger than the whole byte cap is not stored at all — it still gets
    the single-serialization path, just no memo entry.
    """
    global _DETAIL_BODY_CACHE_BYTES
    if len(body) > _DETAIL_BODY_CACHE_MAX_BYTES:
        return
    now = time.monotonic()
    with _DETAIL_BODY_CACHE_LOCK:
        old = _DETAIL_BODY_CACHE.pop(key, None)
        if old is not None:
            _DETAIL_BODY_CACHE_BYTES -= len(old[0])
        for stale_key in [k for k, (_, _, at) in _DETAIL_BODY_CACHE.items()
                          if now - at > _DETAIL_BODY_CACHE_TTL_SECONDS]:
            _DETAIL_BODY_CACHE_BYTES -= len(_DETAIL_BODY_CACHE.pop(stale_key)[0])
        while (_DETAIL_BODY_CACHE
               and (len(_DETAIL_BODY_CACHE) >= _DETAIL_BODY_CACHE_MAX_ENTRIES
                    or _DETAIL_BODY_CACHE_BYTES + len(body)
                    > _DETAIL_BODY_CACHE_MAX_BYTES)):
            oldest_key = next(iter(_DETAIL_BODY_CACHE))
            oldest_body, _, _ = _DETAIL_BODY_CACHE.pop(oldest_key)
            _DETAIL_BODY_CACHE_BYTES -= len(oldest_body)
        _DETAIL_BODY_CACHE[key] = (body, etag, now)
        _DETAIL_BODY_CACHE_BYTES += len(body)


def _send_json_bytes(handler, body: bytes, *, rid: str, cache: str, etag: str,
                     last_modified=None) -> None:
    """Send already-serialized JSON, honouring a conditional request.

    The same headers `json_response` + `send_json` would have written — the
    cache validators, then the CORS headers the allow-list grants (none today) —
    so a memoized body is indistinguishable on the wire from a fresh one.
    """
    if etag and etag_matches(str(handler.headers.get("If-None-Match") or ""), etag):
        not_modified(handler, cache=cache, etag=etag, rid=rid,
                     last_modified=last_modified)
        return
    headers = list(redact.cors_headers_for(str(handler.headers.get("Origin") or "")))
    headers.extend(_cache_headers(cache=cache, etag=etag, rid=rid,
                                  last_modified=last_modified))
    handler.send_bytes(body, content_type="application/json; charset=utf-8",
                       status=200, extra_headers=headers)


def _layer2_problem(handler, result: dict, *, rid: str, path: str,
                    not_found_detail: str = "") -> bool:
    """Answer a not-ok Layer-2 envelope as a §16.4 problem. True if answered."""
    ok, code, message = _from_layer2(result)
    if ok:
        return False
    detail = (not_found_detail or message) if code == "not_found" else message
    problem(handler, code=code, rid=rid, instance=path, detail=detail)
    return True


def _send_ok_layer2(handler, result: dict, *, rid: str, cache: str,
                    etag_seed: str, rev, last_modified=None,
                    operator: bool = False) -> tuple[bytes, str]:
    """Serialize an ok Layer-2 result once and send it.

    The validator is hashed from the wire bytes (one `sha1`, C speed),
    not from a second full serialization: the same body always yields the same
    validator, a different body a different one, and the revision vector still
    moves it when the catalog moves — except art-handle tokens, which
    :func:`_etag_body` blanks first (a re-minted handle is the same artwork,
    see below). Returns the (body, etag) it sent, so a detail route can
    memoize them.
    """
    clean = result if operator else scrub_public(result)
    body = json.dumps(clean, ensure_ascii=False).encode("utf-8")
    etag = etag_for(f"{etag_seed}|{hashlib.sha1(_etag_body(body)).hexdigest()}", rev)
    _send_json_bytes(handler, body, rid=rid, cache=cache, etag=etag,
                     last_modified=last_modified)
    return body, etag


#: §16.2: the one volatile byte range in an otherwise stable body. An art
#: handle mints `expires_at = int(time.time() + ttl)` (`redact.mint_token`,
#: second granularity), so a listing rebuilt a second later carries
#: different `poster.src` bytes for the same artwork — and a conditional
#: GET that straddles the boundary answers 200 with a full page instead
#: of 304 (Backend CI 48204413129: `200 != 304` on `/api/v2/browse`,
#: a pre-existing flake, not a poster-handling regression — the failing
#: commit changed docstrings only). The validator is weak (`W/"..."`,
#: byte-equivalence not promised), so the hash covers the body with art
#: tokens blanked: the token's target id is already in the body as the
#: work id, and only the expiry instant is noise. The revision vector
#: still moves the validator whenever the catalog moves.
_ART_TOKEN_RE = re.compile(rb"/api/v1/art\?id=[A-Za-z0-9_-]+")


def _etag_body(body: bytes) -> bytes:
    """The bytes a weak validator hashes: art-handle tokens blanked."""
    return _ART_TOKEN_RE.sub(b"/api/v1/art?id=", body)


def send_detail(handler, *, build, rid: str, path: str, cache: str,
                etag_seed: str, rev, last_modified=None, operator: bool = False,
                not_found_detail: str = "", db_key: str = "") -> None:
    """A detail route (works / seasons / episodes / releases) with a body memo.

    `build` is a zero-arg callable returning the Layer-2 result; it runs only
    on a memo miss, so a repeat detail hit at the same revision never rebuilds,
    re-scrubs or re-serializes. The key is (database, route, seed, revision
    vector): the seed already carries the work id and any `fields` projection,
    and the vector moves when any group the answer could depend on moves.
    """
    key = None
    if cache == CACHE_DETAIL and not operator:
        key = (db_key, path, etag_seed, rev_token(rev))
        hit = _detail_body_get(key)
        if hit is not None:
            body, etag = hit
            _send_json_bytes(handler, body, rid=rid, cache=cache, etag=etag,
                             last_modified=last_modified)
            return
    result = build()
    if _layer2_problem(handler, result, rid=rid, path=path,
                       not_found_detail=not_found_detail):
        return
    if cache == CACHE_NO_STORE:
        json_response(handler, result, rid=rid, cache=cache, etag="",
                      last_modified=last_modified, operator=operator)
        return
    body, etag = _send_ok_layer2(handler, result, rid=rid, cache=cache,
                                 etag_seed=etag_seed, rev=rev,
                                 last_modified=last_modified, operator=operator)
    if key is not None:
        _detail_body_put(key, body, etag)


def send_layer2(handler, result: dict, *, rid: str, path: str, cache: str,
                etag_seed: str, rev, last_modified=None, operator: bool = False,
                not_found_detail: str = "") -> None:
    """Put a Layer-2 envelope on the wire, validating it against the vector.

    `rev` is the whole `version_vector()` (§16.2), so the validator a client reuses
    moves whenever any group that this reply could depend on moved."""
    if _layer2_problem(handler, result, rid=rid, path=path,
                       not_found_detail=not_found_detail):
        return
    if cache == CACHE_NO_STORE:
        json_response(handler, result, rid=rid, cache=cache, etag="",
                      last_modified=last_modified, operator=operator)
        return
    _send_ok_layer2(handler, result, rid=rid, cache=cache, etag_seed=etag_seed,
                    rev=rev, last_modified=last_modified, operator=operator)


# ── catalog revision / readiness ─────────────────────────────────────────────

#: §16.2's four version groups, in the order they are folded into a validator.
VERSION_GROUPS = ("catalog_rev", "health_rev", "offsets_rev", "entitlements_rev")

#: The meta key that carried the health group before Layer 1 grew `health_rev`
#: (§16.2: "Backing today: `cat_projection_meta.health`"). Read as a fallback so a
#: projection built either way moves the validator instead of resetting it to 0.
_LEGACY_HEALTH_KEY = "health"


def _as_rev(value) -> int:
    """A revision as a non-negative int; anything unreadable is `0` (§16.2)."""
    text = str(value if value is not None else "").strip()
    if not text:
        return 0
    try:
        number = float(text)
    except (TypeError, ValueError):
        return 0
    return int(number) if number > 0 else 0


def catalog_rev(conn) -> int:
    try:
        row = conn.execute("SELECT COALESCE(MAX(source_rev), 0) AS v FROM cat_works").fetchone()
    except sqlite3.Error:
        return 0
    return int(row["v"]) if row else 0


def _meta_revisions(conn) -> dict:
    """Read the version groups straight out of `cat_projection_meta`.

    This is the degradation path: Layer 1's own `projection_versions()` helper may
    not exist yet, or may not carry a key, and a missing key is `0` rather than a
    crash — the wire must still answer with a validator it can revalidate.
    """
    stored: dict[str, str] = {}
    try:
        for row in conn.execute("SELECT key, value FROM cat_projection_meta"):
            stored[str(row[0])] = row[1]
    except sqlite3.Error:
        stored = {}
    out = {key: _as_rev(stored.get(key)) for key in VERSION_GROUPS}
    if not out["health_rev"]:
        out["health_rev"] = _as_rev(stored.get(_LEGACY_HEALTH_KEY))
    return out


def version_vector(conn) -> dict:
    """The four §16.2 groups as one dict — the only source a validator is built from.

    `/sync` publishes this same dict and every cached GET folds it into its `ETag`,
    so the two can never disagree about what moved. `catalog_rev` is the greater of
    the declared group and the newest `source_rev` actually stamped on a work: a
    row that moved further than the declaration did would otherwise keep serving a
    stale `304` under a validator nobody re-wrote.
    """
    getter = getattr(catalog_v2, "projection_versions", None)
    out = _meta_revisions(conn)
    if callable(getter):
        try:
            given = getter(conn) or {}
        except Exception:
            # A half-built Layer-1 helper must not take the edge down; the meta
            # read above already answers with what the projection actually holds.
            given = {}
        if isinstance(given, dict):
            for key in VERSION_GROUPS:
                if key in given:
                    out[key] = _as_rev(given.get(key))
    out["catalog_rev"] = max(out["catalog_rev"], catalog_rev(conn))
    return {key: int(out[key]) for key in VERSION_GROUPS}


def rev_token(rev) -> str:
    """A revision, or a whole version vector, as the digits inside an `ETag`."""
    if isinstance(rev, dict):
        return "-".join(str(_as_rev(rev.get(key))) for key in VERSION_GROUPS)
    return str(_as_rev(rev))


def projected_at(conn):
    try:
        row = conn.execute("SELECT value FROM cat_projection_meta WHERE key = 'projected_at'"
                           ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    try:
        return float(row["value"])
    except (TypeError, ValueError):
        return None


def has_catalog(conn) -> bool:
    """True once Layer 1 exists. A socket answering v2 with no projection is a
    503 with `Retry-After`, not a 200 full of zeroes."""
    try:
        conn.execute("SELECT 1 FROM cat_works LIMIT 1").fetchone()
    except sqlite3.Error:
        return False
    return True


# ── GET /manifest (§7.1, §12) ────────────────────────────────────────────────

def public_catalog_counts(conn, state_counts: dict) -> dict:
    """The manifest's catalog census, inside the same adult scope as `/stats`.

    `catalog_api.catalog_state` scopes works, prints, links, episodes and seasons,
    but its `link_states` block is a bare `GROUP BY` over every `cat_links` row and
    `last_projection` is the projector's own tally of the *ledger*. Published as
    they are, the manifest says 11 links while `/stats` says 9 and the two numbers
    differ by exactly the hidden rows — §13 forbids count skew as a signal, and a
    census of the posts we hold is the one table this service never shows.
    """
    counts = {key: value for key, value in (state_counts or {}).items()
              if key not in ("link_states", "last_projection", "open_review_queue",
                             "offsets")}
    scope = adult_scope("w", conn)
    counts["link_states"] = {
        row["state"]: row["n"] for row in conn.execute(
            f"""
            SELECT COALESCE(l.state, 'unknown') AS state, COUNT(*) AS n
            FROM cat_links l JOIN cat_works w ON w.id = l.work_id
            WHERE {scope} GROUP BY COALESCE(l.state, 'unknown')
            """)}
    try:
        counts["open_review_queue"] = conn.execute(
            f"""
            SELECT COUNT(*) AS n FROM cat_review_queue q
            JOIN cat_works w ON w.id = q.work_id
            WHERE q.resolved_at IS NULL AND {scope}
            """).fetchone()["n"]
        counts["offsets"] = conn.execute(
            f"""
            SELECT COUNT(DISTINCT o.work_key) AS n FROM cat_offsets o
            JOIN cat_works w ON w.work_key = o.work_key WHERE {scope}
            """).fetchone()["n"]
    except sqlite3.Error:
        # A projection older than these tables simply has nothing to report.
        counts["open_review_queue"] = 0
        counts["offsets"] = 0
    return counts


def manifest_payload(conn) -> dict:
    """The machine-readable contract, both scoring axes published as data.

    A client that caches the catalog can re-rank on either axis and reproduce the
    server's answer, because every weight is here — read from the modules that
    compute it, so the manifest cannot tell a story the code does not act out.
    """
    state = catalog_api.catalog_state(conn)
    versions = version_vector(conn)
    return {
        "ok": True,
        "contract_version": CONTRACT_VERSION,
        "base": BASE_PATH,
        "media_type": "application/json; charset=utf-8",
        "scoring": {
            "print": PRINT_FORMULA,
            "link": {
                "field": "candidates[].rank_score",
                "axes": {
                    "projection_prior": {"range": list(LINK_RANK_WEIGHTS["range"]),
                                         "weights": dict(LINK_RANK_WEIGHTS),
                                         "producer": "catalog_v2.project()"},
                    "measured": dict(LINK_MEASURED),
                },
                "which_one_is_served": dict(LINK_SCALE_SELECTOR),
                "band_collapse": dict(BAND_COLLAPSE),
            },
        },
        "enums": {
            "sort": list(catalog_api.SORT_KEYS),
            "order": ["asc", "desc"],
            "coverage_type": list(catalog_api.COVERAGE_TYPES),
            "kind": ["bridge", "cdn_direct", "cloud_page", "dash_manifest", "dead_end",
                     "download_only", "embed", "hls_manifest", "unknown"],
            "playability": ["both", "download", "none", "resolve_required", "stream",
                            "unknown", "webview"],
            "state": ["active", "dead", "expired", "unknown", "unchecked"],
            "tier": [1, 2],
            "prefer": list(PREFER_VALUES),
            "report_event": list(REPORT_EVENTS),
            "work_type": sorted(catalog_api._CONTENT_TYPE_ALIASES),
            "quality": sorted(catalog_api._QUALITY_ALIASES),
            "available": ["stream", "download"],
        },
        "limits": {
            "browse_limit": {"default": catalog_api.DEFAULT_LIMIT,
                             "max": catalog_api.MAX_LIMIT},
            "search_limit": {"default": catalog_api.DEFAULT_LIMIT,
                             "max": catalog_api.MAX_SEARCH_LIMIT},
            "suggest_limit": {"default": 10, "max": 20, "min_query_chars": 2},
            "sync_limit": {"default": 100, "max": MAX_SYNC_LIMIT},
            "body_bytes": MAX_BODY_BYTES,
        },
        "rate_limit": {
            "headers": ["RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset"],
            "retry_after_on": 429,
            "buckets": {name: {"limit": int(limit), "window_seconds": int(window)}
                        for name, (limit, window) in sorted(redact.BUCKET_LIMITS.items())},
            "route_buckets": dict(ROUTE_BUCKETS),
        },
        "error_codes": {code: {"status": status, "title": title}
                        for code, (status, title) in sorted(PROBLEM_CODES.items())},
        "cache_classes": {"browse": CACHE_BROWSE, "detail": CACHE_DETAIL,
                          "manifest": CACHE_MANIFEST, "no_store": CACHE_NO_STORE},
        "conditional_requests": {"etag": "weak", "header": "If-None-Match", "on_match": 304,
                                 "version_groups": list(VERSION_GROUPS),
                                 "folded_into_etag": True},
        "pagination": {"style": "keyset cursor", "opaque": True,
                       "carries": ["next_cursor", "has_more", "total_estimate",
                                   "total_capped", "limit"]},
        "visibility_policy": {
            "rows_are_never_deleted": True,
            "unlisted_answer": "not_found",
            "unlisted_status": 404,
            "note": ("a stored row that is not published answers exactly like a row that"
                     " does not exist, and no response carries the field that decides it"),
        },
        "implemented": {"layer1": True, "layer2": True, "wire": True,
                        "schema_version": catalog_v2.SCHEMA_VERSION},
        "catalog": {"rev": versions["catalog_rev"],
                    "versions": dict(versions),
                    "projected_at": state.get("projected_at"),
                    "counts": redact.scrub(deny_flag_keys(
                        public_catalog_counts(conn, state.get("counts") or {})))},
    }


# ── GET /stats (§12; B15 — never v1's SQL) ───────────────────────────────────

def stats_payload(conn) -> dict:
    """Totals for the public catalog, every one computed inside `adult_scope()`.

    v1's `/api/v1/stats` counts `posts` and `download_sources` wholesale, unlisted
    rows included (HANDOFF B15). Nothing here reuses that SQL: every number is
    read from the projection with the work scoped, so a hidden title cannot
    contribute to a count either.

    §12 also asks for "totals by site". A per-site breakdown *is* the answer to
    "which site did this come from", which is the one thing this service never
    publishes (§16.9) — so the breakdown is by behaviour instead: state,
    playability, tier, band, language.
    """
    scope = adult_scope("w", conn)
    versions = version_vector(conn)
    counts = {
        "works": conn.execute(
            f"SELECT COUNT(*) FROM cat_works w WHERE {scope}").fetchone()[0],
        "seasons": conn.execute(
            f"SELECT COUNT(*) FROM cat_seasons s JOIN cat_works w ON w.id = s.work_id"
            f" WHERE {scope}").fetchone()[0],
        "episodes": conn.execute(
            f"SELECT COUNT(*) FROM cat_episodes e JOIN cat_works w ON w.id = e.work_id"
            f" WHERE {scope}").fetchone()[0],
        "prints": conn.execute(
            f"SELECT COUNT(*) FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            f" WHERE {scope}").fetchone()[0],
        "links": conn.execute(
            f"SELECT COUNT(*) FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
            f" WHERE {scope}").fetchone()[0],
    }
    by_type = {row["work_type"]: row["n"] for row in conn.execute(
        f"SELECT COALESCE(w.work_type, 'unknown') AS work_type, COUNT(*) AS n"
        f" FROM cat_works w WHERE {scope}"
        f" GROUP BY COALESCE(w.work_type, 'unknown')")}
    by_band = {row["resolution"]: row["n"] for row in conn.execute(
        f"SELECT COALESCE(r.resolution, 'unknown') AS resolution, COUNT(*) AS n"
        f" FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
        f" WHERE {scope} GROUP BY COALESCE(r.resolution, 'unknown')")}
    by_print_class = {row["bucket"]: row["n"] for row in conn.execute(
        f"SELECT CASE"
        f"         WHEN r.quality_score >= 700 THEN 'premium'"
        f"         WHEN r.quality_score >= 450 THEN 'high'"
        f"         WHEN r.quality_score >= 250 THEN 'standard'"
        f"         ELSE 'low' END AS bucket, COUNT(*) AS n"
        f" FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
        f" WHERE {scope} GROUP BY bucket")}
    link_health = {row["state"]: row["n"] for row in conn.execute(
        f"SELECT COALESCE(l.state, 'unknown') AS state, COUNT(*) AS n"
        f" FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
        f" WHERE {scope} GROUP BY COALESCE(l.state, 'unknown')")}
    by_playability = {row["playability"]: row["n"] for row in conn.execute(
        f"SELECT COALESCE(l.playability, 'unknown') AS playability, COUNT(*) AS n"
        f" FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
        f" WHERE {scope} GROUP BY COALESCE(l.playability, 'unknown')")}
    by_tier = {str(row["tier"]): row["n"] for row in conn.execute(
        f"SELECT COALESCE(l.tier, 2) AS tier, COUNT(*) AS n"
        f" FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
        f" WHERE {scope} GROUP BY COALESCE(l.tier, 2)")}
    measured = conn.execute(
        f"""
        SELECT COUNT(*) AS n,
               COALESCE(AVG(e.speed_mbps), 0) AS speed,
               COALESCE(AVG(e.latency_ms), 0) AS latency,
               COALESCE(SUM(CASE WHEN e.ok = 1 THEN 1 ELSE 0 END), 0) AS ok,
               COALESCE(SUM(CASE WHEN e.accepts_ranges = 1 THEN 1 ELSE 0 END), 0) AS ranges
        FROM cat_link_evidence e
        JOIN (SELECT link_id, MAX(probed_at) AS probed_at FROM cat_link_evidence
              GROUP BY link_id) latest
          ON latest.link_id = e.link_id AND latest.probed_at = e.probed_at
        JOIN cat_links l ON l.id = e.link_id
        JOIN cat_works w ON w.id = l.work_id
        WHERE {scope}
        """).fetchone()
    streamable = (int(by_playability.get("stream", 0) or 0)
                  + int(by_playability.get("both", 0) or 0))
    downloadable = (int(by_playability.get("download", 0) or 0)
                    + int(by_playability.get("both", 0) or 0))
    links_total = sum(link_health.values())
    return {
        "ok": True,
        "counts": counts,
        "by_work_type": by_type,
        "by_band": by_band,
        "by_print_class": by_print_class,
        "link_health": {
            "by_state": link_health,
            "by_playability": by_playability,
            "by_tier": by_tier,
            "streamable": streamable,
            "downloadable": downloadable,
            "ok_ratio": round(int(link_health.get("active", 0) or 0) / links_total, 4)
                        if links_total else 0.0,
            "probes": {
                "total": int(measured["n"] or 0),
                "ok": int(measured["ok"] or 0),
                "resumable": int(measured["ranges"] or 0),
                "avg_speed_mbps": round(float(measured["speed"] or 0), 2),
                "avg_latency_ms": round(float(measured["latency"] or 0), 2),
            },
        },
        "catalog": {"rev": versions["catalog_rev"],
                    "versions": versions,
                    "projected_at": projected_at(conn),
                    "schema_version": catalog_v2.SCHEMA_VERSION},
        "generated_at": time.time(),
    }


def health_payload(conn) -> dict:
    """§12 liveness/readiness. `no-store`: it is an ops endpoint, and a cached
    "ready" is precisely the failure mode it exists to catch."""
    ready = has_catalog(conn)
    versions = version_vector(conn)
    return {
        "ok": True,
        "status": "ready" if ready else "unavailable",
        "contract_version": CONTRACT_VERSION,
        "schema_version": catalog_v2.SCHEMA_VERSION,
        "catalog_rev": versions["catalog_rev"],
        "versions": versions,
        "projected_at": projected_at(conn),
        "server_time": time.time(),
    }


# ── GET /sync (§16.3) ────────────────────────────────────────────────────────

def cursor_encode(rev, row_id: int) -> str:
    """`(rev, id)` of the last row handed out → an opaque keyset cursor (§16.1).

    `rev` is normally the catalog revision (an integer) but is a row's own version
    timestamp for the scopes keyed on one, so an integral value keeps the integer
    form and anything else keeps every digit a float comparison needs."""
    value = float(rev)
    text = str(int(value)) if value.is_integer() else repr(value)
    raw = f"v1|{text}|{int(row_id)}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


_CURSOR_REV_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _cursor_value(text, *, allow_fraction: bool):
    """One cursor slot as a number, or ``None`` when it is not one.

    Strictly digits (optionally a single fractional part): a forged or truncated
    slot fails here rather than becoming a `float()` exception, and never reaches
    the query as something the caller chose.
    """
    text = str(text or "").strip()
    if not _CURSOR_REV_RE.match(text):
        return None
    if "." in text:
        return float(text) if allow_fraction else None
    return int(text)


def cursor_decode(token) -> tuple[int, int] | None:
    text = str(token or "").strip()
    if not text:
        return (0, 0)
    try:
        padded = text + "=" * (-len(text) % 4)
        parts = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").split("|")
    except Exception:
        return None
    if len(parts) != 3 or parts[0] != "v1":
        return None
    rev = _cursor_value(parts[1], allow_fraction=True)
    row_id = _cursor_value(parts[2], allow_fraction=False)
    if rev is None or row_id is None:
        return None
    return rev, row_id


def sync_payload(conn, *, scope: str, since, limit: int, secret: str,
                 operator: bool = False) -> dict:
    """Row-level upserts for one version group.

    §16.3 keys catalog rows by `work_key`. That column names the identity a
    scraped page carries, so it is on the provenance deny-list by design and
    `redact.scrub` would strip it from the response anyway; the same rows are
    therefore keyed by `work_ref` (an opaque handle for the same value) and by
    our own `id`. Tombstones are empty and say so: the projector does not record
    a withdrawal yet, and pretending otherwise would be a false promise.

    Two rules every scope here obeys, because each was broken once:

    * §13 applies to *all* of them. `AND` binds tighter than `OR`, so writing
      `WHERE rev > :rev OR (…){adult}` leaves the first arm unscoped — a hidden
      title then pours out of `/sync` while every other route 404s it. The
      keyset is parenthesised, and `entitlements` joins to the work it belongs to
      so the clause can reach it.
    * §16.1: a page continues on the exact pair the query orders by, taken from
      the *row*, not from the emitted item. Deriving it from the item gave the
      `health` and `entitlements` scopes a cursor that decoded back to where it
      started, so a client following `next_cursor` refetched the same first row
      forever and never saw the second one.
    """
    rev = catalog_rev(conn)
    versions = version_vector(conn)
    decoded = cursor_decode(since)
    if decoded is None:
        return {"__error__": "cursor_invalid"}
    cur_rev, cur_id = decoded
    scope = (scope or "catalog").lower()
    if scope not in ("catalog", "health", "entitlements"):
        return {"__error__": "invalid_params"}
    where = "" if operator else f" AND {adult_scope('w', conn)}"
    items: list[dict] = []
    after = (cur_rev, cur_id)
    if scope == "catalog":
        rows = conn.execute(
            f"""
            SELECT w.* FROM cat_works w
            WHERE (COALESCE(w.source_rev, 0) > :rev
                   OR (COALESCE(w.source_rev, 0) = :rev AND w.id > :id)){where}
            ORDER BY COALESCE(w.source_rev, 0) ASC, w.id ASC LIMIT :lim
            """, {"rev": cur_rev, "id": cur_id, "lim": limit}).fetchall()
        for row in rows:
            item = catalog_api._browse_item(row)
            item = redact.scrub(deny_flag_keys(item))
            item["rev"] = int(row["source_rev"] or 0)
            item["work_ref"] = (redact.mint_text(str(row["work_key"]), secret)
                                if secret else str(row["id"]))
            items.append(item)
        if rows:
            after = (int(rows[-1]["source_rev"] or 0), int(rows[-1]["id"]))
    elif scope == "health":
        # §16.3 publishes `score_scale` per row, and §7.1's two scales are not
        # comparable, so this cannot be a constant: a link whose journal holds a
        # probe (a row that names a protocol — exactly what `_blend_link()` requires
        # to switch a score over) is on the measured scale, everything else is
        # still on the projection prior. An older projection with no evidence table
        # has nothing measured in it.
        probe = """CASE WHEN EXISTS (SELECT 1 FROM cat_link_evidence x
                                     WHERE x.link_id = l.id
                                       AND COALESCE(x.protocol, '') <> '')
                        THEN 1 ELSE 0 END AS probed"""
        try:
            rows = conn.execute(
                f"""
                SELECT l.id, l.state, l.rank_score, l.playability, l.last_evidence_at,
                       l.latency_ms, {probe}
                FROM cat_links l JOIN cat_works w ON w.id = l.work_id
                WHERE (COALESCE(l.last_evidence_at, 0) > :rev
                       OR (COALESCE(l.last_evidence_at, 0) = :rev AND l.id > :id)){where}
                ORDER BY COALESCE(l.last_evidence_at, 0) ASC, l.id ASC LIMIT :lim
                """, {"rev": float(cur_rev or 0), "id": cur_id, "lim": limit}).fetchall()
        except sqlite3.Error:
            rows = conn.execute(
                f"""
                SELECT l.id, l.state, l.rank_score, l.playability, l.last_evidence_at,
                       l.latency_ms, 0 AS probed
                FROM cat_links l JOIN cat_works w ON w.id = l.work_id
                WHERE (COALESCE(l.last_evidence_at, 0) > :rev
                       OR (COALESCE(l.last_evidence_at, 0) = :rev AND l.id > :id)){where}
                ORDER BY COALESCE(l.last_evidence_at, 0) ASC, l.id ASC LIMIT :lim
                """, {"rev": float(cur_rev or 0), "id": cur_id, "lim": limit}).fetchall()
        for row in rows:
            scale = tiers.scale_of({"measured": bool(row["probed"]) or row["latency_ms"] is not None})
            items.append({"link_ref": link_ref_for(int(row["id"]), secret),
                          "state": row["state"],
                          "rank_score": row["rank_score"],
                          "playability": row["playability"],
                          "score_scale": scale,
                          "score_range": list(tiers.SCALE_RANGES[scale]),
                          "last_evidence_at": row["last_evidence_at"]})
        if rows:
            after = (float(rows[-1]["last_evidence_at"] or 0.0), int(rows[-1]["id"]))
    else:
        rows = conn.execute(
            f"""
            SELECT e.* FROM cat_entitlements e
            JOIN cat_works w ON w.id = e.work_id
            WHERE (e.updated_at > :rev OR (e.updated_at = :rev AND e.id > :id)){where}
            ORDER BY e.updated_at ASC, e.id ASC LIMIT :lim
            """, {"rev": float(cur_rev or 0), "id": cur_id, "lim": limit}).fetchall()
        for row in rows:
            items.append({"id": row["id"], "work_id": row["work_id"],
                          "release_id": row["release_id"], "model": row["model"],
                          "region": row["region"], "updated_at": row["updated_at"]})
        if rows:
            after = (float(rows[-1]["updated_at"] or 0.0), int(rows[-1]["id"]))
    next_cursor = None
    if len(items) == limit and items:
        next_cursor = cursor_encode(after[0], after[1])
    return {
        "ok": True,
        "scope": scope,
        "rev": rev,
        # §16.2/§16.3: the same four groups the `ETag`s of the cached routes are
        # folded from, read from the same call — a client that diffs `/sync`
        # versions and re-reads a validator can never be told two different stories.
        "versions": versions,
        "items": items,
        "count": len(items),
        "limit": limit,
        "tombstones": [],
        "tombstones_note": ("withdrawal is not recorded by the projector yet, so no row"
                            " can be announced as removed"),
        "next_cursor": next_cursor,
        "generated_at": time.time(),
    }



# ── GET /feed.m3u (§12) ──────────────────────────────────────────────────────

def feed_playlist_rows(conn, *, work_id):
    """The rows a playlist is built from, in render order.

    Adult-scoped, and only links that are non-ephemeral, streamable and active:
    an IPTV client has no failover logic, so a token that expired between the
    projection and the playlist load is a dead channel rather than a retry.
    """
    clauses = [adult_scope("w", conn), "l.ephemeral = 0",
               "l.playability IN ('stream', 'both')", "l.state = 'active'"]
    params: dict = {"lim": MAX_FEED_ITEMS}
    if work_id is not None:
        clauses.append("w.id = :wid")
        params["wid"] = int(work_id)
    return conn.execute(
        f"""
        SELECT l.id, w.id AS work_ref_id, w.title, w.runtime_minutes,
               (SELECT MAX(e.runtime_minutes) FROM cat_episodes e WHERE e.work_id = w.id)
                 AS episode_runtime
        FROM cat_links l
        JOIN cat_works w ON w.id = l.work_id
        WHERE {' AND '.join(clauses)}
        ORDER BY w.id DESC, l.id ASC
        LIMIT :lim
        """, params).fetchall()


def feed_playlist_seed(rows, *, work_id) -> str:
    """Stable playlist identity for the validator: the ordered
    (link id, scrubbed title) pairs the body renders, plus the work
    filter — no minted handle, no expiry second. The etag is a weak
    validator (§16.2), so two bodies that differ only in a handle's
    expiry second are the same playlist for caching; minting fresh
    handles every call still hands the client a live token."""
    parts = [f"feed|{'' if work_id is None else int(work_id)}"]
    for row in rows:
        parts.append(f"{int(row['id'])}:"
                     f"{redact.scrub_text(row['title'] or 'Untitled')}")
    return "|".join(parts)


def render_feed_playlist(rows, *, base_url: str, secret: str) -> str:
    lines = ['#EXTM3U']
    for row in rows:
        title = redact.scrub_text(row["title"] or "Untitled")
        runtime = int(row["episode_runtime"] or row["runtime_minutes"] or 0)
        duration = runtime * 60 if runtime > 0 else -1
        handle = redact.mint_token(int(row["id"]), secret) if secret else str(row["id"])
        target = (f"{base_url}{BASE_PATH}/resolve/"
                  f"{urllib.parse.quote(handle, safe='')}")
        lines.append(f'#EXTINF:-1 tvg-name="{title}" group-title="{title}",{title}')
        lines.append(target)
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def feed_playlist(conn, *, work_id, base_url: str, secret: str) -> str:
    """An IPTV playlist of what a player may actually start right now.

    Titles are our own display title with brands removed, and every entry is
    addressed to *our* host through our own resolver — a playlist naming an
    upstream server would undo everything this layer exists to do.
    """
    return render_feed_playlist(feed_playlist_rows(conn, work_id=work_id),
                                base_url=base_url, secret=secret)


# ── GET /resolve/{link_id} (§12, B13) ────────────────────────────────────────

def link_row(conn, link_id: int, *, operator: bool):
    """One `cat_links` row inside the adult scope.

    A row that is not published and a row that does not exist both answer `None`,
    so the caller cannot tell them apart — which is the whole of §13.
    """
    where = "l.id = :id" if operator else f"l.id = :id AND {adult_scope('w', conn)}"
    return conn.execute(
        f"""
        SELECT l.*, w.is_18_plus, w.title AS work_title,
               w.poster_url AS work_poster_url FROM cat_links l
        JOIN cat_works w ON w.id = l.work_id WHERE {where}
        """, {"id": int(link_id)}).fetchone()


def link_row_by_ledger(conn, ledger_id: int, *, operator: bool):
    """One `cat_links` row for a LEDGER id, inside the adult scope.

    H4 R7: the app reports with the bundle's `stream_id`, which is minted from
    `ledger_link_id` — a `download_sources` id (`catalog_api.py`, Session 111) —
    not from the projected `cat_links.id` `link_row` reads. Resolving by
    `ledger_link_id` is what makes a report land on the link the player actually
    tried; resolving by `l.id` answered the wrong row (or 404) whenever the two
    sequences disagreed. A row that is not published and a row that does not
    exist both answer `None`, so the caller cannot tell them apart — which is
    the whole of §13. First row wins when a projection carries the ledger id
    twice.
    """
    where = "l.ledger_link_id = :id" if operator else \
        f"l.ledger_link_id = :id AND {adult_scope('w', conn)}"
    return conn.execute(
        f"""
        SELECT l.*, w.is_18_plus FROM cat_links l
        JOIN cat_works w ON w.id = l.work_id WHERE {where}
        ORDER BY l.id ASC LIMIT 1
        """, {"id": int(ledger_id)}).fetchone()


def ledger_source_id(conn, row):
    """Map a projected link back to its ledger row, so the JIT resolver — which
    owns the bridge recipes — is reused rather than copied (§12 "wraps
    `resolve_live_source` without its fall-through bug").

    `cat_links` deliberately holds no foreign key into the ledger: a projection
    must survive a rebuild of the rows it was read from, so the join is by the URL
    the link was built from.
    """
    try:
        found = conn.execute(
            """
            SELECT s.id FROM download_sources s
            WHERE s.source_url = :url OR s.final_url = :url
               OR s.final_url = :final OR s.source_url = :final
            ORDER BY CASE WHEN s.status = 'active' THEN 0 ELSE 1 END, s.id DESC
            LIMIT 1
            """, {"url": row["url"], "final": row["final_url"]}).fetchone()
    except sqlite3.Error:
        return None
    return int(found["id"]) if found else None


def static_url(row) -> str:
    """A URL a player may be sent to right now, or nothing.

    Only a non-ephemeral, live link whose own classification says it opens
    directly qualifies. `resolve_required` is deliberately excluded: Layer 1
    classified it as a hoster *page*, and 302-ing a player to a page is how a
    link used to look alive while playing nothing. Everything else goes through
    the resolver or fails honestly — which is the one thing a dead or expiring
    link can never again do: answer 200.
    """
    if int(row["ephemeral"] or 0):
        return ""
    if str(row["state"] or "") not in ("active", "unknown", "unchecked"):
        return ""
    if str(row["playability"] or "") not in ("stream", "both", "download"):
        return ""
    return str(row["final_url"] or row["url"] or "")


#: The User-Agent the static probe sends: the same bare agent the
#: probe layer (`current_hosts.USER_AGENT`) uses, so a host that
#: answers the resolver's probes answers this one too. Pinned equal
#: by `test_api_v2`.
_STATIC_PROBE_USER_AGENT = "Mozilla/5.0"

#: Seconds one static-URL liveness probe may take (API-05). A stored
#: URL that never answers must fail fast, not eat the /resolve
#: caller's budget — the v1 stream route pays the same shape of probe
#: per cached serve (Stage-2), and this is the v2 static path's
#: equivalent.
_STATIC_PROBE_TIMEOUT_SECONDS = 5.0

#: Verdicts `_probe_static_url` returns. "alive": serve it. "dead":
#: record it in the negative cache and fall through to live resolve.
#: "unknown": fall through WITHOUT recording — a blocked (403/429),
#: challenged, or unreachable host is evidence about the network, not
#: about the link, and the next press may prove it live.
_STATIC_PROBE_ALIVE = "alive"
_STATIC_PROBE_DEAD = "dead"
_STATIC_PROBE_UNKNOWN = "unknown"


class _NoFollowRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect handler that never follows: a 3xx surfaces as an
    HTTPError carrying its Location, so the probe reads the stored
    URL's own answer instead of chasing it — and never downloads a
    body."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _static_probe_exchange(url, *, method, range_bytes=None):
    """One no-follow exchange against a stored URL.

    Returns ``(status, headers, body)``: headers is a lowercased dict,
    body at most 2 bytes — a Range GET a host answers with 200 still
    yields only 2 bytes here, so the probe never downloads a file. A
    transport failure answers ``(0, {}, b"")``; an HTTP error answers
    its own status with its headers. Never raises.
    """
    req_headers = {"User-Agent": _STATIC_PROBE_USER_AGENT}
    if range_bytes is not None:
        req_headers["Range"] = f"bytes={range_bytes[0]}-{range_bytes[1]}"
    req = urllib.request.Request(url, headers=req_headers, method=method)
    opener = urllib.request.build_opener(_NoFollowRedirect())
    try:
        with opener.open(req, timeout=_STATIC_PROBE_TIMEOUT_SECONDS) as resp:
            body = resp.read(2)
            return (int(resp.status),
                    {str(k).lower(): str(v)
                     for k, v in resp.headers.items()}, body)
    except urllib.error.HTTPError as exc:
        hdrs = {}
        try:
            hdrs = {str(k).lower(): str(v)
                    for k, v in (exc.headers or {}).items()}
        except Exception:  # noqa: BLE001 — headers are best-effort
            hdrs = {}
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return (int(exc.code), hdrs, b"")
    except Exception:  # noqa: BLE001 — timeout, DNS, reset: transport
        return (0, {}, b"")


def _static_probe_is_page(headers) -> bool:
    """True when a probe answer's Content-Type names an HTML page.

    A stored URL that answers a page is not playable media — the shape
    `static_url` already refuses (`resolve_required`): serving it hands
    the player a page that looks alive while playing nothing.
    """
    content_type = str((headers or {}).get("content-type") or "")
    return content_type.split(";", 1)[0].strip().lower() == "text/html"


def _probe_static_url(url) -> str:
    """One cheap liveness probe of a stored static URL.

    HEAD first, no-follow: 200/206 is alive (unless the Content-Type
    names a page — a deleted-file landing page answers 200 too), a 3xx
    with a Location is alive (the stored URL still resolves somewhere;
    the player follows it), 404/410 is dead. 429/403 and anything else
    is unknown — back off, do not hammer, do not record: the
    fall-through to live resolve is the retry, with the resolver's own
    headers and bridges. A HEAD the host refuses outright (405/501)
    earns one 1-byte Range GET; that is the whole retry budget (at most
    two requests, only when the first was method-refused). Never raises.
    """
    try:
        status, headers, _body = _static_probe_exchange(url, method="HEAD")
    except Exception:  # noqa: BLE001 — the exchange never raises; belt
        return _STATIC_PROBE_UNKNOWN
    if status in (200, 206):
        return (_STATIC_PROBE_DEAD if _static_probe_is_page(headers)
                else _STATIC_PROBE_ALIVE)
    if status in (301, 302, 303, 307, 308):
        return (_STATIC_PROBE_ALIVE if headers.get("location")
                else _STATIC_PROBE_UNKNOWN)
    if status in (404, 410):
        return _STATIC_PROBE_DEAD
    if status in (405, 501):
        try:
            status, headers, _body = _static_probe_exchange(
                url, method="GET", range_bytes=(0, 0))
        except Exception:  # noqa: BLE001
            return _STATIC_PROBE_UNKNOWN
        if status in (200, 206):
            return (_STATIC_PROBE_DEAD if _static_probe_is_page(headers)
                    else _STATIC_PROBE_ALIVE)
        if status in (301, 302, 303, 307, 308):
            return (_STATIC_PROBE_ALIVE if headers.get("location")
                    else _STATIC_PROBE_UNKNOWN)
        if status in (404, 410):
            return _STATIC_PROBE_DEAD
        return _STATIC_PROBE_UNKNOWN
    return _STATIC_PROBE_UNKNOWN


def _ledger_known_dead(conn, source_id: int) -> bool:
    """True when the bank already proved this ledger row dead.

    The same law `resolved_cache.lookup_cache` applies before serving
    a banked row — a fresh negative-cache record at the current
    resolver version — so the static path and the bank agree on what
    "known dead" means. Fail-open: no record, a stale record, an
    old-version record, or any read fault all answer False, and the
    caller probes as before.
    """
    try:
        import resolved_cache
        return bool(resolved_cache._ledger_recently_failed(
            conn, int(source_id), now=time.time()))
    except Exception:  # noqa: BLE001 — a cache fault is "unknown"
        return False


def _resolve_banked_hit(conn, source_id):
    """A servable banked resolution for this ledger row, or None.

    FIX 1 (speed, 2026-12-08): the short-TTL cache read for
    `/api/v2/resolve`. `resolved_cache.lookup_cache` (want="watch") is
    the shared law — the same check `/api/v1/stream` serves by: the
    row must be inside `reverify_after`, its failure circuit closed,
    no fresh negative-cache record on the ledger row (H4 R7), kind
    file-or-playlist. An IP-bound row reads as a miss here (no client
    IP is carried on this path, so the safe default refuses it) and
    the caller falls through to the live resolve. A cache fault is
    "unknown", never an error: the caller resolves live exactly as
    before.
    """
    try:
        import ops_db
        import resolved_cache
        # G3 (§3.1): the cache lives in the ops file — the H4 R7
        # recently-failed guard reads the ledger connection
        # (`ledger_conn=conn`), exactly as `_prepare_cache_hit` does.
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            return resolved_cache.lookup_cache(
                ops_conn, int(source_id), want="watch", ledger_conn=conn)
    except Exception:  # noqa: BLE001 — a cache fault is "unknown"
        return None


def resolve_target(conn, *, link_id: int, operator: bool):
    """``("not_found", None)`` / ``("failed", details)`` / ``("url", payload)``."""
    row = link_row(conn, link_id, operator=operator)
    if row is None:
        return "not_found", None
    direct = static_url(row)
    source_id = None
    if direct:
        # API-05: a stored URL is served only after a liveness probe —
        # a row labelled `active` whose token has expired (any FSL/Google
        # row banked weeks ago) used to reach the player unprobed.
        source_id = ledger_source_id(conn, row)
        if source_id is None or not _ledger_known_dead(conn, source_id):
            verdict = _probe_static_url(direct)
            if verdict == _STATIC_PROBE_ALIVE:
                return "url", {"url": direct, "refreshed": False, "cached": True,
                               "title": row["work_title"],
                               "poster_url": row["work_poster_url"]}
            if verdict == _STATIC_PROBE_DEAD and source_id is not None:
                # Measured evidence: this press proved the stored URL
                # dead, so the bank records it (the same write the
                # dead-handle client report makes) and the next press
                # skips the serve. G3 (§3.1): the record is the ops-side
                # retirement (`_retire_cache_row`) — the API writes no
                # ledger negative-cache row — so the next press still
                # probes the static URL once (the ledger has no fresh
                # record for `_ledger_known_dead` to read), but the
                # banked row is refused at once and the fall-through
                # below re-proves the copy or its siblings. Best-effort:
                # a record failure must never break the fall-through below.
                try:
                    _retire_cache_row(conn, int(source_id))
                except Exception:  # noqa: BLE001
                    pass
        # Dead, unknown, or known-dead: fall through to live resolve,
        # which re-proves the copy (or its siblings) or fails honestly.
    if source_id is None:
        source_id = ledger_source_id(conn, row)
    if source_id is None:
        return "failed", {"link_id": int(link_id), "reason": "no_ledger_source"}
    # FIX 1 (speed, 2026-12-08): the bank may already hold a
    # probe-accepted resolution for this link — the detail warm or an
    # earlier press banked it — while the static probe above could say
    # nothing (unknown: the host 403'd / challenged / never answered
    # the HEAD), or there was no static URL to probe at all. Serve
    # the banked row at once instead of paying a full live resolve
    # for the same answer, so a repeat /resolve (or a rung switch
    # that re-resolves) is instant while warm. The bank is consulted
    # ONLY here, after the static probe: an alive static URL still
    # serves exactly as before (API-05), a dead one still retired
    # the row first, and `lookup_cache` itself refuses a row the
    # ledger just proved dead — the negative-cache play ladder and
    # the /play winner selection are untouched.
    banked = _resolve_banked_hit(conn, int(source_id))
    if banked is not None:
        return "url", {"url": banked["url"],
                       "title": row["work_title"],
                       "poster_url": row["work_poster_url"],
                       "refreshed": False,
                       "cached": True,
                       "mime_type": banked.get("mime_type"),
                       "file_size_bytes": banked.get("file_size_bytes"),
                       "resumable": bool(banked.get("is_resumable")),
                       "expires_in": banked.get("expires_in")}
    import fast_fetch
    try:
        result = fast_fetch.resolve_live_source(int(source_id), v2=True)
    except Exception:
        return "failed", {"link_id": int(link_id), "reason": "resolver_error"}
    if result.get("success") and result.get("url"):
        return "url", {"url": result["url"],
                       "title": row["work_title"],
                       "poster_url": row["work_poster_url"],
                       "refreshed": bool(result.get("refreshed")),
                       "cached": bool(result.get("cached")),
                       "mime_type": result.get("mime_type"),
                       "file_size_bytes": result.get("file_size_bytes"),
                       "resumable": bool(result.get("is_resumable")),
                       "expires_in": 6 * 3600 if result.get("is_temporary") else None}
    # B13: the resolver no longer answers `success: true` with a stale URL, so an
    # exhausted ladder reaches here as a failure instead of a fake playable.
    if str(result.get("code") or "") == "not_found":
        return "not_found", None
    return "failed", {"link_id": int(link_id),
                      "reason": str(result.get("reason") or "re_resolve_failed")}


# ── POST /links/{id}/report (§12; feeds axis 2) ──────────────────────────────

def ensure_side_tables(conn) -> None:
    """Client telemetry is ingest, not projection, so it gets its own tables and
    never a `cat_*` one: `catalog_v2.project(reset=True)` rebuilds those from
    scratch and would erase the evidence reports exist to accumulate.

    G3 (§3.1): `conn` is the OPS connection (opened by `ops_db.ops_write`),
    never the ledger — the table lives in the ops file beside the ledger,
    so a re-projection still cannot erase it, and the API writes no
    ledger row. Callers must open the ops connection first; this only
    runs the DDL on the connection they hand in."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_link_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_id INTEGER NOT NULL,
            work_id INTEGER,
            event TEXT NOT NULL,
            latency_ms INTEGER,
            detail TEXT,
            client_ref TEXT,
            reported_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_client_reports_link"
        " ON client_link_reports(link_id, reported_at DESC)")


def record_link_report(conn, *, link_id: int, work_id, event: str, latency_ms,
                       detail: str, client_ref: str) -> int:
    """Record one client link report. `conn` is the OPS connection.

    G3 (§3.1) — why this is an ops table, not a spool `apply_verdicts`
    job: the `link_state._apply_batch` update shape does NOT fit a
    client report. A report is telemetry (a `client_link_reports`
    journal row) plus one evidence sample — `_apply_batch` journals no
    client reports, and it unconditionally moves the sweep cursor to
    `cursor_to` (`link_state._write_cursor` sets `last_id` outright),
    so a job submitted without a real cursor would rewind the sweep to
    0; a single client event is also not a verdict (one "failed" must
    not mark a link dead). The report therefore lands in the ops file
    via `ops_db.ops_write`, where the daemon can consume it later, and
    the `cat_link_evidence` ledger insert is gone from this path — the
    daemon owns that table now, through `_apply_batch`'s `sync_proj`
    evidence writes. The `cat_link_evidence` branch below is kept only
    as a no-op guard: on an ops connection the table is absent, so the
    check answers False and nothing is written; it must never be
    re-pointed at a ledger connection from here.
    """
    # Both strings are typed by a client about somebody's server, and this row is
    # read back: `cat_link_evidence.error` (which the wire then prints as
    # `probe_error`) is the scrubbed copy, so storing the raw one here would keep a
    # provenance string in our catalog under a different name.
    detail_text = redact.scrub_text(str(detail or ""))[:200]
    ensure_side_tables(conn)
    cursor = conn.execute(
        "INSERT INTO client_link_reports (link_id, work_id, event, latency_ms, detail,"
        " client_ref, reported_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (int(link_id), work_id, event, latency_ms, detail_text,
         redact.scrub_text(str(client_ref or ""))[:64], time.time()))
    if catalog_api._has_table(conn, "cat_link_evidence"):
        # The measured axis is the point of the report: one confirmation per event,
        # `ok` for a source that played, not for one that stalled or failed.
        conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, latency_ms, error)"
            " VALUES (?, ?, ?, ?, ?)",
            (int(link_id), time.time(), 1 if event in ("played", "resolved") else 0,
             latency_ms, detail_text or None))
    return int(cursor.lastrowid or 0)


def _retire_cache_row(ledger_conn, link_id: int) -> None:
    """Retire one banked row at once, through the ops file (G3 §3.1).

    The pre-G3 equivalent wrote the LEDGER negative cache
    (`fast_fetch._record_resolve_failure_on`), which made
    `lookup_cache` refuse the banked row at once via
    `_ledger_recently_failed`. The API can no longer write the ledger,
    so the same refusal is bought on the ops side instead: strike the
    resolved-cache circuit to its `MAX_FAIL_COUNT` budget in one short
    ops write, which `lookup_cache` refuses exactly like a fresh
    negative-cache record. What this does NOT replace: the ledger
    negative cache itself — the /play walk's
    `_release_has_unfailed_candidate` still reads the ledger, so a
    retired-here link may still be *walked to* as a candidate (its
    banked row is refused, so the walk live-resolves and fails over
    instead of serving it). The daemon owns the ledger record; this
    keeps the client-facing refusal immediate. Callers treat any
    failure as best-effort and swallow it.
    """
    import ops_db
    import resolved_cache
    with ops_db.ops_write(ledger_conn=ledger_conn,
                          timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
        for _ in range(resolved_cache.MAX_FAIL_COUNT):
            resolved_cache.note_failure(ops_conn, int(link_id))


# ── device probes (§2 / §10 of the device-probe design) ───────────────────
#
# The server half of the crowd prober: assignment (`GET
# /api/v2/probes/assign`) hands each device a leased slice of links to
# check, and the batch report (`POST /api/v2/probes/report`) takes the
# results back in packets. Both read the live prober config fresh from
# `app_remote_config` on every call (the server is the authority —
# §10.3); the app's copy of the config is only a hint. The folding
# itself is the daemon's job (`radd_scheduler.apply_device_probes`),
# never this route's: the API writes no ledger row (G3 §3.1).

def _device_token_hash(handler):
    """The caller's per-install token, as the SHA-256 the server stores.

    None when the header is absent or not a UUID — a caller with no
    token gets no work and stores no report, never a minted identity.
    """
    import device_probes

    try:
        raw = handler.headers.get("X-Device-Token")
    except Exception:  # noqa: BLE001 — a header read must not 500 the route
        raw = None
    return device_probes.device_token_hash(raw)


def route_probes_assign(handler, conn, query, *, rid: str, path: str,
                        operator: bool, secret: str) -> None:
    """GET /api/v2/probes/assign — one leased batch of links to check.

    Order (design §10.4): read the live config fresh; off returns []
    and writes no lease; the frequency throttle and the daily cap
    return [] too (an empty assignment, not an error — the device
    simply has no work yet); then pick the batch from the queue and
    write its leases atomically under the ops flock.
    """
    import device_probes
    import ops_db

    token_hash = _device_token_hash(handler)
    if token_hash is None:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="A per-install device token (X-Device-Token) is required.")
        return
    config = device_probes.read_probe_config(conn)
    if not config["probe_enabled"]:
        json_response(handler, {"ok": True, "probe_enabled": False,
                                "assignments": []},
                      rid=rid, cache=CACHE_NO_STORE, operator=operator)
        return
    now = time.time()
    try:
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            last_assigned = device_probes.device_last_assignment_at(
                ops_conn, token_hash)
            reported_today = device_probes.device_reports_today(
                ops_conn, token_hash, now=now)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The assignment could not be read right now.",
                headers=[("Retry-After", "60")])
        return
    window = device_probes.PROBE_FREQUENCY_WINDOW_S[config["probe_frequency"]]
    if window and last_assigned is not None and now - last_assigned < window:
        json_response(handler, {"ok": True, "probe_enabled": True,
                                "assignments": [],
                                "retry_after_seconds": int(
                                    window - (now - last_assigned))},
                      rid=rid, cache=CACHE_NO_STORE, operator=operator)
        return
    if reported_today >= config["probe_daily_cap"]:
        json_response(handler, {"ok": True, "probe_enabled": True,
                                "assignments": []},
                      rid=rid, cache=CACHE_NO_STORE, operator=operator)
        return
    requested = _int_or_none(_q(query, "limit"))
    try:
        with ops_db.ops_write(
                ledger_conn=conn,
                timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
            assignments = device_probes.issue_assignment(
                conn, ops_conn, token_hash=token_hash, config=config,
                secret=secret, now=now,
                adult_where="" if operator else adult_scope("w", conn),
                limit=requested)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The assignment could not be written right now.",
                headers=[("Retry-After", "60")])
        return
    json_response(handler, {
        "ok": True, "probe_enabled": True,
        "assignments": [{"stream_id": item["stream_id"],
                         "lease_seconds": device_probes.PROBE_LEASE_SECONDS,
                         "expires_at": item["expires_at"]}
                        for item in assignments],
        "batch_size": config["probe_batch_size"],
        "policy": config["probe_assign_policy"]},
        rid=rid, cache=CACHE_NO_STORE, operator=operator)


def route_probes_report(handler, conn, body, *, rid: str, path: str,
                        operator: bool, secret: str) -> None:
    """POST /api/v2/probes/report — one batch of probe results.

    Hard rule (design §2, owner 01:55 PKT 8 Dec): results travel in
    packets, never one call per check. At most 100 results per batch,
    at most 1 batch / 5 min per device, at most `probe_daily_cap`
    results per device per day — excess answers 429 + `Retry-After`
    and is not stored. A result is stored only for a link this device
    currently holds a lease on; anything else is dropped and counted,
    never folded. Stored rows are folded by the daemon
    (`apply_device_probes` spool job), never here.
    """
    import device_probes
    import ops_db
    import radd_scheduler

    token_hash = _device_token_hash(handler)
    if token_hash is None:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="A per-install device token (X-Device-Token) is required.")
        return
    results = body.get("results")
    if not isinstance(results, list) or not results:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="`results` must be a non-empty list of probe results.")
        return
    if len(results) > device_probes.PROBE_MAX_RESULTS_PER_BATCH:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="A batch holds at most %d results."
                       % device_probes.PROBE_MAX_RESULTS_PER_BATCH,
                extra={"max_results": device_probes.PROBE_MAX_RESULTS_PER_BATCH})
        return
    config = device_probes.read_probe_config(conn)
    now = time.time()
    try:
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            last_batch = device_probes.device_last_batch_at(
                ops_conn, token_hash)
            reported_today = device_probes.device_reports_today(
                ops_conn, token_hash, now=now)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    if (last_batch is not None
            and now - last_batch < device_probes.PROBE_MIN_BATCH_INTERVAL_S):
        retry = int(device_probes.PROBE_MIN_BATCH_INTERVAL_S
                    - (now - last_batch)) or 1
        problem(handler, code="rate_limited", rid=rid, instance=path,
                detail="One probe batch per device every 5 minutes.",
                headers=[("Retry-After", str(retry))])
        return
    if reported_today + len(results) > config["probe_daily_cap"]:
        problem(handler, code="rate_limited", rid=rid, instance=path,
                detail="This device is over its daily probe cap.",
                headers=[("Retry-After", "86400")])
        return
    app_version = str(body.get("app_version") or "")[:64]
    try:
        accepted, dropped = _store_probe_batch(
            conn, results, token_hash, app_version,
            operator=operator, secret=secret, now=now)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    if accepted:
        try:
            radd_scheduler.submit_job(
                _spool_dir_for_conn(conn), "apply_device_probes",
                "device-probes")
        except Exception:  # noqa: BLE001 — the fold is best-effort here
            pass  # the rows stay unfolded; the next batch's job drains them
    json_response(handler, {
        "ok": True, "accepted": len(accepted),
        "dropped": sum(dropped.values()), "dropped_reasons": dropped,
        "stored": len(accepted)},
        rid=rid, cache=CACHE_NO_STORE, operator=operator)


def _store_probe_batch(conn, results, token_hash, app_version, *,
                       operator: bool, secret: str, now: float):
    """Resolve, lease-check and store one batch. Returns (accepted, dropped).

    Runs inside one ops write: the lease check and the journal insert
    for a link happen in the same transaction, so a lease expiring
    mid-batch cannot admit a report for it.
    """
    import device_probes
    import ops_db

    accepted: list[dict] = []
    dropped: dict[str, int] = {}
    try:
        with ops_db.ops_write(
                ledger_conn=conn,
                timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
            for raw in results:
                sample = device_probes.normalize_probe_result(raw, now=now)
                if sample is None:
                    dropped["invalid"] = dropped.get("invalid", 0) + 1
                    continue
                ledger_id = link_ref_parse(
                    sample["stream_id"], secret, operator=bool(operator))
                if ledger_id is None:
                    dropped["invalid_handle"] = dropped.get("invalid_handle", 0) + 1
                    continue
                row = link_row_by_ledger(conn, int(ledger_id),
                                         operator=bool(operator))
                if row is None:
                    dropped["unknown_link"] = dropped.get("unknown_link", 0) + 1
                    continue
                lease = device_probes.live_lease_for_link(
                    ops_conn, int(row["id"]), token_hash, now=now)
                if lease is None:
                    dropped["not_assigned"] = dropped.get("not_assigned", 0) + 1
                    continue
                if str(lease[1]) != sample["stream_id"]:
                    # The device holds this link under a different
                    # handle (a re-issue after the first lease): the
                    # report names a handle it was never given.
                    dropped["not_assigned"] = dropped.get("not_assigned", 0) + 1
                    continue
                sample["app_version"] = (
                    sample["app_version"] or app_version)[:64]
                ops_conn.execute(
                    "INSERT INTO device_probe_reports (link_id,"
                    " ledger_link_id, device_token_hash, ok, http_status,"
                    " protocol, content_type, size_bytes, latency_ms,"
                    " speed_mbps, accepts_ranges, resumable, cors_open,"
                    " streamable, downloadable, error, checked_at,"
                    " app_version, device_form, source, folded, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, 'device', 0, ?)",
                    (int(row["id"]), int(ledger_id), token_hash,
                     1 if sample["ok"] else 0, sample["http_status"],
                     sample["protocol"], sample["content_type"],
                     sample["size_bytes"], sample["latency_ms"],
                     sample["speed_mbps"],
                     1 if sample["accepts_ranges"] else 0,
                     1 if sample["resumable"] else 0,
                     1 if sample["cors_open"] else 0,
                     1 if sample["streamable"] else 0,
                     1 if sample["downloadable"] else 0,
                     sample["error"], sample["checked_at"],
                     sample["app_version"], sample["device_form"], now))
                ops_conn.execute(
                    "UPDATE probe_assignments SET status = 'reported'"
                    " WHERE lease_id = ?", (str(lease[0]),))
                accepted.append(sample)
    except ops_db.OpsLockBusy:
        raise
    return accepted, dropped


# ── Frankfurt one-time blitz (link-priority design §3) ────────────────────
#
# Server-to-server, not the device prober: Frankfurt gets REAL link
# rows (it probes directly and must not pay a redirect round-trip per
# check) through its own endpoints, authenticated by a shared secret
# (`RADD_FRANKFURT_TOKEN`, env var on both VMs — never in git, never
# in a log, never printed). The device endpoints are NOT reused here:
# they return handles instead of rows and enforce per-device caps
# (1 batch / 5 min, 100/day) that would cap the blitz at 100/day.
# The lease/assign/report pattern is the same — same `probe_assignments`
# table, same live-lease exclusion — so a link leased to Frankfurt
# cannot be assigned to a phone or the sweep, and vice versa.

def _frankfurt_auth(handler) -> str:
    """`"ok" | "missing" | "wrong"` for the `X-Frankfurt-Token` header.

    Constant-time compare against `RADD_FRANKFURT_TOKEN`. The token
    itself is never logged or printed — this function returns only
    the verdict. An unset env var matches nothing: a configured
    secret is required before any token can be right.
    """
    expected = os.environ.get("RADD_FRANKFURT_TOKEN") or ""
    try:
        presented = handler.headers.get("X-Frankfurt-Token")
    except Exception:  # noqa: BLE001 — a header read must not 500 the route
        presented = None
    if presented is None or str(presented) == "":
        return "missing"
    if not expected:
        return "wrong"
    return "ok" if hmac.compare_digest(str(presented), expected) else "wrong"


def route_frankfurt_assign(handler, conn, query, *, rid: str, path: str,
                           operator: bool, secret: str) -> None:
    """GET /api/v2/frankfurt/assign — one leased batch of real link rows.

    Blitz order (design §3.4): top-200 warm titles, top-1,000
    most-demanded, unchecked, stale — oldest-check first inside each
    tier, adult-excluded. Limit clamped 1..150 (default 150). No
    per-device caps: this is a server, not a phone.
    """
    import device_probes
    import ops_db

    auth = _frankfurt_auth(handler)
    if auth == "missing":
        problem(handler, code="unauthorised", rid=rid, instance=path,
                detail="An X-Frankfurt-Token header is required.")
        return
    if auth == "wrong":
        problem(handler, code="forbidden", rid=rid, instance=path,
                detail="The Frankfurt token is not valid.")
        return
    now = time.time()
    requested = _int_or_none(_q(query, "limit"))
    config = device_probes.read_probe_config(conn)
    # Pick the candidate pool BEFORE the ops flock: it is a read-only
    # catalog scan, and holding the flock across it 503'd every other
    # lane (2026-12-12). Lease exclusion stays inside the transaction.
    pool = device_probes.pick_frankfurt_candidates(
        conn, config=config, now=now,
        limit=device_probes.PROBE_CANDIDATE_POOL)
    try:
        with ops_db.ops_write(
                ledger_conn=conn,
                timeout_ms=ops_db.OPS_LOCK_FRANKFURT_TIMEOUT_MS) as ops_conn:
            assignments = device_probes.issue_frankfurt_assignment(
                conn, ops_conn, config=config,
                now=now, limit=requested, pool=pool)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The assignment could not be written right now.",
                headers=[("Retry-After", "60")])
        return
    json_response(handler, {"ok": True, "assignments": assignments},
                  rid=rid, cache=CACHE_NO_STORE, operator=operator)


def route_frankfurt_report(handler, conn, body, *, rid: str, path: str,
                           operator: bool, secret: str) -> None:
    """POST /api/v2/frankfurt/report — one batch of blitz results.

    At most 100 results per batch; flood guard at most 1 batch per
    second per token (429 + `Retry-After`). No per-day cap. A result
    is stored only for a link Frankfurt currently holds a live lease
    on, under the lease id it was given; anything else is dropped and
    counted, never folded. Stored rows carry `source='frankfurt'` and
    are folded by the daemon (`apply_device_probes` spool job), never
    here.
    """
    import device_probes
    import ops_db
    import radd_scheduler

    auth = _frankfurt_auth(handler)
    if auth == "missing":
        problem(handler, code="unauthorised", rid=rid, instance=path,
                detail="An X-Frankfurt-Token header is required.")
        return
    if auth == "wrong":
        problem(handler, code="forbidden", rid=rid, instance=path,
                detail="The Frankfurt token is not valid.")
        return
    results = body.get("results")
    if not isinstance(results, list) or not results:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="`results` must be a non-empty list of probe results.")
        return
    if len(results) > device_probes.PROBE_MAX_RESULTS_PER_BATCH:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="A batch holds at most %d results."
                       % device_probes.PROBE_MAX_RESULTS_PER_BATCH,
                extra={"max_results": device_probes.PROBE_MAX_RESULTS_PER_BATCH})
        return
    now = time.time()
    try:
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            last_batch = device_probes.device_last_batch_at(
                ops_conn, device_probes.FRANKFURT_TOKEN_HASH)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    if (last_batch is not None
            and now - last_batch
            < device_probes.FRANKFURT_MIN_BATCH_INTERVAL_S):
        retry = int(device_probes.FRANKFURT_MIN_BATCH_INTERVAL_S
                    - (now - last_batch)) or 1
        problem(handler, code="rate_limited", rid=rid, instance=path,
                detail="One Frankfurt batch per second.",
                headers=[("Retry-After", str(retry))])
        return
    try:
        accepted, dropped = _store_frankfurt_batch(
            conn, results, now=now)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    if accepted:
        try:
            radd_scheduler.submit_job(
                _spool_dir_for_conn(conn), "apply_device_probes",
                "device-probes")
        except Exception:  # noqa: BLE001 — the fold is best-effort here
            pass  # the rows stay unfolded; the next batch's job drains them
    json_response(handler, {
        "ok": True, "accepted": len(accepted),
        "dropped": sum(dropped.values()), "dropped_reasons": dropped,
        "stored": len(accepted)},
        rid=rid, cache=CACHE_NO_STORE, operator=operator)


def _store_frankfurt_batch(conn, results, *, now: float):
    """Resolve, lease-check and store one Frankfurt batch. Returns (accepted, dropped).

    Runs inside one ops write: the lease check and the journal insert
    for a link happen in the same transaction, so a lease expiring
    mid-batch cannot admit a report for it. Resolution is by the
    real `link_id` the result carries — Frankfurt was assigned real
    rows, so no handle is minted or decoded. The stored `lease_id`
    must be the live lease's own id: a result naming a lease Frankfurt
    no longer holds (expired, reported, re-issued) is dropped.
    """
    import device_probes
    import ops_db

    accepted: list[dict] = []
    dropped: dict[str, int] = {}
    try:
        with ops_db.ops_write(
                ledger_conn=conn,
                timeout_ms=ops_db.OPS_LOCK_FRANKFURT_TIMEOUT_MS) as ops_conn:
            for raw in results:
                sample = device_probes.normalize_probe_result(
                    raw, now=now, frankfurt=True)
                if sample is None:
                    dropped["invalid"] = dropped.get("invalid", 0) + 1
                    continue
                link_id = int(sample["link_id"])
                row = conn.execute(
                    "SELECT id, ledger_link_id FROM cat_links WHERE id = ?",
                    (link_id,)).fetchone()
                if row is None:
                    dropped["unknown_link"] = dropped.get("unknown_link", 0) + 1
                    continue
                if row["ledger_link_id"] is None:
                    dropped["unknown_link"] = dropped.get("unknown_link", 0) + 1
                    continue
                lease = device_probes.live_lease_for_link(
                    ops_conn, link_id, device_probes.FRANKFURT_TOKEN_HASH,
                    now=now)
                if lease is None:
                    dropped["not_assigned"] = dropped.get("not_assigned", 0) + 1
                    continue
                if str(raw.get("lease_id") or "") != str(lease[0]):
                    dropped["not_assigned"] = dropped.get("not_assigned", 0) + 1
                    continue
                ops_conn.execute(
                    "INSERT INTO device_probe_reports (link_id,"
                    " ledger_link_id, device_token_hash, ok, http_status,"
                    " protocol, content_type, size_bytes, latency_ms,"
                    " speed_mbps, accepts_ranges, resumable, cors_open,"
                    " streamable, downloadable, error, checked_at,"
                    " app_version, device_form, source, folded, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, 'frankfurt', 0, ?)",
                    (link_id, int(row["ledger_link_id"]),
                     device_probes.FRANKFURT_TOKEN_HASH,
                     1 if sample["ok"] else 0, sample["http_status"],
                     sample["protocol"], sample["content_type"],
                     sample["size_bytes"], sample["latency_ms"],
                     sample["speed_mbps"],
                     1 if sample["accepts_ranges"] else 0,
                     1 if sample["resumable"] else 0,
                     1 if sample["cors_open"] else 0,
                     1 if sample["streamable"] else 0,
                     1 if sample["downloadable"] else 0,
                     sample["error"], sample["checked_at"],
                     sample["app_version"], sample["device_form"], now))
                ops_conn.execute(
                    "UPDATE probe_assignments SET status = 'reported'"
                    " WHERE lease_id = ?", (str(lease[0]),))
                accepted.append(sample)
    except ops_db.OpsLockBusy:
        raise
    return accepted, dropped


# ── routing ──────────────────────────────────────────────────────────────────

def is_v2(path: str) -> bool:
    return path == BASE_PATH or path.startswith(BASE_PATH + "/")


def _tail(path: str) -> list[str]:
    return [urllib.parse.unquote(piece) for piece in path.split("/") if piece][2:]


def shape_allowed(method: str, segments: list[str]) -> bool:
    """True when this path is one of §12's documented shapes for its head.

    An unknown head is allowed through: it reaches the `not_found` fall-through at
    the end of the dispatcher and answers the same sentence it always did.
    """
    head = segments[0] if segments else ""
    wanted = ROUTE_ARITY.get(method or "GET", {}).get(head)
    return wanted is None or len(segments) in wanted


def bucket_for(path: str, method: str = "GET", warm: bool = False) -> str:
    """Which shared `redact.limiter` bucket this request pays into.

    `warm` is True for a `redirect=0` press: the descriptor-only form that
    never 302s. Only `resolve` has one, and it pays the `warm` bucket like
    the v1 redirector's — a background check must never spend a Play."""
    segments = _tail(path)
    head = segments[0] if segments else ""
    if method == "POST":
        if head == "play":
            return ROUTE_BUCKETS["play"]
        if head == "download":
            return ROUTE_BUCKETS["download"]
        if head == "links" and len(segments) == 3 and segments[2] == "report":
            return ROUTE_BUCKETS["report"]
        if head == "recipe" and len(segments) == 2 and segments[1] == "report":
            return ROUTE_BUCKETS["report"]
        if head == "episodes" and len(segments) == 3 and segments[2] == "offset":
            return ROUTE_BUCKETS["offset"]
        if head == "enrich":
            return ROUTE_BUCKETS["enrich"]
        if head == "probes":
            return ROUTE_BUCKETS["probes"]
        if head == "frankfurt":
            return ROUTE_BUCKETS["frankfurt"]
        return ROUTE_BUCKETS["browse"]
    if head == "resolve":
        return "warm" if warm else ROUTE_BUCKETS["resolve"]
    return ROUTE_BUCKETS.get(head, "browse")


def link_ref_parse(handle, secret: str, *, operator: bool) -> int | None:
    """Our own opaque handle → a `cat_links` row id, or ``None``.

    `redact.parse_token` owns this rule and already carries the one exception:
    the plain integer form is accepted when ``signed_only`` is False (the loopback
    port, where the operator's own curl and healing scripts address rows directly)
    and refused when it is True, because a row id is *enumerable* — walking
    1..N would harvest every file URL we hold without our API ever naming a host.
    A fallback here that retried `handle.isdigit()` cancelled that rule on the
    public port, so there is deliberately no fallback.
    """
    return redact.parse_token(handle, secret, signed_only=not operator)


def link_ref_for(link_id: int, secret: str) -> str:
    """The public address of one link: a handle we minted, never the row id (§16.9)."""
    return redact.mint_token(int(link_id), secret) if secret else str(int(link_id))


def _ledger_stream_handle(conn, link_id: int, secret: str) -> str | None:
    """The v1-stream handle for one projected link, or ``None``.

    Session 111: `link_ref_for` speaks the cat universe — right for
    `/resolve/{handle}`, wrong for a field named `stream_id`, which a
    client presses at `/api/v1/stream` where the token is parsed as a
    `download_sources` id. The projected `ledger_link_id` IS that id, so
    the handle is minted from it; a row without one has no pressable
    stream handle. Fail closed on a missing row or an unreadable column
    (a projection predating `ledger_link_id`): no handle, never a guess.
    """
    try:
        row = conn.execute("SELECT ledger_link_id FROM cat_links WHERE id = ?",
                           (int(link_id),)).fetchone()
    except sqlite3.Error:
        return None
    ledger_id = row[0] if row is not None else None
    if ledger_id is None:
        return None
    return redact.mint_token(int(ledger_id), secret) if secret else str(int(ledger_id))


def _public_art(result: dict, *, base_url: str, secret: str) -> dict:
    """Replace a Layer-2 raw image URL with our own art handle, in place.

    `suggest` is the one read-model shape that still carries a stored image URL
    under its own name; every other shape publishes the structured `poster`
    object `catalog_api._images` builds. Rewriting it here keeps type-ahead and
    cards byte-identical for the same artwork — and if we did not, `deny_raw_urls`
    would silently delete the field instead, which is a worse client outcome than
    a handle that resolves.
    """
    for item in result.get("items") or []:
        if not isinstance(item, dict) or "poster_url" not in item:
            continue
        raw = item.pop("poster_url")
        item["poster"] = catalog_api._images(
            {"id": item.get("id"), "poster_url": raw},
            base_url=base_url, secret=secret)["poster"]
    return result


def listing_kwargs(query: dict, *, operator: bool, for_search: bool) -> dict:
    kwargs = {
        # `content_type` is the name the function layer and the docs use;
        # `type`/`work_type` are the legacy aliases the app sends today.
        # The explicit name wins when several are sent. (2026-11-16:
        # `content_type=series` was silently dropped here, so v2 browse
        # and search returned the whole catalog for it.)
        "content_type": (_q(query, "content_type") or _q(query, "type")
                         or _q(query, "work_type") or None),
        "genres": _q_list(query, "genre", "genres"),
        "languages": _q_list(query, "language", "languages"),
        "qualities": _q_list(query, "quality", "qualities"),
        "sort": _q(query, "sort") or ("relevance" if for_search else "trending"),
        "order": _q(query, "order") or "desc",
        "cursor": _q(query, "cursor") or None,
        "limit": _int_or_none(_q(query, "limit")) or catalog_api.DEFAULT_LIMIT,
        "include_adult": bool(operator),
        "q": _q(query, "q") or None,
    }
    if not for_search:
        kwargs.update({
            "available": _available(query),
            "year_from": _int_or_none(_q(query, "year_from")),
            "year_to": _int_or_none(_q(query, "year_to")),
            "min_quality": _int_or_none(_q(query, "min_quality")),
            "animated": _tri_state(query, "animated"),
            "country": _q_list(query, "country") or None,
            "industry": _q_list(query, "industry") or None,
        })
    return kwargs


def route_get(handler, path: str, query: dict, *, db_path, operator: bool,
              base_url: str, secret: str) -> bool:
    """Serve one v2 GET. Returns True when this module answered."""
    if not is_v2(path):
        return False
    segments = _tail(path)
    rid = request_id()
    handler.v2_method = "GET"
    # A `redirect=0` resolve answers metadata, never the file: on a bare
    # mount the peeked triple must name the warm bucket, not play.
    warm = (path.startswith("/api/v2/resolve/")
            and query.get("redirect", ["1"])[0] in ("0", "false", "no"))
    attach_rate_headers(handler, path, "GET", warm=warm)
    if not shape_allowed("GET", segments):
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such v2 route.")
        return True
    catalog_api.configure_public(base_url, secret)
    with session(db_path) as conn:
        if not has_catalog(conn):
            problem(handler, code="unavailable", rid=rid, instance=path,
                    detail="The catalog projection has not been built yet.",
                    headers=[("Retry-After", "60")])
            return True
        versions = version_vector(conn)
        stamp = projected_at(conn)
        head = segments[0] if segments else ""

        if head == "manifest":
            payload = manifest_payload(conn)
            etag = etag_for(json.dumps(payload, sort_keys=True, default=str), versions)
            if etag_matches(str(handler.headers.get("If-None-Match") or ""), etag):
                not_modified(handler, cache=CACHE_MANIFEST, etag=etag, rid=rid,
                             last_modified=stamp)
                return True
            json_response(handler, payload, rid=rid, cache=CACHE_MANIFEST, etag=etag,
                          last_modified=stamp, operator=operator)
            return True

        if head in ("browse", "search"):
            for_search = head == "search"
            # An empty `q` is not a malformed search: `catalog_api.search`
            # answers it with an empty page by design, and the app search
            # screen sends a blank query whenever filters are active with
            # no text — a 400 there surfaced as an app error (Firebase Robo,
            # 2026-11-13). `/suggest` below still requires `q`: suggestions
            # genuinely need text.
            kwargs = listing_kwargs(query, operator=operator, for_search=for_search)
            if for_search:
                kwargs["fields"] = _q_list(query, "fields") or None
                result = catalog_api.search(conn, **kwargs)
            else:
                result = catalog_api.browse(conn, **kwargs)
            send_layer2(handler, result, rid=rid, path=path, cache=CACHE_BROWSE,
                        etag_seed=head, rev=versions, last_modified=stamp,
                        operator=operator)
            return True

        if head == "suggest":
            text = _q(query, "q")
            if not text:
                problem(handler, code="invalid_params", rid=rid, instance=path,
                        detail="`q` is required on /suggest.")
                return True
            result = catalog_api.suggest(conn, q=text,
                                         limit=_int_or_none(_q(query, "limit")) or 10,
                                         include_adult=bool(operator))
            _public_art(result, base_url=base_url, secret=secret)
            send_layer2(handler, result, rid=rid, path=path, cache=CACHE_BROWSE,
                        etag_seed=f"suggest|{text}", rev=versions, last_modified=stamp,
                        operator=operator)
            return True

        if head == "works" and len(segments) >= 2 and segments[1]:
            ident = segments[1]
            if len(segments) == 4 and segments[2] == "seasons":
                number = _int_or_none(segments[3])
                if number is None:
                    problem(handler, code="invalid_params", rid=rid, instance=path,
                            detail="Season number must be an integer.")
                    return True
                send_detail(handler,
                            build=lambda: catalog_api.season_detail(
                                conn, work_id=ident, season_number=number,
                                include_adult=bool(operator)),
                            rid=rid, path=path, cache=CACHE_DETAIL,
                            etag_seed=f"season|{ident}|{number}", rev=versions,
                            last_modified=stamp, operator=operator,
                            not_found_detail="No such season in the catalog.",
                            db_key=str(db_path))
                return True
            if len(segments) not in (2,):
                problem(handler, code="not_found", rid=rid, instance=path,
                        detail="No such v2 route.")
                return True
            # 2-button Phase 2: the detail ladder marks the gate bands
            # only for a caller the gate actually binds (free, non-operator).
            # The VIP bit joins the memo seed, so a free caller's body is
            # never served to a VIP caller or the reverse; the gate state
            # itself is memoised up to the 1 h body TTL, the same staleness
            # the memo already accepts for the verification stamps.
            _detail_is_vip = _request_is_vip(
                handler.headers, query, secret=secret)
            _detail_gated = (GATED_QUALITY_BANDS
                             if (_gate_is_on(conn) and not _detail_is_vip
                                 and not operator) else ())
            send_detail(handler,
                        build=lambda: catalog_api.work_detail(
                            conn, work_id=ident, include_adult=bool(operator),
                            fields=_q_list(query, "fields") or None,
                            include_provenance=bool(operator),
                            max_prints=catalog_api.DETAIL_MAX_PRINTS,
                            gated_bands=_detail_gated),
                        rid=rid, path=path, cache=CACHE_DETAIL,
                        etag_seed=f"work|{ident}|{_q(query, 'fields')}"
                        f"|vip={1 if _detail_is_vip else 0}",
                        rev=versions, last_modified=stamp,
                        operator=operator,
                        not_found_detail="No such work in the catalog.",
                        db_key=str(db_path))
            return True

        if head == "episodes" and len(segments) == 2:
            send_detail(handler,
                        build=lambda: catalog_api.episode_detail(
                            conn, episode_id=segments[1],
                            include_adult=bool(operator)),
                        rid=rid, path=path, cache=CACHE_DETAIL,
                        etag_seed=f"episode|{segments[1]}", rev=versions,
                        last_modified=stamp, operator=operator,
                        not_found_detail="No such episode in the catalog.",
                        db_key=str(db_path))
            return True

        if head == "releases" and len(segments) == 2:
            # Session 108: this route is cat-native — v2 speaks cat ids
            # everywhere (works/episodes/seasons take them untranslated),
            # `release_detail` is cat-native, and no live caller sends a
            # legacy id here (the app never calls this route; its detail
            # comes from v1). Translating would redirect a genuine cat
            # id that also exists as a legacy id to a different print.
            send_detail(handler,
                        build=lambda: catalog_api.release_detail(
                            conn, release_id=segments[1],
                            include_adult=bool(operator)),
                        rid=rid, path=path, cache=CACHE_DETAIL,
                        etag_seed=f"release|{segments[1]}", rev=versions,
                        last_modified=stamp, operator=operator,
                        not_found_detail="No such print in the catalog.",
                        db_key=str(db_path))
            return True

        if head == "resolve" and len(segments) == 2:
            handle = segments[1]
            link_id = link_ref_parse(handle, secret, operator=bool(operator))
            if link_id is None:
                problem(handler, code="invalid_params", rid=rid, instance=path,
                        detail="The link reference is not one we issued.")
                return True
            kind, payload = resolve_target(conn, link_id=int(link_id),
                                           operator=bool(operator))
            if kind == "not_found":
                problem(handler, code="not_found", rid=rid, instance=path,
                        detail="No such link in the catalog.")
                return True
            if kind == "failed":
                problem(handler, code="no_playable_source", rid=rid, instance=path,
                        detail="This source could not be re-resolved right now.",
                        extra=payload)
                return True
            # Sweep 2026-11-30: a resolved URL with a raw non-ASCII character
            # would raise UnicodeEncodeError inside send_header and drop the
            # request with no response (the art redirector's live crash).
            # Encode it; an unencodable URL falls through to the JSON body
            # below instead of crashing.
            location = redact.safe_location_url(payload["url"])
            if location is not None and _q(query, "redirect", "1") not in ("0", "false", "no"):
                # The 302 model: the player follows it and gets bytes, the VM
                # moves none of them, and the URL never appears in a JSON body.
                handler.send_response(302)
                handler.send_header("Location", location)
                handler.send_header("Cache-Control", CACHE_NO_STORE)
                for name, value in redact.cors_headers_for(
                        str(handler.headers.get("Origin") or "")):
                    handler.send_header(name, value)
                handler.send_header("X-Request-Id", rid)
                # §16.5 on the redirect too: this path writes its own header block,
                # so the budget the gate already spent has to be repeated here.
                for name, value in (getattr(handler, "rate_headers", []) or []):
                    handler.send_header(name, value)
                handler.send_header("Connection", "close")
                handler.end_headers()
                return True
            issued = link_ref_for(int(link_id), secret)
            # Session 111: `link_ref` is this route's own namespace (a cat id,
            # for re-entering /resolve), but a field named `stream_id` is
            # pressed at /api/v1/stream, which parses its token as a ledger
            # id — echoing the cat handle here 404s exactly like the bundle
            # did. Mint the ledger handle; a row with no ledger id has none.
            stream_handle = _ledger_stream_handle(conn, int(link_id), secret)
            json_response(handler, redact.scrub(deny_flag_keys({
                "ok": True,
                "link_ref": issued,
                "stream_id": stream_handle,
                "kind": "url",
                "title": payload.get("title"),
                "poster_url": payload.get("poster_url"),
                "mime_type": payload.get("mime_type"),
                "file_size_bytes": payload.get("file_size_bytes"),
                "resumable": bool(payload.get("resumable")),
                "expires_in": payload.get("expires_in"),
                "refreshed": bool(payload.get("refreshed")),
            })), rid=rid, cache=CACHE_NO_STORE, operator=operator)
            return True

        if head == "sync":
            scope = _q(query, "scope") or "catalog"
            limit = _int_or_none(_q(query, "limit")) or 100
            result = sync_payload(conn, scope=scope, since=_q(query, "since"),
                                  limit=max(1, min(MAX_SYNC_LIMIT, limit)),
                                  secret=secret, operator=bool(operator))
            if result.get("__error__"):
                code = result.pop("__error__")
                problem(handler, code=code, rid=rid, instance=path,
                        detail="The sync cursor is not one we issued."
                               if code == "cursor_invalid"
                               else "`scope` must be catalog, health or entitlements.")
                return True
            send_layer2(handler, result, rid=rid, path=path, cache=CACHE_NO_STORE,
                        etag_seed=f"sync|{scope}|{_q(query, 'since')}", rev=versions,
                        last_modified=stamp, operator=operator)
            return True

        if head == "collections":
            # No backing table exists (§12 marks it 📝), and an id we cannot look
            # up answers exactly like any other id we cannot look up.
            problem(handler, code="not_found", rid=rid, instance=path,
                    detail="No such collection in the catalog.")
            return True

        if head == "feed.m3u":
            wid = _int_or_none(_q(query, "work_id"))
            rows = feed_playlist_rows(conn, work_id=wid)
            body = render_feed_playlist(rows, base_url=base_url, secret=secret)
            # The validator is over the stable playlist content, NOT the
            # minted body: every call mints fresh handles whose expiry is
            # stamped to the second, so an etag over the body moves across
            # a second boundary and a revalidation answers 200, not 304.
            etag = etag_for(feed_playlist_seed(rows, work_id=wid), versions)
            if etag_matches(str(handler.headers.get("If-None-Match") or ""), etag):
                not_modified(handler, cache=CACHE_DETAIL, etag=etag, rid=rid,
                             last_modified=stamp)
                return True
            filename = f"radd-{_q(query, 'work_id') or 'all'}.m3u"
            handler.send_bytes(body.encode("utf-8"),
                               content_type="application/x-mpegURL; charset=utf-8",
                               extra_headers=(_cache_headers(cache=CACHE_DETAIL,
                                                             etag=etag, rid=rid,
                                                             last_modified=stamp)
                                              + [("Content-Disposition",
                                                  f'attachment; filename="{filename}"')]))
            return True

        if head == "stats":
            payload = stats_payload(conn)
            etag = etag_for(json.dumps(payload["counts"], sort_keys=True, default=str)
                            + json.dumps(payload["catalog"], sort_keys=True,
                                         default=str), versions)
            if etag_matches(str(handler.headers.get("If-None-Match") or ""), etag):
                not_modified(handler, cache=CACHE_BROWSE, etag=etag, rid=rid,
                             last_modified=stamp)
                return True
            json_response(handler, payload, rid=rid, cache=CACHE_BROWSE, etag=etag,
                          last_modified=stamp, operator=operator)
            return True

        if head == "health":
            json_response(handler, health_payload(conn), rid=rid, cache=CACHE_NO_STORE,
                          operator=operator)
            return True

        if head == "probes" and len(segments) == 2 and segments[1] == "assign":
            route_probes_assign(handler, conn, query, rid=rid, path=path,
                                operator=operator, secret=secret)
            return True

        if head == "frankfurt" and len(segments) == 2 and segments[1] == "assign":
            route_frankfurt_assign(handler, conn, query, rid=rid, path=path,
                                   operator=operator, secret=secret)
            return True

    problem(handler, code="not_found", rid=rid, instance=path,
            detail="No such v2 route.")
    return True


# ── POST surface ─────────────────────────────────────────────────────────────

def read_body(handler) -> tuple[dict | None, str]:
    """A parsed JSON object, or the §16.4 code explaining why it is not one."""
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return None, "invalid_params"
    if length < 0 or length > MAX_BODY_BYTES:
        return None, "invalid_params"
    raw = handler.rfile.read(length) if length else b""
    if not raw:
        return {}, ""
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "invalid_params"
    if not isinstance(parsed, dict):
        return None, "invalid_params"
    return parsed, ""


def route_post(handler, path: str, query: dict, *, db_path, operator: bool,
               base_url: str, secret: str) -> bool:
    if not is_v2(path):
        return False
    segments = _tail(path)
    rid = request_id()
    handler.v2_method = "POST"
    attach_rate_headers(handler, path, "POST")
    catalog_api.configure_public(base_url, secret)
    body, body_error = read_body(handler)
    if body_error:
        problem(handler, code=body_error, rid=rid, instance=path,
                detail="The request body must be a JSON object.")
        return True
    if not shape_allowed("POST", segments):
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such v2 route.")
        return True
    head = segments[0] if segments else ""

    with session(db_path) as conn:
        if not has_catalog(conn):
            problem(handler, code="unavailable", rid=rid, instance=path,
                    detail="The catalog projection has not been built yet.",
                    headers=[("Retry-After", "60")])
            return True

        if head == "play":
            route_play(handler, conn, body, rid=rid, path=path, operator=operator,
                       query=query, secret=secret)
            return True

        if head == "download" and len(segments) == 2 and segments[1] == "prepare":
            route_download_prepare(handler, conn, body, rid=rid, path=path,
                                   operator=operator, query=query, secret=secret)
            return True

        if head == "recipe" and len(segments) == 2 and segments[1] == "report":
            route_recipe_report(handler, conn, body, rid=rid, path=path,
                                operator=operator)
            return True

        if head == "links" and len(segments) == 3 and segments[2] == "report":
            # H4 R7: the handle the app sends is the bundle's `stream_id`,
            # minted from `ledger_link_id` — a `download_sources` id — not a
            # `cat_links` id. `link_id` below is that ledger id throughout;
            # the projected row is resolved by it, not by `l.id`.
            link_id = link_ref_parse(segments[1], secret, operator=bool(operator))
            if link_id is None:
                problem(handler, code="invalid_params", rid=rid, instance=path,
                        detail="The link reference is not one we issued.")
                return True
            event = str(body.get("event") or "").strip().lower()
            if event not in REPORT_EVENTS:
                problem(handler, code="invalid_params", rid=rid, instance=path,
                        detail="`event` must be one of " + ", ".join(REPORT_EVENTS) + ".",
                        extra={"allowed": list(REPORT_EVENTS)})
                return True
            failure_class = str(body.get("failure_class") or "").strip().lower()
            if failure_class not in REPORT_FAILURE_CLASSES:
                failure_class = ""
            row = link_row_by_ledger(conn, int(link_id), operator=bool(operator))
            if row is None:
                problem(handler, code="not_found", rid=rid, instance=path,
                        detail="No such link in the catalog.")
                return True
            latency = _int_or_none(body.get("ms") if body.get("ms") is not None
                                   else body.get("latency_ms"))
            try:
                # G3 (§3.1): the report lands in the OPS file, not the
                # ledger — `record_link_report` takes the ops connection.
                import ops_db
                with ops_db.ops_write(
                        ledger_conn=conn,
                        timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
                    report_id = record_link_report(
                        ops_conn, link_id=int(row["id"]), work_id=row["work_id"],
                        event=event,
                        latency_ms=max(0, latency) if latency is not None else None,
                        detail=str(body.get("error") or "")[:200],
                        client_ref=str(body.get("device") or "")[:64])
            except ops_db.OpsLockBusy:
                # The ops flock did not free inside the tap-time budget —
                # same degradation as the old lock loss: the report is
                # telemetry, and a dropped connection is worse than a lost
                # report. 503 with Retry-After so the client retries.
                problem(handler, code="unavailable", rid=rid, instance=path,
                        detail="The report could not be recorded right now.",
                        headers=[("Retry-After", "60")])
                return True
            except sqlite3.OperationalError as error:
                # Sweep 2026-11-30: the write lost a lock race to the sweep /
                # merge writer (busy_timeout is already 30000) — live, 2 in
                # ~50 min. The report is telemetry, and a dropped connection
                # is worse than a lost report: answer 503 with Retry-After so
                # the client retries instead of seeing a network error. Only
                # the lock error degrades; any other write failure still raises.
                if "locked" not in str(error).lower():
                    raise
                problem(handler, code="unavailable", rid=rid, instance=path,
                        detail="The report could not be recorded right now.",
                        headers=[("Retry-After", "60")])
                return True
            # G3 (§3.1): the measured axis — one `cat_link_evidence` row
            # per report (`ok` for a source that played, not for one that
            # stalled or failed) — is a ledger write, so it goes through
            # the daemon as a `record_evidence` spool job (P2). The
            # error text is the scrubbed copy, exactly as
            # `record_link_report` stores it. Best-effort: the report
            # itself is already recorded (ops); a full spool must not
            # lose the client's acknowledgement, and the next report
            # re-measures.
            try:
                import fast_fetch
                import radd_scheduler

                radd_scheduler.submit_job(
                    _spool_dir_for_conn(conn), "record_evidence",
                    "link:%d" % int(row["id"]),
                    payload={"link_id": int(row["id"]),
                             "ok": 1 if event in ("played", "resolved") else 0,
                             "latency_ms": (max(0, latency)
                                            if latency is not None else None),
                             "error": redact.scrub_text(
                                 str(body.get("error") or ""))[:200] or None,
                             # G3: the daemon also owns the ledger
                             # negative-cache record for a dead_handle
                             # report (see _handle_record_evidence) —
                             # the ledger id is the handle's id, not the
                             # projected row's, and the version is the
                             # resolver's, so the walk's TTL/version rule
                             # reads the same values the old inline
                             # strike wrote.
                             "ledger_link_id": int(link_id),
                             "dead_handle": 1 if failure_class == "dead_handle" else 0,
                             "failure_resolver_v": int(
                                 fast_fetch.RESOLVER_VERSION)})
            except Exception:  # noqa: BLE001 — evidence is best-effort
                pass
            if event == "failed":
                # §6 fix 2: a client "failed" report is measured evidence —
                # the player actually tried this link — so it strikes the
                # resolved_cache failure circuit, exactly as the
                # MAX_FAIL_COUNT docstring promises. Other events ("played",
                # "stalled", "resolved") never strike. A cache problem must
                # never break the report itself.
                #
                # G3 (§3.1): the strike lands on the OPS connection. A
                # "dead_handle" report — a 404/403/410 from OUR redirector,
                # the resolver's own verdict that the source is gone, the
                # same evidence class as a probe failure — retires the
                # banked row at once (`_retire_cache_row`, MAX_FAIL_COUNT
                # strikes in one ops write) instead of after three
                # strikes, which is the half of the old ledger negative
                # cache (`_record_resolve_failure_on`) this path can still
                # buy: `lookup_cache` refuses the banked row immediately.
                # The other half — the next /play walk skipping this
                # winner via the ledger negative cache — is NOT bought
                # here: the walk reads the ledger, and the API writes no
                # ledger row. The walk still fails over (the banked row
                # is refused, so it live-resolves onto the next
                # candidate); the ledger record itself is the daemon's
                # to write, from the ops report row. Other failure
                # classes record evidence only, never strike.
                try:
                    if failure_class == "dead_handle":
                        _retire_cache_row(conn, int(link_id))
                    else:
                        import ops_db
                        import resolved_cache
                        with ops_db.ops_write(
                                ledger_conn=conn,
                                timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
                            resolved_cache.note_failure(ops_conn, int(link_id))
                except Exception:  # noqa: BLE001
                    pass
            json_response(handler, {"ok": True, "recorded": True,
                                    "report_id": report_id, "event": event,
                                    "link_ref": link_ref_for(int(row["id"]), secret)},
                          rid=rid, cache=CACHE_NO_STORE, operator=operator)
            return True

        if head == "episodes" and len(segments) == 3 and segments[2] == "offset":
            route_offset(handler, conn, body, segments[1], rid=rid, path=path,
                         operator=operator)
            return True

        if head == "enrich":
            route_enrich(handler, conn, body, rid=rid, path=path,
                         operator=operator, base_url=base_url, secret=secret)
            return True

        if head == "probes" and len(segments) == 2 and segments[1] == "report":
            route_probes_report(handler, conn, body, rid=rid, path=path,
                                operator=operator, secret=secret)
            return True

        if head == "frankfurt" and len(segments) == 2 and segments[1] == "report":
            route_frankfurt_report(handler, conn, body, rid=rid, path=path,
                                   operator=operator, secret=secret)
            return True

    problem(handler, code="not_found", rid=rid, instance=path,
            detail="No such v2 route.")
    return True


# Session 109: how many prints of one work/episode a single `/play` press
# may try before it gives up. The live case needs 2 (the playable sibling
# sits right behind a dead best print); 5 leaves headroom for works whose
# top prints share one dead host family, while bounding the walk — each
# bundle build is a few indexed reads (`catalog_api` never probes the
# network), so 5 costs ~5x one bundle build and nothing more. A series
# work can hold hundreds of prints; the walk never scans past this cap.
#: The shipped cap on candidate prints, used when the panel is unwired.
#: The live cap is the operator's `candidate_cap` tuning knob
#: (panel_feed.read_tuning_knobs), clamped to the panel's own bounds
#: (3..20); the panel's seed is 10.
_CANDIDATE_CAP_DEFAULT = 5


def _candidate_cap():
    """How many candidate prints the play route walks, best first.

    The operator's `candidate_cap` tuning knob, read fresh from the panel
    on each play request (a single-row read on a small database). An
    unwired panel, or a knob the panel never stored, answers the shipped
    5 — the consumer's own default, not the panel's seed, so an unwired
    backend behaves exactly as it always did. A larger cap tries more
    prints before giving up (a dead best print hides less); a smaller cap
    answers faster. Never raises.
    """
    try:
        return panel_feed.tuning_knob(
            name="candidate_cap", default=_CANDIDATE_CAP_DEFAULT)
    except Exception:
        return _CANDIDATE_CAP_DEFAULT


def _episode_sibling_prints(conn, episode_id, best_release_id, *, operator):
    """Other prints covering one episode, in the projector's best-first order.

    Session 109: `cat_release_episodes` is many-to-many, so an episode
    genuinely has several candidate prints — the projector's
    `best_release_id` is just the first of them. The filters and the
    ordering below mirror the projector's `best_release_id` query
    (`catalog_v2.py`), so the first print of the walk is the projector's
    best and the siblings are the prints it passed over.
    """
    where = "" if operator else f" AND {adult_scope('w', conn)}"
    rows = conn.execute(
        f"""
        SELECT r.id FROM cat_release_episodes re
        JOIN cat_releases r ON r.id = re.release_id
        JOIN cat_works w ON w.id = r.work_id
        WHERE re.episode_id = :ep AND re.release_id != :best
          AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
          AND r.streamable_count > 0 AND r.identity_suspect = 0{where}
        ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC
        LIMIT :lim
        """, {"ep": int(episode_id), "best": int(best_release_id),
              "lim": _candidate_cap() - 1}).fetchall()
    return [int(row["id"]) for row in rows]


def _same_coverage_sibling_prints(conn, named_release_id, *, operator):
    """Other prints of the same work covering EXACTLY what the named print covers.

    Session 110 — the coverage rule, the hard constraint on the release_id
    fallback. "Same coverage" is defined from `cat_releases.coverage_type`
    plus the materialised episode set in `cat_release_episodes`:
      * whole_work -> another whole_work print of the same work with the
        same season number (0 for a movie, the stamped season for a series
        print that carries one).
      * season_pack -> another season_pack of the same work, same season.
      * single_episode / episode_range -> another print of the same
        coverage_type whose materialised episode set is exactly the named
        print's set — same episodes, no more, no fewer (compared with two
        NOT EXISTS, so a print with no rows can never match).
      * parts -> another parts print of the same work, same part number
        and season.
    Anything whose coverage cannot be PROVED equal yields no siblings: an
    unstamped season_pack, a range with no materialised rows, a parts print
    with no part number, an unknown coverage_type. Fail closed, never guess
    — a caller who asked for S1E3 must never be handed S1E4 or a
    whole-season pack. The adult scope and the streamable/identity filters
    mirror Session 109; ordering mirrors the projector (quality_score DESC,
    print_version DESC, id DESC); the cap leaves room for the named print,
    so at most `_candidate_cap() - 1` siblings come back.
    """
    where = "" if operator else f" AND {adult_scope('w', conn)}"
    named = conn.execute(
        f"""
        SELECT r.id, r.work_id, r.coverage_type,
               COALESCE(r.season_number, 0) AS season_number,
               COALESCE(r.part_number, 0) AS part_number
        FROM cat_releases r JOIN cat_works w ON w.id = r.work_id
        WHERE r.id = :rid{where}
        """, {"rid": int(named_release_id)}).fetchone()
    if named is None:
        return []
    coverage = str(named["coverage_type"] or "")
    season = int(named["season_number"] or 0)
    part = int(named["part_number"] or 0)
    if coverage == "season_pack" and not season:
        return []
    if coverage == "parts" and not part:
        return []
    if coverage in ("single_episode", "episode_range"):
        named_eps = {int(row[0]) for row in conn.execute(
            "SELECT episode_id FROM cat_release_episodes WHERE release_id = ?",
            (int(named["id"]),)).fetchall()}
        if not named_eps:
            return []
        rows = conn.execute(
            f"""
            SELECT r.id FROM cat_releases r
            JOIN cat_works w ON w.id = r.work_id
            WHERE r.work_id = :work AND r.id != :named
              AND r.coverage_type = :type
              AND r.streamable_count > 0 AND r.identity_suspect = 0{where}
              AND NOT EXISTS (
                  SELECT 1 FROM cat_release_episodes n
                  WHERE n.release_id = :named AND n.episode_id NOT IN (
                      SELECT episode_id FROM cat_release_episodes
                      WHERE release_id = r.id))
              AND NOT EXISTS (
                  SELECT 1 FROM cat_release_episodes s
                  WHERE s.release_id = r.id AND s.episode_id NOT IN (
                      SELECT episode_id FROM cat_release_episodes
                      WHERE release_id = :named))
            ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC
            LIMIT :lim
            """, {"work": int(named["work_id"]), "named": int(named["id"]),
                  "type": coverage, "lim": _candidate_cap() - 1}).fetchall()
        return [int(row["id"]) for row in rows]
    if coverage in ("whole_work", "season_pack", "parts"):
        part_clause = (" AND COALESCE(r.part_number, 0) = :part"
                       if coverage == "parts" else "")
        params: dict = {"work": int(named["work_id"]), "named": int(named["id"]),
                        "type": coverage, "season": season,
                        "lim": _candidate_cap() - 1}
        if coverage == "parts":
            params["part"] = part
        rows = conn.execute(
            f"""
            SELECT r.id FROM cat_releases r
            JOIN cat_works w ON w.id = r.work_id
            WHERE r.work_id = :work AND r.id != :named
              AND r.coverage_type = :type
              AND COALESCE(r.season_number, 0) = :season{part_clause}
              AND r.streamable_count > 0 AND r.identity_suspect = 0{where}
            ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC
            LIMIT :lim
            """, params).fetchall()
        return [int(row["id"]) for row in rows]
    return []


def _release_has_unfailed_candidate(conn, release_id, mega_decrypt: bool = False) -> bool:
    """Session 113: does this print hold a playable-classified copy the
    negative cache has NOT freshly failed?

    `play_bundle`'s `playable` is a static classification — a copy whose
    service is resolvable counts as playable whether or not it plays
    (live 2026-11-08: Ali Baba 720p print 130306 claims playable while
    all three copies press 404). The negative cache is where a failed
    press leaves its evidence (`fast_fetch._record_resolve_failure`,
    written by the stream route), so a copy with a fresh record at the
    current resolver version is known-dead and does not count; a copy
    with no record, an expired record, or a record from an older
    resolver (Session 107: a new unwrapper may have landed since)
    counts as unfailed. The freshness rule here mirrors
    `fast_fetch.resolve_live_source` exactly — same TTL, same version
    comparison, NULL version counting as 0 — except this check is
    read-only: it never clears a stale record (the next real press does
    that) and never writes. Fail-open throughout: no evidence of
    failure means the copy counts, so a print the cache knows nothing
    about behaves exactly as it did before this session.

    Bounded and fast: one indexed read over this print's links plus a
    PK join per link; no network, no unwrap, no probe. That is
    deliberate: /play is a routing endpoint measured at 0.016–0.031 s
    and the app gives `playV2` a 2 s timeout, so a live unwrap+probe
    per candidate (5 s landing timeout, up to 3 copies plus 4
    siblings) would blow the caller's budget and turn routing into
    resolving — the stream route is the live check, and this consults
    what it recorded. The known limitation is the first play of a
    never-pressed dead print: it still returns the named bundle, the
    app's handle presses record the failures, and the NEXT /play call
    falls back.
    """
    # Imported where it is used, like `fast_fetch` in `viewer.py`:
    # `api_v2` must not import the resolver at module level, and the
    # TTL/version are the resolver's constants to own.
    import fast_fetch
    now = time.time()
    rows = conn.execute(
        """
        SELECT l.kind, l.playability, l.state, l.final_url, l.url,
               l.ledger_link_id, s.last_failed_at, s.failure_resolver_v
        FROM cat_links l
        LEFT JOIN download_sources s ON s.id = l.ledger_link_id
        WHERE l.release_id = ?
        """, (int(release_id),)).fetchall()
    for row in rows:
        if row["ledger_link_id"] is None:
            # Session 111: no ledger id, no pressable handle — not
            # playable from this bundle, whatever its group claims.
            continue
        # Playable-unify (Doraemon 2026, 2026-12-01): the one verdict —
        # an embed with playability `resolve_required` used to count here
        # as an unfailed candidate, so the sibling walk never ran for a
        # print with nothing playable.
        if not catalog_api._link_playable(row):
            # A mega copy is download-only by group, but it plays through
            # the app's decrypting proxy for a client that declared it
            # can decrypt — so it counts as an unfailed candidate for
            # that client, and never for one that did not declare it.
            # The row is recognised by its mega.nz URL, not by a service
            # column: `cat_links.service` is not guaranteed on every table
            # (older/test fixtures lack it), and the URL is already
            # selected — the same test `fast_fetch._is_mega_row` uses.
            if not (mega_decrypt
                    and ("mega.nz" in str(row["final_url"] or "").lower()
                         or "mega.nz" in str(row["url"] or "").lower())):
                continue
        if str(row["state"]) in tiers.UNPLAYABLE_STATES:
            continue
        failed_at = row["last_failed_at"]
        if failed_at is not None:
            try:
                failed_age = now - float(failed_at)
            except (TypeError, ValueError):
                failed_age = None
            if (failed_age is not None
                    and failed_age < fast_fetch.NEGATIVE_CACHE_TTL_SECONDS):
                failed_v = row["failure_resolver_v"]
                try:
                    failed_v = int(failed_v) if failed_v is not None else 0
                except (TypeError, ValueError):
                    failed_v = 0
                if failed_v >= fast_fetch.RESOLVER_VERSION:
                    continue
        return True
    return False


def _release_has_verified_candidate(conn, release_id, client_ip=None) -> bool:
    """Player Fix v2: does this print hold a playable copy with a FRESH
    banked resolution (resolved within ``VERIFIED_FRESHNESS_S``)?

    The fast, no-network half of the serve-time rule: a print the detail
    warm already banked is known-good, so `/play` prefers it over a
    print whose candidates are merely unfailed-but-never-checked. A
    print with no fresh banked copy is NOT failed — it is unknown — so
    this is a preference, never a refusal: the walk below falls back to
    the unfailed-candidate rule when nothing in the work is verified.
    Bounded and fast like `_release_has_unfailed_candidate`: indexed
    reads + one cache lookup per link, no resolve, no probe — `/play`
    keeps its 2 s budget, and the live verification already happened at
    detail time (warm) or at serve time (detail ladder).

    Reverse reuse (2026-12-08): ``client_ip`` is the pressing client's
    address. A banked row the download press minted for this IP is
    servable to the play walk only when the walk can prove the same IP
    — without it an IP-bound row reads as no row, exactly as the stream
    route sees a foreign IP. ``client_ip=None`` keeps the old behaviour
    (bound rows invisible); the walk and the press then agree, because
    the press also refuses a bound row it cannot prove.
    """
    import ops_db
    import resolved_cache
    import serve_verify
    now = time.time()
    try:
        rows = conn.execute(
            """
            SELECT l.kind, l.playability, l.state, l.final_url, l.url,
                   l.ledger_link_id
            FROM cat_links l
            WHERE l.release_id = ?
            """, (int(release_id),)).fetchall()
    except Exception:      # noqa: BLE001 — an unreadable ledger means "unknown"
        return False
    # G3 (§3.1): the cache lives in the ops file — one read-only ops
    # connection for the whole walk, opened once, not once per link.
    # The H4 R7 recently-failed guard reads the LEDGER connection
    # (`ledger_conn=conn`): without it the guard would fail open on
    # the ops connection and a recently-failed row would count as
    # verified.
    try:
        ops_ctx = ops_db.ops_read(ledger_conn=conn)
    except Exception:      # noqa: BLE001 — an unreadable ops file means "unknown"
        return False
    with ops_ctx as ops_conn:
        for row in rows:
            if row["ledger_link_id"] is None:
                continue
            if not catalog_api._link_playable(row):  # playable-unify 2026-12-01
                continue
            if str(row["state"]) in tiers.UNPLAYABLE_STATES:
                continue
            try:
                hit = resolved_cache.lookup_cache(
                    ops_conn, int(row["ledger_link_id"]), want="watch",
                    allow_ip_bound=client_ip is not None,
                    client_ip=client_ip, ledger_conn=conn)
            except Exception:      # noqa: BLE001 — a cache fault is "unknown"
                continue
            if not hit:
                continue
            try:
                resolved_at = float(hit.get("resolved_at"))
            except (TypeError, ValueError):
                continue
            if 0 <= now - resolved_at <= serve_verify.VERIFIED_FRESHNESS_S:
                return True
    return False


def _release_has_servable_banked_candidate(conn, release_id, client_ip=None) -> bool:
    """Player Fix v2 follow-up (2026-11-23): does this print hold a copy
    with a SERVABLE banked resolution — a `resolved_cache` row
    `lookup_cache` accepts right now?

    This is the walk's question, not the display rung's, so it does NOT
    use `_release_has_verified_candidate`'s 600 s freshness window: a row
    the stream route would serve after its (<= 5 s) re-probe is still the
    fastest press available, so the walk prefers it over a print with no
    banked row at all — which must live-resolve. Live 2026-11-23: a
    HubCloud-banked press walked to a sibling print and live-resolved it
    because the banked row was older than 600 s and counted as
    "unverified", even though it was servable inside `reverify_after`.
    A refused row (dead, stale, over the fail budget, or carrying a fresh
    negative-cache record) reads as no row, exactly as the stream route
    sees it — `lookup_cache` is the shared law, so the two cannot
    disagree. The display rung (`catalog_api._annotate_print_verification`)
    keeps the fresh rule; this is preference only, never a refusal.

    Reverse reuse (2026-12-08): ``client_ip`` is the pressing client's
    address — see `_release_has_verified_candidate`. An IP-bound row the
    download press banked is visible to the walk only for the IP it was
    minted for; any other caller reads it as no row.
    """
    import ops_db
    import resolved_cache
    try:
        rows = conn.execute(
            """
            SELECT l.kind, l.playability, l.state, l.final_url, l.url,
                   l.ledger_link_id
            FROM cat_links l
            WHERE l.release_id = ?
            """, (int(release_id),)).fetchall()
    except Exception:      # noqa: BLE001 — an unreadable ledger means "unknown"
        return False
    # G3 (§3.1): the cache lives in the ops file — one read-only ops
    # connection for the whole walk (the H4 R7 recently-failed guard
    # reads the ledger connection, as in
    # `_release_has_verified_candidate`).
    try:
        ops_ctx = ops_db.ops_read(ledger_conn=conn)
    except Exception:      # noqa: BLE001 — an unreadable ops file means "unknown"
        return False
    with ops_ctx as ops_conn:
        for row in rows:
            if row["ledger_link_id"] is None:
                continue
            if not catalog_api._link_playable(row):  # playable-unify 2026-12-01
                continue
            if str(row["state"]) in tiers.UNPLAYABLE_STATES:
                continue
            try:
                hit = resolved_cache.lookup_cache(
                    ops_conn, int(row["ledger_link_id"]), want="watch",
                    allow_ip_bound=client_ip is not None,
                    client_ip=client_ip, ledger_conn=conn)
            except Exception:      # noqa: BLE001 — a cache fault is "unknown"
                continue
            if hit:
                return True
    return False


def _bearer_token(headers) -> str:
    raw = str((headers or {}).get("Authorization", "") or "")
    parts = raw.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


#: The bands the free tier does not get once the operator switches the quality
#: gate on — the twin of `viewer.GATED_QUALITY_BANDS`. This module cannot
#: import `viewer` (viewer imports api_v2), so the list lives here too, and a
#: test pins the two equal so one cannot drift silently.
GATED_QUALITY_BANDS = ("1080p", "2160p")


def _request_is_vip(headers, query, *, secret: str) -> bool:
    """Whether this /play caller carries a live VIP capability.

    The mirror of `viewer.request_is_vip`, which this module cannot import
    (viewer imports api_v2): a sync account whose `vip_until` has not passed
    (`Authorization: Bearer <sync key>`), a signed pass minted for a
    rewarded-ad flow (`?vip=` or `?vip_token=`), or the same signed pass in the
    `X-Radd-Vip-Pass` request header (the embed player sends it there so the
    pass never lands in browser history). A wrong or absent key is an
    ordinary free user, never an error — and never charged against the key's
    attempt budget. An unreadable state DB means "free", same as the viewer.
    """
    token = _bearer_token(headers)
    if token:
        try:
            if accounts.vip_status(accounts.default_db_path(), token).get("vip"):
                return True
        except Exception:      # noqa: BLE001 — an unreadable state DB means "free"
            pass
    if secret:
        header_pass = str((headers or {}).get(redact.VIP_PASS_HEADER, "") or "").strip()
        if header_pass and redact.parse_vip_pass(header_pass, secret):
            return True
        params = query if isinstance(query, dict) else {}
        for key in ("vip", "vip_token"):
            raw = (params.get(key) or [""])[0]
            if raw and redact.parse_vip_pass(raw, secret):
                return True
    return False


def _gate_is_on(conn) -> bool:
    """Whether the operator's quality gate is switched on, fail-open.

    The same read `viewer.quality_gate_block_reason` makes: a missing row or
    an unreadable settings table answers "free", because refusing every
    premium play over a config that could not be read is an availability
    failure. The row itself is seeded (default on) by the viewer's
    `_ensure_monetization` on press paths and by the operator panel.
    """
    try:
        row = conn.execute(
            "SELECT feature_quality_gate FROM app_remote_config WHERE id = 1"
        ).fetchone()
    except Exception:      # noqa: BLE001 — an unreadable ledger means free tier
        return False
    if row is None:
        return False
    try:
        return int(row[0] or 0) == 1
    except (TypeError, ValueError):
        return False


def _bundle_is_gated(conn, bundle: dict, *, is_vip: bool, operator: bool) -> bool:
    """True when this bundle's print sits in a gated band for this caller.

    Session 123: the mint refuses what the press would refuse. The band is
    the release's own (`tiers.band_of` over the release's resolution/
    quality/codec/title columns, never a link field) — the exact rule the
    viewer's press-time gate applies per source id, so the two enforcement
    points cannot disagree about a print. The operator and a VIP caller are
    never gated; a bundle with no release id, or one whose release row is
    gone, fails open (the press-time gate still stands behind it).

    Salaar (2026-11-12): the bundle's release id is ALWAYS a cat id
    (`play_bundle` translates a legacy id at entry), so this must read
    `cat_releases`. It used to read legacy `releases` with that cat id —
    a wrong row (or none, fail-open) — so a gated 4K print minted handles
    for a free caller and every one pressed 402.
    """
    if operator or is_vip:
        return False
    if not _gate_is_on(conn):
        return False
    release_id = _int_or_none(bundle.get("release_id"))
    if release_id is None:
        return False
    try:
        row = conn.execute(
            "SELECT resolution, quality_label, codec, label FROM cat_releases "
            "WHERE id = ?", (release_id,)).fetchone()
    except Exception:      # noqa: BLE001 — an unreadable ledger means free tier
        return False
    if row is None:
        return False
    # No size_bytes: band_of matches substrings, and a byte count can
    # contain "1080"/"720" spuriously ("2160" in 2160000000). The resolution
    # alone names the band; label/codec are the same words the press gate
    # reads on the legacy side.
    band = tiers.band_of(row["resolution"], row["quality_label"],
                         row["codec"], row["label"])
    return band in GATED_QUALITY_BANDS


# Host-priority table (2026-12-09, AirFlix §3 + host re-crack — our own
# table, written from the technique descriptions, no copied code): which
# final host serves first, per job. This is a SERVING-ORDER tie-breaker
# only — it never changes `tiers.score` (design doc §7.3: the score
# formula does not change) and it never overrides measured evidence:
# `_band_order` applies it after the measured host rank, and the
# verified/banked preference in `_play_first_playable` still dominates
# the walk. A host the table does not know ranks "unknown", between the
# known mid-tier and the known-worst for the job — a new good host must
# not be demoted below a host that is known to be download-only for play
# (Google user-content) or worker-only for download.
#
# Buckets, by the host of the FINAL file URL (a resolved copy's
# `final_url`, else its `source_url`): "cloud" is direct object storage
# (public R2, presigned R2); "worker" is a Cloudflare Workers file
# (`*.workers.dev`, e.g. the filmyzilla /verified/ hop); "direct_ip" is
# a bare-IPv4 file host (the vsembed pool — no hostname to match, the
# URL itself is the file); "hls" is an adaptive-manifest host (Vidmoly
# `*.vmpx.online`, tlnob `*.tlnob.com`); the rest are named file hosts.
# The AirFlix orderings are preserved as subsequences: play keeps
# cloud < worker < gofile < pixeldrain < fastdl < hubcdn < gdrive, and
# download keeps cloud < gdrive < pixeldrain < gofile < fastdl < hubcdn
# < worker — the re-crack hosts slot in around them (direct_ip and hls
# are fast to play; megaup is a direct file, good to download).
_HOST_PRIORITY_RANK = {
    "play": {
        "cloud": 1, "worker": 2, "direct_ip": 3, "gofile": 4, "hls": 5,
        "pixeldrain": 6, "streamtape": 7, "fastdl": 8, "hubcdn": 9,
        "megaup": 10, "unknown": 11, "gdrive": 12,
    },
    "download": {
        "cloud": 1, "gdrive": 2, "pixeldrain": 3, "direct_ip": 4,
        "megaup": 5, "gofile": 6, "streamtape": 7, "fastdl": 8,
        "hubcdn": 9, "hls": 10, "worker": 11, "unknown": 12,
    },
}


def _host_priority_bucket(host: str) -> str:
    """Final-host bucket for the host-priority table, from a netloc.

    Pure string matching on the host `serve_verify._host_of` returns —
    no network, no table reads. An empty or unparseable host is
    "unknown". A bare IPv4 address is the vsembed pool ("direct_ip");
    an IPv6 netloc is not a host we serve from and stays "unknown".
    """
    h = str(host or "").strip().lower()
    if not h:
        return "unknown"
    if h.endswith(".r2.dev") or "cloudflarestorage.com" in h:
        return "cloud"
    if h.endswith(".workers.dev"):
        return "worker"
    bare = h.split(":", 1)[0].strip("[]")
    try:
        import ipaddress
        if isinstance(ipaddress.ip_address(bare), ipaddress.IPv4Address):
            return "direct_ip"
    except ValueError:
        pass
    if h == "gofile.io" or h.endswith(".gofile.io"):
        return "gofile"
    if "vmpx.online" in h or "tlnob.com" in h:
        return "hls"
    if "pixeldrain.com" in h:
        return "pixeldrain"
    if "streamtape." in h:
        return "streamtape"
    if "fastdl." in h or h.startswith("fsl."):
        return "fastdl"
    if h.startswith("hubcdn."):
        return "hubcdn"
    if "megaup.net" in h:
        return "megaup"
    if "googleusercontent.com" in h or h == "drive.google.com":
        return "gdrive"
    return "unknown"


def host_priority_rank(host: str, job: str = "play") -> int:
    """Serving-order rank of a final host for one job (lower is better).

    `job` is "play" or "download"; anything else answers the play
    table (fail-open — a bad job name must never break the walk).
    The rank is only a tie-breaker: `_band_order` applies it after
    the measured host rank and before the projection score.
    """
    table = _HOST_PRIORITY_RANK.get(
        str(job or "").strip().lower() or "play",
        _HOST_PRIORITY_RANK["play"])
    return table[_host_priority_bucket(host)]


def _print_host_ranks(conn, release_ids, job: str = "play"):
    """R1 (2026-11-18): per-print host rank — the best measured host
    among the print's playable copies, for the band-walk key.

    One batched read: cat_links (release_id, ledger_link_id, kind, url,
    final_url, playability, state) for the candidate ids, joined to
    download_sources.source_url for the same ledger ids, then one
    host_health read per distinct host (indexed by host PK). A print's
    rank is the MAX decayed host rank among its playable copies —
    playable by the same rule the views use
    (`catalog_api._link_playable`); an unmeasured host
    ranks 0.5, a print with no playable copies ranks 0.5 too, so it
    sorts by score exactly as before. Fail-open everywhere: a missing
    table, an unreadable row or a host_health miss returns 0.5, never
    an exception — the walk must never fail for want of a ranking.

    Returns `(ranks, priorities)`: `priorities` is the print's best
    host-priority rank for `job` ("play" or "download") — the lowest
    `host_priority_rank` among the print's playable copies, read off
    the FINAL host (a resolved copy's `final_url`, else its
    `source_url`, because the table ranks where the file actually
    sits, not the bridge that led to it). `_band_order` applies it
    after the measured rank, before the projection score.
    """
    ids = [int(r) for r in (release_ids or [])]
    ranks = {rid: serve_verify.HOST_UNMEASURED_RANK for rid in ids}
    priorities = {rid: host_priority_rank("", job) for rid in ids}
    if not ids:
        return ranks, priorities
    try:
        has_links = conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table' AND name = 'cat_links'").fetchone()
        has_sources = conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table' AND name = 'download_sources'").fetchone()
        if has_links is None or has_sources is None:
            return ranks, priorities
        marks = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT cl.release_id, cl.ledger_link_id, cl.kind, cl.url,"
            f" cl.final_url, cl.playability, cl.state, ds.source_url"
            f" FROM cat_links cl"
            f" JOIN download_sources ds ON ds.id = cl.ledger_link_id"
            f" WHERE cl.release_id IN ({marks})",
            ids).fetchall()
    except sqlite3.Error:
        return ranks, priorities

    def _playable(row) -> bool:
        # Playable-unify (Doraemon 2026, 2026-12-01): the same rule the
        # views use — `catalog_api._link_playable`, not the group restated.
        try:
            if int(row["ledger_link_id"] or 0) == 0:
                return False
            return catalog_api._link_playable(row)
        except (TypeError, ValueError, KeyError, IndexError):
            return False

    hosts = {}
    for row in rows:
        if not _playable(row):
            continue
        try:
            host = serve_verify._host_of(row["source_url"])
        except (TypeError, ValueError):
            continue
        if host:
            hosts.setdefault(host, serve_verify.HOST_UNMEASURED_RANK)
    # G3 (§3.1): host_health lives in the ops file — one read-only ops
    # connection for the whole rank read, opened once (same shape as
    # _release_has_verified_candidate). A ledger read would always
    # miss: the sweep/verifier write host_health to the ops file, so
    # the band order's host rank silently stopped working the moment
    # the table moved. Fail-open: an unreadable ops file leaves every
    # host unmeasured (0.5), never an exception — the walk must never
    # fail for want of a ranking.
    try:
        import ops_db
        ops_ctx = ops_db.ops_read(ledger_conn=conn)
    except Exception:      # noqa: BLE001 — an unreadable ops file means "unknown"
        ops_ctx = None
    if ops_ctx is not None:
        with ops_ctx as ops_conn:
            for host in hosts:
                try:
                    hosts[host] = serve_verify.host_rank_score(ops_conn, host)
                except Exception:      # noqa: BLE001 — fail-open: unmeasured
                    hosts[host] = serve_verify.HOST_UNMEASURED_RANK
    for row in rows:
        if not _playable(row):
            continue
        try:
            host = serve_verify._host_of(row["source_url"])
            rid = int(row["release_id"])
        except (TypeError, ValueError):
            continue
        if host in hosts and rid in ranks and hosts[host] > ranks[rid]:
            ranks[rid] = hosts[host]
        # Host-priority table (2026-12-09): the print's best final
        # host for this job. The final URL names where the file sits;
        # a bridge hostname (hubcdn.club) would misrank a copy whose
        # file is already on permanent R2, so it is only the fallback
        # for a copy with no resolved final URL yet.
        try:
            final_host = serve_verify._host_of(row["final_url"])
        except (TypeError, ValueError):
            final_host = ""
        best_host = final_host or host
        if rid in priorities:
            rank = host_priority_rank(best_host, job)
            if rank < priorities[rid]:
                priorities[rid] = rank
    return ranks, priorities


def _band_order(conn, release_ids, job: str = "play"):
    """Order candidate prints best-band first (B1 cursor pagination).

    `quality_score` is a composite prior — resolution ladder plus
    source tag plus HDR/codec/official/subs/audio/edition bonuses —
    so a kitted-out 720p BluRay outscores a bare 1080p print, and
    score order is NOT band order. The walk tries the best band
    first; inside a band the print whose copies sit on the healthiest
    measured host goes first (R1, 2026-11-18 — the decayed host rank
    from `_print_host_ranks`, between band and score), then the print
    whose best final host ranks highest for `job` (2026-12-09 — the
    host-priority table, after the measured rank, before the score),
    then the score, then id for stability. A print the projection
    never described (no row) sorts last, never first. This only orders
    the TRIES: the verified preference in `_play_first_playable` is
    untouched — a verified lower-band print still wins over an
    unverified higher-band one — and the banked-resolution semantics
    never change.

    `job` is "play" (default — the play walk and the sibling walk) or
    "download" (the prepare path, where Google user-content outranks
    worker links instead of trailing them). A bad job name answers
    the play table (fail-open, see `host_priority_rank`).
    """
    ids = [int(r) for r in (release_ids or [])]
    if not ids:
        return []
    # No projection, no bands: a caller that walks prints without a
    # projected catalog (the verified-preference tests build the
    # ledger only) keeps exactly the order it handed in, so the old
    # behaviour survives where there is nothing to order by.
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master"
        " WHERE type = 'table' AND name = 'cat_releases'").fetchone()
    if has_table is None:
        return list(ids)
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id, quality_label, codec, resolution, quality_score"
        f" FROM cat_releases WHERE id IN ({marks})",
        ids).fetchall()
    info = {int(r["id"]): r for r in rows}
    ranks, priorities = _print_host_ranks(conn, ids, job)

    def key(rid):
        row = info.get(int(rid))
        if row is None:
            return (len(tiers.BANDS) + 1, 0, 0, 0, int(rid))
        band = tiers.band_of(row["quality_label"], row["codec"],
                             row["resolution"])
        return (tiers.band_rank(band),
                -ranks.get(int(rid), serve_verify.HOST_UNMEASURED_RANK),
                priorities.get(int(rid), host_priority_rank("", job)),
                -int(row["quality_score"] or 0), int(rid))

    return sorted(ids, key=key)


def _play_first_playable(conn, release_ids, *, episode_id, include_adult,
                         is_vip=False, operator=False, mega_decrypt: bool = False,
                         client_ip=None):
    """Session 109: walk a work/episode's prints, best first, cat ids only.

    Returns the first bundle with a playable candidate. When no print
    plays, the BEST print's bundle — so the caller's download-only/409
    answer is exactly today's, on the print the caller would have got
    before the walk existed. `legacy_release_id=False` throughout: every
    id here was resolved by the route itself (Session 108).

    "Best" is band-first (B1): the highest quality band is tried
    before any lower band, whatever the projection-time score says —
    a 720p BluRay's bonuses must not let it jump a 1080p print. Inside
    a band the score still decides. The first entry is therefore the
    best-band print, not the highest-score print; the fallback when
    nothing plays is that print's bundle, same rule as before.

    Session 113: "playable" here is cache-verified, not just static — a
    print whose copies all carry a fresh negative-cache failure does not
    stop the walk (its copies are known-dead), so the walk continues to
    the next print. When nothing verifies, the best print's bundle is
    still returned, exactly as before.

    Session 123: a gated print does not stop the walk either — a free caller
    asking for the work gets the free sibling that plays, not the premium
    print they cannot. The walk's `first` may still be that gated best
    print, and `route_play` refuses it at the tail (no handles minted).

    Player Fix v2: the walk now prefers a VERIFIED print — one holding a
    copy with a fresh banked resolution (`_release_has_verified_candidate`,
    the detail warm's evidence) — over the first merely-unfailed one.
    When nothing in the work is verified the answer is exactly today's
    (first unfailed, non-gated bundle), so a cold title never 409s for
    want of a warm-up.

    Follow-up (2026-11-23): a print with a SERVABLE banked row — older
    than the 600 s fresh window but inside `reverify_after`
    (`_release_has_servable_banked_candidate`) — ranks between verified
    and merely-unfailed. The stream route would serve that row after one
    capped re-probe, so it is still the fastest press available; a cold
    sibling must live-resolve. Verified still wins over banked (a fresh
    row 302s at once, an aging one pays the re-probe), and the named
    print is never overridden — this tier only orders prints the walk
    was already choosing between.
    """
    release_ids = _band_order(conn, release_ids)
    first = None
    first_acceptable = None
    first_banked = None
    for release_id in release_ids:
        bundle = catalog_api.play_bundle(
            conn, release_id=int(release_id), episode_id=episode_id,
            include_adult=include_adult, legacy_release_id=False,
            mega_decrypt=mega_decrypt)
        if first is None:
            first = bundle
        if (bundle.get("ok") and bundle.get("playable")
                and _release_has_unfailed_candidate(conn, int(release_id),
                                                    mega_decrypt=mega_decrypt)
                and not _bundle_is_gated(conn, bundle, is_vip=is_vip,
                                         operator=operator)):
            if first_acceptable is None:
                first_acceptable = bundle
            if _release_has_verified_candidate(conn, int(release_id),
                                              client_ip=client_ip):
                return bundle
            if (first_banked is None
                    and _release_has_servable_banked_candidate(
                        conn, int(release_id), client_ip=client_ip)):
                first_banked = bundle
    if first_banked is not None:
        return first_banked
    return first_acceptable if first_acceptable is not None else first


def _metadata_cache_dir() -> str:
    """Where the live-fill response cache and daily budget live. The batch
    takes its cache path on the command line; the live server has no
    command line, so it reads RADD_METADATA_CACHE_DIR and otherwise uses
    ~/.cache/radd-stream-metadata."""
    override = os.environ.get("RADD_METADATA_CACHE_DIR")
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".cache",
                        "radd-stream-metadata")


def route_enrich(handler, conn, body: dict, *, rid: str, path: str,
                 operator: bool, base_url: str, secret: str) -> None:
    """POST /api/v2/enrich — fill one work's missing metadata, live.

    The detail-open path: the app fires this in the background when a
    detail shows blank fields, and patches the screen from the `filled`
    values when it returns — the next projection run carries them into
    cat_works. The fill itself is metadata_backfill.fill_one (the batch's
    four passes at group scope, same disambiguation, same guards).

    G3 (§3.1): the API never writes the ledger. The fill is computed
    read-only in-request (`fill_one(..., apply=False)` — the passes
    only read the ledger plus upstream sources), the response carries
    the computed values exactly as before, and the persistence is a
    best-effort `apply_metadata_fill` spool job (P1) for the daemon,
    which applies the plan with fill-only-empty guards. A full spool
    (or any submit failure) still returns 200 with the values — the
    app re-fires enrich on the next detail open, so the fill is
    retried, not lost.

    Identity: exactly one of `work_id` (resolved to posts through
    cat_work_sites) or `post_id` (the post plus its canonical_key
    siblings). A flagged work, a missing work, and a flagged post all
    answer the same 404 `not_found` as a missing one — the flag is never
    named. The wire answer never carries a ledger row id: `posts_updated`
    stays server-side and the `post_id` is stripped from `ambiguous`
    entries. Artwork is shaped exactly like the v1 detail
    (`redact.public_art_value` against the post that holds the art), so a
    site-hosted image becomes one of our own handles, never a raw upstream
    URL. RADD_SKIP_LIVE_ENRICH=1 answers 503 `unavailable` (the
    kill-switch; the app treats it as "no fill")."""
    import metadata_backfill as mb

    if os.environ.get("RADD_SKIP_LIVE_ENRICH") == "1":
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="Live enrichment is disabled on this server.",
                headers=[("Retry-After", "60")])
        return
    work_id = _int_or_none(body.get("work_id"))
    post_id = _int_or_none(body.get("post_id"))
    if ((work_id is None) == (post_id is None)
            or (work_id is not None and work_id <= 0)
            or (post_id is not None and post_id <= 0)):
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="Send exactly one of `work_id`, `post_id`.")
        return
    fill_kwargs: dict = {}
    if work_id is not None:
        work = conn.execute(
            "SELECT id, is_18_plus FROM cat_works WHERE id = ?",
            (work_id,)).fetchone()
        # G1.1: a denylisted work answers exactly like a flagged one — the
        # same 404, never naming the flag or the list.
        if (work is None or int(work["is_18_plus"] or 0)
                or catalog_api.is_denylisted(conn, work_id)):
            # A flagged work answers exactly like a missing one.
            problem(handler, code="not_found", rid=rid, instance=path,
                    detail="No such work in the catalog.")
            return
        try:
            post_ids = [row[0] for row in conn.execute(
                "SELECT DISTINCT post_id FROM cat_work_sites WHERE work_id = ?",
                (work_id,)).fetchall()]
        except sqlite3.Error:
            post_ids = []
        if not post_ids:
            problem(handler, code="not_found", rid=rid, instance=path,
                    detail="No such work in the catalog.")
            return
        fill_kwargs["post_ids"] = post_ids
    else:
        fill_kwargs["post_id"] = post_id
    cache_dir = _metadata_cache_dir()
    cache = mb.ResponseCache(os.path.join(cache_dir, "responses.json"))
    budget = mb.DailyBudget(os.path.join(cache_dir, "live-fill-budget.json"))
    # Item 13 add-on (Revyl build 2329: enrich timed out at the app's
    # 15 s read timeout): the upstream phase gets 8 s total
    # (LIVE_FILL_DEADLINE_SECONDS), not 10 s per source stacked — a
    # stalled source used to cost 22 s, a 429'd one ~3 min. The write
    # gets a 3 s lock wait on this request's connection (the serve
    # default is 30 s, which alone can push the answer past the app's
    # timeout under sweep load); a write that cannot land in that
    # window answers 503 unavailable (Retry-After 60 — the app treats
    # it as "no fill", same as the kill-switch) instead of hanging or
    # 500ing. Worst case ≈ 8 s + 3 s + response < 15 s.
    deadline = time.monotonic() + mb.LIVE_FILL_DEADLINE_SECONDS
    sources = mb.build_sources(cache, timeout=10.0, min_interval=0.0,
                               deadline=deadline)
    try:
        conn.execute("PRAGMA busy_timeout = 3000")
    except sqlite3.Error:
        pass
    try:
        result = mb.fill_one(conn, sources=sources, datasets=None,
                             budget=budget, cache=cache, deadline=deadline,
                             apply=False, **fill_kwargs)
    except sqlite3.OperationalError:
        # A contended read (sweep/merge holding the lock past the
        # 3 s window): degrade to "no fill" instead of a 500 or a
        # hang — nothing was written, the session rolls back cleanly.
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="Live enrichment is busy; try again shortly.",
                headers=[("Retry-After", "60")])
        return
    if result["status"] in ("not_found", "skipped_adult"):
        # A flagged post answers exactly like a missing one.
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such work in the catalog.")
        return
    # G3 (§3.1): persist the computed plan through the daemon — the
    # API never writes the ledger. Best-effort: the response already
    # carries the values, so a full spool degrades to "persist later"
    # (the app re-fires enrich on the next detail open), never to a
    # failed request.
    plan = result.get("plan") or {}
    if plan:
        try:
            import radd_scheduler

            target = ("work:%d" % work_id if work_id is not None
                      else "post:%d" % post_id)
            radd_scheduler.submit_job(
                _spool_dir_for_conn(conn), "apply_metadata_fill", target,
                payload={"updates": plan})
        except Exception:  # noqa: BLE001 — persistence is best-effort
            pass
    # The wire answer never carries a ledger row id.
    ambiguous = [{k: v for k, v in entry.items() if k != "post_id"}
                 for entry in result["ambiguous"]]
    filled = dict(result["filled"])
    filled_post = result["filled_post"]
    if "poster" in filled and "poster" in filled_post:
        shaped = redact.public_art_value(
            filled["poster"], filled_post["poster"], secret, base_url,
            "poster", 0)
        if shaped is not None:
            filled["poster"] = shaped
        else:
            # Nothing shapable: drop the key rather than leak a raw URL.
            del filled["poster"]
    if "backdrop" in filled and "backdrop" in filled_post:
        try:
            items = json.loads(filled["backdrop"])
            if isinstance(items, str):
                items = [items]
        except ValueError:
            items = [u.strip() for u in str(filled["backdrop"]).split(",")
                     if u.strip()]
        pid = filled_post["backdrop"]
        shaped_backdrops = [
            redact.public_art_value(item, pid, secret, base_url,
                                    "backdrop", i)
            for i, item in enumerate(items if isinstance(items, list) else [])
            if str(item or "").strip()
        ]
        shaped_backdrops = [s for s in shaped_backdrops if s]
        if shaped_backdrops:
            filled["backdrop"] = json.dumps(shaped_backdrops)
        else:
            # Nothing shapable: drop the key rather than leak a raw URL.
            del filled["backdrop"]
    # Display text is scrubbed at the edge, like the detail route's
    # catalog_api._text: a synopsis or cast list scraped from a site can
    # carry the site's name inside it. The stored rows keep the original
    # text — this is a rendering decision, never a rewrite of the ledger.
    for field in ("synopsis", "cast", "director", "genres"):
        if field in filled:
            filled[field] = redact.scrub_text(filled[field])
    ambiguous = [{**entry, "title": redact.scrub_text(entry.get("title") or ""),
                  "candidates": [
                      {**c, "title": redact.scrub_text(c.get("title") or "")}
                      for c in entry.get("candidates") or []]}
                 for entry in ambiguous]
    json_response(handler, {
        "ok": True,
        "status": result["status"],
        "filled": filled,
        "sources": result["sources"],
        "ambiguous": ambiguous,
        "fields_filled": result["fields_filled"],
    }, rid=rid, cache=CACHE_NO_STORE, operator=operator)


def _merged_play_ladder(conn, release_ids, *, episode_id, include_adult,
                        is_vip: bool, operator: bool,
                        mega_decrypt: bool = False) -> dict | None:
    """The /play bundle's tiers, merged across the candidate prints (2-button Phase 2).

    The walk already chose ONE print to play; the quality switch still needs
    every band the target holds, so the candidate prints' ladders (the walk's
    own candidates, capped at `_candidate_cap()` — 5 by default) merge
    through `catalog_api.merged_ladder_for_prints`, the same call the
    detail ladder makes. Returns None when no candidate print builds a
    ladder (the caller then keeps the bundle's own tiers, exactly as
    before); otherwise the merged `{"tiers", "auto",
    "download_only_bands"}` — `auto` in the bundle's own shape
    (`{"band", "playable"}`).

    Gating is the caller's: the gate bands apply only when the gate is on
    and the caller is neither VIP nor operator — the same decision
    `_bundle_is_gated` makes per print, and equivalent to it here because
    every merged tier's winner comes from a release this call just read.
    A gated tier still travels, marked, so the sheet can offer the VIP
    upsell. This helper never runs on a refused mint: the caller skips
    the merge outright when the bundle's reason is
    `premium_quality_requires_vip`, so no handle can leak through it.
    """
    ids = [int(rid) for rid in (release_ids or [])][:_candidate_cap()]
    gated_bands = (GATED_QUALITY_BANDS
                   if (_gate_is_on(conn) and not is_vip and not operator)
                   else ())
    prints = []
    for rid in ids:
        detail = catalog_api.release_detail(
            conn, release_id=rid, include_adult=include_adult)
        if detail.get("ok"):
            prints.append(detail["print"])
    if not prints:
        return None
    merged = catalog_api.merged_ladder_for_prints(
        conn, prints, mega_decrypt=mega_decrypt, gated_bands=gated_bands)
    return merged if merged["tiers"] else None


def _press_has_live_tier(conn, bundle, *, mega_decrypt: bool = False,
                         client_ip=None) -> bool:
    """Press-honest-409 (2026-12-03): can any tier in the final ladder play?

    The tiers' `playable` flags are a STATIC classification — a copy
    whose service is resolvable counts as playable whether or not it
    plays — so a bundle can answer 200 with playable tiers while every
    copy behind them is known-dead. Live 2026-12-03: Doraemon post
    38280 pressed 200 with HubCloud tiers whose links had all failed
    to unwrap; the player then hit /api/v1/stream ~45x and got fast
    404s (`all_siblings_negative_cached`), because the stream route
    consults the negative cache and the press did not.

    The check reuses the walk's own law, per release behind a playable
    tier: an unfailed playable copy (`_release_has_unfailed_candidate`,
    Session 113 — no record, an expired record, or a record from an
    older resolver counts as unfailed) or a servable banked row
    (`_release_has_servable_banked_candidate` — a row `lookup_cache`
    accepts right now, which is what the stream route's fail-open serve
    would hand the player after one capped re-probe). One live release
    keeps the 200: the app presses that tier, and the stream route
    fails over onto it. Only when EVERY playable tier's release is
    known-dead on both counts does the press answer 409.

    Fail-open throughout: a tier with no release id, no playable tiers
    at all, or a read error on the ledger is "unknown", never dead — a
    cold title (no evidence anywhere) still answers 200 exactly as
    before, and a press never 500s over an unreadable row. The 12 h
    negative-cache TTL is untouched: one failed unwrap still writes a
    12 h record, and the app's retry storm still gets fast 404s from
    the stream route in the meantime — this only stops the press from
    promising what the stream cannot serve.
    """
    release_ids: list[int] = []
    for tier in bundle.get("tiers") or []:
        link = tier.get("link") or {}
        if not (tier.get("playable") and link):
            continue
        rid = link.get("release_id")
        if rid is None:
            return True
        try:
            rid = int(rid)
        except (TypeError, ValueError):
            return True
        if rid not in release_ids:
            release_ids.append(rid)
    if not release_ids:
        return True
    for rid in release_ids:
        try:
            if _release_has_unfailed_candidate(conn, rid,
                                               mega_decrypt=mega_decrypt):
                return True
            if _release_has_servable_banked_candidate(conn, rid,
                                                      client_ip=client_ip):
                return True
        except Exception:  # noqa: BLE001 — an unreadable ledger means "unknown"
            return True
    return False


def _negative_cached_tried(bundle) -> list:
    """The final ladder's playable tiers as a `tried` list (409 body).

    The same shape `play_bundle` builds (`link_id`, `state`, `group`),
    plus the stream route's refusal reason: these links are not dead
    in the catalog — their `state` is whatever the projection says —
    but the resolver's negative cache knows each one just failed, so
    the press names them with the reason the stream route would give.
    Only playable tiers are listed: a download-only tier was never
    offered as a play.
    """
    tried = []
    for tier in bundle.get("tiers") or []:
        link = tier.get("link") or {}
        if not (tier.get("playable") and link):
            continue
        tried.append({
            "link_id": link.get("link_id"),
            "state": link.get("state"),
            "group": link.get("group"),
            "reason": "all_siblings_negative_cached",
        })
    return tried


# ── POST /download/prepare (download-verified-links) ───────────────────────
#
# The app's Download button waits on this: it lists ONLY qualities whose
# link resolves to a real file right now, best-first, one entry per
# quality, each with the opaque `stream_id` the app already downloads
# from and the backend-computed filename. A quality whose best link is
# a page, is dead, or cannot be proven inside the 15 s budget is simply
# absent — never an error, never a press that fails.

#: The whole prepare call — cache reads, live resolves, response — must
#: answer inside the 20 s the app waits for its Download button
#: ("Preparing download..." → enabled). The route's own deadline is 15 s,
#: leaving 5 s for the JSON write; a live resolve still running at the
#: deadline is abandoned, never awaited.
_PREPARE_TIMEOUT_SECONDS = 15.0

#: Bound on live resolves per call: the deadline is what stops the walk,
#: but a fast-failing ladder of cold copies must not burn the whole
#: budget on retries either. Twelve covers the tier links of three
#: qualities at four prints each (FD 480p, 2026-12-08: the 480p slot
#: carries three tier links and the cap of eight cut the band's last
#: working copy off — the slow fastdl/gdrive copies never got a turn,
#: because the 1080p and 720p slots' tier links consumed all eight
#: resolves before the 480p gdrive was submitted). The deadline still
#: bounds the whole call; the cap only stops a slot being starved
#: before its tier links are even submitted.
_PREPARE_MAX_LIVE_RESOLVES = 12

#: Live resolves verified at once, so one slow slot cannot starve the
#: others of the shared 15 s budget. Live 2026-12-06 (release 329620):
#: the 2160p winner is an uploadever page with no unwrapper, so its
#: resolve burns the whole budget in the sibling failover ladder, and
#: the 1080p/720p fastdl slots — whose stored Google tokens are
#: expired and need a ~2 s re-unwrap each — never got a turn, so the
#: release answered [] although two qualities resolve fine. Three
#: workers match the usual band count and bound the per-call resolver
#: concurrency; the deadline still bounds the whole call.
_PREPARE_MAX_PARALLEL_RESOLVES = 3

#: Backups tried per quality after the tier winner, before giving up on
#: the band.
_PREPARE_MAX_BACKUPS_PER_QUALITY = 2

#: Fallback prints tried per quality band, beyond the best print, when
#: the best print's copies all fail to resolve (Inception, 2026-12-08:
#: the best ssrmovies prints are dead while lower-ranked prints in the
#: same band hold live hubcloud/vcloud links). Three fallbacks keep the
#: per-quality candidate list bounded while giving the band a real
#: second, third and fourth chance inside the shared resolve cap
#: (FD 480p, 2026-12-08: the top three 480p prints are a slow fastdl,
#: a dead kmhd and a slow gdrive — the fourth print is the band's
#: next chance at a working copy).
_PREPARE_MAX_FALLBACK_PRINTS = 3

#: Prints fetched for the work path's per-quality candidate selection.
#: The old top-N-by-score list is the first N of these rows; the rest
#: supply the per-band coverage and fallback prints. 200 bounds the
#: read (one indexed query) while covering any work's bands.
_PREPARE_CANDIDATE_PRINTS_FETCH = 200

#: Seconds to sit out before a second-chance resolve of a candidate the
#: upstream host just rate-limited (PL-14, 2026-12-07). A 429 inside the
#: 15 s deadline is retried once, after this backoff, instead of leaving
#: the quality unverified for the user to re-press: the device session
#: showed the Retry succeeding ~10-15 s after the refusal, so the
#: limiter clears inside the budget. Patched to 0 in tests.
_PREPARE_RATE_LIMIT_RETRY_DELAY_SECONDS = 2.0

#: A link whose kind IS a page, not a file behind a page: an iframe, an
#: embed, an external viewer, or a row already classified viewer/page.
#: These never reach a live resolve — the contract excludes the quality
#: when its best link is a page, and resolving one would only spend the
#: budget proving what the projection already knows. A `resolve`-kind
#: copy is NOT in this set: it is a hoster page the resolver unwraps
#: into a file, and the verification below is what proves it did.
_PREPARE_PAGE_KINDS = frozenset(
    {"iframe", "embed", "external", "viewer", "page"})

#: A mime that names a page, never a file — the verification's second
#: half. The cache and the resolver already refuse these, but a banked
#: row from before the shape law (or a resolver answer that carried no
#: kind) is judged here too, so the verdict never depends on one layer
#: remembering.
_PREPARE_PAGE_MIMES = frozenset({"text/html", "application/xhtml+xml"})

#: Mime → extension for the filename. Unknown mimes fall back to the
#: resolved URL's suffix, then to ".mp4" (the contract's default) —
#: never ".bin": a download the app cannot name is a download the user
#: cannot find.
_PREPARE_MIME_EXTENSIONS = {
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-msvideo": ".avi",
    "video/x-flv": ".flv",
    "video/mp2t": ".ts",
    "video/mpeg": ".mpg",
    "video/3gpp": ".3gp",
    "video/x-ms-wmv": ".wmv",
    "video/m4v": ".m4v",
}
_PREPARE_VIDEO_SUFFIXES = frozenset(_PREPARE_MIME_EXTENSIONS.values()) | {
    ".mpeg", ".mp4v"}

#: The characters Android refuses in a filename, plus control codes.
#: Whitespace controls (tab, LF, CR...) are NOT in this set: the
#: whitespace collapse below turns them into a single space instead of
#: deleting them, so "Born\nAgain" becomes "Born Again", not "BornAgain".
_PREPARE_FILENAME_BAD = re.compile(r"[/\\:*?\"<>|\x00-\x08\x0e-\x1f\x7f]+")


def _prepare_extension(mime_type, url_hint) -> str:
    """The resolved file's extension: mime first, URL suffix second."""
    mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    if mime in _PREPARE_MIME_EXTENSIONS:
        return _PREPARE_MIME_EXTENSIONS[mime]
    if url_hint:
        suffix = os.path.splitext(
            urllib.parse.urlparse(str(url_hint)).path)[1].lower()
        if suffix in _PREPARE_VIDEO_SUFFIXES:
            return suffix
    return ".mp4"


def _prepare_filename(title, quality, mime_type, url_hint=None) -> str:
    """`clean work title + " " + quality + extension`, safe for Android.

    The title loses the characters Android refuses in a filename, runs
    of whitespace collapse to one space, and leading/trailing dots and
    spaces go — a title that is only punctuation still names its file
    ("Download") instead of producing ".720p.mp4". The extension is
    the resolved file's, never a guess from the title.
    """
    clean = _PREPARE_FILENAME_BAD.sub("", str(title or ""))
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    if not clean:
        clean = "Download"
    return f"{clean} {quality}{_prepare_extension(mime_type, url_hint)}"


def _prepare_is_page_mime(mime_type) -> bool:
    mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    return mime in _PREPARE_PAGE_MIMES


def _prepare_cache_hit(conn, ledger_id, *, client_ip=None):
    """A banked file for this ledger row, or None.

    `lookup_cache(want="download")` is the shared law: kind must be
    'file' (a playlist is segments, not a file), the row must be
    inside `reverify_after`, the failure circuit closed, no fresh
    negative-cache record — exactly what the download route serves.
    A hit whose mime names a page is refused here too: a banked row
    from before the shape law must not outvote the mime.

    Reuse-proven-play-link (Dec 2026): the caller is the pressing
    client, so its IP rides along (`client_ip`, the same address
    `redact.client_ip` keys the rate limiter by) and
    `allow_ip_bound=True` — an IP-bound file row a play press just
    banked for this client is a Phase-1 hit for the same client's
    download prepare, instead of an invisible row that forced a
    second live resolve. A bound row for another IP still reads as
    a miss: `lookup_cache` compares the minting IP itself, and
    `allow_ip_bound` alone never serves one. No law is weakened.

    HLS plays can never yield a file URL here, and no change below
    tries: `resolve_live_source` returns exactly one url + one kind,
    `want="watch"` accepts playlist-or-file while `want="download"`
    accepts file-only, and no `file_url` field exists — the resolver
    never knows a file URL for an HLS play. A playlist row stays
    refused by the kind law above; the download press's
    `want="download"` live resolve (and the app's keep-via-engine
    segment path) remain the correct fallbacks for HLS.
    """
    try:
        import ops_db
        import resolved_cache
        # G3 (§3.1): the cache lives in the ops file. The H4 R7
        # recently-failed guard reads the ledger connection
        # (`ledger_conn=conn`), so a banked row a probe just proved
        # dead is refused at once, as before.
        with ops_db.ops_read(ledger_conn=conn) as ops_conn:
            hit = resolved_cache.lookup_cache(ops_conn, int(ledger_id),
                                              want="download",
                                              allow_ip_bound=True,
                                              client_ip=client_ip,
                                              ledger_conn=conn)
    except Exception:  # noqa: BLE001 — a cache fault is "unknown"
        return None
    if not hit or hit.get("kind") != "file":
        return None
    if _prepare_is_page_mime(hit.get("mime_type")):
        return None
    return hit


def _prepare_accept_live_result(result):
    """A live resolve dict is a proven file, else None.

    The shared verdict for a resolve answer: it must claim success,
    name a URL, name a file mime (never a page), and — when it names
    a kind at all — name 'file'. A playlist offered to a download
    caller is refused here, exactly as the cache and the resolver
    already refuse it.
    """
    if not isinstance(result, dict) or not result.get("success"):
        return None
    if not result.get("url"):
        return None
    if _prepare_is_page_mime(result.get("mime_type")):
        return None
    if result.get("kind") is not None and result.get("kind") != "file":
        return None
    return result


def _prepare_host_key(url):
    """The host of a ledger link's URL, for the per-call skip set.

    The hostname of the URL, lowercased with a leading ``www.``
    stripped, so ``hubcloud.mov`` and ``www.hubcloud.mov`` are one
    host and a host that just failed is skipped once, not once per
    spelling. Empty when the link names no host at all — such a
    candidate is never skipped.
    """
    try:
        host = urllib.parse.urlsplit(str(url or "")).hostname or ""
    except (TypeError, ValueError):
        host = ""
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _prepare_embed_rows(conn, ledger_ids):
    """``{ledger_id: (service, source_url)}`` for a batch of ledger rows.

    App fix #1 (server half): the download descriptor carries the same
    per-URL ``http_headers`` the play candidates do, and the header rule
    needs the SERVING row's embed page (its ``source_url``) beside the
    resolved file URL — the row that actually served, which may be a
    failover winner rather than the pressed copy. One SELECT for the
    verified set, never per quality; an unreadable row is "unknown"
    (``(None, None)`` — the header helper then answers ``{}``), never
    an error, so a header lookup can never break a download answer.
    """
    out = {}
    ids = sorted({int(ledger_id) for ledger_id in (ledger_ids or [])})
    if not ids:
        return out
    try:
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            "SELECT id, service, source_url FROM download_sources"
            f" WHERE id IN ({placeholders})", tuple(ids)).fetchall()
    except Exception:  # noqa: BLE001 — an unreadable embed is "unknown"
        return out
    for row in rows:
        try:
            out[int(row[0])] = (row[1], row[2])
        except (TypeError, ValueError, IndexError):
            continue
    return out


#: Resolve failure reasons that name the HOST, not the file (Phase 2,
#: 2026-12-08): the host answered wrong, refused, or never answered,
#: so another copy on the same host in this call would fail the same
#: way. A file-level failure (``re_resolve_failed`` with a 404/410
#: ``fail_cause``, or ``not_media``) is NOT here — the host is fine,
#: that one file is not, and the host's other copies stay in play.
_PREPARE_HOST_LEVEL_REASONS = frozenset({
    "bridge_unresolved", "no_unwrapper", "stale_probe_failed",
    "transport_failed", "rate_limited",
})


def _prepare_failure_is_host_level(result):
    """Whether a failed resolve indicts its host for this call.

    Host-level when the result's reason is a host-level one, when its
    ``fail_cause`` is a transport verdict (the resolver's own
    vocabulary: timeout, TLS, reset, refused, DNS), or when the
    upstream HTTP status is a host refusal (403, 429, or any 5xx).
    A 404/410 file, a ``not_media`` verdict, or a missing reason is a
    file-level failure and does not skip the host.
    """
    if not isinstance(result, dict):
        return False
    if result.get("rate_limited"):
        return True
    if str(result.get("reason") or "") in _PREPARE_HOST_LEVEL_REASONS:
        return True
    fail_cause = result.get("fail_cause")
    if isinstance(fail_cause, str) and fail_cause in (
            "timeout", "tls", "conn_reset", "conn_refused",
            "dns", "transport"):
        return True
    status = result.get("http_status")
    if isinstance(status, int) and (status in (403, 429) or status >= 500):
        return True
    return False


def _prepare_live_resolve_job(ledger_id, *, deadline):
    """One live resolve, run on a pool worker.

    Calls the resolver directly (no nested submit: this already runs
    on the pool, so submitting again would deadlock it) with the same
    contract the old single-worker verify used — v2, want download —
    and the call's deadline. There is no per-candidate bound (Phase 3,
    2026-12-08): the resolver ignores a bound for the hung hosts
    (uploadflix took 31.1 s against an 8 s deadline), and the bound cut
    a slow live print instead (FD's 1080p hubcloud, ~5–10 s). The
    fallback gets its turn by running concurrently on another host —
    the route's per-slot pipeline, one resolve per host at a time —
    not by cutting the best print off. The resolver still honours the
    deadline itself (its fetches cap at the remaining time, via
    ``fast_fetch.resolve_deadline_scope``). A resolve still running at
    the deadline is abandoned by the caller, never awaited (it finishes
    on its own thread and banks whatever it proved — a late bank is
    still a true one). Returns ``(accepted, rate_limited,
    host_failed)``: the resolve dict on a proven file (else None),
    whether the attempt died on an upstream rate limit — the caller
    retries exactly those once, after a backoff, inside the deadline
    (PL-14) — and whether the failure indicts the candidate's host
    for this call, so the caller skips that host's later candidates.
    Never raises.
    """
    try:
        import fast_fetch
        with fast_fetch.resolve_deadline_scope(deadline):
            result = fast_fetch.resolve_live_source(
                int(ledger_id), v2=True, want="download",
                deadline=deadline)
    except Exception:  # noqa: BLE001 — a dead resolver is "unknown"
        return None, False, False
    rate_limited = bool(
        isinstance(result, dict) and result.get("rate_limited"))
    accepted = _prepare_accept_live_result(result)
    if accepted is not None:
        return accepted, rate_limited, False
    return None, rate_limited, _prepare_failure_is_host_level(result)


def _prepare_ledger_for_link(conn, link):
    """The ledger row a tier link presses, or None when the link has
    no pressable handle (Session 111: a row with no ledger id mints
    no stream_id, so it cannot be pressed from any bundle)."""
    if not link.get("stream_id"):
        return None
    link_id = _int_or_none(link.get("link_id"))
    if link_id is None:
        return None
    try:
        row = conn.execute(
            "SELECT ledger_link_id FROM cat_links WHERE id = ?",
            (int(link_id),)).fetchone()
    except Exception:  # noqa: BLE001 — an unreadable ledger means "unknown"
        return None
    if row is None or row["ledger_link_id"] is None:
        return None
    return int(row["ledger_link_id"])


def _prepare_kind_for_ledger(conn, ledger_id) -> str:
    """The projected kind of one ledger row, "" when it cannot be read.

    Only a pre-filter for backup handles (whose kind the tier does not
    carry): a failed read means "unknown", never "page" — the
    verification below is the real gate, so an unreadable kind must
    not exclude a copy that would have verified.
    """
    try:
        row = conn.execute(
            "SELECT kind FROM cat_links WHERE ledger_link_id = ? LIMIT 1",
            (int(ledger_id),)).fetchone()
    except Exception:  # noqa: BLE001 — an unreadable ledger means "unknown"
        return ""
    return str(row["kind"] or "") if row else ""


def _prepare_candidate_prints(conn, *, release_id, work_id, operator,
                            legacy_release_id=True):
    """Print ids for the target, best band first, or None when the
    target is unknown or unlisted.

    A named release walks its same-coverage siblings exactly like
    /play (Session 110): the caller asked for one print, and a dead
    best print must not hide a verified sibling of the same coverage.
    A work walks its prints best-first. Both paths are adult-scoped
    at the read, so an unlisted target answers exactly like a missing
    one. `release_id` is a cat id when `legacy_release_id` is False
    (the v2 detail hands the app cat ids); when True (the default,
    like /play) it is a legacy `releases.id` translated through
    cat_id_map, so a v1 detail's id never presses another title
    (Salaar, Session 108).
    """
    if release_id is not None:
        bundle = catalog_api.play_bundle(
            conn, release_id=int(release_id), include_adult=bool(operator),
            legacy_release_id=legacy_release_id)
        if not bundle.get("ok"):
            return None
        named = bundle.get("release_id")
        if named is None:
            return None
        ids = [int(named)] + _same_coverage_sibling_prints(
            conn, int(named), operator=operator)
        # Download job: the prepare path serves the download picker, so
        # the first print per band should sit on the best DOWNLOAD host
        # (Google user-content outranks worker links here, the reverse
        # of the play table) — see `host_priority_rank`.
        return _band_order(conn, ids, job="download")
    where = "" if operator else f" AND {adult_scope('w', conn)}"
    row = conn.execute(
        f"SELECT id FROM cat_works w WHERE w.id = ?{where}",
        (int(work_id),)).fetchone()
    if row is None:
        return None
    # The candidate prints, best-first by score — and, for every quality
    # band the work carries, the next prints in that band. The old
    # top-N-by-score list starved lower bands (a 480p print can rank
    # below the cap while 1080p prints fill it), and a band with only
    # its best print in the list has no fallback when that print is dead
    # (Inception, 2026-12-08: best ssrmovies prints dead, live links on
    # lower prints never tried). The list is still band-ordered below,
    # and the live-resolve cap still bounds the work. The quality key
    # matches the tier quality the slot builder reads
    # (`resolution` or `quality_label`), so a fallback print lands in
    # the same slot as the best print it backs up.
    rows = conn.execute(
        f"""
        SELECT r.id, r.resolution, r.quality_label, r.quality_score
        FROM cat_releases r JOIN cat_works w ON w.id = r.work_id
        WHERE r.work_id = :wid{where}
        ORDER BY r.quality_score DESC, r.id ASC LIMIT :lim
        """, {"wid": int(work_id),
              "lim": _PREPARE_CANDIDATE_PRINTS_FETCH}).fetchall()

    def _quality_key(r):
        return str(r["resolution"] or r["quality_label"] or "").strip()

    cap = _candidate_cap()
    selected = [int(r["id"]) for r in rows[:cap]]
    selected_set = set(selected)
    by_key = {}
    for r in rows:
        by_key.setdefault(_quality_key(r), []).append(r)
    # A band with no print in the top-N still gets its best print, so
    # the quality can list at all.
    for key, group in by_key.items():
        if not key:
            continue
        if not any(int(r["id"]) in selected_set for r in group):
            best = group[0]
            selected.append(int(best["id"]))
            selected_set.add(int(best["id"]))
    # Up to two more prints per band, best-first, so a dead best print
    # has a next print to fall back to.
    for key, group in by_key.items():
        if not key:
            continue
        extra = 0
        for r in group:
            if extra >= _PREPARE_MAX_FALLBACK_PRINTS:
                break
            if int(r["id"]) in selected_set:
                continue
            selected.append(int(r["id"]))
            selected_set.add(int(r["id"]))
            extra += 1
    # Download job, same as the named-release branch above.
    return _band_order(conn, selected, job="download")


def _prepare_quality_slots(conn, print_ids, *, operator, is_vip, secret):
    """One slot per quality: the tier link + backup handles of the
    best print in that band, with the next prints in the same band as
    fallback candidates.

    A print whose tier has no link (every copy dead) holds no slot — a
    band with nothing to press is not a quality the picker can offer.
    A gated print holds no slot for a free caller: the mint refuses
    what the press would refuse (Session 123), so a listed 1080p
    never 402s on press. The first print per quality wins the slot;
    the prints arrive band-ordered, so the slot order is best-first.

    Fallback (Inception, 2026-12-08): the best print's copies can all
    be dead while a lower-ranked print in the same band holds a live
    one — the old code never tried it, so the quality answered empty
    although a playable copy existed. A slot now also carries the next
    prints in its band (up to _PREPARE_MAX_FALLBACK_PRINTS each): the
    tier link of each fallback print, then every print's backup
    handles. Tier links come first so the fallback is reachable inside
    the shared live-resolve cap — a strict best-print-first order
    would spend the cap on the dead print's backups and never reach
    the next print. Returns [(quality, band, [(ledger_id, kind), ...],
    tier_count), ...], where tier_count is how many of the leading
    candidates are tier links of distinct prints (the rest are backup
    handles of those same prints): the route's per-slot pipeline
    prefers tier links over backups, and a backup never spends the
    last resolve a tier link still waiting for its host still needs.
    A slow live tier link is never cut off for a backup handle of the
    same print (a 10 s re-unwrap must still verify, release 619440,
    2026-12-06) — the fallback runs concurrently on another host.
    """
    by_quality = {}
    order = []
    for print_id in print_ids:
        bundle = catalog_api.play_bundle(
            conn, release_id=int(print_id), include_adult=bool(operator),
            legacy_release_id=False)
        if not bundle.get("ok"):
            continue
        if _bundle_is_gated(conn, bundle, is_vip=is_vip, operator=operator):
            continue
        tier_list = bundle.get("tiers") or []
        if not tier_list:
            continue
        tier = tier_list[0]
        quality = str(tier.get("quality") or "")
        if not quality:
            continue
        group = by_quality.get(quality)
        if group is None:
            group = {"band": str(tier.get("band") or ""), "prints": []}
            by_quality[quality] = group
            order.append(quality)
        if len(group["prints"]) >= 1 + _PREPARE_MAX_FALLBACK_PRINTS:
            continue
        # A print whose tier has no pressable link and no usable
        # backup handle contributes nothing — it must not consume one
        # of the 1+3 print slots (FD 1080p, 2026-12-08: the 10xflix
        # print's only copy was dead, so its tier had no link and no
        # backups, yet it filled a slot and hid the hdhub4u print
        # whose hubcloud_10g backup resolves in 2.1 s). Skip it so
        # the next print gets the slot.
        _link = tier.get("link") or {}
        if _prepare_ledger_for_link(conn, _link) is None and not any(
                redact.parse_token(str(h), secret) is not None
                for h in (tier.get("backup_handles") or [])):
            continue
        group["prints"].append(tier)
    slots = []
    for quality in order:
        group = by_quality[quality]
        candidates = []
        seen = set()
        tier_count = 0
        # Tier links first (best print, then fallbacks), so a dead best
        # print's slot still reaches the next print inside the cap.
        for tier in group["prints"]:
            link = tier.get("link") or {}
            ledger_id = _prepare_ledger_for_link(conn, link)
            if ledger_id is not None and ledger_id not in seen:
                seen.add(ledger_id)
                candidates.append((ledger_id, str(link.get("kind") or "")))
                tier_count += 1
        # Then every print's backup handles, best print first.
        for tier in group["prints"]:
            for handle in (tier.get("backup_handles") or [])[
                    :_PREPARE_MAX_BACKUPS_PER_QUALITY]:
                backup_id = redact.parse_token(str(handle), secret)
                if backup_id is None:
                    continue
                backup_id = int(backup_id)
                if backup_id in seen:
                    continue
                seen.add(backup_id)
                candidates.append((backup_id,
                                   _prepare_kind_for_ledger(conn, backup_id)))
        if candidates:
            slots.append((quality, group["band"], candidates, tier_count))
    return slots


def _work_is_safety_flagged(conn, work_id) -> bool:
    """G3 safety recheck: is this work flagged, by the PRECOMPUTED columns only?

    Runs immediately before any playable/downloadable link leaves
    (`route_play`, `route_download_prepare`), against the one read-only
    ledger lookup the task allows — no request-time reads of
    `posts`/`releases`/`download_sources`, and no re-derivation of the
    flag from titles. Two shapes, in order:

    * `cat_works.has_flagged_source` — the precomputed column the
      projector maintains (plan §3.1; catalog_v2 lane). Its sibling
      column `safety_change_id` is change tracking for the daemon, not
      a verdict input here: the wire's verdict is the flag itself.
    * the G1.1 interim: the `adult_denylist` table — public works
      (`is_18_plus = 0`) that contain >= 1 flagged folded post. The
      same table `redact.adult_work_clause` reads, so the recheck
      agrees with the scope every public read already applies.

    A missing row, a missing table, or any read fault answers False
    ("unknown", not "flagged") — the scope on the reads is the primary
    gate, and this is the second line of defence; a fault here must
    not 404 a work the scope already cleared. The caller applies the
    operator rule: the recheck only ever refuses a PUBLIC caller —
    the operator port may see a flagged/denylisted work (the panel's
    job is to see it), so `route_*` calls this only when
    `operator` is False.
    """
    if work_id is None:
        return False
    try:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(cat_works)").fetchall()}
    except sqlite3.Error:
        return False
    try:
        if "has_flagged_source" in columns:
            row = conn.execute(
                "SELECT has_flagged_source FROM cat_works WHERE id = ?",
                (int(work_id),)).fetchone()
            return bool(row and row[0])
        row = conn.execute(
            "SELECT 1 FROM adult_denylist WHERE work_id = ? LIMIT 1",
            (int(work_id),)).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def route_download_prepare(handler, conn, body: dict, *, rid: str, path: str,
                           operator: bool, query=None, secret: str = "") -> None:
    """POST /api/v2/download/prepare — verified-only download qualities.

    `release_id` names one print; a `work_id` falls back to the work's
    prints. `release_id` wins when both are given. `legacy_release_id`
    (default True, like /play) says whether `release_id` is a legacy
    `releases.id` to translate or a cat id to use as given. The answer
    is always HTTP 200 for a well-formed request — an empty `qualities`
    array when nothing verifies is a real answer, not an error — while
    an unknown or unlisted target answers `not_found` exactly like
    /play, so the route is never an oracle for hidden rows.
    """
    release_id = _int_or_none(body.get("release_id"))
    work_id = _int_or_none(body.get("work_id"))
    if release_id is None and work_id is None:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="One of `release_id` or `work_id` is required.")
        return
    # The id's universe, exactly like /play (Session 108): a v1 detail
    # hands the app a legacy `releases.id`, a v2 detail a cat id. The
    # app sends the flag (mirroring WirePlayRequest); default True so
    # a caller that omits it still translates.
    legacy_release_id = release_id is not None and \
        body.get("legacy_release_id", True) is not False
    is_vip = _request_is_vip(handler.headers, query or {}, secret=secret)
    deadline = time.monotonic() + _PREPARE_TIMEOUT_SECONDS
    print_ids = _prepare_candidate_prints(
        conn, release_id=release_id, work_id=work_id, operator=operator,
        legacy_release_id=legacy_release_id)
    if print_ids is None:
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such print in the catalog.")
        return
    slots = _prepare_quality_slots(conn, print_ids, operator=operator,
                                   is_vip=is_vip, secret=secret)
    # The work title is the filename's first word, read once: every
    # slot belongs to the same work. The work id rides along for the
    # safety recheck at the return, below.
    title = ""
    work_id = None
    if print_ids:
        row = conn.execute(
            "SELECT w.id, w.title FROM cat_releases r JOIN cat_works w"
            " ON w.id = r.work_id WHERE r.id = ?",
            (int(print_ids[0]),)).fetchone()
        title = str(row["title"] or "") if row else ""
        work_id = int(row["id"]) if row is not None else None
    verified = {}
    # Phase 1 — the bank: instant, no network. Every slot's candidates
    # are checked before any live resolve starts, so a warm 720p is
    # never starved by a cold 1080p eating the budget. The caller is
    # the pressing client: its IP rides along, so an IP-bound file row
    # a play press just banked for this client is a hit here (see
    # `_prepare_cache_hit`) instead of an invisible row that forced a
    # second live resolve for the same link.
    client_ip = redact.client_ip(handler)
    for quality, _band, candidates, _tier_count in slots:
        for ledger_id, kind in candidates:
            if str(kind or "").lower() in _PREPARE_PAGE_KINDS:
                continue
            hit = _prepare_cache_hit(conn, ledger_id, client_ip=client_ip)
            if hit is not None:
                verified[quality] = (ledger_id, hit.get("file_size_bytes"),
                                     hit.get("mime_type"), hit.get("url"))
                break
    # Phase 2 — live resolves, per-slot pipeline, inside the deadline.
    # Each quality slot is an independent chain: its candidates are
    # tried best-first, and a slot's next candidate starts as soon as
    # a worker is free — never waiting for another slot's slow
    # candidate. The old lockstep rounds submitted the r-th candidate
    # of every slot at once and waited for the whole round, so one hung
    # host starved the others: Inception's three best prints are all
    # uploadflix (30–39 s to fail), and the rounds filled every worker
    # with the same hung host while the live themoviebox fallbacks
    # queued behind them and never started. Now at most one resolve
    # per host runs at a time in the call, so the three uploadflix
    # copies collapse to one worker and the other workers press the
    # live hosts. A candidate is never cut off by a per-candidate
    # bound: the resolver ignores the bound for the hung hosts
    # (uploadflix took 31.1 s against an 8 s deadline, 2026-12-08),
    # and the bound cut a slow live print instead (FD's 1080p
    # hubcloud, ~5–10 s, lost its quality in the parent's 02:15
    # scratch proof). Each job carries the whole remaining call
    # deadline, and a slot's fallback gets its turn by running
    # concurrently on another host — not by cutting the best print
    # off. At most one resolve per host runs at a time, unless a
    # slot has no other choice: a slot whose only remaining copy is
    # on a busy host still presses it (Gated Twins, 2026-12-06),
    # because a busy-host copy the slot cannot avoid is better than
    # no turn at all. Tier links are always preferred over backup handles, and a
    # backup never spends the last resolve a deferred tier still
    # needs. A host that already failed at host level in this call
    # (transport, refusal, no unwrapper, bridge unresolved, rate
    # limit) is skipped for its later candidates: re-pressing the
    # same dead host burns the shared resolve cap and the deadline
    # on an answer already known. A file-level failure (404,
    # not_media) does not skip the host — the host is fine, that one
    # file is not. The deadline still bounds the whole call, and the
    # live-resolve cap still bounds the work; a resolve still running
    # at the deadline is abandoned, never awaited. A candidate that
    # died on an upstream rate limit gets exactly one second chance
    # (below), after a backoff, inside the same deadline — a dead
    # candidate never does.
    live_resolves = 0
    executor = None
    rate_limited_jobs = []
    skipped_hosts = set()
    # The host of each candidate, read once up front from the ledger
    # row's URLs, so the skip check costs no query per refill.
    host_of_ledger = {}
    try:
        ledger_ids = {int(lid) for _q, _b, cands, _t in slots
                      for lid, _kind in cands}
        if ledger_ids:
            placeholders = ",".join("?" * len(ledger_ids))
            for row in conn.execute(
                    "SELECT id, source_url, final_url FROM "
                    "download_sources WHERE id IN (%s)" % placeholders,
                    tuple(sorted(ledger_ids))).fetchall():
                host_of_ledger[int(row[0])] = (
                    _prepare_host_key(row[1])
                    or _prepare_host_key(row[2]))
    except Exception:  # noqa: BLE001 — an unreadable host is "unknown"
        host_of_ledger = {}
    # Per-slot pipeline state: the untried candidate indices, best-first
    # (tier links first, then backup handles, as built by
    # _prepare_quality_slots). A candidate leaves the list when it is
    # submitted, or when its host is skipped; a candidate whose host is
    # busy stays, and is reconsidered once the host frees up.
    pipeline = []
    for quality, _band, candidates, tier_count in slots:
        if quality in verified:
            continue
        pipeline.append({
            "quality": quality,
            "candidates": list(candidates),
            "tier_count": int(tier_count),
            "untried": list(range(len(candidates))),
        })
    in_flight = {}
    in_flight_hosts = set()

    def _pipeline_take(slot, *, tier_only):
        """The first submittable candidate of one slot, or None.

        Best-first in the slot's order. A candidate on a skipped host
        is dropped (the host is dead for this call); a candidate on a
        busy host is left for a later refill, not discarded — unless
        it is the slot's only remaining choice (no untried candidate
        on a free host passes the tier filter), in which case it is
        taken anyway: a slot whose only copy is on a busy host must
        not starve (Gated Twins, 2026-12-06 — its 1080p and 720p
        copies share one host, and the slow 1080p must not hide the
        fast 720p). A candidate that names no host is never busy and
        never skipped. ``tier_only`` takes tier links only (indices
        below tier_count); the backup pass takes the rest. Returns
        (index, ledger_id, host).
        """
        keep = []
        found = None
        busy_fallback = None
        for idx in slot["untried"]:
            ledger_id, _kind = slot["candidates"][idx]
            host = host_of_ledger.get(int(ledger_id))
            if host in skipped_hosts:
                continue
            if (idx < slot["tier_count"]) != tier_only:
                keep.append(idx)
                continue
            if host and host in in_flight_hosts:
                # Busy host: keep it, but remember the first one as
                # the fallback if the slot has no free-host choice —
                # and only if this slot has no candidate already
                # in-flight on that host (pressing a second copy of
                # the same hung host for the same slot is redundant).
                if busy_fallback is None and not any(
                        q == slot["quality"] and h == host
                        for q, _lid, h in in_flight.values()):
                    busy_fallback = (idx, int(ledger_id), host)
                keep.append(idx)
                continue
            if found is None:
                found = (idx, int(ledger_id), host)
                continue
            keep.append(idx)
        if found is None and busy_fallback is not None:
            # No free-host candidate — take the busy-host fallback
            # rather than starve the slot.
            found = busy_fallback
            keep = [i for i in keep if i != busy_fallback[0]]
        slot["untried"] = keep
        return found

    def _pipeline_deferred_tiers():
        """Untried tier links whose host is busy — the cap must keep a
        resolve for them, so a backup never spends their last turn."""
        count = 0
        for slot in pipeline:
            if slot["quality"] in verified:
                continue
            for idx in slot["untried"]:
                if idx >= slot["tier_count"]:
                    continue
                ledger_id, _kind = slot["candidates"][idx]
                host = host_of_ledger.get(int(ledger_id))
                if host and host in in_flight_hosts:
                    count += 1
        return count

    try:
        while time.monotonic() < deadline:
            # Refill free workers. One candidate per slot per round,
            # tier links first across all slots, then backups — so the
            # best quality cannot take every worker while a lower
            # quality waits, and a tier is never starved by a backup
            # handle. The refill repeats until a full round submits
            # nothing: a slot's fallback on another host is pressed in
            # the same round as its best (a hedge), not after the best
            # finishes — otherwise a hung best holds the slot up for
            # the whole call. Each submission spends a worker or a
            # resolve, so the repeat always terminates.
            while True:
                submitted = False
                for tier_only in (True, False):
                    if len(in_flight) >= _PREPARE_MAX_PARALLEL_RESOLVES:
                        break
                    if live_resolves >= _PREPARE_MAX_LIVE_RESOLVES:
                        break
                    if not tier_only and live_resolves >= (
                            _PREPARE_MAX_LIVE_RESOLVES
                            - _pipeline_deferred_tiers()):
                        break
                    for slot in pipeline:
                        if slot["quality"] in verified:
                            continue
                        if len(in_flight) >= _PREPARE_MAX_PARALLEL_RESOLVES:
                            break
                        if live_resolves >= _PREPARE_MAX_LIVE_RESOLVES:
                            break
                        found = _pipeline_take(slot, tier_only=tier_only)
                        if found is None:
                            continue
                        if executor is None:
                            executor = concurrent.futures.ThreadPoolExecutor(
                                max_workers=_PREPARE_MAX_PARALLEL_RESOLVES)
                        _idx, ledger_id, host = found
                        live_resolves += 1
                        submitted = True
                        if host:
                            in_flight_hosts.add(host)
                        in_flight[executor.submit(
                            _prepare_live_resolve_job, ledger_id,
                            deadline=deadline)] = (
                                slot["quality"], ledger_id, host)
                if not submitted:
                    break
                if len(in_flight) >= _PREPARE_MAX_PARALLEL_RESOLVES:
                    break
                if live_resolves >= _PREPARE_MAX_LIVE_RESOLVES:
                    break
            if all(slot["quality"] in verified for slot in pipeline):
                # Every slot is verified: the answer cannot change, so
                # do not wait out the hedges that lost (a hung best
                # print still unwrapping on its own thread).
                break
            if not in_flight:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, _not_done = concurrent.futures.wait(
                list(in_flight), timeout=remaining,
                return_when=concurrent.futures.FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                quality, ledger_id, host = in_flight.pop(fut)
                if host:
                    in_flight_hosts.discard(host)
                if quality in verified:
                    continue
                try:
                    result, rate_limited, host_failed = fut.result()
                except Exception:  # noqa: BLE001 — a dead job is "unknown"
                    continue
                if result is None:
                    if rate_limited:
                        rate_limited_jobs.append((quality, ledger_id))
                    if host_failed and host:
                        skipped_hosts.add(host)
                    continue
                # A failover winner is a DIFFERENT row than the pressed
                # one: the handle must name the row that actually
                # served, or the app would download the pressed (dead)
                # copy instead of the verified file.
                serving = result.get("failover_row_id") or ledger_id
                try:
                    serving = int(serving)
                except (TypeError, ValueError):
                    serving = ledger_id
                verified[quality] = (serving, result.get("file_size_bytes"),
                                     result.get("mime_type"),
                                     result.get("url"))
        # Second chance (PL-14): the candidates above that died on an
        # upstream 429 get one more resolve of the SAME candidate, after
        # one backoff, while the deadline and the live-resolve cap still
        # allow it. The limiter that refused them clears in seconds —
        # the device Retry proved it — so this is the press succeeding
        # on its own instead of making the user press again. Only
        # rate-limited candidates are retried; a dead candidate's
        # failure is final for this call.
        retry_jobs = [(q, lid) for q, lid in rate_limited_jobs
                      if q not in verified]
        if retry_jobs and live_resolves < _PREPARE_MAX_LIVE_RESOLVES:
            retry_jobs = retry_jobs[
                :_PREPARE_MAX_LIVE_RESOLVES - live_resolves]
            if (time.monotonic()
                    + _PREPARE_RATE_LIMIT_RETRY_DELAY_SECONDS < deadline):
                time.sleep(_PREPARE_RATE_LIMIT_RETRY_DELAY_SECONDS)
                if executor is None:
                    executor = concurrent.futures.ThreadPoolExecutor(
                        max_workers=_PREPARE_MAX_PARALLEL_RESOLVES)
                futures = {}
                for quality, ledger_id in retry_jobs:
                    live_resolves += 1
                    futures[executor.submit(
                        _prepare_live_resolve_job, ledger_id,
                        deadline=deadline)] = (quality, ledger_id)
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    # The retry is the last chance: nothing waits
                    # behind it, so it gets the whole remaining call
                    # deadline, like a non-blocking round.
                    done, _not_done = concurrent.futures.wait(
                        futures, timeout=remaining)
                    for fut in done:
                        quality, ledger_id = futures[fut]
                        if quality in verified:
                            continue
                        try:
                            result, _rate_limited, _host_failed = \
                                fut.result()
                        except Exception:  # noqa: BLE001 — dead job
                            continue
                        if result is None:
                            continue
                        serving = result.get("failover_row_id") or ledger_id
                        try:
                            serving = int(serving)
                        except (TypeError, ValueError):
                            serving = ledger_id
                        verified[quality] = (
                            serving, result.get("file_size_bytes"),
                            result.get("mime_type"), result.get("url"))
    finally:
        if executor is not None:
            # Never awaited: a worker still unwrapping at the deadline
            # finishes on its own thread (and banks what it proved).
            executor.shutdown(wait=False, cancel_futures=True)
    band_of_quality = {quality: band for quality, band, _c, _t in slots}
    # App fix #1 (server half): the serving rows' embed pages, read once
    # for the verified set — the download descriptor carries the same
    # per-URL `http_headers` the play candidates do (the app's download
    # descriptor parses the key), derived from the serving row's embed
    # page and the resolved file URL it verified. A row with no readable
    # embed serves `{}` — the download still works, exactly as before.
    embed_by_ledger = _prepare_embed_rows(
        conn, [value[0] for value in verified.values()])
    qualities = []
    for quality in sorted(verified,
                          key=lambda q: tiers.band_rank(band_of_quality.get(q, ""))):
        ledger_id, size, mime, url = verified[quality]
        try:
            size_value = int(size) if size is not None else None
        except (TypeError, ValueError):
            size_value = None
        stream_id = (redact.mint_token(int(ledger_id), secret) if secret
                     else str(int(ledger_id)))
        service, embed_url = embed_by_ledger.get(ledger_id, (None, None))
        qualities.append({
            "quality": quality,
            "filename": _prepare_filename(title, quality, mime, url),
            "stream_id": stream_id,
            "size_bytes": size_value,
            "http_headers": per_url_headers.headers_for_link(
                service=service, embed_url=embed_url, final_url=url),
        })
    echo_release = release_id
    if echo_release is None and print_ids:
        echo_release = int(print_ids[0])
    # G3 safety recheck, immediately before the download info leaves:
    # a flagged work never returns a downloadable link. The public
    # scope already excluded it at the read, so this fires only on a
    # scope miss — and then the answer is the same `not_found` an
    # unknown print gets, never a reason that names the flag. The
    # operator port is exempt (the panel's job is to see the work);
    # the refusal here is public-only.
    if not operator and _work_is_safety_flagged(conn, work_id):
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such print in the catalog.")
        return
    json_response(handler, {
        "ok": True,
        "release_id": echo_release,
        "qualities": qualities,
    }, rid=rid, cache=CACHE_NO_STORE, operator=operator)


def _recipes_for_bundle(conn, bundle: dict) -> list:
    """Ranked proven recipes for one playable /play bundle (spec §2).

    Reads the bundle's top stream candidates' raw ledger rows (service
    + final URL + latest ok-probe time), transcribes them, and keeps
    only the ones the server already probed ok inside their recipe TTL
    — ``proven_at`` is real evidence time, never "now". Demotion from
    the ops journal applies (retired recipes drop, demoted sort last);
    an unreadable ops file means "no demotion", never "no recipes".
    Additive only: any failure here returns [] and the play itself is
    untouched.
    """
    try:
        band = (bundle.get("auto") or {}).get("band")
        if not band:
            playable = [tier for tier in (bundle.get("tiers") or [])
                        if tier.get("playable") and tier.get("band")]
            band = playable[0]["band"] if playable else None
        if not band:
            return []
        candidate_ids = []
        for link in (bundle.get("stream_candidates") or []):
            link_id = link.get("link_id")
            if link_id is None:
                continue
            candidate_ids.append(int(link_id))
            if len(candidate_ids) >= 5:
                break
        if not candidate_ids:
            return []
        placeholders = ",".join("?" for _ in candidate_ids)
        rows = conn.execute(
            f"""SELECT l.id, l.service, l.final_url,
                       MAX(e.probed_at) AS proven_at
                FROM cat_links l
                LEFT JOIN cat_link_evidence e
                  ON e.link_id = l.id AND e.ok = 1
                WHERE l.id IN ({placeholders})
                GROUP BY l.id""",
            candidate_ids).fetchall()
        order = {cid: index for index, cid in enumerate(candidate_ids)}
        rows = sorted(rows, key=lambda row: order.get(int(row["id"]), 99))
        candidates = [{
            "service": row["service"],
            "final_url": row["final_url"],
            "proven_at": int(row["proven_at"]) if row["proven_at"] else None,
        } for row in rows]
        health = {}
        try:
            import ops_db
            with ops_db.ops_read(ledger_conn=conn) as ops_conn:
                health = recipe_engine.health_for_candidates(
                    ops_conn, candidates, int(time.time()))
        except Exception:  # noqa: BLE001 — no ops read, no demotion
            health = {}
        return recipe_engine.recipes_for_play(
            candidates, band, health=health)
    except Exception:  # noqa: BLE001 — recipes are additive, never fatal
        return []


def route_recipe_report(handler, conn, body: dict, *, rid: str, path: str,
                        operator: bool) -> None:
    """POST /api/v2/recipe/report — one hybrid-recipe report (wire spec §3).

    One report per recipe attempt that fails, and one per play that
    starts. Fire-and-forget from the app's side: the answer is always
    ``{"ok": true}`` (HTTP 200) and nothing else. The body carries ids
    and error classes only — never raw URLs, headers or token values —
    and the validation enforces that shape before anything is stored.

    The report lands in the OPS file (``client_recipe_reports``), never
    the ledger — the same rule as ``record_link_report`` — and the
    demotion it feeds is a score change from distinct devices
    (``recipe_engine.demotion_for``), never one report alone. A report
    is telemetry: an ops lock that does not free inside the tap-time
    budget answers 503 with Retry-After so the client retries, exactly
    as the link-report route degrades.
    """
    errors = recipe_engine.validate_report(body)
    if errors:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="The recipe report failed validation.",
                extra={"errors": errors})
        return
    try:
        import ops_db
        with ops_db.ops_write(
                ledger_conn=conn,
                timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops_conn:
            recipe_engine.record_recipe_report(ops_conn, body)
    except ops_db.OpsLockBusy:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    except sqlite3.OperationalError as error:
        if "locked" not in str(error).lower():
            raise
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The report could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    json_response(handler, {"ok": True}, rid=rid, cache=CACHE_NO_STORE,
                  operator=operator)


def route_play(handler, conn, body: dict, *, rid: str, path: str, operator: bool,
               query=None, secret: str = "") -> None:
    """POST /play — one PlayBundle for a work, a print or an episode (§8.1, §9, S11).

    `prefer` orders the ladder on either axis; a print whose only copies are
    downloads answers 200 with an empty play ladder and the download options
    present (S11), because "you may save this" is a real answer, not a conflict.

    Session 109: a `work_id`/`episode_id` caller asked for the WORK, not one
    print, so the route walks the target's prints best-first and returns the
    first bundle with a playable candidate — a dead best print must not hide
    a playable sibling (live 2026-11-08: work 54221's best print 624765 is
    dead while sibling 624764 plays).

    Session 110: a bare `release_id` names one print, so its bundle is
    built first and returned unchanged when it plays; only when it has no
    playable candidate does the route walk same-coverage siblings of the
    same work (the coverage rule in `_same_coverage_sibling_prints`) — the
    live case is the app's release_id play of Ali Baba aur 40 Bhoot 720p,
    whose three copies are all dead while a sibling print of the same work
    may play. When nothing plays, the NAMED print's bundle is returned, so
    the 409 / download-only answer is exactly today's.

    Session 113: the Session 110 trigger read the bundle's STATIC
    `playable` flag, which is classification, not a press — Ali Baba's
    named print claims playable while every copy presses 404, so the
    walk never ran. The walk now also runs when the named print claims
    playable but every playable copy carries a fresh negative-cache
    failure (`_release_has_unfailed_candidate`), and a sibling is
    accepted only when it too holds an unfailed playable copy.

    Session 123: the mint refuses what the press would refuse. A gated
    print (1080p/2160p, gate on) for a caller with no VIP capability mints
    no stream handles: the walk skips it for a free sibling, a named gated
    print answers 200 with `playable: false` and
    `reason: "premium_quality_requires_vip"` (the S11 shape — the app shows
    the VIP upsell for that print instead of a play that would 402 on
    press), and the same rule exempts the operator and a VIP caller
    (`Authorization: Bearer <sync key>` or a signed `?vip=` pass).
    """
    release_id = _int_or_none(body.get("release_id"))
    episode_id = _int_or_none(body.get("episode_id"))
    work_id = _int_or_none(body.get("work_id"))
    # The caller's VIP capability, read once: the gate below is the same
    # question at three points, and it must not change mid-route.
    is_vip = _request_is_vip(handler.headers, query or {}, secret=secret)
    # Reverse reuse (2026-12-08): the pressing client's address, read
    # once like the VIP flag. The walk's banked preference can only see
    # an IP-bound row for the IP it was minted for, so the address rides
    # into the walk — a caller with no provable address reads bound rows
    # as no row, exactly as the stream route sees them.
    client_ip = redact.client_ip(handler)
    # The caller's MEGA capability, read once like the VIP flag: only an
    # explicit JSON `true` counts — a client that cannot decrypt on-device
    # must never be served a mega winner, whatever it sends.
    mega_decrypt = body.get("mega_decrypt") is True
    # Salaar (2026-11-12): a release_id in the body is a legacy id ONLY when
    # the caller says so. A v2 detail hands the app cat ids (its prints carry
    # `release_id` from `cat_releases`), and translating one as legacy
    # presses whatever other title the map points at — live: cat 1318138
    # (Salaar 4K) mapped to 1353016 (The Strangers Chapter 2), whose winner
    # then 404s, and cat 1318132 (Salaar 720p) to 1406771 (download_only).
    # A v1 detail still sends legacy ids, so the default stays True.
    legacy_release_id = release_id is not None and \
        body.get("legacy_release_id", True) is not False
    named = release_id is not None or episode_id is not None or work_id is not None
    # Session 109: the candidate prints for a derived target, best first.
    # The first entry is exactly the print the old code picked alone, so
    # the walk only ADDS tries — it never changes the first choice.
    candidate_ids: list[int] = []
    if release_id is None and episode_id is not None:
        # Read inside the adult scope like every other query here. Unscoped, this
        # one lookup still ended up answering `not_found` (the print it points at is
        # filtered by `play_bundle`), but a hidden row reaching *any* branch of a
        # route is the shape that turns into a leak the next time somebody edits the
        # branch — §13 puts the scope on the read, not on the reply.
        where = "" if operator else f" AND {adult_scope('w', conn)}"
        row = conn.execute(
            f"""
            SELECT e.best_release_id FROM cat_episodes e
            JOIN cat_works w ON w.id = e.work_id WHERE e.id = ?{where}
            """, (episode_id,)).fetchone()
        best = _int_or_none(row["best_release_id"]) if row else None
        if best is not None:
            candidate_ids = [best] + _episode_sibling_prints(
                conn, episode_id, best, operator=operator)
    if not candidate_ids and release_id is None and work_id is not None:
        where = "" if operator else f" AND {adult_scope('w', conn)}"
        rows = conn.execute(
            f"""
            SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id
            WHERE r.work_id = :wid{where}
            ORDER BY r.quality_score DESC, r.id ASC LIMIT :lim
            """, {"wid": work_id, "lim": _candidate_cap()}).fetchall()
        candidate_ids = [int(row["id"]) for row in rows]
    if release_id is None and not candidate_ids:
        # Two different questions, and §13 decides which answer is legal. A caller
        # that named no target at all has made a malformed request: 400. A caller
        # that *did* name one we cannot see has asked for a row that is either
        # absent or unlisted, and those are the same sentence to the public: the
        # same 404 an unknown `release_id` gets from `play_bundle` below, with the
        # same wording. Answering 400 here instead made /play an oracle for the
        # hidden titles — a 400 meant "that work exists and is 18+".
        if named:
            problem(handler, code="not_found", rid=rid, instance=path,
                    detail="No playable print exists for that target.")
        else:
            problem(handler, code="invalid_params", rid=rid, instance=path,
                    detail="One of `release_id`, `episode_id` or `work_id` is required.")
        return

    # 2-button Phase 2: the merge candidates, whichever path chose the
    # bundle — the derived walk's ids, or the named print plus its
    # same-coverage siblings. Initialised here so the merge below never
    # reads an unbound name on the path that did not set them.
    named_cat_id = None
    sibling_ids: list[int] = []
    if candidate_ids:
        # A derived target: walk its prints, best first (Session 109).
        bundle = _play_first_playable(conn, candidate_ids,
                                      episode_id=episode_id,
                                      include_adult=bool(operator),
                                      is_vip=is_vip, operator=operator,
                                      mega_decrypt=mega_decrypt,
                                      client_ip=client_ip)
    else:
        # Session 110: a bare release_id names one print — build its bundle
        # first (legacy translation applies to the NAMED print only) and
        # return it unchanged when it plays. Only when it has no playable
        # candidate, walk same-coverage siblings of the same work, best
        # first; every sibling id is a cat id resolved by the route itself,
        # so `legacy_release_id=False` (Session 108 lesson). When nothing
        # plays the named print's bundle stands, so the 409 / download-only
        # answer is exactly today's, on the print the caller asked for. A
        # bundle that is not ok (unknown or hidden target) never walks: the
        # walk cannot run without the named print's coverage, and a 404
        # must not become an oracle for hidden rows.
        bundle = catalog_api.play_bundle(conn, release_id=int(release_id),
                                         episode_id=episode_id,
                                         include_adult=bool(operator),
                                         legacy_release_id=legacy_release_id,
                                         mega_decrypt=mega_decrypt)
        named_cat_id = bundle.get("release_id") if bundle.get("ok") else None
        if named_cat_id is not None:
            # 2-button Phase 2: the same-coverage siblings are the merge
            # candidates too — computed once, used by the walk below and
            # by the merged tiers after the gate refusal.
            sibling_ids = _same_coverage_sibling_prints(
                conn, int(named_cat_id), operator=operator)
            # Session 110: walk when the named print has no playable
            # candidate. Session 113: ALSO walk when it claims playable
            # but every playable copy carries a fresh negative-cache
            # failure — the static flag is classification, not a press,
            # and a known-dead named print must not hide a playing
            # sibling. A sibling is accepted only when it too holds an
            # unfailed playable copy; when nothing verifies, the named
            # print's bundle stands, so the 409 / download-only answer
            # is exactly today's, on the print the caller asked for.
            needs_walk = (not bundle.get("playable")
                          or not _release_has_unfailed_candidate(
                              conn, int(named_cat_id),
                              mega_decrypt=mega_decrypt))
            if needs_walk:
                # Player Fix v2: prefer a VERIFIED sibling when one exists
                # (a copy with a fresh banked resolution); otherwise the
                # first acceptable sibling — best band first (B1), not
                # highest projection score — exactly as the derived-target
                # walk orders them. A cold title never loses its named
                # print for want of a warm-up.
                # Follow-up (2026-11-23): a sibling with a SERVABLE banked
                # row — older than the 600 s fresh window but inside
                # `reverify_after` — ranks between verified and
                # merely-acceptable, for the same reason as the
                # derived-target walk: the stream route serves it after one
                # capped re-probe, while a cold sibling must live-resolve.
                acceptable = None
                banked = None
                verified = None
                for sibling_id in _band_order(conn, sibling_ids):
                    sibling_bundle = catalog_api.play_bundle(
                        conn, release_id=sibling_id, episode_id=episode_id,
                        include_adult=bool(operator), legacy_release_id=False,
                        mega_decrypt=mega_decrypt)
                    if (sibling_bundle.get("ok")
                            and sibling_bundle.get("playable")
                            and _release_has_unfailed_candidate(
                                conn, sibling_id, mega_decrypt=mega_decrypt)
                            and not _bundle_is_gated(
                                conn, sibling_bundle, is_vip=is_vip,
                                operator=operator)):
                        if acceptable is None:
                            acceptable = sibling_bundle
                        if _release_has_verified_candidate(conn, sibling_id,
                                                          client_ip=client_ip):
                            verified = sibling_bundle
                            break
                        if (banked is None
                                and _release_has_servable_banked_candidate(
                                    conn, sibling_id, client_ip=client_ip)):
                            banked = sibling_bundle
                if verified is not None:
                    bundle = verified
                elif banked is not None:
                    bundle = banked
                elif acceptable is not None:
                    bundle = acceptable
    ok, code, _message = _from_layer2(bundle)
    if not ok:
        problem(handler, code=code or "not_found", rid=rid, instance=path,
                detail="No playable print exists for that target.")
        return
    # G3 safety recheck, immediately before any playable/downloadable
    # link leaves: a flagged work never returns one. The public scope
    # already excluded it at every read above, so this fires only on a
    # scope miss — and then the answer is the same `not_found` an
    # unknown target gets, never a reason that names the flag. Placed
    # here, before the gated / download-only / playable returns below,
    # so all three are covered by the one check. The operator port is
    # exempt: the panel may see a flagged work, and operator play of
    # one is the tested bypass (`test_release_id_never_returns_an_
    # adult_flagged_sibling`); the refusal here is public-only.
    if not operator and _work_is_safety_flagged(conn, bundle.get("work_id")):
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No playable print exists for that target.")
        return
    if bundle.get("playable") and _bundle_is_gated(
            conn, bundle, is_vip=is_vip, operator=operator):
        # Session 123: the mint refuses what the press would refuse. The
        # bundle reached here as the best (or only) print and it is gated
        # for this caller, so no handle may leave in it — not in the
        # candidates, not in the tiers' winner link, not in the print
        # descriptor's embedded link list, and not as a recommended link id
        # either (the test caught all three). The print's metadata stays
        # (the caller already named it), the download options stay (the
        # download route gates them the same way), and the reason names the
        # refusal so the app shows the VIP upsell instead of a play that
        # would 402 on press.
        bundle["playable"] = False
        bundle["stream_candidates"] = []
        bundle["candidates"] = []
        bundle["tiers"] = []
        bundle["reason"] = "premium_quality_requires_vip"
        if isinstance(bundle.get("print"), dict):
            bundle["print"]["links"] = []
        bundle.pop("recommended_link_id", None)
        if isinstance(bundle.get("auto"), dict):
            bundle["auto"]["playable"] = False
    # 2-button Phase 2: the bundle's tiers cover the whole target, not just
    # the chosen print — merge the candidate prints' ladders (cap 5) so the
    # Quality Sheet sees every band. This runs AFTER the mint refusal
    # above, and NEVER on a refused mint: a gated chosen print answers
    # with emptied tiers and no handle anywhere
    # (test_bare_gated_release_id_mints_no_handles), so the merge is
    # skipped outright when the reason is premium_quality_requires_vip.
    # A derived target merges its walk candidates; a named print merges
    # itself with its same-coverage siblings. When the merge builds
    # nothing (no candidate print yields a ladder) the bundle keeps its
    # own tiers, exactly as before.
    if bundle.get("reason") == "premium_quality_requires_vip":
        merged = None
    else:
        if candidate_ids:
            merge_ids = candidate_ids
        elif named_cat_id is not None:
            merge_ids = [int(named_cat_id)] + sibling_ids
        else:
            merge_ids = []
        merged = _merged_play_ladder(
            conn, merge_ids, episode_id=episode_id,
            include_adult=bool(operator), is_vip=is_vip, operator=operator,
            mega_decrypt=mega_decrypt)
    if merged is not None:
        bundle["tiers"] = merged["tiers"]
        bundle["auto"] = merged["auto"]
    prefer = str(body.get("prefer") or "quality").strip().lower()
    if prefer not in PREFER_VALUES:
        prefer = "quality"
    apply_prefer(bundle, prefer)
    bundle["prefer"] = prefer
    bundle["device"] = str(body.get("device") or "")[:64] or None
    if merged is not None:
        # Merge-fix (Doraemon 2026, 2026-12-01): the merge replaced the
        # bundle's tiers with the whole target's ladder, but `playable`,
        # `recommended_link_id` and `ladder_exhausted` still describe the
        # NAMED print's own ladder — a print whose only playable copy was
        # displaced by a download_only sibling tier answered top-level
        # playable True with no tier that plays (live release 3604499).
        # The top-level verdict is the FINAL tiers' verdict, never the
        # named print's. When nothing plays, the recommended link and the
        # exhaustion flag go with it; the check below then sets reason
        # download_only (download options present) or 409s, exactly as
        # before. This never runs on a refused mint: the premium path
        # skips the merge (merged is None), so a gated mint stays gated.
        final_playable = any(
            tier.get("playable") and tier.get("link")
            for tier in (bundle.get("tiers") or []))
        bundle["playable"] = final_playable
        if not final_playable:
            bundle.pop("recommended_link_id", None)
            bundle["ladder_exhausted"] = True
    if not bundle.get("playable"):
        if bundle.get("reason") == "premium_quality_requires_vip":
            # Session 123: the mint refused this print for a free caller —
            # a 200 with the reason, not a 409: the source CAN play, the
            # caller just cannot have it free. The app shows the VIP upsell
            # for the named print instead of a dead-end error.
            json_response(handler, bundle, rid=rid, cache=CACHE_NO_STORE,
                          operator=operator)
            return
        if bundle.get("download_options"):
            # A gated print keeps its premium reason (set by the refusal
            # above): "download only" would hide the VIP upsell behind a
            # download the gate would refuse the same way.
            if bundle.get("reason") != "premium_quality_requires_vip":
                bundle["reason"] = "download_only"
            json_response(handler, bundle, rid=rid, cache=CACHE_NO_STORE,
                          operator=operator)
            return
        problem(handler, code="no_playable_source", rid=rid, instance=path,
                detail=(f"{len(bundle.get('tried') or [])} ranks tried; every candidate"
                        " returned a transport or HTTP failure."),
                extra={"tried": bundle.get("tried") or [],
                       "candidate_count": bundle.get("candidate_count")})
        return
    if not _press_has_live_tier(conn, bundle, mega_decrypt=mega_decrypt,
                                client_ip=client_ip):
        # Press-honest-409 (2026-12-03): the bundle is `playable` by
        # static classification, but every playable tier's copies carry
        # a fresh negative-cache failure and no banked row exists to
        # fail open to — the stream route would 404
        # `all_siblings_negative_cached` on the first press. Answer
        # 409 here, with the tried links named, so the player shows the
        # honest "nothing playable" message instead of a 50 s timeout.
        # Download-only and gated answers above are untouched: this
        # fires only on a 200 that would have carried playable tiers.
        tried = _negative_cached_tried(bundle)
        problem(handler, code="no_playable_source", rid=rid, instance=path,
                detail=(f"{len(tried)} playable ranks known-dead; every candidate"
                        " carries a fresh negative-cache failure and no banked"
                        " resolution exists to serve."),
                extra={"tried": tried,
                       "candidate_count": bundle.get("candidate_count"),
                       "reason": "all_siblings_negative_cached"})
        return
    # Hybrid recipes (wire spec §2): the ranked proven recipes for this
    # bundle's band, plus the server time the app judges staleness
    # against and the report endpoint. Present only on a playable
    # answer — gated, download-only and 409 paths returned above, and
    # a bundle with no transcribable proven candidate answers
    # ``recipes: []``. No file URLs anywhere in the response: a recipe
    # carries entry URLs and mint steps; the file URL is minted at play
    # time and never stored. Privacy note (see recipe_engine module
    # docstring): the entry URLs intentionally name their host — the
    # app must fetch them — which is a deliberate, spec-mandated
    # exception to the no-upstream-host public-edge rule, recorded at
    # the sweep (sweep_public_edge._without_recipe_entries).
    bundle["recipes"] = _recipes_for_bundle(conn, bundle)
    bundle["server_time"] = int(time.time())
    bundle["recommended_recipe_id"] = (
        bundle["recipes"][0]["recipe_id"] if bundle["recipes"] else None)
    bundle["report_endpoint"] = recipe_engine.REPORT_ENDPOINT
    json_response(handler, bundle, rid=rid, cache=CACHE_NO_STORE, operator=operator)


def apply_prefer(bundle: dict, prefer: str) -> None:
    """§9 — the two axes, chosen by the caller instead of assumed by us."""
    def sort_key(link: dict):
        size = int(link.get("size_bytes") or link.get("file_size_bytes") or 0)
        speed = float(link.get("speed_mbps") or 0)
        rank = int(link.get("rank_score") or 0)
        if prefer == "speed":
            return (0 if link.get("measured") else 1, -speed, -rank,
                    int(link.get("link_id") or 0))
        if prefer == "data_saver":
            return (0 if size else 1, size, -rank, int(link.get("link_id") or 0))
        return (1 if link.get("dead") else 0, -rank, -speed,
                int(link.get("link_id") or 0))

    for field in ("candidates", "stream_candidates", "alternates", "download_options"):
        items = bundle.get(field)
        if isinstance(items, list):
            bundle[field] = sorted(items, key=sort_key)
    ladder = bundle.get("tiers") or []
    if prefer == "speed":
        ladder = sorted(ladder, key=lambda tier: -float((tier.get("link") or {})
                                                        .get("speed_mbps") or 0))
    elif prefer == "data_saver":
        ladder = sorted(ladder, key=lambda tier: int((tier.get("link") or {})
                                                     .get("size_bytes") or 0))
    bundle["tiers"] = ladder
    playable = [link for link in (bundle.get("candidates") or []) if link.get("playable")]
    if playable:
        bundle["recommended_link_id"] = playable[0]["link_id"]
    bundle["ladder_exhausted"] = not playable


def _spool_dir_for_conn(conn):
    """The daemon spool directory beside this request's ledger.

    The ledger path comes from the connection itself (`PRAGMA
    database_list`), so a route that only holds `conn` still finds
    the right spool; `RADD_SPOOL_DIR` wins when set, exactly as in
    `ops_db.default_spool_dir`."""
    import ops_db
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == "main" and row[2]:
                return ops_db.default_spool_dir(row[2])
    except sqlite3.Error:
        pass
    return ops_db.default_spool_dir()


def route_offset(handler, conn, body: dict, raw_episode_id: str, *, rid: str,
                 path: str, operator: bool) -> None:
    """POST /episodes/{id}/offset — a learned pack offset into `cat_offsets`.

    The row is addressed by our own episode id and stored against the work's
    identity; the identity string itself is never echoed back.

    G3 (§3.1): the API never writes the ledger — the offset is a spool
    `record_offset` job (P1) for the daemon, which applies it through
    `catalog_v2.record_offset`. The answer is still 200 once the job is
    queued: the client learns the offset was accepted, not the daemon's
    apply time. A full spool degrades to 503 with Retry-After so the
    client retries instead of losing the report. Dedupe key is
    work:season:episode — an identical pending re-report coalesces,
    a different episode of the same work does not, and a newer value
    for the same episode while one is pending is dropped in favour of
    the queued one (spool has no replace; the next report re-learns
    it).
    """
    episode_id = _int_or_none(raw_episode_id)
    offset = _int_or_none(body.get("offset_seconds"))
    if episode_id is None:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail="Episode id must be an integer.")
        return
    if offset is None or offset < 0 or offset > MAX_OFFSET_SECONDS:
        problem(handler, code="invalid_params", rid=rid, instance=path,
                detail=f"`offset_seconds` must be an integer between 0 and {MAX_OFFSET_SECONDS}.")
        return
    where = "" if operator else f" AND {adult_scope('w', conn)}"
    row = conn.execute(
        f"""
        SELECT e.id, e.number, e.work_id, s.number AS season_number, w.work_key
        FROM cat_episodes e
        JOIN cat_seasons s ON s.id = e.season_id
        JOIN cat_works w ON w.id = e.work_id
        WHERE e.id = :id{where}
        """, {"id": episode_id}).fetchone()
    if row is None:
        problem(handler, code="not_found", rid=rid, instance=path,
                detail="No such episode in the catalog.")
        return
    chapter = body.get("chapter_title")
    # `chapter_title` is echoed back to every public client by the next `/play` and
    # episode read, so a client that posts "hdhub4u S01E01" would publish a source
    # site through our own catalog. Scrub it at ingest, the same rule
    # `record_link_report` applies to a reported error string.
    chapter_text = redact.scrub_text(str(chapter))[:200].strip() if chapter else ""
    import radd_scheduler
    season_number = int(row["season_number"] or 0)
    episode_number = int(row["number"])
    try:
        radd_scheduler.submit_job(
            _spool_dir_for_conn(conn), "record_offset",
            f"{row['work_key']}:s{season_number}e{episode_number}",
            payload={"work_key": str(row["work_key"]),
                     "episode_number": episode_number,
                     "offset_seconds": int(offset),
                     "season_number": season_number,
                     "release_label": str(body.get("release_label") or ""),
                     "chapter_title": chapter_text or None})
    except radd_scheduler.SpoolFull:
        problem(handler, code="unavailable", rid=rid, instance=path,
                detail="The offset could not be recorded right now.",
                headers=[("Retry-After", "60")])
        return
    json_response(handler, {"ok": True, "recorded": True,
                            "episode_id": int(row["id"]),
                            "season": int(row["season_number"] or 0),
                            "episode": int(row["number"]),
                            "offset_seconds": int(offset)},
                  rid=rid, cache=CACHE_NO_STORE, operator=operator)
