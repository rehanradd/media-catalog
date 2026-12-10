"""Hybrid recipe engine — server half (wire spec v1, 2026-12-10).

The app carries a generic engine only; the server sends ranked proven
recipes as data. This module is the server half, pure stdlib, no imports
from ``fast_fetch`` / ``api_v2`` / ``catalog_api`` so it is unit-testable
standalone:

* :func:`validate_recipe` — the §1 schema, limits and safety rules.
* :func:`transcribe` — turn one internal candidate link (service + raw
  URL) into a recipe, for the hosts whose mint is proven in the repo and
  expressible in v1 steps (pixeldrain, vidmoly, hubcloud-drive,
  animetoonhindi).
* :func:`verify_recipe` — execute a recipe's steps server-side (fake
  opener injectable) and prove it mints a working file. CI's prover for
  transcriber output; the live /play path does NOT call it per press
  (latency) — see :func:`recipes_for_play`.
* :func:`recipes_for_play` — build the ≤3 ranked recipes for one /play
  bundle from the candidate links' existing probe evidence.
* :func:`validate_report`, :func:`record_recipe_report`,
  :func:`recipe_health` — the §3 failure report and the demotion
  contract (score change from distinct devices, never one report alone).

Two v1 clarifications of the spec (recorded here so the app-side lane
builds against the same reading):

1. A ``get`` step whose ``out`` is ``file_url`` binds the step's own
   (substituted) URL as the minted file URL. It is only valid with
   ``expect_status`` present: the step must prove the URL live (HEAD
   200/206) before the URL counts as minted. This is the only way the
   never-expires direct-file hosts (pixeldrain ``/api/file/``,
   archive.org ``/download/``) can be expressed — there is no bridge
   page or header to extract from, and the URL is a stable public
   endpoint, not a pre-minted (expiring, signed) file URL. A literal
   step URL ending in a media suffix (``.mp4``, ``.mkv``, ``.m3u8`` …)
   is still rejected as an embedded file URL.
2. The ``post`` step is form-encoded only (spec §1). Hosts whose mint
   needs a JSON body (xCloud ``/api/encode``) or a JS evaluation
   (streamtape's signed ``get_video`` rebuild, the vCloud HubCloud
   flow whose file URL lives in the final URL's ``link=`` param) are
   NOT transcribable in v1. They are skipped, not faked — see
   :func:`transcribe`. The HubCloud *Drive* flow IS transcribable
   (the gamerxyt page's R2 button href is a body extract); the
   moviesdrive post → archive → drive chain is NOT — 9 steps against
   the v1 limit of 6. The importer already resolves that chain at
   ingest (it banks the drive anchor as the source, service
   ``hubcloud``), so the recipe starts at the banked drive URL, which
   is what :func:`recipes_for_play` actually sees.
3. A ``get`` step that probes a minted URL (``out == "file_url"`` with
   ``expect_status``) is executed as a capped short read — at most
   64 KiB, then the connection is aborted, never a full download.
   :func:`verify_recipe` already caps this way. It matters because
   the two hosts added 2026-12-10 cannot be HEAD-probed: the R2 edge
   answers HEAD with 403 while a Range GET returns 206 (verified
   live), and googleusercontent ignores Range and answers HEAD with
   400 — so both recipes probe with a GET, and the app engine MUST
   cap that read the same way. A GET probe that downloads the whole
   file is a recipe-execution bug, not a recipe bug.

Privacy boundary, stated plainly: a recipe intentionally names its
host (the ``host`` label and the entry URLs in its steps) — the app
must fetch those hosts from the user's IP, which is the whole point of
the hybrid design. That is functional mint data, not provenance
leakage, but it IS an exception to the no-upstream-host public-edge
rule: ``redact.PROVENANCE`` forbids a ``url`` key and the needle
vocabulary contains ``pixeldrain``/``vidmoly``, so the public-edge
sweep records the exception in ``_without_recipe_entries``
(sweep_public_edge.py): inside a ``recipes`` list only, the ``host``
label, step ``url``/``pattern`` values and http(s) header values are
removed before the scan, and anything else naming an upstream host
still flags. The report endpoint carries ids and error classes
only — no URLs, headers or tokens ever leave the device in a report.
"""

import hashlib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

# ── wire constants (spec §1–§3) ─────────────────────────────────────────────

RECIPE_VERSION = 1
MAX_RECIPES_PER_RESPONSE = 3
MAX_STEPS = 6
MAX_DELAYS_PER_RECIPE = 1
MAX_TOTAL_DELAY_MS = 10000
MAX_ATTEMPTS = 2
BANDS = ("480p", "720p", "1080p", "2160p")
STEP_TYPES = ("get", "post", "extract", "delay")
ERROR_CLASSES = (
    "network", "timeout", "http_status", "extract_failed",
    "invalid_recipe", "expired", "playback_error",
)
OUTCOMES = ("failed", "played", "stale")
REPORT_ENDPOINT = "/api/v2/recipe/report"

#: Header names a recipe may never carry — a recipe carries no secrets.
FORBIDDEN_HEADER_NAMES = frozenset({"cookie", "authorization", "x-api-key"})

#: A literal step URL ending in one of these is a pre-minted file URL,
#: not an entry point — rejected as ``invalid_recipe``.
MEDIA_SUFFIXES = (
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".flv",
    ".ts", ".m3u8",
)

#: Demotion thresholds (v1 tuning knobs, spec §3 contract): distinct
#: devices in the health window, never one device's reports alone.
DEMOTE_DISTINCT_DEVICES = 3
RETIRE_DISTINCT_DEVICES = 5
HEALTH_WINDOW_SECONDS = 86400

#: Default recipe TTL when the transcriber does not know better (24 h).
DEFAULT_RECIPE_TTL_SECONDS = 86400

RECIPE_ID_RE = re.compile(r"^r_[0-9a-f]{6}$")
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_EXTRACT_FROM_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)\.(body|headers\.([A-Za-z][A-Za-z0-9-]*))$")
_PIXELDRAIN_ID_RE = re.compile(r"/(?:u|d|api/file)/([A-Za-z0-9_-]+)")
_VIDMOLY_FILE_RE = (
    r"""sources\s*:\s*\[\s*\{\s*file\s*:\s*['"]([^'"]+\.m3u8[^'"]*)['"]"""
)
#: A HubCloud drive URL as the ledger banks it (service ``hubcloud``):
#: ``hubcloud.<tld>/drive/<id>`` or the ``search-recover.php`` variant
#: newer moviesdrive posts bank. The vCloud ``/d/<id>`` landing and the
#: pixel ``10Gbps`` landing are NOT drive URLs and never match.
_HUBCLOUD_DRIVE_RE = re.compile(
    r"https?://hubcloud\.[a-z0-9.-]+/drive/"
    r"(?:search-recover\.php\?[^\"'\s]+|[A-Za-z0-9_\-]+/?)")
#: The gamerxyt mint link on a drive page — the exact regex the
#: resolver uses (``fast_fetch.unwrap_hubcloud_drive``). Live pages
#: use raw ``&`` separators (verified 2026-12-10); an ``&amp;``-encoded
#: href would bind verbatim and fail honestly at the next GET.
_GAMERXYT_HREF_RE = (
    r"""href=["'](https?://gamerxyt\.com/hubcloud\.php\?[^"']+)["']""")
#: The first FSL R2 button href on a gamerxyt page — the presigned
#: file URL itself. (The page may carry a second R2 button; the first
#: is the top [FSLv2 Server] button.)
_R2_HREF_RE = (
    r"""href=["'](https://[a-z0-9]+\.r2\.cloudflarestorage\.com/[^"']+)["']""")
#: The CSRF token on an animetoonhindi episode page — the ``<meta>``
#: value is identical to the page JSON's ``csrfToken`` (verified live
#: 2026-12-10); the meta tag is the stabler anchor.
_ATH_CSRF_RE = r"""name="csrf-token" content="([^"]+)"""
#: The Google Drive direct file inside ``player_sources`` — anchored
#: on the key so a ``download_sources`` URL can never win the match.
_ATH_FILE_RE = (
    r"""player_sources[^]]*"url"\s*:\s*"""
    r"""\"(https://video-downloads\.googleusercontent\.com/[^"]+)\"""")


def recipe_id_for(steps) -> str:
    """Stable id for a recipe: ``r_`` + 6 hex of the canonical steps.

    Stable across re-ranks; changes exactly when the steps change, so a
    report about ``r_xxxxxx`` always names the same mint.
    """
    canonical = json.dumps(steps, sort_keys=True, separators=(",", ":"))
    return "r_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:6]


def _is_var_ref(value) -> bool:
    return isinstance(value, str) and value.strip().startswith("${")


def _literal_media_url(url) -> bool:
    """True when a literal (non-variable) URL points at a media file."""
    if not isinstance(url, str) or _is_var_ref(url):
        return False
    path = urllib.parse.urlparse(url).path.lower()
    return path.endswith(MEDIA_SUFFIXES)


def validate_recipe(recipe) -> list:
    """Validate one recipe against spec §1. Returns error strings ([] = valid)."""
    errors = []
    if not isinstance(recipe, dict):
        return ["recipe must be an object"]
    rid = recipe.get("recipe_id")
    if not isinstance(rid, str) or not RECIPE_ID_RE.match(rid):
        errors.append("recipe_id must match r_<6 hex>")
    if recipe.get("recipe_version") != RECIPE_VERSION:
        errors.append("recipe_version must be 1")
    if not isinstance(recipe.get("rank"), int) or recipe.get("rank", 0) < 1:
        errors.append("rank must be an int >= 1")
    if not isinstance(recipe.get("host"), str) or not recipe["host"]:
        errors.append("host must be a non-empty string")
    if recipe.get("band") not in BANDS:
        errors.append("band must be one of " + ", ".join(BANDS))
    for field in ("proven_at", "recipe_ttl_seconds", "mint_ttl_seconds"):
        value = recipe.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            errors.append(f"{field} must be a positive int")
    attempts = recipe.get("max_attempts")
    if not isinstance(attempts, int) or isinstance(attempts, bool) \
            or not 1 <= attempts <= MAX_ATTEMPTS:
        errors.append("max_attempts must be an int in 1..2")
    if not isinstance(recipe.get("resume_supported"), bool):
        errors.append("resume_supported must be a bool")
    headers = recipe.get("headers")
    if not isinstance(headers, dict):
        errors.append("headers must be an object")
    else:
        for name, value in headers.items():
            if not isinstance(name, str) or not isinstance(value, str):
                errors.append("headers must map strings to strings")
                break
            if name.lower() in FORBIDDEN_HEADER_NAMES:
                errors.append(f"header {name!r} is forbidden in a recipe")
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        errors.append(f"steps must be a list of 1..{MAX_STEPS}")
        return errors
    bound = set()
    delays = 0
    total_delay_ms = 0
    for position, step in enumerate(steps):
        where = f"step {position + 1}"
        if not isinstance(step, dict):
            errors.append(f"{where}: must be an object")
            continue
        if step.get("step") != position + 1:
            errors.append(f"{where}: step number must be {position + 1}")
        kind = step.get("type")
        if kind not in STEP_TYPES:
            errors.append(f"{where}: unknown type {kind!r}")
            continue
        out = step.get("out")
        if not isinstance(out, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", out or ""):
            errors.append(f"{where}: out must be a variable name")
            out = None
        if kind == "get":
            url = step.get("url")
            if not isinstance(url, str) or not url:
                errors.append(f"{where}: url must be a non-empty string")
            elif _literal_media_url(url):
                errors.append(f"{where}: url embeds a file URL")
            else:
                for var in _VAR_RE.findall(url):
                    if var not in bound:
                        errors.append(f"{where}: unbound variable ${{{var}}}")
            method = step.get("method", "GET")
            if method not in ("GET", "HEAD"):
                errors.append(f"{where}: method must be GET or HEAD")
            if "follow_redirects" in step \
                    and not isinstance(step["follow_redirects"], bool):
                errors.append(f"{where}: follow_redirects must be a bool")
            expect = step.get("expect_status")
            if expect is not None and (
                    not isinstance(expect, list)
                    or not expect
                    or any(not isinstance(s, int) for s in expect)):
                errors.append(f"{where}: expect_status must be a list of ints")
            if out == "file_url" and expect is None:
                errors.append(
                    f"{where}: a get step binding file_url must carry "
                    "expect_status (the probe is what proves the mint)")
        elif kind == "post":
            url = step.get("url")
            if not isinstance(url, str) or not url:
                errors.append(f"{where}: url must be a non-empty string")
            elif _literal_media_url(url):
                errors.append(f"{where}: url embeds a file URL")
            else:
                for var in _VAR_RE.findall(url):
                    if var not in bound:
                        errors.append(f"{where}: unbound variable ${{{var}}}")
            if out == "file_url":
                errors.append(f"{where}: a post step cannot bind file_url")
            fields = step.get("fields")
            if not isinstance(fields, dict):
                errors.append(f"{where}: fields must be an object")
            else:
                for value in fields.values():
                    if not isinstance(value, str):
                        errors.append(f"{where}: field values must be strings")
                        break
                    for var in _VAR_RE.findall(value):
                        if var not in bound:
                            errors.append(
                                f"{where}: unbound variable ${{{var}}}")
        elif kind == "extract":
            source = step.get("from")
            if not isinstance(source, str) \
                    or not _EXTRACT_FROM_RE.match(source):
                errors.append(
                    f"{where}: from must be <var>.body or "
                    "<var>.headers.<Name>")
            else:
                if _EXTRACT_FROM_RE.match(source).group(1) not in bound:
                    errors.append(
                        f"{where}: extract source "
                        f"{_EXTRACT_FROM_RE.match(source).group(1)!r} "
                        "is not bound by an earlier step")
            pattern = step.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                errors.append(f"{where}: pattern must be a non-empty string")
            else:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    errors.append(f"{where}: pattern does not compile: {exc}")
        elif kind == "delay":
            ms = step.get("ms")
            if not isinstance(ms, int) or isinstance(ms, bool) or ms <= 0:
                errors.append(f"{where}: ms must be a positive int")
            else:
                delays += 1
                total_delay_ms += ms
        if out:
            bound.add(out)
    if delays > MAX_DELAYS_PER_RECIPE:
        errors.append(f"at most {MAX_DELAYS_PER_RECIPE} delay step per recipe")
    if total_delay_ms > MAX_TOTAL_DELAY_MS:
        errors.append(
            f"total delay {total_delay_ms} ms exceeds "
            f"{MAX_TOTAL_DELAY_MS} ms")
    if "file_url" not in bound:
        errors.append("no step binds file_url")
    return errors


# ── transcription: candidate link → recipe ─────────────────────────────────

def transcribe_pixeldrain(url: str):
    """Pixeldrain (proven: ``fast_fetch.unwrap_pixeldrain``).

    ``/u/<id>`` unwraps to the permanent ``/api/file/<id>?download``
    endpoint; the recipe HEAD-probes it, which is the mint — the URL is
    a stable public endpoint, not a pre-minted file URL (see module
    docstring, clarification 1).
    """
    match = _PIXELDRAIN_ID_RE.search(url or "")
    if not match:
        return None
    direct = f"https://pixeldrain.com/api/file/{match.group(1)}?download"
    return {
        "host": "pixeldrain",
        "mint_ttl_seconds": 86400,
        "resume_supported": True,
        "headers": {},
        "steps": [
            {"step": 1, "type": "get", "url": direct, "method": "HEAD",
             "follow_redirects": True, "expect_status": [200, 206],
             "out": "file_url"},
        ],
    }


def transcribe_vidmoly(url: str):
    """Vidmoly (proven: ``fast_fetch.VIDMOLY_JWPLAYER_FILE_RE``).

    The embed page publishes its master in plain JWPlayer setup —
    ``sources: [{ file: 'https://…/master.m3u8?…' }]`` — so the recipe
    GETs the embed page, extracts the manifest, HEAD-probes it. The
    12 h mint TTL and ``resume_supported: false`` follow the spec's
    worked example.
    """
    if not url or "vidmoly" not in url.lower():
        return None
    return {
        "host": "vidmoly",
        "mint_ttl_seconds": 43200,
        "resume_supported": False,
        "headers": {"Referer": url},
        "steps": [
            {"step": 1, "type": "get", "url": url, "method": "GET",
             "follow_redirects": True, "out": "page"},
            {"step": 2, "type": "extract", "from": "page.body",
             "pattern": _VIDMOLY_FILE_RE, "out": "file_url"},
            {"step": 3, "type": "get", "url": "${file_url}", "method": "HEAD",
             "follow_redirects": True, "expect_status": [200, 206],
             "out": "probe"},
        ],
    }


def transcribe_hubcloud_drive(url: str):
    """HubCloud Drive (proven: ``fast_fetch.unwrap_hubcloud_drive``).

    The drive page links the gamerxyt mint page, whose first FSL R2
    button href IS the presigned file URL — so the recipe GETs the
    drive page, extracts the gamerxyt URL, GETs it, extracts the R2
    href, and probes it. The probe is a GET, not a HEAD: the R2 edge
    answers HEAD with 403 while a Range GET returns 206 (verified
    live 2026-12-10 on a moviesdrive archive chain) — the executor
    reads only a prefix and aborts (clarification 3). The R2 mint
    lives 5–8 h (``X-Amz-Expires`` 18000–28800 in the repo's
    fixtures); the 4 h TTL re-mints conservatively early. This is
    the recipe that serves moviesdrive titles: the importer banks
    the drive anchor as the source (service ``hubcloud``), so the
    post → archive → drive hops are ingest-time work, not recipe
    steps — a post URL needs 9 steps against the v1 limit of 6.
    """
    if not url:
        return None
    match = _HUBCLOUD_DRIVE_RE.search(url)
    if not match:
        return None
    drive = match.group(0)
    return {
        "host": "hubcloud",
        "mint_ttl_seconds": 14400,
        "resume_supported": True,
        "headers": {"Referer": drive},
        "steps": [
            {"step": 1, "type": "get", "url": drive, "method": "GET",
             "follow_redirects": True, "out": "drive_page"},
            {"step": 2, "type": "extract", "from": "drive_page.body",
             "pattern": _GAMERXYT_HREF_RE, "out": "gamerxyt"},
            {"step": 3, "type": "get", "url": "${gamerxyt}", "method": "GET",
             "follow_redirects": True, "out": "gamerxyt_page"},
            {"step": 4, "type": "extract", "from": "gamerxyt_page.body",
             "pattern": _R2_HREF_RE, "out": "file_url"},
            {"step": 5, "type": "get", "url": "${file_url}", "method": "GET",
             "follow_redirects": True, "expect_status": [200, 206],
             "out": "file_url"},
        ],
    }


def transcribe_animetoonhindi(url: str):
    """Animetoonhindi (proven: CF-crack Lane A, 2026-12-10, live
    re-verified for this transcriber the same day).

    The site rebuilt its player; the old argon/groovy route is DEAD
    and is never used here. The episode page carries a
    ``<meta name="csrf-token">`` (identical to the page JSON's
    ``csrfToken``); that token mints the file via same-origin
    ``switch_episode``. The recipe GETs the episode page, extracts
    the meta token, calls switch_episode with the episode id baked
    in at transcribe time, extracts the Google Drive direct URL
    from ``player_sources``, and probes it with a GET:
    googleusercontent ignores Range and answers HEAD with 400, so
    a capped GET-200 is the only probe (clarification 3).
    ``resume_supported`` is False — a Range request returns the
    whole file from 0, so the app must never resume this host from
    an offset. Mint fresh at Play; the googleusercontent URL is
    never stored — only these steps are.
    """
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if "animetoonhindi.com" not in parsed.netloc.lower():
        return None
    if "/streambeta/" not in parsed.path \
            and "/zipper/" not in parsed.path:
        return None
    fid = urllib.parse.parse_qs(parsed.query).get("url", [""])[0]
    if not fid:
        return None
    episode = f"https://animetoonhindi.com/streambeta/?url={fid}"
    switch = ("https://animetoonhindi.com/streambeta/"
              "?action=switch_episode&prefetch=1"
              f"&fid={fid}&token=${{csrf}}")
    return {
        "host": "animetoonhindi",
        "mint_ttl_seconds": 3600,
        "resume_supported": False,
        "headers": {"Referer": episode},
        "steps": [
            {"step": 1, "type": "get", "url": episode, "method": "GET",
             "follow_redirects": True, "out": "page"},
            {"step": 2, "type": "extract", "from": "page.body",
             "pattern": _ATH_CSRF_RE, "out": "csrf"},
            {"step": 3, "type": "get", "url": switch, "method": "GET",
             "follow_redirects": True, "out": "switch"},
            {"step": 4, "type": "extract", "from": "switch.body",
             "pattern": _ATH_FILE_RE, "out": "file_url"},
            {"step": 5, "type": "get", "url": "${file_url}", "method": "GET",
             "follow_redirects": True, "expect_status": [200, 206],
             "out": "file_url"},
        ],
    }


def transcribe(service: str, url: str):
    """One candidate link → a recipe body (no id/rank/proven_at yet).

    Returns None when the host's mint is not transcribable in v1 steps —
    streamtape (signed ``get_video`` needs JS evaluation), xCloud
    (``/api/encode`` needs a JSON post body), the vCloud HubCloud flow
    (file URL in the final URL's ``link=`` param), and a moviesdrive
    post/archive URL (the chain to the drive page needs 9/7 steps
    against the v1 limit of 6 — the importer banks the drive anchor,
    so pass the drive URL). Skipped, never faked.
    """
    service = (service or "").lower()
    if "pixeldrain" in service:
        return transcribe_pixeldrain(url)
    if "vidmoly" in service:
        return transcribe_vidmoly(url)
    if "hubcloud" in service:
        return transcribe_hubcloud_drive(url)
    if "moviesdrive" in service:
        return transcribe_hubcloud_drive(url)
    if "animetoonhindi" in service:
        return transcribe_animetoonhindi(url)
    # Fallback for banked rows whose importer stored a generic label
    # ("embed") instead of the host: the URL is the evidence, the label
    # is the fallback — the same host-first order host_classifier uses.
    # transcribe_vidmoly() still validates the URL, so a non-vidmoly
    # "embed" link returns None exactly as before.
    if "vidmoly" in (url or "").lower():
        return transcribe_vidmoly(url)
    return None


# ── server-side verification (the prover) ──────────────────────────────────

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _substitute(value: str, bound: dict) -> str:
    def replace(match):
        name = match.group(1)
        if name not in bound or not isinstance(bound[name], str):
            raise KeyError(name)
        return bound[name]
    return _VAR_RE.sub(replace, value)


def verify_recipe(recipe, *, opener=None, now=None, budget_s=5.0):
    """Execute a recipe's steps and prove it mints a working file.

    Returns ``(ok, file_url, error_class, failed_step)``. ``opener`` is
    a ``urllib`` opener (a fake one in tests — no socket is opened then);
    ``budget_s`` caps the whole run. A ``get`` step with
    ``out == "file_url"`` binds its own URL once the probe passes
    (clarification 1); an ``extract`` binds the regex hit. Bodies are
    capped at 64 KiB — a mint never needs a download.
    """
    started = time.monotonic()
    bound = {}
    headers = dict(recipe.get("headers") or {})
    if opener is None:
        opener = urllib.request.build_opener(_NoRedirect())
    for position, step in enumerate(recipe.get("steps") or []):
        index = position + 1
        if time.monotonic() - started > budget_s:
            return False, None, "timeout", index
        kind = step.get("type")
        try:
            if kind == "delay":
                time.sleep(min(step.get("ms", 0) / 1000.0,
                               max(0.0, budget_s - (time.monotonic() - started))))
                bound[step["out"]] = True
                continue
            if kind == "extract":
                source = step["from"]
                var, _, rest = source.partition(".")
                if var not in bound or not isinstance(bound[var], dict):
                    return False, None, "extract_failed", index
                if rest == "body":
                    text = bound[var].get("body", "")
                else:
                    name = rest.split(".", 1)[1].lower()
                    text = bound[var].get("headers", {}).get(name, "")
                match = re.search(step["pattern"], text or "")
                if not match:
                    return False, None, "extract_failed", index
                groups = match.groups()
                bound[step["out"]] = groups[0] if groups else match.group(0)
                continue
            # get / post
            url = _substitute(step["url"], bound)
            request_headers = dict(headers)
            data = None
            if kind == "post":
                fields = {}
                for key, value in (step.get("fields") or {}).items():
                    fields[key] = _substitute(value, bound)
                data = urllib.parse.urlencode(fields).encode("utf-8")
                request_headers["Content-Type"] = (
                    "application/x-www-form-urlencoded")
            req = urllib.request.Request(
                url, data=data,
                method=step.get("method", "GET") if kind == "get" else "POST",
                headers=request_headers)
            timeout = max(0.1, min(3.0, budget_s - (time.monotonic() - started)))
            try:
                with opener.open(req, timeout=timeout) as resp:
                    status = resp.status
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    body = resp.read(65536) if step.get("method", "GET") != "HEAD" else b""
            except urllib.error.HTTPError as exc:
                status = exc.code
                resp_headers = {k.lower(): v for k, v in exc.headers.items()}
                body = b""
            expect = step.get("expect_status")
            if expect is not None and status not in expect:
                return False, None, "http_status", index
            if step.get("out") == "file_url" and kind == "get":
                bound["file_url"] = url
            elif step.get("out"):
                bound[step["out"]] = {
                    "status": status,
                    "headers": resp_headers,
                    "body": body.decode("utf-8", "ignore"),
                }
        except KeyError:
            return False, None, "extract_failed", index
        except TimeoutError:
            return False, None, "timeout", index
        except (urllib.error.URLError, OSError):
            return False, None, "network", index
        except Exception:  # noqa: BLE001 — a step that raises is a failed mint
            return False, None, "network", index
    file_url = bound.get("file_url")
    if not isinstance(file_url, str) or not file_url:
        return False, None, "extract_failed", len(recipe.get("steps") or [])
    return True, file_url, None, 0


# ── selection: stale-skip, rank, cap ───────────────────────────────────────

def select_recipes(recipes, band: str, now: int):
    """Rank, stale-skip and cap a validated recipe list for one band.

    A recipe whose ``proven_at`` is older than its
    ``recipe_ttl_seconds`` is stale and dropped (the app reports it as
    ``stale``; the server simply does not issue it). Returns at most
    :data:`MAX_RECIPES_PER_RESPONSE` recipes, ranks re-numbered 1..n.
    """
    fresh = [
        r for r in recipes
        if r.get("band") == band
        and isinstance(r.get("proven_at"), int)
        and now - r["proven_at"] <= int(r.get("recipe_ttl_seconds") or 0)
    ]
    fresh.sort(key=lambda r: (r.get("rank") or 0))
    chosen = fresh[:MAX_RECIPES_PER_RESPONSE]
    for index, recipe in enumerate(chosen, start=1):
        recipe["rank"] = index
    return chosen


def recipes_for_play(candidate_rows, band: str, *, now=None,
                     health=None, opener=None):
    """Build the ranked recipes for one /play bundle.

    ``candidate_rows`` are internal ledger rows (``service``,
    ``final_url``, ``proven_at`` = latest ok-probe unix time, in the
    bundle's server order). Only links the server already probed ok
    inside their recipe TTL are issued — ``proven_at`` is real evidence
    time, never "now". ``health`` maps recipe_id → ``"demoted"`` /
    ``"retired"`` (see :func:`demotion_for`); retired recipes are
    dropped, demoted ones sort last. Untranscribable hosts are skipped.
    Recipes are validated before they leave; an invalid one is dropped,
    never served.
    """
    now = int(now if now is not None else time.time())
    health = health or {}
    built = []
    for row in candidate_rows:
        body = transcribe(row.get("service"), row.get("final_url"))
        if body is None:
            continue
        proven_at = row.get("proven_at")
        if not isinstance(proven_at, int) or proven_at <= 0:
            continue
        if now - proven_at > DEFAULT_RECIPE_TTL_SECONDS:
            continue
        recipe = {
            "recipe_id": recipe_id_for(body["steps"]),
            "recipe_version": RECIPE_VERSION,
            "rank": len(built) + 1,
            "host": body["host"],
            "band": band,
            "proven_at": proven_at,
            "recipe_ttl_seconds": DEFAULT_RECIPE_TTL_SECONDS,
            "mint_ttl_seconds": body["mint_ttl_seconds"],
            "max_attempts": 1,
            "resume_supported": body["resume_supported"],
            "headers": body["headers"],
            "steps": body["steps"],
        }
        if validate_recipe(recipe):
            continue
        state = health.get(recipe["recipe_id"])
        if state == "retired":
            continue
        recipe["_demoted"] = state == "demoted"
        built.append(recipe)
    indexed = list(enumerate(built))
    indexed.sort(key=lambda pair: (pair[1].pop("_demoted"), pair[0]))
    built = [recipe for _, recipe in indexed]
    chosen = built[:MAX_RECIPES_PER_RESPONSE]
    for index, recipe in enumerate(chosen, start=1):
        recipe["rank"] = index
    return chosen


# ── failure reports (§3) ────────────────────────────────────────────────────

def validate_report(body) -> list:
    """Validate a §3 report body. Returns error strings ([] = valid).

    The body carries ids and error classes only — any other key (a
    raw URL, a header, a token) is rejected outright. ``error_class``,
    ``failed_step`` and ``http_status`` describe a failure, so they
    may be null only when nothing failed (``played`` / ``stale``); a
    ``failed`` report must name its error class.
    """
    errors = []
    if not isinstance(body, dict):
        return ["report must be a JSON object"]
    known = {"device_id", "app_version", "recipe_id", "release_id",
             "band", "outcome", "error_class", "failed_step",
             "http_status", "elapsed_ms", "attempted_at", "minted_ok"}
    for key in sorted(body):
        if key not in known:
            errors.append(f"unknown field {key!r}: a report carries ids"
                          " and error classes only, never URLs or headers")
    for field in ("device_id", "app_version", "recipe_id", "band"):
        value = body.get(field)
        if not isinstance(value, str) or not value:
            errors.append(f"{field} must be a non-empty string")
    if not isinstance(body.get("recipe_id"), str) \
            or not RECIPE_ID_RE.match(body.get("recipe_id") or ""):
        errors.append("recipe_id must match r_<6 hex>")
    if body.get("band") not in BANDS:
        errors.append("band must be one of " + ", ".join(BANDS))
    release_id = body.get("release_id")
    if not isinstance(release_id, int) or isinstance(release_id, bool):
        errors.append("release_id must be an int")
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        errors.append("outcome must be one of " + ", ".join(OUTCOMES))
    nothing_failed = outcome in ("played", "stale")
    error_class = body.get("error_class")
    if error_class is None:
        if not nothing_failed:
            errors.append("error_class is required when outcome is failed")
    elif error_class not in ERROR_CLASSES:
        errors.append("error_class must be one of " + ", ".join(ERROR_CLASSES))
    failed_step = body.get("failed_step")
    if failed_step is None:
        if not nothing_failed:
            errors.append("failed_step is required when outcome is failed")
    elif not isinstance(failed_step, int) or isinstance(failed_step, bool) \
            or failed_step < 0:
        errors.append("failed_step must be an int >= 0")
    http_status = body.get("http_status")
    if http_status is None:
        if not nothing_failed:
            errors.append("http_status is required when outcome is failed")
    elif not isinstance(http_status, int) or isinstance(http_status, bool) \
            or not 0 <= http_status <= 599:
        errors.append("http_status must be an int in 0..599")
    elapsed = body.get("elapsed_ms")
    if not isinstance(elapsed, int) or isinstance(elapsed, bool) or elapsed < 0:
        errors.append("elapsed_ms must be an int >= 0")
    attempted_at = body.get("attempted_at")
    if not isinstance(attempted_at, int) or isinstance(attempted_at, bool) \
            or attempted_at <= 0:
        errors.append("attempted_at must be a positive int")
    if not isinstance(body.get("minted_ok"), bool):
        errors.append("minted_ok must be a bool")
    return errors


def ensure_recipe_tables(ops_conn) -> None:
    """Create the recipe-report journal on the OPS connection.

    Telemetry is ingest, not projection — the same rule as
    ``api_v2.ensure_side_tables``: the table lives in the ops file
    beside the ledger, so a re-projection cannot erase it.
    """
    ops_conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_recipe_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id TEXT NOT NULL,
            release_id INTEGER,
            band TEXT,
            device_id TEXT NOT NULL,
            app_version TEXT,
            outcome TEXT NOT NULL,
            error_class TEXT,
            failed_step INTEGER,
            http_status INTEGER,
            elapsed_ms INTEGER,
            attempted_at INTEGER NOT NULL,
            minted_ok INTEGER NOT NULL,
            reported_at REAL NOT NULL
        )
        """
    )
    ops_conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_recipe_reports_recipe"
        " ON client_recipe_reports(recipe_id, reported_at DESC)")


def record_recipe_report(ops_conn, report: dict) -> int:
    """Insert one validated §3 report into the ops journal. Returns row id."""
    ensure_recipe_tables(ops_conn)
    cursor = ops_conn.execute(
        "INSERT INTO client_recipe_reports (recipe_id, release_id, band,"
        " device_id, app_version, outcome, error_class, failed_step,"
        " http_status, elapsed_ms, attempted_at, minted_ok, reported_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (report["recipe_id"], report.get("release_id"), report.get("band"),
         str(report["device_id"])[:64], str(report.get("app_version") or "")[:32],
         report["outcome"], report.get("error_class"),
         report.get("failed_step"), report.get("http_status"),
         report.get("elapsed_ms"),
         int(report["attempted_at"]), 1 if report["minted_ok"] else 0,
         time.time()))
    return int(cursor.lastrowid or 0)


def recipe_health(ops_conn, recipe_id: str, now: int,
                  window_s: int = HEALTH_WINDOW_SECONDS) -> dict:
    """Distinct-device failure counts for one recipe in the window.

    ``bridge_failures`` counts ``failed`` + ``minted_ok=false`` (the
    bridge/mint broke); ``file_failures`` counts ``failed`` +
    ``minted_ok=true`` (the minted file broke — the v1 proxy for the
    host demotion of §3, whose host-level aggregation is a v2 step:
    the journal keeps ``minted_ok``, so the data exists). ``played``
    reports never count as failures.
    """
    ensure_recipe_tables(ops_conn)
    since = int(now) - int(window_s)
    row = ops_conn.execute(
        "SELECT"
        " COUNT(DISTINCT CASE WHEN outcome='failed' AND minted_ok=0"
        " THEN device_id END),"
        " COUNT(DISTINCT CASE WHEN outcome='failed' AND minted_ok=1"
        " THEN device_id END),"
        " COUNT(DISTINCT CASE WHEN outcome='played' THEN device_id END)"
        " FROM client_recipe_reports"
        " WHERE recipe_id = ? AND attempted_at >= ?",
        (recipe_id, since)).fetchone()
    bridge, file_broken, played = (row or (0, 0, 0))
    return {
        "bridge_failures": int(bridge or 0),
        "file_failures": int(file_broken or 0),
        "played_devices": int(played or 0),
    }


def demotion_for(health: dict) -> str:
    """``"ok"`` / ``"demoted"`` / ``"retired"`` from a health dict.

    One device's reports alone never demote anything: both thresholds
    count distinct devices. A recipe retires at 5 distinct-device
    failures of either kind in the window, demotes at 3.
    """
    worst = max(int(health.get("bridge_failures") or 0),
                int(health.get("file_failures") or 0))
    if worst >= RETIRE_DISTINCT_DEVICES:
        return "retired"
    if worst >= DEMOTE_DISTINCT_DEVICES:
        return "demoted"
    return "ok"


def health_for_recipes(ops_conn, recipe_ids, now: int,
                       window_s: int = HEALTH_WINDOW_SECONDS) -> dict:
    """``{recipe_id: demotion}`` for a batch of recipes (one query each)."""
    return {rid: demotion_for(recipe_health(ops_conn, rid, now, window_s))
            for rid in recipe_ids}


def health_for_candidates(ops_conn, candidate_rows, now: int,
                          window_s: int = HEALTH_WINDOW_SECONDS) -> dict:
    """Demotion map for candidate rows, via their transcribed recipe ids.

    The route calls this once per /play instead of transcribing twice:
    the same deterministic id :func:`recipes_for_play` will compute.
    """
    ids = set()
    for row in candidate_rows:
        body = transcribe(row.get("service"), row.get("final_url"))
        if body is not None:
            ids.add(recipe_id_for(body["steps"]))
    return health_for_recipes(ops_conn, ids, now, window_s)
