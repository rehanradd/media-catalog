#!/usr/bin/env python3
"""
host_resolvers.py — stdlib-only, read-only resolvers for third-party hosts.

No database access, no writes anywhere but a socket read: an importer asks a
question about one URL and gets a verdict back. Pure Python standard library,
zero pip packages, importable from any importer in this directory.

WHY THIS MODULE EXISTS
----------------------
`AGENTS.md` and the owner's rule for this project are the same: an iframe is
catalog metadata, never a playable row, because the Android client has no
WebView escape hatch. A host is therefore only interesting here if a plain
HTTP request chain — no browser, no JS engine — gets from its page to a byte
endpoint. That is exactly what mxdrop does, verified live on 2026-10-28 against
six different posts (Land of the Lost, Bigg Boss Ep 51, The One About Matthew
Perry, Crawlers, Chand Mera Dil, plus three more sampled from the REST feed):

    GET https://mxdrop.to/e/<id>                     200, one packed script
    unpack the Dean-Edwards p/a/c/k/e/d payload      MDCore.* config
    https: + MDCore.wurl                             a direct .mp4
    Range: bytes=0-511, NO Referer                   206 video/mp4, \\x00\\x00\\x00 ftypisom

The unpacker mirrors the packer's own loop, including its odd detail: in this
build `e` is the identity function (`e=function(c){return c}`), so the
substitution really is "replace every standalone occurrence of the index,
written in base `a`, with the key list entry at that index". Indices are walked
highest-first, exactly like the packer's `while(c--)`, which also keeps an
inserted value (a 32-char hex file hash is full of digits) from ever being
re-substituted.

PKEMBED — THE SAME CHAIN, A DIFFERENT SCRIPT
--------------------------------------------
Verified live on 2026-10-28 against four posts (Bigg Boss Ep 51, haiwaan,
Crawlers, The One About Matthew Perry), and it is the dominant player on that
catalog: 100 of the newest 100 posts carry a `pkembed.site/embed-<id>.html`
iframe. The chain is the same shape and the same two requests:

    GET https://pkembed.site/embed-<id>.html          200, one packed script
    unpack it with radix 36                           a fluidPlayer() call
    <source src="https://plus22.vkpluscdn.site/v/01/00002/<id>_l/l.mp4
              ?t=<sig>&s=<issue epoch>&e=43200&v=<view id>&sp=3000&i=0.3">
    Range: bytes=0-511, NO Referer                    206 video/mp4

Three details differ from mxdrop, and each is encoded rather than assumed:

* The packer is called with four arguments, not mxdrop's six (no trailing
  `0,{}`), and its radix is 36, so the indices are words like `1f` (=51) and
  `4g` (=160). `PACKER_RE` accepts both tails; `to_base` supplies the radix.
* The payload is a JS single-quoted literal, so it arrives holding `\\'`
  escapes that the parser removes before the packer runs.
  `_unescape_js_string` does that first; substituting first would corrupt them.
* `e` is not an expiry timestamp here. `s` is the issue epoch (measured equal
  to the clock at unpack time, `s - now = 0`) and `e=43200` is a twelve-hour
  *lifetime*, so the answer is `s + e - now` — `duration_expiry_from_url`, kept
  separate from mxdrop's `expiry_from_url` because each one rejects the other's
  query by digit count. `expiry_from_url` would read `e=43200` as an epoch in
  1970 and call a working file expired.

A page may offer one rendition or two (`_l` and `_n`, titled e.g. "360p 414
kbps" and "480p 658 kbps"); `final_url` is the highest of them and `sources`
lists every one, so the catalog keeps the quality labels the host published.

THE REFERER RULE IS NOT COSMETIC
--------------------------------
Measured on the same six posts: the MP4 answers `206` with no Referer and with
`Referer: https://mxdrop.top/e/<id>`, and `403` with
`Referer: https://www.moviesmela.com/`. So this module never attaches a
referrer to a media request — see FORBIDDEN_REFERRERS — and an importer that
already knows the catalog page's URL must still not pass it here. A resolver
that "helpfully" sends the source site as Referer turns a working catalog into
a wall of 403s, and every probe below is written so that the mistake cannot be
made by accident.

SHORT-LIVED URLS: WHAT MAY BE STORED
------------------------------------
`MDCore.wurl` is signed (`s`), carries an expiry (`e`, roughly six hours out)
and a ticket (`_t`); pkembed signs its renditions with `t` and stamps the issue
epoch in `s` with a twelve-hour lifetime in `e`. Replaying a stored signature
returns 403 while the host's own poster still returns 200, which is how
`unwrap_mxdrop` and `unwrap_pkembed` tell "this signature expired" from "this
host is gone". The consequence for callers is explicit: **the embed URL is the
durable identifier; the mp4 URL is a result of this call and must not be
persisted.** Both resolvers therefore return it to the caller and leave it out
of every stored shape.

GOOGLE DRIVE — A FILE HOST BEING USED AS A VIDEO HOST
-----------------------------------------------------
`animahd.com` publishes one Google Drive file id per episode (`data-fileid`), so
its "host" is a general file store with no embed page and no packer. One request
to the download endpoint has three possible answers, all measured live on
2026-10-28 (owner) against a real episode id:

    GET https://drive.google.com/uc?export=download&id=<id>   200 text/html
        the "Virus scan warning" interstitial a file over ~100 MB answers with,
        whose body carries <form action="https://drive.usercontent.google.com/
        download"> with hidden `id` / `export=download` / `confirm=t` / `uuid`;
    GET that form action + `Range: bytes=0-511`              206,
        `Content-Range bytes 0-511/253161185`, magic `1A45DFA3`,
        `Content-Type: application/octet-stream`;
    302 straight to the bytes, which is what a small public file does instead.

Two consequences are coded here rather than assumed. Drive labels *every* file
`application/octet-stream`, so the Range probe cannot recognise video from the
content type and reads the container header instead (`container_magic`). And a
refusal is a quota, not a verdict: Drive throttles downloads per file per day,
so 403/429/503 come back as `unverified` with one attempt spent and no retry —
hammering a rate limit is how one blocked file gets the whole client blocked.
Unlike the two packer hosts, the durable identifier here is the file id, so
`verify=False` asks Drive for nothing at all.

ANIMAHD — THE SAME FILE, TWO HOSTS, ONE DURABLE URL
---------------------------------------------------
The same `animahd.com` row that carries a Drive file id also carries the site's
own watch link, and that link turned out to be resolvable without a browser —
`AGENTS.md`'s "an iframe is never a playable row" rule does not apply to a page
whose script is one `window.location.replace` of a literal printed in its own HTML.
Verified live on 2026-10-28, one request per hop:

    GET https://animahd.com/player/?file_id=<id>&show_id=<post>&ep=<n>   200, 84 KB
        const targetStreamUrl = "https://<varies>.animahd.fun/?id=<id>";
        window.location.replace(targetStreamUrl);
    GET https://<varies>.animahd.fun/?id=<id>   200, 57 KB, with a browser UA and
        NO Referer (the same request with no UA at all answers 403)
        <video id="player"><source src="https://<sub>.animahdNNN.workers.dev/
        ?eid=…&token=…&v=0&ext=.mp4" type="video/mp4">
    GET that URL with Range: bytes=0-511   206, video/x-matroska,
        Content-Range bytes 0-511/253161185, magic 1A45DFA3, no Referer needed

Three measurements decide the shape of `unwrap_animahd`. The secure host's label
is not fixed — `theultimateanimehub` and `animeepisodesandmore` were both seen —
so it is read out of the player page each time and never stored. `token`
regenerates on every load of the secure page (`eid` stayed put), so the worker
URL is a result, never catalog data; a URL minted at 17:16 still answered 206 at
17:48, so `expires_in` claims a deliberately conservative 1800 s against a
measured window of at least 32 minutes whose ceiling nobody has observed. And the
page's `<source type="video/mp4">` is contradicted by its own bytes (EBML,
served as `video/x-matroska`), so the mime a caller receives is the response's,
not the declaration.

HOSTS DELIBERATELY NOT IMPLEMENTED — THE VERDICT, WITH THE MEASUREMENTS
-----------------------------------------------------------------------
Two other players in this catalog were examined on 2026-10-28 and each got the
same answer: **NEEDS-JS.** No code in this module pretends to resolve them; the
measurements are recorded here so the verdict is auditable rather than re-argued.

`movieshub.rpmplay.xyz` — a Vite single-page app, not a page.

    GET /                                        200, 1386 bytes: title
                                                 "Loading...", an empty <body>,
                                                 one <script type="module">
    GET /api/v1/player?t=test                   200 {"error": "Token is invalid"}
    GET /api/v1/video?id=test                   400 {"message": "Request is invalid"}
    GET /api/v1/log?t=test                      200 {"error": "Token is invalid"}
    GET /api/v1/info                             200 application/octet-stream,
                                                 3040 hex chars = 95 16-byte
                                                 blocks; two calls 12 s apart
                                                 differ from the first byte

There is no URL to extract: the host answers with an AES-CBC ciphertext that is
re-randomised per request, and the key is not in the bundle — `index-B82x0F06.js`
(974,778 bytes) contains no CryptoJS and no static key/IV or hex-decode helper
outside hls.js. What it does contain is `crypto.subtle.importKey("raw", …,
"AES-CBC")` beside a minified software-AES fallback, a `capacityToken`
handshake with server-driven `capacityTokenExpire`/`retryAfter` exponential
backoff, `crypto.randomUUID()`, and browser-integrity probes (`webdriver`,
`visibilityState`, `ancestorOrigins`, `adBlock`). Reaching a byte therefore needs
both a JS engine *and* an imitation of checks whose stated purpose is to keep
non-browser clients out — that is a headless browser plus anti-bot evasion, not
a resolver, and this project does not ship either.

`filemoon.to` — the same shape, one tier worse.

    GET /e/<anything>                            200, 1605 bytes: title "Byse
                                                 Frontend", <body><div
                                                 id="root"></div></body>, a
                                                 bootstrap that only adds a CSS
                                                 class; zero media URLs
    GET /assets/index-DocunfmE.js                TLS handshake refused by the
                                                 asset host (curl exit 35 over
                                                 HTTP/2 and HTTP/1.1 alike)
    GET https://filemoon.org/e/<unknown id>      302 -> /en, a 282 KB landing
                                                 page, not a file

So a plain request chain cannot even read the code that would tell it where the
file is. `filemoon` rows stay `playback_type='iframe'` / `status='unverified'`
in the catalog: honest evidence that the site published a player, and no claim
that a client can play it.

MEGA (`mega.nz`) — THE API WORKS, THE BYTES ARE CIPHERTEXT, SO NO PLAYABLE URL EXISTS
--------------------------------------------------------------------------------------
Probed live from the Oracle VM egress on 2026-11-20 (full notes:
`Fast_Fetch/checkpoints/20261120-phase-c-mega.md`). The catalog holds 68,507
`service='mega'` rows (68,306 unverified / 201 active); the probed sample was
an active `/file/<id>#<key>` row, a ~901 MB MKV.

    POST https://g.api.mega.co.nz/cs  [{"a":"g","g":1,"p":"<node_id>"}]
                                        200, no account, no CAPTCHA:
                                        {"g": "<gfs URL>", "at": "<attrs>",
                                         "s": 944948612, ...}
    `at` (URL-safe base64) AES-128-CBC, zero IV
                                        MEGA{"n": "Scarlet (2025)
                                        [RareToonsIndia].mkv", ...}
    GET <gfs URL>  Range: bytes=0-63    206 application/octet-stream,
                                        64 bytes, random-looking — not ftyp,
                                        not EBML
    same 64 bytes, AES-128-CTR with the unmerged link key
                                        EBML magic 1a45dfa3 + "matroska"

So the whole chain to *bytes* is proven — the link key unmerges (first 16
bytes XOR second 16 = AES key, next 8 = CTR IV), the attributes decrypt to a
real filename, the content decrypts to a real MKV — and still nothing here is
a resolver, because the only URL MEGA will ever hand out serves ciphertext
and ExoPlayer cannot play AES-CTR bytes. Returning the gfs URL would 302 to
garbage the player cannot decode: a false crack. Three independent blockers,
any one of which is enough:

  1. No playable URL exists on this host, by design (client-side encryption;
     the `#` fragment key is never sent to the server).
  2. No AES in the Python stdlib, so a server-side decrypting proxy cannot
     be built under the stdlib-only rule (pure-Python AES is ~1-3 MB/s on a
     1-vCPU box; ctypes/libcrypto and third-party `cryptography` are outside
     it).
  3. The anonymous/free transfer quota is ~5 GB per 6 h per egress IP, and
     the Oracle VM has ONE egress IP shared by every user — about five plays
     of a 900 MB file exhausts mega for everyone until reset. Only a paid
     MEGA Pro account (money, owner-only) raises it server-side.

The viable unblock is client-side, not server-side: the app has AES natively
and already runs a loopback media proxy, so it could fetch the ciphertext,
decrypt on device, and serve plaintext to Media3 — with quota then applying
per user's own IP. That needs a new API contract to deliver the fragment key
to the app without leaking it through a public play_url (the classifier
already bars mega from `kind='file'` banking for exactly that reason) plus
an app-side decryptor: a new app + API feature, not a resolver. The owner
commissioned exactly that on 2026-11-20 (Phase C decision, client-side
decrypt, no paid Pro): `verify_mega_live` below asks the g API whether the
node is still alive and passes the encrypted attributes + size back for the
app to check the key against — the server never sees the key, never returns
the ciphertext URL, and never banks a mega row. `mega` rows stay
`download_only` for any client that cannot decrypt (the golden vectors
already classify them that way); a client that declares it can decrypt is
served the descriptor instead.

HUBCLOUD — THE DRIVE PAGE IS A DOOR, NOT A FILE
-------------------------------------------------
The catalog's largest gateway family (460,696 links: hubcloud, fsl_r2,
hubcloud-ist, hubcloud_10g) stores `hubcloud.ist/drive/<id>` pages. A probe
of the gateway itself scores dead — it returns 200 HTML — while the file sits
two hops behind it. Cracked 2026-11-12, re-verified live 2026-11-13, and
cross-checked against CloudStream core `HubCloud.kt`, which implements the
same chain (its `div.card-body h2 a.btn` selector is stale as written — the
live template wraps the whole card in one <h2> — so the buttons are read as
btn-class anchors and dispatched by id/text):

    GET https://hubcloud.ist/drive/<id>                    200, ~19 KB
        <a id="download" href="https://gamerxyt.com/hubcloud.php
        ?host=hubcloud&id=<id>&token=<60-char>">
    GET that gamerxyt URL (Referer: drive page, Cookie: xla=s4t)
        200, ~17-20 KB. Buttons, in serve order: FSLv2 (#s3, presigned R2,
        5 h) -> FSL (#fsl, presigned R2, 5 h) -> PixelServer (#pxl-1,
        pixeldrain) -> S3 -> Buzz (GET $link/download, hx-redirect) ->
        Mega -> PDL -> 10Gbps (a page, "Resume Not Supported")
    Range: bytes=0-511 on each candidate in order; the first 206 with real
    video bytes is the file. Viruman 2022 (8.63 GB): FSL 206, EBML, resumable.
    Ramayana 2026 (1.7 GB): FSLv2 206 while the same page's FSL was 403
    NotEntitled — the two are different R2 accounts, so FSLv2 is tried first
    and neither is assumed alive.

The gamerxyt token is per page load (same file fetched twice -> two
different tokens) and expires, so the drive page is fetched fresh on every
resolve and the gamerxyt URL is never stored; the presigned URL dies in 5-8
hours, so it is never served stored either. The gamerxyt HTML always
contains a `swal({title: "Token Expired!"…})` script — a static template
that fires only when the size reads `NAN` — so the string is never a
dead-token signal; an empty button list is. MUST run from the Oracle VM's
egress: the hatch egress proxy gets an empty reply from gamerxyt.
"""

from __future__ import annotations

import base64
import contextlib
from datetime import datetime, timezone
import functools
import gzip
import hashlib
import html as html_lib
import html
import http.client
import json
from pathlib import Path
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib

try:  # package-style import when run as Fast_Fetch/importers/*.py
    from Fast_Fetch import warp_proxy as _warp_proxy
except ImportError:  # running from inside Fast_Fetch/importers/
    import warp_proxy as _warp_proxy  # type: ignore


def mega_parse_url(url: str) -> dict | None:
    """Split a MEGA file URL into its node id and link key.

    ``https://mega.nz/file/<node_id>#<key>`` — the ``#`` fragment is never
    sent to any server, which is why the key can travel in the URL at all.
    Returns ``{"node_id": ..., "key": ...}`` or None when the URL is not a
    MEGA file link. A folder link (``/folder/``) is not a file and answers
    None, as does a bare ``mega.nz`` domain with no file path.
    """
    if not url:
        return None
    match = re.search(r"""mega\.nz/file/([A-Za-z0-9_-]+)#([A-Za-z0-9_-]+)""", url)
    if not match:
        return None
    return {"node_id": match.group(1), "key": match.group(2)}


def verify_mega_live(node_id: str, fetch=None) -> dict:
    """Ask MEGA's public API whether one file node is still alive.

    ``POST https://g.api.mega.co.nz/cs`` with ``[{"a": "g", "g": 1,
    "p": "<node_id>"}]`` — no account, no CAPTCHA. The answer carries the
    ciphertext URL (``g``), the encrypted attributes (``at``) and the size
    (``s``); the server keeps NONE of the URL (the app mints it itself, so
    quota accrues on the user's own IP, not the shared server IP) and
    passes ``at`` + ``s`` through opaquely — the app needs ``at`` to check
    the key before playing, and ``at`` is useless without the key.

    Returns ``{"ok": True, "size": int, "attrs": str}`` on a live file, or
    ``{"ok": False, "reason": "dead" | "quota" | "network"}``:

    * ``dead`` — the API answered -9 (not found), -11 (access violation)
      or -16 (banned uploader), or the node is gone;
    * ``quota`` — the API answered -18 (over quota) or HTTP 509: MEGA's
      free transfer budget for this connection is used up (~5 GB / 6 h);
    * ``network`` — no answer at all (a transport failure on our side).

    ``fetch`` is the ``http_request``-shaped callable, injected by tests.
    """
    _fetch = fetch or http_request
    try:
        payload = json.dumps([{"a": "g", "g": 1, "p": node_id}]).encode("utf-8")
        status, body, _headers, _url = _fetch(
            "https://g.api.mega.co.nz/cs", method="POST", data=payload,
            headers={"Content-Type": "application/json"}, timeout=10.0)
    except Exception:  # noqa: BLE001 — any fetch failure is "network"
        return {"ok": False, "reason": "network"}
    if status == 0:
        return {"ok": False, "reason": "network"}
    if status == 509:
        return {"ok": False, "reason": "quota"}
    if status != 200:
        return {"ok": False, "reason": "dead"}
    try:
        text = body.decode("utf-8") if isinstance(body, bytes) else body
        answer = json.loads(text)
    except Exception:  # noqa: BLE001 — an unparsable 200 is not a live file
        return {"ok": False, "reason": "dead"}
    if isinstance(answer, int):
        # The API answers a bare negative integer on error: -9 not found,
        # -11 access violation, -16 banned uploader, -18 over quota.
        if answer == -18:
            return {"ok": False, "reason": "quota"}
        return {"ok": False, "reason": "dead"}
    if not isinstance(answer, dict) or not answer.get("g"):
        return {"ok": False, "reason": "dead"}
    try:
        size = int(answer.get("s") or 0)
    except (TypeError, ValueError):
        size = 0
    if size <= 0:
        return {"ok": False, "reason": "dead"}
    return {"ok": True, "size": size, "attrs": answer.get("at") or ""}


BASE_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
#: Default socket timeout for one resolver fetch (API-14, 2026-11-24:
#: 25 -> 15). The latency audit's slowest live cold resolve is 5.9 s
#: (direct_cloud) and every other live host answers inside ~5 s, so 15 s
#: keeps 2.5x headroom over the slowest live host while a hung host costs
#: 15 s instead of 25 s per attempt. Aligns with ``fast_fetch.http_get``'s
#: 15 s default.
DEFAULT_TIMEOUT = 15
RANGE_PROBE_BYTES = 512
# A probe reads a header-sized slice, never a whole file.
PROBE_READ_BYTES = 200_000

#: Per-candidate resolve deadline (Phase 2, 2026-12-08): a thread-local
#: absolute ``time.monotonic`` bound a caller sets for ONE candidate
#: resolve, honoured by every fetch in this module. The prepare route
#: sets it per candidate (8 s) so one slow host — uploadflix's XFS
#: chain measured 30–37 s on a single candidate — cannot eat the whole
#: 15 s prepare deadline while the fallback prints wait. A fetch caps
#: its own timeout at the remaining time, so an in-flight unwrap stops
#: starting new requests past the bound instead of running to 60 s.
#: No deadline set means unchanged behaviour: the sweep, /play, and
#: background resolves that pass no bound fetch exactly as before.
#: Nested scopes take the earlier deadline (a failover sibling cannot
#: outlive the slice its parent was given) and restore the outer one
#: on exit, so a leaked deadline can never poison the next resolve on
#: the same pool thread. The fetch functions read this local on the
#: thread that does the network work — a caller must set it on the
#: same thread that resolves (the prepare job does; the Stage-1
#: sibling failover runs on pool threads and is NOT covered — its own
#: 10 s budget and the route's wait bound it instead).
_RESOLVE_DEADLINE = threading.local()


@contextlib.contextmanager
def resolve_deadline_scope(deadline):
    """Set this thread's per-candidate resolve deadline for the block.

    ``deadline`` is an absolute ``time.monotonic`` value, or None to
    clear it. Nested scopes take the minimum and restore the outer
    deadline on exit.
    """
    previous = getattr(_RESOLVE_DEADLINE, "value", None)
    if deadline is None:
        value = previous
    elif previous is None:
        value = deadline
    else:
        value = min(previous, deadline)
    _RESOLVE_DEADLINE.value = value
    try:
        yield
    finally:
        _RESOLVE_DEADLINE.value = previous


def _cap_fetch_timeout(timeout):
    """Cap one fetch's timeout at the resolve deadline's remainder.

    Returns the caller's timeout unchanged when no deadline is set,
    and never below 0.05 s — a fetch started just inside the bound
    still gets a real (if tiny) socket timeout instead of an instant
    failure that would read as a transport error.
    """
    deadline = getattr(_RESOLVE_DEADLINE, "value", None)
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 0.05
    return min(timeout, max(0.05, remaining))

# Hosts whose page holds a packed MDCore config. `mxdrop.to` and `mxdrop.top`
# both serve it; membership is label-anchored so a look-alike host is not
# mistaken for this one. Unlike pkembed, mxdrop does NOT serve the bare
# `/<code>` form: `https://mxdrop.to/xo78jxvjagwq9x` answers 200 with a 10,692-byte
# page titled "MixDrop" and no packed config, so the path rule stays `/e/` and
# `/embed/` only.
#
# Session 103 (2026-11-08): the same packed config is served by the
# mixdrop family the catalog actually stores — `mixdrop.ag/f/<id>` (the file
# page) 302s to `mxdrop.click/f/<id>`, and `mxdrop.click/e/<id>` carries the
# identical packer (`MDCore.wurl` → signed .mp4, verified live: the unpacked
# URL answered 206 video/mp4). `mixdrop.ag/e/<id>` 302s to the same embed.
# The host rule therefore covers both spellings and the live TLDs (.ag,
# .click); the catalog's `mixdrop` service rows resolve through the same
# `unwrap_mxdrop`, which rewrites a stored `/f/` file page to `/e/` itself
# (`mxdrop_embed_url`) instead of relying on the caller to do it.
#
# 2026-11-22: mixdrop has rotated through more TLDs since Session 103, and
# the catalog now stores rows on eight more of them (measured on the live
# merged catalog, download_sources: mixdrop.co 27,046, mixdrop.is 2,583,
# mixdrop.gl 412, mixdrop.vc 239, mixdrop.ch 83, mixdrop.ps 57, mixdrop.cv 5,
# mixdrop.ms 1 — 30,426 rows, 58% of all mixdrop rows). The sweep fix
# (24b07db) routes mixdrop no-verdict URLs through this resolver, but the
# old allowlist rejected every one of those hosts, so the resolver answered
# 'unknown' ("not an mxdrop embed URL") and the sweep still showed 0
# verdicts. The rule now covers the catalog's real TLDs. Deliberately NOT
# included: `mixdropjmk.pw` (55 rows) — that host merely contains "mixdrop"
# as a substring and is not a mixdrop host; the label anchor rejects it.
MXDROP_HOST_RE = re.compile(r"(?:^|\.)(?:mxdrop|mixdrop)\.(?:to|top|click|ag|co|is|gl|vc|ch|ps|cv|ms)$", re.I)
MXDROP_CONTENT_RE = re.compile(r"^/(?:e|embed)/[A-Za-z0-9_-]+/?$", re.I)
# The page mxdrop serves for a deleted file: HTTP 200, MDCore present, no
# packer, and its own words are "WE ARE SORRY / We can't find the video you
# are looking for" (measured 2026-11-13 on 4/4 failing embed pages). A page
# that says that is a dead file, not an unpacking failure.
MXDROP_NOT_FOUND_RE = re.compile(
    r"We can'?t find the video you are looking for|WE ARE SORRY", re.I)

# pkembed serves the same page under two paths: `/embed-<filecode>.html` and the
# bare `<filecode>.html`. Both were verified live on 2026-10-28 — the bare form
# (`/zp8vd43rpa80.html`) answers 200 with the same packed config and the same
# two renditions, and it is the URL this catalog writes into a `download` row —
# so a matcher that requires the `embed-` prefix silently un-resolves real files.
# The shape is still NOT mxdrop's `/e/<id>`: a matcher that requires `/e/` finds
# zero pkembeds. `pkembed.online` is a sibling this catalog publishes rarely and
# has not been re-verified here, so it is recognized but stays honest: an
# unpack that fails on it reports `unknown`, never `active`.
PKEMBED_HOST_RE = re.compile(r"(?:^|\.)pkembed\.(?:site|online)$", re.I)
PKEMBED_CONTENT_RE = re.compile(r"^/(?:embed-)?[A-Za-z0-9]{6,}\.html$", re.I)

# eval(function(p,a,c,k,e,d){…}('<payload>',10,27,'k1|k2|…'.split('|'),0,{}))
# mxdrop's build ends with the trailing `0,{}` pair; pkembed's ends at
# `.split('|')`. The tail is therefore optional, never anchored.
PACKER_RE = re.compile(
    r"""eval\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k\s*,\s*e\s*,\s*d\s*\)"""
    r"""\s*\{.*?\}\s*\(\s*'(.*?)'\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*'(.*?)'"""
    r"""\s*\.split\(\s*'\|'\s*\)\s*(?:,\s*\d+\s*,\s*\{\}\s*)?\)\s*\)""",
    re.S,
)
# The payload is a JS single-quoted literal, so it reaches Python still holding
# `\'` and `\\`. The packer's substitutions run on the parsed value, not on the
# source text.
JS_STRING_ESCAPE_RE = re.compile(r"\\([\\'])")
MD_FIELD_RE = re.compile(r'MDCore\.(\w+)\s*=\s*"([^"]*)"')
MD_ARRAY_RE = re.compile(r"MDCore\.(\w+)\s*=\s*(\[(?:[^\[\]]|\[[^\[\]]*\])*\])")
SIGNED_QUERY_KEYS = frozenset({"s", "t", "sig", "signature", "token", "auth_key", "_t",
                               "e", "expires", "exp", "st"})

# pkembed publishes the file as `<source>` tags inside a fluidPlayer() call.
PK_SOURCE_TAG_RE = re.compile(r"<source\b[^>]*>", re.I)
PK_ATTR_RE = re.compile(r"([\w-]+)\s*=\s*\"([^\"]*)\"")
PK_POSTER_RE = re.compile(r"""posterImage\s*:\s*['"]([^'"]+)['"]""")
# The media host is not fixed: `plus1`/`plus22.vkpluscdn.site` and
# `stoplus.vkcdn5.com` were all seen serving the same file code, so the host is
# whatever the payload says and is never pinned or guessed here.
MEDIA_URL_RE = re.compile(
    r"""(?:(?:https?:)?//)[^\s"'<>()\\]+?\.(?:mp4|m3u8|webm|mpd)(?:\?[^\s"'<>()\\]*)?""",
    re.I)
# Captions on this host are a view-ping (`…&upload_srt=`), not a published
# track, so a subtitle is recorded only when an actual .vtt/.srt URL is present.
PK_SUB_RE = re.compile(r"""['"]((?:https?:)?//[^'"]+?\.(?:vtt|srt)(?:\?[^'"]*)?)['"]""")

# Referrers that are known to make these hosts answer 403. Never sent, checked
# in code so a future caller cannot reintroduce the bug.
FORBIDDEN_REFERRERS = ("moviesmela", "hindidubbedmovies", "moviehax")

# Google Drive names a file two ways: the download endpoint's `?id=`, and the
# viewer's `/file/d/<id>/view`. Both are the same file, and the id is the only
# part worth keeping — the rest of either URL is a request shape, not identity.
GDRIVE_HOST_RE = re.compile(r"(?:^|\.)drive\.google\.com$", re.I)
GDRIVE_ID_RE = re.compile(r"[0-9A-Za-z_-]{20,}")
GDRIVE_DOWNLOAD_PAGE = "https://drive.google.com/uc"
# Only a form pointing at Google's own byte host gets replayed. A page's form
# action is the page's data, not an instruction for where to send the next
# request, so an interstitial that named somebody else's host is refused here.
GDRIVE_BYTE_HOSTS = ("drive.usercontent.google.com", "drive.google.com", "docs.google.com")
GDRIVE_FORM_RE = re.compile(
    r"""<form\b[^>]*\baction\s*=\s*["'](?P<action>[^"']*)["'][^>]*>(?P<body>.*?)</form>""",
    re.I | re.S)
GDRIVE_INPUT_RE = re.compile(r"<input\b[^>]*>", re.I)
GDRIVE_ATTR_RE = re.compile(r"""\b(?P<name>type|name|value)\s*=\s*["'](?P<value>[^"']*)["']""",
                            re.I)

SERVICE_MXDROP = "mxdrop"
SERVICE_PKEMBED = "pkembed"
SERVICE_GDRIVE = "gdrive"
SERVICE_ANIMAHD = "animahd-player"
SERVICE_GOFILE = "gofile"
SERVICE_FILEPRESS = "filepress"
SERVICE_UPLOADEVER = "uploadever"
SERVICE_STREAMTAPE = "streamtape"
SERVICE_STREAM = "stream"
SERVICE_STREAMWISH = "streamwish"
SERVICE_VOE = "voe"
SERVICE_VIDHIDE = "vidhide"
SERVICE_VIDMOLY = "vidmoly"
SERVICE_UPLOADFLIX = "uploadflix"
SERVICE_1XPLAYER = "1xplayer"
SERVICE_MOVIEBOX = "moviebox"
SERVICE_CASTLE = "castle"
SERVICE_HUBCLOUD = "hubcloud"
SERVICE_VIDBOLT = "vidbolt"
SERVICE_VIBUXER = "vibuxer"
SERVICE_VIDRIFT = "vidrift"
SERVICE_IQSMART = "iqsmart"
SERVICE_THENEOZEN = "theneozen"
SERVICE_FILMU = "filmu"
SERVICE_CINEVERSE = "cineverse"
SERVICE_VIDOUT = "vidout"
SERVICE_INSERTUNIT = "insertunit"
SERVICE_DOODSTREAM = "doodstream"
SERVICE_ARYZAP_VOD = "aryzap-vod"
SERVICE_BCDNXW = "bcdnxw.hakunaymatata.com"
SERVICE_PHOTOJIN = "photojin"
SERVICE_PHOTOLINX = "photolinx"
SERVICE_MEDIAFIRE = "mediafire"
SERVICE_BFDL = "bfdl"
SERVICE_GDXFILES = "gdxfiles"
SERVICE_MULTICLOUDLINKS = "multicloudlinks"
SERVICE_CM7 = "cm7"
SERVICE_ARGON = "argon"
SERVICE_FILESDL = "filesdl"
SERVICE_LINKSHUB = "linkshub"
SERVICE_VSEMBED = "vsembed"
SERVICE_LPLAYGO = "lplaygo"
SERVICE_NEXUS = "nexus"

SERVICE_MOVIEZZWAPHD = "moviezzwaphd"

SERVICE_MODLIST = "modlist"

SERVICE_UPBOLT = "upbolt"

# filmyzilla (repo-learnings item 3, 2026-12-09): the label the filmyzilla
# extractor stamps on its /server/ rows. Its /verified/ hop resolves to a
# rotating Cloudflare Workers file — a DIFFERENT path from the fzsdl
# resolver (mfilmyzilla template -> fzsdl cloud -> R2 / Google Drive),
# whose rows carry service "fzsdl" / "gdrive" and never reach this label.
SERVICE_FILMYZILLA = "filmyzilla"
SERVICE_FASTILINKS = "fastilinks"
SERVICE_TRANSFERIT = "transferit"
SERVICE_MEGAUP = "megaup"

# photojin (Phase 5 follow-up, verified live 2026-11-30): a Bolly4u gateway
# that rotates TLDs — the catalog rows say photojin.study, the live site
# 301s to photojin.garden, and the /action API lives on whatever origin
# the landing redirect lands on. The host match is therefore any TLD on
# the photojin label, and the unwrapper always posts /action to the FINAL
# origin, never the input one: posting to the input origin 301s to
# photojin.buzz/action and 404s. The per-load uid/token rotate, so the
# Google URL is a result of this call, never stored durably.
PHOTOJIN_HOST_RE = re.compile(r"(?:^|\.)photojin\.[a-z]{2,}$", re.I)
PHOTOJIN_FORM_RE = re.compile(
    r"""<form\s+[^>]*action=["']([^"']*)["'][^>]*>(.*?)</form>""", re.I | re.S)
PHOTOJIN_TOKEN_RE = re.compile(
    r"""name=["']access_token["']\s+value=["']([^"']*)["']""", re.I)
PHOTOJIN_UID_RE = re.compile(
    r"""id=["']generate_url["'][^>]*data-uid=["']([^"']*)["']""", re.I)
PHOTOJIN_GEN_TOKEN_RE = re.compile(
    r"""id=["']generate_url["'][^>]*data-token=["']([^"']*)["']""", re.I)

# photolinx (re-verify 2026-12-09, Lane B §S2): a fastilinks bridge that
# rotates TLDs like photojin, so the host match is any TLD on the
# photolinx label and the /action POST goes to the FINAL origin, never
# the input one (photojin precedent: the input origin 301s and its
# /action 404s). The page's `generate_url` element carries the same
# `data-uid` / `data-token` shape as photojin's, so those two regexes
# are reused here. The answer's download_url is a Cloudflare Workers
# direct file (workers.dev) — and Workers ignores Range and streams the
# whole file, so the probe is HEAD-only (Lane B accidentally read
# 136,902,018 B before a 25 s cut); a capped Range probe is only the
# fallback when HEAD is refused.
PHOTOLINX_HOST_RE = re.compile(r"(?:^|\.)photolinx\.[a-z]{2,}$", re.I)
PHOTOLINX_PATH_RE = re.compile(r"^/download/[A-Za-z0-9_-]+/?$", re.I)

VIDBOLT_HOST_RE = re.compile(r"(?:^|\.)vidbolt\.(?:xyz|pro)$", re.I)
VIDBOLT_CONTENT_RE = re.compile(
    r"^/(?:embed/)?(?:movie|tv)/([A-Za-z0-9_-]+)(?:/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+))?/?$",
    re.I)
VIBUXER_HOST_RE = re.compile(r"(?:^|\.)vibuxer\.com$", re.I)
VIBUXER_CONTENT_RE = re.compile(r"^/(?:e|embed)/([A-Za-z0-9_-]+)/?$", re.I)
# Streamwish's loader (hglink.to/<id>) and the vibuxer page it lands on
# (vibuxer.com/<id>, a bare id at the root — NOT the /e/<id> embed shape
# is_vibuxer_embed recognises). HAR 2026-11-13: hglink.to/g70gj3eith1c is an
# 819-byte JS loader (/main.js navigates the browser); the id is preserved
# onto vibuxer.com/<id>, which serves the JWPlayer page.
HGLINK_HOST_RE = re.compile(r"(?:^|\.)hglink\.to$", re.I)
HGLINK_ID_RE = re.compile(r"^/([A-Za-z0-9_-]+)/?$", re.I)
STREAMWISH_VIBUXER_PATH_RE = re.compile(r"^/([A-Za-z0-9_-]+)/?$", re.I)
# strwish.com is a StreamWish-family loader mirror: its /e/<id> page is the
# same 819-byte "Loading..." shell + /main.js?v=1.1.9 as hglink.to, and the
# script navigates to niramirus.com/e/<same id> (measured live 2026-11-23).
STRWISH_HOST_RE = re.compile(r"(?:^|\.)strwish\.com$", re.I)
STRWISH_EMBED_RE = re.compile(r"^/e/([A-Za-z0-9_-]+)/?$", re.I)
VIDRIFT_HOST_RE = re.compile(r"(?:^|\.)vidrift\.net$", re.I)
VIDRIFT_CONTENT_RE = re.compile(
    r"^/(?:embed/)?(?:movie|tv)/([A-Za-z0-9_-]+)(?:/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+))?/?$",
    re.I)
# Vidrift sits behind Cloudflare: a UA-only fetch (and even UA + Referer,
# the old production header set) answers 403. The embed page answers 200
# only with the full Chrome header set below — measured live 2026-11-23
# (Playwright capture + stdlib re-proof, movie 1241982). Two traps:
# (a) Accept-Encoding must NOT include `br` — stdlib has no Brotli
# decoder, so a Brotli body would come back as unreadable bytes;
# (b) the orion master lives on the same host, so the Range probe needs
# the same headers (plus Referer). /api/source stays browser-only (403
# from stdlib even with XHR headers); the stdlib route is orion only.
VIDRIFT_EMBED_REFERER = "https://embed.vidrift.net/"
VIDRIFT_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
              "image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "sec-ch-ua": '"Chromium";v="122", "Not(A:Brand";v="24", "Google Chrome";v="122"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
    "Upgrade-Insecure-Requests": "1",
}
IQSMART_HOST_RE = re.compile(r"(?:^|\.)iqsmartgames\.com$", re.I)
IQSMART_CONTENT_RE = re.compile(
    r"^/embed/(?:movie|tv)/([A-Za-z0-9_-]+)(?:/([0-9]+)/([0-9]+))?/?$",
    re.I)
# theneozen (netcap multimovies §5, verified live 2026-12-09): the same
# file-index family as iqsmart on its own pair of hosts — the streams
# host serves the embed page + /mymovieapi + /myseriesapi, the pro host
# serves /evid/<fileslug> (302 to a minted /svid/<token>), the player
# page, /embedhelper2.php and /embeds/check_st_strm.php. The key in the
# embed URL is part of the link, never printed or shared separately.
THENEOZEN_HOST_RE = re.compile(r"(?:^|\.)theneozen\.com$", re.I)
THENEOZEN_CONTENT_RE = re.compile(
    r"^/embed/(?:movie|tv)/([A-Za-z0-9_-]+)(?:/([0-9]+)/([0-9]+))?/?$",
    re.I)
THENEOZEN_STREAMS_HOST = "streams.theneozen.com"
THENEOZEN_PRO_HOST = "pro.theneozen.com"
FILMU_HOST_RE = re.compile(r"(?:^|\.)(?:filmu\.in|vidly\.pro)$", re.I)
FILMU_CONTENT_RE = re.compile(
    r"^/(?:embed/)?(?:movie|tv)/([A-Za-z0-9_-]+)(?:/([0-9]+)/([0-9]+))?/?$",
    re.I)
CINEVERSE_HOST_RE = re.compile(r"(?:^|\.)(?:modiplay\.xyz|cineverse\.[a-z]+)$", re.I)
CINEVERSE_CONTENT_RE = re.compile(
    r"^/embed/tmdb/(?:movie|tv)/?$",
    re.I)
# The proxy's current shape (measured 2026-11-13): a wrapper page carrying an
# <iframe> to the vidrift embed instead of a directSrc. Only a vidrift iframe
# chains through unwrap_vidrift; any other iframe is not a stream offer.
CINEVERSE_VIDRIFT_IFRAME_RE = re.compile(
    r"""<iframe\b[^>]*\bsrc\s*=\s*["'](https?://embed\.vidrift\.net/embed/(?:movie|tv)/[^"'\s<>]+)["']""",
    re.I)
# Doodstream (dood): the stored rows are doodstream.com/d/<id>; the chain runs
# from the /e/<id> embed page, which the host itself redirects to its current
# brand host (playmogo.com, measured 2026-11-13). The mirror set is the hosts
# the service has published under; the pass_md5 step always runs against the
# host the embed fetch actually landed on, so a future rename needs no edit.
# 2026-12-09: dood.wf and dood.ws 301 to playmogo.com (live probe from the
# VM) — they are Dood brand hosts. doodrive.com (403), doods.pro and dood.re
# (connection reset) and dood.work (DNS does not resolve) were NOT added:
# none of them proved a redirect to the brand host.
DOODSTREAM_HOST_RE = re.compile(
    r"(?:^|\.)(?:doodstream\.com|dood\.(?:watch|pm|to|la|so|li|sh|yt|wf|ws)|playmogo\.com|dooood\.com)$",
    re.I)
DOODSTREAM_CONTENT_RE = re.compile(r"^/(?:e|d)/([A-Za-z0-9]+)/?$", re.I)
# The host's own words for a deleted file, served with HTTP 200 (measured
# 2026-11-13): a page that says this is a dead file, not an unpacking failure.
DOODSTREAM_REMOVED_RE = re.compile(
    r"The resource you are looking for has been removed", re.I)
# The embed page's hand-off to the direct URL, in either published form: a
# `pass_md5` assignment or a literal /pass_md5/<token> URL. The token is a
# bare alphanumeric string (no shorter than 16 characters, measured against
# the documented CloudStream/JDownloader chain — no live file was found in
# the 2026-11-13 sample to read the literal shape from, so both forms match).
DOODSTREAM_PASS_MD5_RE = re.compile(
    r"""pass_md5["']?\s*[:=]\s*["']([A-Za-z0-9]{16,})["']|/pass_md5/([A-Za-z0-9]{16,})""",
    re.I)
VIDOUT_HOST_RE = re.compile(r"(?:^|\.)vidout\.pages\.dev$", re.I)
# Two page shapes live in the catalog: /movie/<imdb> and /tv/<imdb>/<s>/<e>
# (IMDb id, plain season/episode), and /tv/<tmdb>/s<s>/e<e> (TMDB id,
# s/e-prefixed season/episode). The id is tt-prefixed for IMDb, bare digits
# for TMDB.
VIDOUT_CONTENT_RE = re.compile(
    r"^/(movie|tv)/((?:tt\d+)|[0-9]+)(?:/s?([0-9]+)/e?([0-9]+))?/?$",
    re.I)
# Vidout resolves through a public TMDB lookup + a public GitHub API (see
# unwrap_vidout): the vidout page URL carries only the IMDb id, so the
# resolver maps it to a TMDB id first, then to the master.txt URL.
WECOLLEGE_FIND_URL = "https://db.wecollege.net/3/find/{imdb}?external_source=imdb_id"
VIDOUT_API_BASE = ("https://raw.githubusercontent.com/Watchout2025/api/"
                   "refs/heads/main/hls")
VIDBOLT_DEFAULT_EXPIRY_SECONDS = 14400  # 4 hours conservative cache window
# Vidbolt fetch budget (2026-11-23, press-timing lane): the live press path
# has no resolve deadline — `resolve_live_source` only ever passes a
# deadline to failover siblings, never to the primary copy — so one
# vidbolt resolve ran 69 s and then 404'd. The two fetches in
# `unwrap_vidbolt` used `http_request`'s defaults (25 s x up to 4 attempts
# each, ~200 s worst for the chain). A JSON API call and a Range probe of
# a small HLS playlist need nothing like that: 10 s x 2 attempts each
# bounds the whole chain near 40 s worst case, inside nginx's 60 s read
# timeout, while a healthy vidbolt answers in ~1 s. The press-path
# deadline itself (bound the ANSWER, let the resolve finish and bank) is
# still owed as a follow-up; this cap is the unbounded piece it replaces
# for the observed host.
VIDBOLT_FETCH_TIMEOUT_SECONDS = 10.0
VIDBOLT_FETCH_RETRIES = 1

# uploadflix (Session 104b, verified live 2026-11-08): a generic XFS file
# host. The file page (dl.uploadflix.com/<id> 302s to 1uploadflix.net/f/<id>)
# already carries the download2 form AND the storage-host dllink anchor, so
# the common path is one GET + one Range probe; the download1/download2 form
# POSTs are the fallback for a page that shows the form first. The dllink
# lives on a storage host with a self-signed certificate (curl -k / an
# unverified SSL context is the only way the probe succeeds), and its token
# rotates on every page load — the link is a result of this call, never
# stored durably, and the resolver re-unwraps on every press.
UPLOADFLIX_HOST_RE = re.compile(r"(?:^|\.)(?:dl\.uploadflix\.com|1uploadflix\.net)$", re.I)
UPLOADFLIX_FORM_RE = re.compile(
    r"""<form\b[^>]*>(?P<body>.*?)</form>""", re.I | re.S)
UPLOADFLIX_INPUT_RE = re.compile(
    r"""<input\b[^>]*?\bname\s*=\s*["'](?P<name>[^"']+)["'][^>]*?(?:\bvalue\s*=\s*["'](?P<value>[^"']*)["'])?""",
    re.I)
# The dllink anchor: an href on a host other than the file host, path /d/<long
# token>/<filename>. The filename carries spaces unencoded in the href, so the
# value is read whole (single- or double-quoted) and quoted before requesting.
UPLOADFLIX_DLLINK_RE = re.compile(
    r"""href\s*=\s*["'](?P<url>https?://[^"'\s<>]+/d/[A-Za-z0-9_-]{20,}/[^"']*)["']""",
    re.I)
UPLOADFLIX_VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m3u8")

# 1xplayer (Session 104b, verified live 2026-11-08): the play page carries
# `let p3 = {"file":"~<per-load>", "key":"<64-char per-load>", ...}` and the
# player POSTs /playlist/<file-minus-~>.txt with X-CSRF-TOKEN = key, which
# answers a single signed master URL. The master, its variants and its
# segments are signed to the requesting IP with a ~2h expiry AND gated on
# Referer: the play page — a bare master GET 404s, with the Referer it
# answers 200 #EXTM3U with 4 variants. The resolver MUST re-resolve per
# play and NEVER cache the master URL. The `file`/`key` values are per-load
# and the play host rotates (vd.1xplayer.com -> geoxe446syt.com, streams on
# salov447hev.com), so nothing about the host is pinned.
XPLAYER_HOST_RE = re.compile(r"(?:^|\.)(?:vd\.)?1xplayer\.com$", re.I)
XPLAYER_FILE_RE = re.compile(r'''"file"\s*:\s*"([^"]+)"''')
XPLAYER_KEY_RE = re.compile(r'''"key"\s*:\s*"([^"]+)"''')
XPLAYER_MASTER_EXPIRY_RE = re.compile(r":(\d{10}):")
XPLAYER_VARIANT_RE = re.compile(
    r"""#EXT-X-STREAM-INF:[^\n]*RESOLUTION=\d+x(\d+)[^\n]*\n([^\n#][^\n]*)""")
XPLAYER_SEGMENT_RE = re.compile(r"""^([^\n#][^\n]*?\.ts(?:\?[^\n\s]*)?)\s*$""", re.M)

# MovieBox (Session 104b, verified live 2026-11-08; chain re-proven
# 2026-12-09 by the netcap rollout, themoviebox + themoviebox-play runs):
# themoviebox.xyz and 123moviesfree.club are the same MovieBox frontend on
# the shared aoneroom backend. The playable route is the signed PLAY API,
# not the page HTML: GET the detail API for the numeric subjectId, then GET
# /wefeed-h5api-bff/subject/play with Referer = the /movies/ player-page
# URL — the same call from /detail/ (or with no Referer) returns
# streams:[] even with session cookies, and plain HTTP with NO cookies at
# all returns the streams when the Referer is the /movies/ URL, so the
# Referer is the discriminator and no cookie jar is needed. The play
# answer carries streams[] (MP4 on bcdnxw.hakunaymatata.com, /bt/ for
# 360/480, /cms/ for 1080, each with resolution/size/duration/codecName
# h264 and a per-call sign+t query), freeNum, limited, hasResource and
# hls:[]; DASH entries are vipLocked and need an Edge-Cache-Cookie +
# X-MB-Token, so they are never taken. The play and download endpoints
# DISAGREE about 1080p and the disagreement flips per session: the
# netcap browser capture had play-1080p vipLocked with an empty URL, while
# a plain curl replay the same day had play-1080p vipLocked:false with a
# URL that Range-probed 206 (video/mp4, 2.2 GB) — and the download
# endpoint on that same title still said 1080p vipLocked with an empty
# URL. So the client trusts the play endpoint's own flags (vipLocked +
# URL present) and lets the Range probe decide, falling through to the
# next free tier when the top tier refuses; it never hardcodes a 480p
# cap and never serves a tier the play endpoint locked. The download
# endpoint (/subject/download, same Referer) is the captions + download
# source: downloads[] (resolution singular, 360/480 free, 1080 vipLocked
# with an empty URL) and captions[] (SRT per language). A stream may
# carry a signCookie + signHeaderKey in a browser session (absent from a
# plain curl replay); the client records only their presence, never the
# value, and the Range probe needs Referer only. Signed MP4 URLs are
# re-minted per press and never stored. NEVER probe a signed URL with
# HEAD (the CDN answers 429) — GET Range only, ~4 s apart.
MOVIEBOX_HOST_RE = re.compile(
    r"(?:^|\.)(?:themoviebox\.xyz|123moviesfree\.club)$", re.I)
MOVIEBOX_DETAIL_RE = re.compile(
    r"^/(?:detail|movies)/([^/?#]+)", re.I)

# Castle (bulwik.com, Session newsites-batch1, verified live 2026-11-10):
# a movie/series page ships a signed tlnob HLS master in its JSON-LD.
# The signature lives ~3h from minting and the page itself may be
# CDN-cached with an already-expired signature, so the stored final_url is
# never served — unwrap_castle re-extracts a fresh signature from the live
# page on every press. The URL is JSON-escaped in the page (\\u0026 for &)
# and must be unescaped before use: a truncated URL (no expire param) 403s.
# The playlist answers 200/206 with a real #EXTM3U to a plain GET, with or
# without Referer, so the Range probe needs no special headers.
CASTLE_HOST_RE = re.compile(r"(?:^|\.)bulwik\.com$", re.I)
CASTLE_PAGE_RE = re.compile(r"^/(?:movie|series)/[^/?#]+/\d+", re.I)
CASTLE_M3U8_RE = re.compile(
    # Two tlnob hosts serve the signed master: img01 (index_401) and
    # img1 (index_365) — the img1 form serves ~30% of titles (measured
    # 2026-11-10); the old img01-only pattern missed all of them.
    r"https://img0?1\.tlnob\.com/video/[^\s\"'<>]+", re.I)
CASTLE_EXPIRE_RE = re.compile(r"[?&]expire=(\d+)")

# gofile (Session 103, verified live 2026-11-08): the real website token is
# generated client-side as sha256(UA :: language :: accountToken ::
# 4h-window :: salt), salt embedded in gofile.io/dist/js/wt.obf.js. The
# static token in config.js is a decoy and the token must travel in the
# X-Website-Token HEADER — the query-param form still answers
# error-notPremium. The salt rotates (Mar-Aug 2026 rotations on record);
# the value below is the one verified live 2026-11-08, and a persistent
# error-notPremium means it rotated and this constant needs updating.
# The UA hashed into the token MUST be the UA sent on the request, so gofile
# has its own UA string (Windows Chrome/126, the reference client's), not
# this module's Linux one.
GOFILE_API = "https://api.gofile.io"
GOFILE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
GOFILE_LANGUAGE = "en-US"
GOFILE_WT_SALT = "12af056dacea0b"
GOFILE_WT_WINDOW_SECONDS = 14400  # 4-hour rotating window
GOFILE_TIMEOUT = 10
GOFILE_ID_RE = re.compile(r"(?:gofile\.io/(?:d/)?)([A-Za-z0-9]+)", re.I)
GOFILE_VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".m3u8", ".mov", ".avi")

# streamtape (Session 103, verified live 2026-11-08): the embed page carries
# three hidden link divs and a script that REBUILDS two of them with string
# surgery. The raw `#ideoooolink` div is a decoy — its id is wrong and the
# URL it names answers {"status":500}. The `#norobotlink` (and
# `#captchalink`) rebuilds evaluate to the true signed get_video URL, which
# answers 206 video/mp4 on a bare Range probe. Only those two are read,
# plus the `#robotlink` rebuild as a last resort — a live page (2026-12-09)
# carried only `#botlink`/`#robotlink` rebuilds and no norobotlink line, so
# without the robotlink fallback the resolver finds nothing there.
STREAMTAPE_LINK_RE = re.compile(
    r"""getElementById\('(\w+link)'\)\.innerHTML\s*=\s*'([^']*)'\s*\+\s*\(?'([^']*)'\)"""
    r"""\.substring\((\d+)\)(?:\.substring\((\d+)\))?""")

# Packer video hosts of the streamwish family (Session 103, verified live
# 2026-11-08 on watch-online.mom, service "stream"): one GET of the embed
# page, unpack the P.A.C.K.E.R. block with the repo's own unpacker, read the
# HLS master out of the decoded JS. `hls2` is the absolute master.m3u8;
# `hls4` is a bare path that is rebuilt against the embed host (streamflix
# v1.7.117: domainless hls4 links are always rebuilt). The media probe must
# carry Referer: the embed URL — the host 403s without it.
# Streamwish via vibuxer (HAR 2026-11-13, hglink.to/g70gj3eith1c) publishes
# a third source, `hls3`, an absolute master.txt, and the player's own setup
# prefers `links.hls4 || links.hls3 || links.hls2` — that order is what
# unwrap_streamwish follows. `qualityLabels` carries the band
# ({"1361":"720p"} on the captured page).
PACKER_HLS2_RE = re.compile(r'"hls2"\s*:\s*"([^"]+)"')
PACKER_HLS3_RE = re.compile(r'"hls3"\s*:\s*"([^"]+)"')
PACKER_HLS4_RE = re.compile(r'"hls4"\s*:\s*"([^"]+)"')
PACKER_FILE_RE = re.compile(r'''(?:"file"|\bfile)\s*:\s*"([^"]+)"''')
#: Lulustream's jwplayer setup spells the key bare (`file:"https://…"`),
#: not quoted — the quoted-only form missed the lplaygo master entirely
#: (2026-12-09: `unwrap_packer_hls` returned "no hls2 / hls4 / file URL"
#: on the real page). The bare alternative is word-boundary anchored so
#: a longer key ending in "file" (e.g. `profile`) never matches.
PACKER_QUALITY_LABEL_RE = re.compile(
    r"""qualityLabels['"]?\s*:\s*\{\s*"[^"]+"\s*:\s*"([^"]+)\"""")

# AnimaHD's own player page. It is not an iframe and it is not a JS puzzle: the
# page's script is `const targetStreamUrl = "<literal>"; …
# window.location.replace(targetStreamUrl)`, so the destination is in the HTML
# and a server-side fetch can follow it. Measured on 2026-10-28 on two
# different files: the secure host NAME varies per file (`theultimateanimehub`
# and `animeepisodesandmore` were both served), so it is read out of the page
# every time and never stored or pinned — only the player URL is durable.
ANIMAHD_HOST_RE = re.compile(r"(?:^|\.)animahd\.com$", re.I)
ANIMAHD_PLAYER_PATH_RE = re.compile(r"^/player/?$", re.I)
# The secure host's label rotates per load — and so does its TLD. Measured
# 2026-12-09 on the same player URL: one load answered
# `animefansviewingzone.animahd.fun`, another `animewatchinghubonline.
# animahd.online`. The pattern therefore matches any TLD and the whole host
# is copied out of the page; only the `?id=<file id>` shape is structural.
ANIMAHD_TARGET_RE = re.compile(
    r"""["']https://((?:[A-Za-z0-9-]+\.)+animahd\.[A-Za-z]{2,24})/\?id=([A-Za-z0-9_-]{6,})["']""",
    re.I)
# The secure page's own media tag: <video id="player" …><source src="…workers.dev/
# ?eid=…&token=…&v=0&ext=.mp4">. One per page (measured), and its `src` is about
# 2,900 characters long, which is why the value is captured rather than counted.
ANIMAHD_SOURCE_RE = re.compile(
    r"""<source\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.I | re.S)
# The byte host is Cloudflare Workers under `animahdNNN.workers.dev`, but the
# name is the deployer's choice, so the guard is structural: an https URL whose
# host ends in `workers.dev` and whose query carries `eid` and `token`.
ANIMAHD_WORKER_RE = re.compile(r"(?:^|\.)workers\.dev$", re.I)
# The page's own words for "Google's per-file quota is spent, so the file is not
# playing right now". The branch is client-side, so its presence alone does not
# make the `<source>` a lie — it just names why a probe may fail.
ANIMAHD_LOCKED_RE = re.compile(r"Stream Locked by Google|API limit has been reached", re.I)
# The secure page's subtitle/audio manifest: `const tracksManifestUrl =
# 'https://<host>.animahd.fun/?action=gdrive_tracks&eid=…&token=…&burner=…
# &v=0'`. The manifest is a JSON document `{"subtitles": […],
# "audio_tracks": […]}` — the only place subtitles exist on this host: the
# secure page carries no <track> tags and no subtitle text of its own.
# Measured 2026-12-09 on one live episode: the endpoint answers 200
# application/json, but both lists came back empty, so the per-entry field
# names are unproven on a non-empty sample and `animahd_track_entries`
# reads them defensively.
ANIMAHD_TRACKS_RE = re.compile(
    r"""tracksManifestUrl\s*=\s*["']([^"']+)["']""", re.I)
# `token` regenerates on every load of the secure page (`eid` stayed put). A URL
# minted at 17:16 still answered 206 at 17:48, so the window is at least ~32
# minutes and nobody has measured its ceiling: 1800 is what this module claims,
# deliberately shorter than the shortest observation.
ANIMAHD_TOKEN_SECONDS = 1800
# Measured from the live host's own header on a 206 response, twice. The URL ends
# in `ext=.mp4` and the bytes are EBML, so the extension is the least trustworthy
# statement on the page and the mime here comes from the response, not the name.
ANIMAHD_MIME = "video/x-matroska"


# ---------------------------------------------------------------------------
# Fetch seams — one primitive, so tests can drive the real bodies offline
# ---------------------------------------------------------------------------

# Let's Encrypt "Y" hierarchy bundle (2026-12-08, uploadever fix): the
# intermediates YE1/YR1 plus the cross-signed roots Root YE (by ISRG Root
# X2) and Root YR (by ISRG Root X1). The uploadever.in leaf is signed by
# YE1, whose chain runs leaf <- YE1 <- Root YE <- ISRG Root X2; the server
# sends only leaf + YE1, and Root YE is not yet in the system CA store, so
# the default context fails it with "unable to get local issuer
# certificate" (verify code 20). Loading this bundle as additional trust
# anchors (it ADDS to the system store, never replaces it) makes the
# chain verify. Source: https://letsencrypt.org/certs/gen-y/ (public
# certificates, not secrets). Valid until 2028-09-02; if LE rotates the
# hierarchy, refresh this file from the same page.
_LE_Y_CHAIN_PEM = Path(__file__).resolve().parent / "certs" / "le-y-chain.pem"


def _build_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    try:
        context.load_verify_locations(cafile=str(_LE_Y_CHAIN_PEM))
    except Exception:
        # The bundle is a best-effort addition: the system store alone
        # still verifies the hosts it already covered.
        pass
    return context


class _StopRedirect(urllib.request.HTTPRedirectHandler):
    """Keeps a redirect visible as a verdict instead of silently following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENERS = {}


def _build_openers(context: ssl.SSLContext | None = None):
    """
    (follow-opener, no-follow-opener), cached per context.

    The key is the context object itself, not `id()` of it: a recycled address
    would otherwise hand back openers built for a certificate store that no
    longer exists.
    """
    context = context or _build_ssl_context()
    # The cache key carries the proxy setting, so a process that gains
    # (or loses) RADD_WARP_PROXY builds a fresh opener instead of
    # reusing one built for the other egress.
    proxy = _warp_proxy.proxy_url()
    key = (context, proxy)
    cached = _OPENERS.get(key)
    if cached is not None:
        return cached
    https = urllib.request.HTTPSHandler(context=context)
    handlers = [https]
    _ph = _warp_proxy.urllib_proxy_handler()
    if _ph is not None:
        handlers.append(_ph)
    built = (urllib.request.build_opener(*handlers),
             urllib.request.build_opener(*handlers, _StopRedirect()))
    _OPENERS[key] = built
    return built


_SSL_CONTEXT = _build_ssl_context()
_FOLLOW, _NO_FOLLOW = _build_openers(_SSL_CONTEXT)


#: ALPN-enabled twin of _SSL_CONTEXT (upbolt, 2026-12-09): Cloudflare's
#: "Just a moment" challenge 403s a ClientHello that carries no ALPN
#: extension — measured on upbolt.to, same headers/IP/URL: stock urllib
#: (ALPN http/1.1) answers 200 while the pool's ALPN-less hello answers
#: 403. The stock handler sets ALPN; this context matches it, so a host
#: that gates on ALPN can be fetched through the repo's own urllib
#: transport instead of the pool. Other resolvers keep _SSL_CONTEXT.
def _build_alpn_context() -> ssl.SSLContext:
    context = _build_ssl_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


_ALPN_CONTEXT = _build_alpn_context()


def _open(request: urllib.request.Request, timeout: float = DEFAULT_TIMEOUT,
          follow: bool = True, context: ssl.SSLContext | None = None):
    """The only socket call in this module; everything above it is testable."""
    # Re-derived per call (cached by _build_openers) so a proxy setting
    # that changes after import is honoured instead of the import-time one.
    _follow, _no_follow = _build_openers(context or _SSL_CONTEXT)
    opener = _follow if follow else _no_follow
    return opener.open(request, timeout=timeout)


#: Transport retries for ``http_request`` (Session 126 follow-up). The
#: MovieBox edge resets ~2 of 3 handshakes from this host, so a single
#: attempt succeeds about a third of the time and the first TLS reset
#: used to surface at press time as an "unknown" verdict on a title whose
#: streams exist (proven by re-probe: 8/9 series rows active on retry).
#: The importer retries the same edge 6x for bulk harvest; the press path
#: is latency-bounded, so this defaults to 3 (4 attempts, ~80% first-pass
#: success on a 1/3-per-attempt edge). Only transport failures (status 0)
#: are retried — an HTTP answer is evidence about the URL and returns at
#: once, exactly as before.
TRANSPORT_RETRIES = 3

#: Retries after a transport TIMEOUT (API-14, 2026-11-24). A timeout is
#: not a reset: the host stayed silent for the whole timeout, so paying
#: it again buys the same silence — the latency audit's filmu cold
#: 15.9 s was 2x 12.5 s timeouts for a dead verdict, and mixdrop's 51.7 s
#: tail was 4x 12.5 s. A timeout fails fast after ``TIMEOUT_RETRIES``
#: further attempts (0 = the first timeout is the verdict). Resets,
#: refusals and DNS failures are NOT timeouts and keep TRANSPORT_RETRIES.
TIMEOUT_RETRIES = 0


def _is_timeout(exc: BaseException) -> bool:
    """True when ``exc`` is a transport timeout, not a reset/refusal.

    ``socket.timeout`` is ``TimeoutError`` since 3.10; urllib wraps the
    socket error in a ``URLError`` whose ``reason`` carries it. A
    ``ConnectionResetError`` / refused connection / DNS failure answers
    False here and keeps the retry budget — only silence fails fast.
    (``fast_fetch._is_timeout`` is the twin for the ``http_get`` path.)
    """
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, TimeoutError):
        return True
    text = str(reason if reason is not None else exc).lower()
    return "timed out" in text or "timeout" in text


#: Consecutive transport timeouts on one host that trip the fail-fast
#: breaker (API-14, 2026-11-24): after the 2nd consecutive timeout the
#: host is skipped without a socket call until the cooldown lapses, so a
#: dead host stops eating a full timeout on every press (filmu's 2nd
#: press in a row, mixdrop's tail sample). Any HTTP answer — even a 403
#: — resets the count: an answer is evidence the host is alive, and the
#: breaker must never outlive the outage it measured.
HOST_TIMEOUT_CONSECUTIVE = 2
HOST_TIMEOUT_COOLDOWN_SECONDS = 120.0
_HOST_TIMEOUTS: dict[str, tuple[int, float]] = {}
_HOST_TIMEOUTS_LOCK = threading.Lock()


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except Exception:
        return ""


def _host_timeout_blocked(url: str, *, now: float | None = None) -> bool:
    """True when ``url``'s host tripped the timeout breaker recently."""
    host = _host_of(url)
    if not host:
        return False
    with _HOST_TIMEOUTS_LOCK:
        state = _HOST_TIMEOUTS.get(host)
    if state is None:
        return False
    count, last = state
    moment = time.monotonic() if now is None else now
    return (count >= HOST_TIMEOUT_CONSECUTIVE
            and moment - last < HOST_TIMEOUT_COOLDOWN_SECONDS)


def _note_host_timeout(url: str, timed_out: bool,
                       *, now: float | None = None) -> None:
    """Record one outcome for ``url``'s host: a timeout counts up, any
    HTTP answer (or success) clears the count at once."""
    host = _host_of(url)
    if not host:
        return
    moment = time.monotonic() if now is None else now
    with _HOST_TIMEOUTS_LOCK:
        if timed_out:
            count, _last = _HOST_TIMEOUTS.get(host, (0, moment))
            _HOST_TIMEOUTS[host] = (count + 1, moment)
        else:
            _HOST_TIMEOUTS.pop(host, None)


def reset_host_timeout_state() -> None:
    """Drop the timeout-breaker state (tests; process-shutdown hygiene)."""
    with _HOST_TIMEOUTS_LOCK:
        _HOST_TIMEOUTS.clear()


def _http_request_urllib(url: str, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT,
                 method: str = "GET", follow: bool = True,
                 data: bytes | None = None,
                 transport_retries: int = TRANSPORT_RETRIES,
                 timeout_retries: int = TIMEOUT_RETRIES,
                 context: ssl.SSLContext | None = None):
    """
    (status, body, headers, final_url) for one request, via plain urllib.

    This is the transport ``http_request`` used before the keep-alive
    pool: it is still the transport for any URL that is not HTTP(S)
    with a hostname (no pool to talk to), and for a caller that opts
    into a timeout-retry budget (API-14, see below) — the pool does
    not take that budget, so the opt-in routes here.

    A redirect that was asked not to be followed comes back as its 3xx with the
    Location in `headers`; a transport failure comes back as status 0 with the
    reason in the body, because a resolver's job is to name what it saw.
    A transport failure (DNS, TLS reset, timeout, refused — the ``except
    Exception`` branch) is retried up to ``transport_retries`` times with a
    short backoff, because on this edge a reset says nothing about the URL.
    An HTTP answer, including a 429, is never retried.
    A TIMEOUT is the exception to the retry rule (API-14): the host stayed
    silent for the whole timeout, so it is retried at most
    ``timeout_retries`` times (default 0 — the first timeout is the
    verdict) instead of re-paying the timeout. After
    ``HOST_TIMEOUT_CONSECUTIVE`` consecutive timeouts the host is skipped
    without a socket call until ``HOST_TIMEOUT_COOLDOWN_SECONDS`` lapses.
    """
    timeout = _cap_fetch_timeout(timeout)
    fields = {"User-Agent": USER_AGENT}
    fields.update(headers or {})
    request = urllib.request.Request(url, headers=fields, method=method,
                                     data=data)
    if _host_timeout_blocked(url):
        return (0, "host timeout budget exhausted", {}, url)
    last: tuple = (0, "", {}, url)
    timeout_attempts = 0
    # The context rides along only when a caller asked for one, so the
    # default call keeps _open's old shape (its test doubles assert it).
    open_kwargs = {}
    if context is not None:
        open_kwargs["context"] = context
    for attempt in range(max(1, transport_retries + 1)):
        if attempt:
            time.sleep(0.25 + 0.15 * (attempt % 4))
        try:
            with _open(request, timeout=timeout, follow=follow,
                       **open_kwargs) as response:
                _note_host_timeout(url, False)
                return (int(response.status), response.read(PROBE_READ_BYTES),
                        {k.lower(): v for k, v in response.getheaders()},
                        response.geturl())
        except urllib.error.HTTPError as exc:
            _note_host_timeout(url, False)
            return (int(exc.code), exc.read(PROBE_READ_BYTES),
                    {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
                    url)
        except Exception as exc:                      # DNS, TLS, timeout, refused
            last = (0, str(exc), {}, url)
            if _is_timeout(exc):
                _note_host_timeout(url, True)
                timeout_attempts += 1
                if timeout_attempts > timeout_retries:
                    return last
                continue
    return last


def http_request(url: str, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT,
                 method: str = "GET", follow: bool = True,
                 data: bytes | None = None,
                 transport_retries: int = TRANSPORT_RETRIES,
                 timeout_retries: int = TIMEOUT_RETRIES):
    """
    (status, body, headers, final_url) for one request.

    A redirect that was asked not to be followed comes back as its 3xx with the
    Location in `headers`; a transport failure comes back as status 0 with the
    reason in the body, because a resolver's job is to name what it saw.
    A transport failure (DNS, TLS, timeout, refused — the ``except
    Exception`` branch) is retried up to ``transport_retries`` times with a
    short backoff, because on this edge a reset says nothing about the URL.
    An HTTP answer, including a 429, is never retried.

    Keep-alive (2026-11-23, latency-audit fix 3): HTTP(S) requests run
    over the shared per-host ``http.client`` pool (``_KEEPALIVE``)
    instead of a fresh urllib connection per call, so a multi-hop
    resolve stops paying a TLS + TCP handshake per hop (audit: fastdl
    5.0 -> 3.0 s, 1xplayer 5.1 -> 2.5 s, voe 3.1 -> 1.4 s cold). A dead
    pooled connection is dropped and the request retried on a fresh
    one. The pool tunnels through the WARP proxy exactly like the
    urllib openers, so the egress is unchanged. Non-HTTP(S) URLs fall
    back to ``_http_request_urllib``.
    """
    parts = urllib.parse.urlsplit(url or "")
    if timeout_retries != TIMEOUT_RETRIES:
        # Opt-in timeout-retry budget (API-14): the pool does not take
        # a timeout_retries budget, so route to the urllib transport
        # that implements it.
        return _http_request_urllib(url, headers=headers, timeout=timeout,
                                    method=method, follow=follow, data=data,
                                    transport_retries=transport_retries,
                                    timeout_retries=timeout_retries)
    timeout = _cap_fetch_timeout(timeout)
    if parts.scheme in ("http", "https") and parts.hostname:
        return _KEEPALIVE.fetch(url, headers=headers, timeout=timeout,
                                method=method, follow=follow, data=data,
                                transport_retries=transport_retries)
    return _http_request_urllib(url, headers=headers, timeout=timeout,
                                method=method, follow=follow, data=data,
                                transport_retries=transport_retries,
                                timeout_retries=timeout_retries)


#: Bound on the HubCloud keep-alive pool (2026-11-23, one-round refresh):
#: one connection per (scheme, host, port) the resolver is talking to
#: right now — drive page, gamerxyt, and the byte endpoints its Range
#: probes knock on. Eight covers a full gamerxyt page (drive + gamerxyt
#: + FSLv2 + FSL + PixelServer + 10Gbps + ZipDisk + one spare) without
#: holding a connection per host in the catalog. Past the bound the
#: least-recently-used connection is closed and dropped.
KEEPALIVE_MAX_CONNECTIONS = 8

#: Bound on the redirects KeepAliveFetch follows for one fetch
#: (2026-11-23, keep-alive in http_request): urllib follows up to 10,
#: so the pool matches it — otherwise http_request would answer 3xx
#: where it used to answer the final page.
KEEPALIVE_MAX_REDIRECTS = 10


class KeepAliveFetch:
    """``http_request``-shaped fetch over reused ``http.client`` connections.

    One connection per (scheme, host, port), created lazily through
    ``warp_proxy.make_connection`` so a configured WARP proxy is
    tunnelled (CONNECT), exactly as the urllib openers are — the pool
    never bypasses the egress the process was told to use. A lock
    serialises use: ``http.client`` connections are not thread-safe,
    and the serve path is threaded.

    Measured 2026-11-23 (Oracle VM egress, ``hubcloud_fast.py`` probe3):
    three full HubCloud resolves cost 3.02 s on fresh urllib
    connections and 0.57 s on reused ones (5.3x); a warm resolve is
    0.02-0.04 s. The win is the TLS + TCP handshake the second GET
    stops paying, not a new endpoint — the 2-GET chain is forced.

    A dead connection (server closed it, reset, broken pipe, bad status
    line) is dropped and the request retried on a fresh connection —
    the connection was dead, not the server. A timeout is NOT retried
    (API-14): the host stayed silent for the whole timeout, so a fresh
    connection would re-pay it. Any other transport failure (DNS, TLS)
    is retried like ``http_request``'s, up to ``transport_retries``
    times with a short sleep (default 2, i.e. three attempts, as before
    — ``http_request`` passes its own budget through). An HTTP answer,
    including a 429, is never retried: it is evidence, not a transport
    failure. After two consecutive timeouts on one host the breaker
    skips the host without a socket call until its cooldown lapses
    (see ``_host_timeout_blocked``).
    """

    def __init__(self, connection_factory=None,
                 max_connections: int = KEEPALIVE_MAX_CONNECTIONS):
        self._factory = connection_factory or self._default_factory
        self._max = max(1, int(max_connections))
        self._conns: dict[tuple[str, int, bool], object] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _default_factory(host, port, https, timeout):
        return _warp_proxy.make_connection(host, port, https, timeout,
                                           context=_SSL_CONTEXT)

    @property
    def pooled_connections(self) -> int:
        """How many connections the pool currently holds (tests/diagnostics)."""
        with self._lock:
            return len(self._conns)

    def close(self) -> None:
        """Drop every pooled connection (tests; process-shutdown hygiene)."""
        with self._lock:
            conns, self._conns = self._conns, {}
        for conn in conns.values():
            try:
                conn.close()
            except Exception:
                pass

    def _drop_locked(self, key) -> None:
        conn = self._conns.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _conn_for_locked(self, key, timeout):
        conn = self._conns.get(key)
        if conn is not None:
            # Reused: most-recently-used again, so eviction below
            # drops the connection idle longest, not this one.
            self._conns[key] = self._conns.pop(key)
            return conn
        host, port, https = key
        conn = self._factory(host, port, https, timeout)
        if len(self._conns) >= self._max:
            self._drop_locked(next(iter(self._conns)))
        self._conns[key] = conn
        return conn

    def fetch(self, url, headers=None, timeout=DEFAULT_TIMEOUT,
              method="GET", follow=True, data=None,
              transport_retries: int = 2):
        """``(status, body, headers, final_url)``, ``http_request``'s shape.

        ``headers`` are lowercase-name in the answer, as ``http_request``
        returns them. ``body`` is bytes, capped at ``PROBE_READ_BYTES``
        like ``http_request``'s read; a longer body cannot be left
        half-read on a reusable connection, so that connection is
        dropped instead of poisoned for the next request.

        ``transport_retries`` is the retry budget after the first
        attempt, as in ``http_request`` (default 2: three attempts).
        Redirects follow urllib's shape: up to KEEPALIVE_MAX_REDIRECTS
        hops, and a POST becomes a GET on 301/302/303.
        """
        timeout = _cap_fetch_timeout(timeout)
        parts = urllib.parse.urlsplit(url or "")
        host = parts.hostname or ""
        if not host:
            return 0, "no host in URL", {}, url
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return 0, "unparsable port", {}, url
        fields = {"User-Agent": USER_AGENT}
        fields.update(headers or {})
        # A stored URL may carry raw non-ASCII (fast_probe hit this with
        # a curly quote in a filename) and http.client encodes the
        # request line as ASCII — percent-encode the target first.
        target = urllib.parse.quote(parts.path or "/", safe="/%")
        if parts.query:
            target += "?" + urllib.parse.quote(parts.query, safe="=&%")
        key = (host, port, parts.scheme == "https")
        current_url = url
        if _host_timeout_blocked(url):
            return 0, "host timeout budget exhausted", {}, url
        for _redirect in range(KEEPALIVE_MAX_REDIRECTS):
            status, body, resp_headers, error = 0, b"", {}, None
            for attempt in range(max(1, transport_retries + 1)):
                if attempt:
                    time.sleep(0.25 + 0.15 * (attempt % 4))
                with self._lock:
                    conn = self._conn_for_locked(key, timeout)
                    try:
                        conn.request(method, target, body=data,
                                     headers=fields)
                        resp = conn.getresponse()
                        raw = resp.read(PROBE_READ_BYTES + 1)
                        status = int(resp.status)
                        resp_headers = {k.lower(): v
                                        for k, v in resp.getheaders()}
                        error = None
                    except Exception as exc:  # dead conn, timeout, DNS, TLS
                        # The connection cannot be trusted for the next
                        # request — drop it and retry on a fresh one.
                        self._drop_locked(key)
                        error = exc
                        status = 0
                        if _is_timeout(exc):
                            # API-14: a timeout is the verdict, not a dead
                            # connection — the host stayed silent for the
                            # whole timeout, so no fresh connection re-pays
                            # it. (A dead pooled connection — reset, bad
                            # status line, broken pipe — is not a timeout
                            # and still retries below.)
                            break
                        continue
                    if len(raw) > PROBE_READ_BYTES:
                        # Over the cap: the unread tail would poison the
                        # connection, so drop it and keep the capped body.
                        self._drop_locked(key)
                        raw = raw[:PROBE_READ_BYTES]
                    body = raw
                    break
            if error is not None:
                if _is_timeout(error):
                    _note_host_timeout(current_url, True)
                return 0, str(error), {}, current_url
            _note_host_timeout(current_url, False)
            location = (resp_headers.get("location") or "").strip()
            if (follow and status in (301, 302, 303, 307, 308)
                    and location):
                nxt = urllib.parse.urljoin(current_url, location)
                nparts = urllib.parse.urlsplit(nxt)
                nhost = nparts.hostname or ""
                if not nhost:
                    return status, body, resp_headers, current_url
                try:
                    nport = (nparts.port
                             or (443 if nparts.scheme == "https" else 80))
                except ValueError:
                    return status, body, resp_headers, current_url
                if status == 303 or (status in (301, 302)
                                     and method == "POST"):
                    # urllib converts a POST to a GET on 301/302/303;
                    # 307/308 keep the method and the body.
                    method, data = "GET", None
                key = (nhost, nport, nparts.scheme == "https")
                target = urllib.parse.quote(nparts.path or "/", safe="/%")
                if nparts.query:
                    target += "?" + urllib.parse.quote(nparts.query,
                                                       safe="=&%")
                current_url = nxt
                continue
            return status, body, resp_headers, current_url
        return status, body, resp_headers, current_url


#: The process-wide HubCloud keep-alive pool (see KeepAliveFetch): one
#: pool per process, bounded, shared by every HubCloud resolve in it.
_KEEPALIVE = KeepAliveFetch()


def keepalive_fetch(url, headers=None, timeout=DEFAULT_TIMEOUT,
                    method="GET", follow=True, data=None,
                    transport_retries: int = 2):
    """``http_request``'s shape over the shared keep-alive pool."""
    return _KEEPALIVE.fetch(url, headers=headers, timeout=timeout,
                            method=method, follow=follow, data=data,
                            transport_retries=transport_retries)


def close_keepalive_pool():
    """Drop every pooled connection (tests; process-shutdown hygiene)."""
    _KEEPALIVE.close()


def _cookie_jar_fetch():
    """A fetch with the http_request return shape that keeps cookies.

    The XFS form flow is a session: the download2 POST is the same session
    the file page opened. Plain http_request is stateless, so a host that
    checks the session cookie would refuse the POST; the jar makes the
    flow match the browser's. One jar per call — nothing persists between
    unwraps.

    `follow=False` is honoured (the 3xx comes back with its Location in
    `headers` instead of being followed): the Joken chain needs to read
    the hop-1 302 Location without following it. Both openers share the
    one jar, so a cookie set on a no-follow hop is still carried on the
    next hop.
    """
    import http.cookiejar

    jar = http.cookiejar.CookieJar()
    _handlers = [urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
                 urllib.request.HTTPCookieProcessor(jar)]
    _ph = _warp_proxy.urllib_proxy_handler()
    if _ph is not None:
        _handlers.append(_ph)
    opener = urllib.request.build_opener(*_handlers)
    no_follow_opener = urllib.request.build_opener(*_handlers, _StopRedirect())

    def _fetch(url, headers=None, timeout=DEFAULT_TIMEOUT, method="GET",
               follow=True, data=None):
        fields = {"User-Agent": USER_AGENT}
        fields.update(headers or {})
        request = urllib.request.Request(url, headers=fields, method=method,
                                         data=data)
        timeout = _cap_fetch_timeout(timeout)
        _opener = opener if follow else no_follow_opener
        try:
            with _opener.open(request, timeout=timeout) as response:
                return (int(response.status), response.read(PROBE_READ_BYTES),
                        {k.lower(): v for k, v in response.getheaders()},
                        response.geturl())
        except urllib.error.HTTPError as exc:
            return (int(exc.code), exc.read(PROBE_READ_BYTES),
                    {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
                    url)
        except Exception as exc:                  # DNS, TLS, timeout, refused
            return 0, str(exc), {}, url

    return _fetch


# The uploadflix storage host (cloud.secure-storage.top:8080) serves a
# self-signed certificate: the default context fails the handshake and the
# probe would call a live file dead. This context is used ONLY for the Range
# probe of a dllink this module just extracted from the host's own page —
# never for a page fetch, never for a URL a caller supplied.
_UNVERIFIED_CONTEXT = ssl._create_unverified_context()


def _unverified_fetch(url, headers=None, timeout=DEFAULT_TIMEOUT,
                      method="GET", follow=True, data=None):
    """http_request's shape over the unverified context (see above)."""
    fields = {"User-Agent": USER_AGENT}
    fields.update(headers or {})
    request = urllib.request.Request(url, headers=fields, method=method,
                                     data=data)
    timeout = _cap_fetch_timeout(timeout)
    _handlers = [urllib.request.HTTPSHandler(context=_UNVERIFIED_CONTEXT)]
    _ph = _warp_proxy.urllib_proxy_handler()
    if _ph is not None:
        _handlers.append(_ph)
    opener = urllib.request.build_opener(*_handlers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return (int(response.status), response.read(PROBE_READ_BYTES),
                    {k.lower(): v for k, v in response.getheaders()},
                    response.geturl())
    except urllib.error.HTTPError as exc:
        return (int(exc.code), exc.read(PROBE_READ_BYTES),
                {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
                url)
    except Exception as exc:                      # DNS, TLS, timeout, refused
        return 0, str(exc), {}, url


# ---------------------------------------------------------------------------
# The packer — pure, no I/O
# ---------------------------------------------------------------------------

def to_base(value: int, base: int) -> str:
    """The packer's `i.toString(a)`: index 62 in base 62 is "10"."""
    if base < 2 or base > len(BASE_ALPHABET):
        raise ValueError(f"unsupported radix {base}")
    if value == 0:
        return BASE_ALPHABET[0]
    out = ""
    while value:
        value, rem = divmod(value, base)
        out = BASE_ALPHABET[rem] + out
    return out


def unpack_packed_js(payload: str, radix: int, count: int, keys: list[str]) -> str:
    """
    The Dean Edwards unpacker, faithful to the emitted script.

    Walks the indices highest-first and substitutes only whole words, so digits
    that arrive inside a replaced value are never re-read as an index. An empty
    key (the packer's spare slots) is skipped, exactly like the packer's
    `if(k[c])` test — and that skip is load-bearing, not tidiness: pkembed's
    `k[0]` is the empty string, and replacing `0` with it would silently erase
    every literal zero in the payload.
    """
    out = payload
    for index in range(min(count, len(keys)) - 1, -1, -1):
        key = keys[index]
        if not key:
            continue
        token = re.escape(to_base(index, radix))
        out = re.sub(rf"\b{token}\b", lambda _m, value=key: value, out)
    return out


def find_packed_config(html: str) -> str:
    """The unpacked script text, or "" when the page holds no recognisable packer."""
    match = PACKER_RE.search(html or "")
    if not match:
        return ""
    payload, radix, count, keylist = match.group(1), int(match.group(2)), int(match.group(3)), \
        match.group(4).split("|")
    return unpack_packed_js(JS_STRING_ESCAPE_RE.sub(r"\1", payload), radix, count, keylist)


def parse_mdcore(config: str) -> dict:
    """
    MDCore assignments -> a dict, plus the subtitle map if the host published one.

    Only fields that are literally present are returned; an absent `sublangs`
    stays absent rather than becoming an invented track list.
    """
    out: dict[str, object] = {}
    for name, value in MD_FIELD_RE.findall(config or ""):
        out[name] = value
    for name, literal in MD_ARRAY_RE.findall(config or ""):
        parsed = _parse_pair_array(literal)
        if parsed is not None:
            out[name] = parsed
    return out


def _parse_pair_array(literal: str) -> list[tuple[str, str]] | None:
    """
    `[["English","//h/en.vtt"], …]` -> the pairs, or None when the value is not a
    list of pairs.

    A field this module cannot read stays unread rather than becoming an
    invented subtitle track.
    """
    try:
        loaded = json.loads(literal)
    except json.JSONDecodeError:
        pairs = re.findall(r'\[\s*"([^"]*)"\s*,\s*"([^"]*)"', literal or "")
        return pairs or None
    if isinstance(loaded, list) and all(
            isinstance(item, list) and len(item) == 2 for item in loaded):
        return [(str(first), str(second)) for first, second in loaded]
    return None


def absolutize(url: str) -> str:
    """Protocol-relative -> https. The host's own config is always relative."""
    text = (url or "").strip()
    if text.startswith("//"):
        return "https:" + text
    return text


def _origin_of(url: str) -> str:
    """``scheme://host[:port]`` of a URL, or "" when it has no host."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except Exception:
        return ""
    if not parts.hostname:
        return ""
    origin = f"{parts.scheme or 'https'}://{parts.hostname}"
    if parts.port:
        origin += f":{parts.port}"
    return origin


# --- Protector filename match (2026-12-09) ---
# A protector page (linksddr / mobilejsr / linkskeep) holds whatever file was
# uploaded to it, not necessarily the post's title: the host re-crack audit
# (§10) unlocked one protector chain whose links were for a different title
# than the post that pointed at it. A protector resolver must therefore check
# the file's name against the post title before serving a mirror, and drop the
# mirror on a positive mismatch. A mirror with no filename at all is kept:
# only a proven mismatch drops one, never the absence of a name. The check is
# a correctness gate on what is served, not a display surface: anything that
# passes it still carries the post's is_18_plus flag exactly as before.
_PROTECTOR_MEDIA_EXTS = frozenset(
    {"mkv", "mp4", "avi", "mov", "webm", "m4v"}
)
#: Release tags stripped before comparing: quality, codec, container and
#: format words. A tag is dropped only while another word survives, so a work
#: actually titled with one of these words ("Cam", "1917") still compares on
#: it instead of comparing on nothing.
_PROTECTOR_TAG_WORDS = frozenset({
    "480p", "720p", "1080p", "2160p", "4320p", "4k", "8k",
    "hd", "hdts", "hdtc", "hdcam", "cam", "ts",
    "web", "dl", "webdl", "webrip", "hdrip", "brrip", "bluray",
    "dvdrip", "dvdscr", "hdtv", "hevc", "x264", "x265", "xvid", "avc",
    "10bit", "8bit", "12bit", "hdr", "hdr10", "dolby", "dts", "aac",
    "ac3", "truehd", "atmos", "ddp", "dd",
    "mkv", "mp4", "avi", "mov", "webm", "m4v",
    "proper", "repack", "remux", "extended", "unrated", "uncut",
    "multi", "dual", "audio", "hindi", "english", "esub", "msub",
    "sub", "dubbed", "org",
})
#: Articles and conjunctions carry no identity, so they are not required to
#: appear in the filename ("The Dark Knight" matches "Dark.Knight.2008").
_PROTECTOR_STOP_WORDS = frozenset({"the", "a", "an", "and", "of"})


def _protector_stripped(text: str) -> list[str]:
    """Words left after release tags, years and season/episode markers are
    removed. Empty when the text carried nothing but those markers."""
    tokens = re.sub(r"[^0-9a-z]+", " ", (text or "").lower()).split()
    tokens = [t for t in tokens if t not in _PROTECTOR_TAG_WORDS]
    tokens = [t for t in tokens if re.fullmatch(r"(?:19|20)\d{2}", t) is None]
    tokens = [
        t for t in tokens
        if re.fullmatch(r"s\d{1,2}(?:e\d{1,2})?|e\d{1,2}", t) is None
    ]
    return tokens


def _protector_words(text: str) -> list[str]:
    """Title/filename reduced to comparable words: lowercased, split on every
    non-alphanumeric, release tags / years / season-episode markers dropped.
    When stripping would leave nothing — a work actually titled with one of
    those words ("Cam", "1917") — the raw words are kept instead, so the work
    still compares on its own name rather than on nothing."""
    tokens = re.sub(r"[^0-9a-z]+", " ", (text or "").lower()).split()
    if not tokens:
        return []
    stripped = _protector_stripped(text)
    return stripped if stripped else tokens


def protector_filename_matches(post_title: str, filename: str) -> bool:
    """True when a protector mirror's filename is the post's title.

    Both sides are normalised the same way (case, punctuation, quality /
    codec / year / season tags stripped), then the title matches when every
    key word of the title appears in the filename, or when the title's words
    run together appear inside the filename's run-together words — the
    second arm is what survives hyphenation and glued compounds
    ("K-Pop" vs "KPop", "Ocean's" vs "Oceans"). A short title matches a
    filename containing it ("Dune" in "Dune.Part.Two..."), while a filename
    built from a different title's words does not match at all.
    """
    title_words = _protector_words(post_title)
    file_words = _protector_words(filename)
    if not title_words or not file_words:
        return False
    key_words = [w for w in title_words if w not in _PROTECTOR_STOP_WORDS]
    if not key_words:
        key_words = title_words
    file_set = set(file_words)
    if all(w in file_set for w in key_words):
        return True
    compact_title = "".join(title_words)
    compact_file = "".join(file_words)
    return len(compact_title) >= 4 and compact_title in compact_file


def protector_filename_from_url(url: str) -> str | None:
    """The filename a mirror URL itself carries, or None.

    Only a last path segment ending in a media extension counts: an id
    segment (hubcloud / gofile / voe) is not a filename, and treating one as
    a name would drop good mirrors on a mismatch that was never a title.
    """
    try:
        path = urllib.parse.urlsplit(url or "").path
    except Exception:
        return None
    segment = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    if not segment:
        return None
    ext = segment.rsplit(".", 1)[-1].lower() if "." in segment else ""
    if ext not in _PROTECTOR_MEDIA_EXTS:
        return None
    return segment


def protector_filename_from_label(text: str) -> str | None:
    """The filename a protector page's link text carries, or None.

    A label only counts when it names a media file (it carries a media
    extension word, e.g. "Blackwater 1080p BluRay mkv"); a host name or a
    bare action ("MegaUp", "Download 720p") is not a filename.
    """
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return None
    if not re.search(r"\b(?:mkv|mp4|avi|mov|webm|m4v)\b", cleaned, re.I):
        return None
    return cleaned


def filter_protector_mirrors(
    post_title: str | None, mirrors: list[dict], labels: dict | None = None
) -> list[dict]:
    """Drop protector mirrors whose filename positively mismatches the post
    title; keep everything else.

    ``labels`` optionally maps a mirror URL to the protector page's link text
    for it, so a filename printed as text (not carried in the URL) is still
    checked. A mirror with no filename from any source is kept, and with no
    post title the list is returned unchanged — the check only ever fires on
    a proven mismatch, never on missing evidence.
    """
    if not post_title or not mirrors:
        return list(mirrors)
    labels = labels or {}
    kept: list[dict] = []
    for mirror in mirrors:
        if not isinstance(mirror, dict):
            kept.append(mirror)
            continue
        url = mirror.get("final_url") or mirror.get("source_url") or ""
        filename = protector_filename_from_url(url)
        if filename is None:
            filename = protector_filename_from_label(
                labels.get(url) or labels.get(mirror.get("source_url") or "") or ""
            )
        if filename is None:
            filename = protector_filename_from_label(mirror.get("source_name") or "")
        # Only a filename that still carries title-like words can positively
        # mismatch: a name made of nothing but tags ("720p.mkv") proves
        # neither a match nor a different title, so it is kept.
        if (
            filename is not None
            and _protector_stripped(filename)
            and not protector_filename_matches(post_title, filename)
        ):
            continue
        kept.append(mirror)
    return kept


def expiry_from_url(url: str) -> tuple[int | None, int | None]:
    """
    (expires_at epoch seconds, seconds-from-now) for a query whose `e` is an
    ABSOLUTE timestamp — mxdrop's convention.

    Do not feed a pkembed URL here: its `e` is a lifetime (`43200`), and read as
    an epoch that is 1970, which would call a live file expired. Nine to eleven
    digits is what separates the two conventions, and each function rejects the
    other's shape rather than guessing.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    raw = (query.get("e") or query.get("expires") or query.get("exp") or [""])[0]
    if not re.fullmatch(r"\d{9,11}", raw or ""):
        return None, None
    expires_at = int(raw)
    return expires_at, expires_at - int(time.time())


def duration_expiry_from_url(url: str) -> tuple[int | None, int | None]:
    """
    (expires_at, seconds-from-now) for a query whose `s` is the issue epoch and
    whose `e` is a lifetime in seconds — pkembed's convention.

    Measured on the live host: `s` equalled the clock at unpack time
    (`s - now = 0`) and `e` was `43200`, so the window is `s + e - now`, twelve
    hours from issue. `v` (a view counter), `sp` and `i` (player settings) carry
    no expiry meaning and are ignored here.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    start = (query.get("s") or [""])[0]
    lifetime = (query.get("e") or [""])[0]
    if not re.fullmatch(r"\d{9,11}", start or ""):
        return None, None
    if not re.fullmatch(r"\d{1,7}", lifetime or ""):
        return None, None
    expires_at = int(start) + int(lifetime)
    return expires_at, expires_at - int(time.time())


def duration_param_expiry(url: str) -> tuple[int | None, int | None]:
    """
    (expires_at, seconds-from-now) for a query whose `e` is a bare lifetime
    in seconds — voe/stream's convention (`e=14400` = 4 h, `e=129600` = 36 h).

    `expiry_from_url` reads `e` as an ABSOLUTE epoch (9–11 digits) and
    `duration_expiry_from_url` needs an `s` issue epoch beside it, so a voe
    source carrying only the lifetime got (None, None) from both and its row
    banked a NULL expiry. This reads the lifetime on its own and counts it
    from now. The bound (< 10^6 s, ~11.5 days) is what separates a lifetime
    from an epoch: a 9-digit `e` is an epoch, not a duration, and
    `expiry_from_url` already owns that shape — so this helper only ever
    runs as the fallback after it returns (None, None).
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    raw = (query.get("e") or [""])[0]
    if not re.fullmatch(r"\d{1,6}", raw or ""):
        return None, None
    lifetime = int(raw)
    if lifetime <= 0:
        return None, None
    return int(time.time()) + lifetime, lifetime


def r2_presigned_expiry(url: str) -> tuple[int | None, int | None]:
    """
    (expires_at epoch seconds, seconds-from-now) for an R2/S3 presigned URL,
    else (None, None).

    The presigned form carries `X-Amz-Date` (the generation instant, UTC,
    `YYYYMMDDTHHMMSSZ`) and `X-Amz-Expires` (a LIFETIME in seconds, not an
    epoch — fresh FSL/FSLv2 mints measured 18000, five hours; the 28800
    rows belong to a different minting path, DOC-01 2026-11-24). Neither
    `expiry_from_url` (wants an epoch in `e`) nor `duration_expiry_from_url`
    (wants an `s` epoch) reads this shape, and each rejects the other's, so
    the presigned convention gets its own reader rather than a guess. A
    stripped or forged query returns (None, None): the signature is required
    and a URL without it is not a live file.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    date_raw = (query.get("X-Amz-Date") or [""])[0]
    lifetime_raw = (query.get("X-Amz-Expires") or [""])[0]
    if not date_raw or not lifetime_raw.isdigit():
        return None, None
    try:
        issued = datetime.strptime(date_raw, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None, None
    expires_at = int(issued) + int(lifetime_raw)
    return expires_at, expires_at - int(time.time())


def signature_params(url: str) -> dict:
    """
    Which signed query keys the endpoint carries, values masked.

    The parameter *names* are the diagnostic ("is this URL temporary?"); the
    tokens themselves are never returned, so a verdict can be logged or written
    into raw_meta without storing a credential-shaped string.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    return {name: "present" for name in sorted(query)
            if name in SIGNED_QUERY_KEYS}


# ---------------------------------------------------------------------------
# Recognition
# ---------------------------------------------------------------------------

def _matches(url: str, host_re, path_re) -> bool:
    parts = urllib.parse.urlsplit(absolutize(url))
    host = (parts.netloc or "").lower()
    if not host or not host_re.search(host):
        return False
    return bool(path_re.match(parts.path or "/"))


def is_mxdrop_embed(url: str) -> bool:
    return _matches(url, MXDROP_HOST_RE, MXDROP_CONTENT_RE)


def is_pkembed_embed(url: str) -> bool:
    return _matches(url, PKEMBED_HOST_RE, PKEMBED_CONTENT_RE)


def vidbolt_parse_url(url: str) -> dict | None:
    """
    Parse a Vidbolt embed or page URL into its content locator:
    returns {"type": "movie"|"tv", "tmdb_id": str, "season": str|None, "episode": str|None}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not VIDBOLT_HOST_RE.search(host):
        return None
    match = VIDBOLT_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    path_lower = (parts.path or "").lower()
    is_tv = "/tv/" in path_lower
    tmdb_id, season, episode = match.groups()
    return {
        "type": "tv" if is_tv else "movie",
        "tmdb_id": tmdb_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
    }


def is_vidbolt_embed(url: str) -> bool:
    return vidbolt_parse_url(url) is not None


def is_vibuxer_embed(url: str) -> bool:
    clean = (url or "").replace("\t", "").strip()
    return _matches(clean, VIBUXER_HOST_RE, VIBUXER_CONTENT_RE)


def is_hglink_loader(url: str) -> bool:
    """hglink.to/<id> — the streamwish loader page (819-byte JS redirect)."""
    clean = (url or "").replace("\t", "").strip()
    return _matches(clean, HGLINK_HOST_RE, HGLINK_ID_RE)


def streamwish_vibuxer_url(url: str) -> str:
    """
    The vibuxer.com page a streamwish URL resolves to, or "" when the URL
    is neither the hglink.to loader nor a bare-id vibuxer.com page.

    The loader preserves the id: hglink.to/<id> -> vibuxer.com/<id>.
    A vibuxer /e/<id> or /embed/<id> URL is unwrap_vibuxer's shape, not
    this chain's, so it is refused here rather than silently re-routed.
    """
    clean = (url or "").replace("\t", "").strip()
    if is_hglink_loader(clean):
        parts = urllib.parse.urlsplit(clean)
        ident = HGLINK_ID_RE.match(parts.path or "").group(1)
        return f"https://vibuxer.com/{ident}"
    if _matches(clean, VIBUXER_HOST_RE, STREAMWISH_VIBUXER_PATH_RE):
        parts = urllib.parse.urlsplit(clean)
        ident = STREAMWISH_VIBUXER_PATH_RE.match(parts.path or "").group(1)
        return f"https://vibuxer.com/{ident}"
    return ""


# StreamWish-family mirror services (coverage map 2026-11-23): the sb* /
# wish* / strwish labels, 11,391 rows, whose stored URLs carry the same
# P.A.C.K.E.R. embed shape as streamwish itself. The label is the mirror's
# first DNS label (sbbrisk -> sbbrisk.com, strwish -> strwish.com), so the
# same tuple doubles as the URL markers the dispatch matches on. Listed
# explicitly, in one place, so a future unrelated "sb…" label cannot be
# swept in by a prefix rule.
STREAMWISH_MIRROR_SERVICES = (
    "asnwish", "cdnwish", "flastwish", "flaswish", "hlswish", "jodwish",
    "obeywish", "playerwish", "sbanh", "sbbrisk", "sbchill", "sbface",
    "sbfast", "sbfull", "sbhight", "sblanh", "sblona", "sblongvu",
    "sbnet-mirror", "sbnetmirror", "sbrapid", "sbrity", "sbsonic",
    "sbspeed", "sbthe", "sfastwish", "strwish", "swdyu", "swhoi",
    "swishsrv", "wishfast", "wishonly",
)


def streamwish_loader_redirect(url: str) -> str:
    """
    The packer URL a StreamWish-family loader URL redirects to, or "".

    Measured live 2026-11-23: GET strwish.com/e/<id> returns the same
    819-byte "Loading..." shell + /main.js?v=1.1.9 as hglink.to (71,214 B,
    the same build), and running that main.js under node with a stubbed
    DOM sets location.href to https://niramirus.com/e/<same id>. The
    niramirus page is the classic packer embed (verified live the same
    day: 200, packed eval, the same title as the watch-online.mom copy
    of the same id). The redirect target is a property of the loader's
    current main.js, not of the id — if strwish rows start failing with
    "no packed config" on the niramirus URL, re-measure the hop before
    assuming the files are dead. Only strwish is mapped: the other
    mirrors were unreadable from this egress, so their hops are not
    guessed here.
    """
    clean = (url or "").replace("\t", "").strip()
    if _matches(clean, STRWISH_HOST_RE, STRWISH_EMBED_RE):
        parts = urllib.parse.urlsplit(clean)
        ident = STRWISH_EMBED_RE.match(parts.path or "").group(1)
        return f"https://niramirus.com/e/{ident}"
    return ""


def vidrift_parse_url(url: str) -> dict | None:
    """
    Parse a Vidrift embed URL:
    returns {"type": "movie"|"tv", "tmdb_id": str, "season": str|None, "episode": str|None}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not VIDRIFT_HOST_RE.search(host):
        return None
    match = VIDRIFT_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    path_lower = (parts.path or "").lower()
    is_tv = "/tv/" in path_lower
    tmdb_id, season, episode = match.groups()
    return {
        "type": "tv" if is_tv else "movie",
        "tmdb_id": tmdb_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
    }


def is_vidrift_embed(url: str) -> bool:
    return vidrift_parse_url(url) is not None


def vidout_parse_url(url: str) -> dict | None:
    """
    Parse a Vidout page URL:
    returns {"type": "movie"|"tv", "imdb_id": str|None, "tmdb_id": str|None,
    "season": str|None, "episode": str|None}. Exactly one of imdb_id /
    tmdb_id is set: a tt-prefixed id is IMDb, bare digits are TMDB (the
    /tv/<tmdb>/s<s>/e<e> shape). The TMDB id comes from the wecollege find
    step for IMDb URLs; TMDB URLs skip that step.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not VIDOUT_HOST_RE.search(host):
        return None
    match = VIDOUT_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    kind, content_id, season, episode = match.groups()
    is_tv = kind.lower() == "tv"
    is_imdb = content_id.lower().startswith("tt")
    return {
        "type": "tv" if is_tv else "movie",
        "imdb_id": content_id if is_imdb else None,
        "tmdb_id": None if is_imdb else content_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
    }


def is_vidout_page(url: str) -> bool:
    return vidout_parse_url(url) is not None


def iqsmart_parse_url(url: str) -> dict | None:
    """
    Parse an iqsmart embed URL:
    returns {"type": "movie"|"tv", "id": str, "season": str|None, "episode": str|None, "key": str}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not IQSMART_HOST_RE.search(host):
        return None
    match = IQSMART_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    is_tv = "/tv/" in (parts.path or "").lower()
    title_id, season, episode = match.groups()
    params = urllib.parse.parse_qs(parts.query)
    key = params.get("key", [""])[0]
    return {
        "type": "tv" if is_tv else "movie",
        "id": title_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
        "key": key,
    }


def is_iqsmart_embed(url: str) -> bool:
    return iqsmart_parse_url(url) is not None


def theneozen_parse_url(url: str) -> dict | None:
    """
    Parse a theneozen embed URL:
    returns {"type": "movie"|"tv", "id": str, "season": str|None, "episode": str|None, "key": str}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not THENEOZEN_HOST_RE.search(host):
        return None
    if not parts.netloc.lower().startswith("streams."):
        return None
    match = THENEOZEN_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    is_tv = "/tv/" in (parts.path or "").lower()
    title_id, season, episode = match.groups()
    params = urllib.parse.parse_qs(parts.query)
    key = params.get("key", [""])[0]
    return {
        "type": "tv" if is_tv else "movie",
        "id": title_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
        "key": key,
    }


def is_theneozen_embed(url: str) -> bool:
    return theneozen_parse_url(url) is not None


def filmu_parse_url(url: str) -> dict | None:
    """
    Parse a Filmu or Vidly embed/page URL:
    returns {"type": "movie"|"tv", "tmdb_id": str, "season": str|None, "episode": str|None}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not FILMU_HOST_RE.search(host):
        return None
    match = FILMU_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    is_tv = "/tv/" in (parts.path or "").lower()
    tmdb_id, season, episode = match.groups()
    return {
        "type": "tv" if is_tv else "movie",
        "tmdb_id": tmdb_id,
        "season": season if is_tv else None,
        "episode": episode if is_tv else None,
    }


def is_filmu_embed(url: str) -> bool:
    return filmu_parse_url(url) is not None


def cineverse_parse_url(url: str) -> dict | None:
    """
    Parse a Cineverse/Modiplay embed URL:
    returns {"type": "movie"|"tv", "tmdb_id": str, "season": str|None, "episode": str|None}.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not CINEVERSE_HOST_RE.search(host):
        return None
    if not CINEVERSE_CONTENT_RE.match(parts.path or "/"):
        return None
    is_tv = "/tv" in (parts.path or "").lower()
    params = urllib.parse.parse_qs(parts.query)
    tmdb_id = params.get("id", [""])[0]
    if not tmdb_id:
        return None
    season = params.get("s", ["1"])[0] if is_tv else None
    episode = params.get("e", ["1"])[0] if is_tv else None
    return {
        "type": "tv" if is_tv else "movie",
        "tmdb_id": tmdb_id,
        "season": season,
        "episode": episode,
    }


def is_cineverse_embed(url: str) -> bool:
    return cineverse_parse_url(url) is not None


def vsembed_parse_url(url: str) -> dict | None:
    """
    Parse a vsembed URL: returns {"code": str} or None.

    Two shapes carry the code: the bare page ``vsembed.com/<code>`` and the
    Cineverse proxy hop ``proxy.php?p=vsembed&c=<code>`` (the proxy hop is
    skippable — the bare page answers the same code — but it is the shape
    the multimovies Cineverse embed actually links, so it routes here too).
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    params = urllib.parse.parse_qs(parts.query)
    if ((parts.path or "").rsplit("/", 1)[-1] == "proxy.php"
            and params.get("p", [""])[0] == "vsembed"
            and params.get("c", [""])[0]):
        return {"code": params["c"][0]}
    if host in ("vsembed.com", "www.vsembed.com"):
        code = (parts.path or "/").strip("/")
        if code and "/" not in code:
            return {"code": code}
    return None


def is_vsembed_embed(url: str) -> bool:
    return vsembed_parse_url(url) is not None


def _vsembed_expiry_from_url(url: str) -> tuple[int | None, int | None]:
    """
    (expires_at, seconds-from-now) for a minted vsembed file URL.

    The mint carries the expiry as a path epoch: ``/e/<epoch>/…`` — the
    2026-12-09 live mint read 1796795887, ~5 h ahead of the probe clock.
    """
    match = re.search(r"/e/(\d{9,11})(?:/|$)", url or "")
    if not match:
        return None, None
    expires_at = int(match.group(1))
    return expires_at, expires_at - int(time.time())


# HubCloud's drive page — and its /video/<id> twin. The TLD is not pinned:
# the family rotates it (hubcloud.ist 302s to hubcloud.pw, measured
# 2026-11-12) and the in-tree bridge tracer already matches
# `hubcloud\.[a-z]+/drive/<id>`; what is pinned is the `/drive/<id>` or
# `/video/<id>` path, which is what makes the page a file page rather than
# any other hubcloud host. The /video/ page carries the same gamerxyt
# download link as the drive page, so unwrap_hubcloud fetches it the same
# way; a page with no download link still answers "unknown".
HUBCLOUD_HOST_RE = re.compile(r"(?:^|\.)hubcloud\.[a-z]+$", re.I)
HUBCLOUD_DRIVE_RE = re.compile(r"^/(?:drive|video)/([A-Za-z0-9_-]+)/?$", re.I)
# The gamerxyt intermediate page: `hubcloud.php?host=hubcloud&id=<id>&token=<60>`.
HUBCLOUD_BRIDGE_RE = re.compile(r"(?:^|\.)gamerxyt\.com$", re.I)
HUBCLOUD_BRIDGE_PATH_RE = re.compile(r"^/hubcloud\.php$", re.I)


def hubcloud_drive_id(url: str) -> str:
    """The drive id a hubcloud URL names, or "" when it names none."""
    parts = urllib.parse.urlsplit(absolutize(url))
    host = (parts.netloc or "").lower()
    if not host or not HUBCLOUD_HOST_RE.search(host):
        return ""
    match = HUBCLOUD_DRIVE_RE.match(parts.path or "/")
    return match.group(1) if match else ""


def is_hubcloud_drive(url: str) -> bool:
    return bool(hubcloud_drive_id(url))


def is_hubcloud_bridge(url: str) -> bool:
    """True for a gamerxyt hubcloud.php intermediate URL (the drive page's target)."""
    parts = urllib.parse.urlsplit(absolutize(url))
    host = (parts.netloc or "").lower()
    if not host or not HUBCLOUD_BRIDGE_RE.search(host):
        return False
    if not HUBCLOUD_BRIDGE_PATH_RE.match(parts.path or "/"):
        return False
    params = urllib.parse.parse_qs(parts.query)
    return bool(params.get("id", [""])[0])


def gdrive_file_id(url: str) -> str:
    """
    The Drive file id a URL names, or "" when it names none.

    Both published shapes are read — `?id=` on the download endpoint and
    `/file/d/<id>/view` on the viewer — and the candidate is validated by
    character class and length before anything uses it, because this is the one
    field this module copies into a request to google.com.
    """
    parts = urllib.parse.urlsplit(absolutize(url))
    if not GDRIVE_HOST_RE.search((parts.netloc or "").lower()):
        return ""
    candidate = (urllib.parse.parse_qs(parts.query).get("id") or [""])[0]
    if not candidate:
        bits = [bit for bit in parts.path.split("/") if bit]
        if len(bits) >= 3 and bits[:2] == ["file", "d"]:
            candidate = bits[2]
    return candidate if GDRIVE_ID_RE.fullmatch(candidate or "") else ""


def is_gdrive_link(url: str) -> bool:
    return bool(gdrive_file_id(url))


def is_animahd_player(url: str) -> bool:
    return _matches(url, ANIMAHD_HOST_RE, ANIMAHD_PLAYER_PATH_RE)


def animahd_player_file_id(url: str) -> str:
    """The `file_id=` a player URL carries, or "" when it carries none."""
    parts = urllib.parse.urlsplit(absolutize(url))
    if not ANIMAHD_HOST_RE.search((parts.netloc or "").lower()):
        return ""
    candidate = (urllib.parse.parse_qs(parts.query).get("file_id") or [""])[0]
    return candidate if re.fullmatch(r"[A-Za-z0-9_-]{6,}", candidate or "") else ""


def gdrive_download_url(file_id: str) -> str:
    """
    The durable identifier for one Drive file: the download endpoint and its id.

    `file_id` arrives from `gdrive_file_id`, which already rejected anything
    outside a URL-safe character class, so it is interpolated rather than
    encoded — a forged id cannot reach here through this module's own parser.
    """
    return f"{GDRIVE_DOWNLOAD_PAGE}?export=download&id={file_id}"


def drive_confirm_form(html: str) -> str:
    """
    The URL a "Virus scan warning" page asks the browser to replay, or "".

    Google hands a large file's bytes over by making the client resubmit a
    hidden form, so the fields are read as they are published and never
    invented. The form's own action host is checked against GDRIVE_BYTE_HOSTS
    first: a page's action is the page's data, not an instruction about where
    this module sends its next request.
    """
    for match in GDRIVE_FORM_RE.finditer(html or ""):
        action = absolutize(match.group("action") or "")
        host = (urllib.parse.urlsplit(action).netloc or "").lower()
        if not any(host == name or host.endswith("." + name) for name in GDRIVE_BYTE_HOSTS):
            continue
        fields = {}
        for tag in GDRIVE_INPUT_RE.findall(match.group("body") or ""):
            attrs = {found.group("name").lower(): found.group("value")
                     for found in GDRIVE_ATTR_RE.finditer(tag)}
            if attrs.get("type", "").lower() == "hidden" and attrs.get("name"):
                fields[attrs["name"]] = attrs.get("value", "")
        if fields:
            return f"{action}?{urllib.parse.urlencode(fields)}"
    return ""


# ---------------------------------------------------------------------------
# The shared resolve chain: embed page -> config -> media -> probe verdict
# ---------------------------------------------------------------------------

def _new_result(service: str, embed_url: str) -> dict:
    return {"service": service, "embed_url": absolutize(embed_url), "final_url": "",
            "is_temporary": True, "expires_in": None, "status": "unverified",
            "notes": [], "poster_url": "", "signed_params": [], "subtitles": [],
            "sources": [], "quality": ""}


def _withheld_referrer(result: dict, referer: str | None) -> None:
    """
    Record the referrer policy against what the caller offered.

    No request this module makes carries a Referer: mxdrop 403s on the catalog
    site's, and pkembed's CDN tolerates it, so one rule serves both. A caller
    that passes the page URL anyway therefore changes nothing — except that a
    referrer from a host known to break the probe is named in `notes`, so the
    verdict explains itself instead of silently discarding the argument.
    """
    if referer and any(token in referer.lower() for token in FORBIDDEN_REFERRERS):
        result["notes"].append(
            "referrer withheld: this host 403s on the catalog site's referer")


def _unpack_embed_page(fetch, result: dict, not_found_re=None) -> str:
    """The packed script text of the embed page; failures are recorded in `result`.

    `not_found_re` is a host's own "this file is gone" wording, matched against
    the page text: when it hits, the verdict is "dead" — a page that says the
    video cannot be found is a dead file, not an unpacking failure. Callers
    that pass none keep the old "unknown" for a page with no packed config.
    """
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = "dead" if status in (404, 410) else (
            "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return ""
    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    config = find_packed_config(page)
    if not config:
        if not_found_re is not None and not_found_re.search(page):
            result["status"] = "dead"
            result["notes"].append("embed page says the video cannot be found")
        else:
            result["status"] = "unknown"
            result["notes"].append("embed page carries no recognisable packed config")
    return config


def _finish_media(result: dict, fetch, verify: bool,
                  req_headers: dict | None = None,
                  probe: dict | None = None) -> dict:
    """Expiry + signature names, then the Range probe when the caller asked for one.

    `probe` is a verdict the caller already took (streamtape's `&stream=1`
    A/B): when given, it is reported instead of probing the same URL again.
    """
    if result["expires_in"] is None:
        result["notes"].append("signed query carries no parsable expiry")
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    if probe is None:
        probe = probe_range(result["final_url"], fetch=fetch, req_headers=req_headers)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["status"] == "active":
        if probe["reason"]:
            result["notes"].append(probe["reason"])
        return result
    if probe["status"] == "blocked":
        alive = host_is_alive(result["poster_url"], fetch=fetch)
        if alive is True:
            result["notes"].append("media refused while the host's poster answers: "
                                   "signature expired or referer policy")
        elif alive is False:
            result["status"] = "dead"
            result["notes"].append("media and poster both refused: host no longer serves this file")
        else:
            result["notes"].append(f"media refused ({probe['reason']}), poster unavailable")
    else:
        result["notes"].append(probe["reason"] or f"media HTTP {probe['http_status']}")
    return result


# ---------------------------------------------------------------------------
# mxdrop
# ---------------------------------------------------------------------------

def mxdrop_embed_url(url: str) -> str:
    """
    A MixDrop file page (`/f/<id>`) -> the embed page (`/e/<id>`) on the
    same host, or the URL unchanged when it is not a file page.

    The packed config lives only on the embed page: the file page is a
    landing page, never the packer. The id is the same on both paths, so
    the rewrite swaps one path segment and nothing else moves — scheme,
    host, query and fragment are kept. Only a MixDrop host is rewritten;
    any other host's `/f/` path is returned untouched.
    """
    parts = urllib.parse.urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    if not host or not MXDROP_HOST_RE.search(host):
        return url
    match = re.fullmatch(r"/f/([A-Za-z0-9_-]+)/?", parts.path or "")
    if not match:
        return url
    return urllib.parse.urlunsplit(
        parts._replace(path=f"/e/{match.group(1)}"))


def unwrap_mxdrop(embed_url: str, fetch=None, verify: bool = True,
                  referer: str | None = None) -> dict:
    """
    Embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    `verify=False` unpacks without touching the byte endpoint (status
    `unverified`), which is what a polite crawl uses; `verify=True` adds one
    Range request and upgrades the status to what the host actually answered.
    The mp4 URL is a return value, never a stored value.
    """
    fetch = fetch or http_request
    # The catalog stores file pages (`/f/<id>`), not embeds: normalise to
    # the embed page before anything else, so a direct caller gets the
    # same rewrite the resolve path used to do for it. An `/e/` URL passes
    # through unchanged.
    embed_url = mxdrop_embed_url(embed_url)
    result = _new_result(SERVICE_MXDROP, embed_url)
    _withheld_referrer(result, referer)
    if not is_mxdrop_embed(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not an mxdrop embed URL")
        return result

    config = _unpack_embed_page(fetch, result, not_found_re=MXDROP_NOT_FOUND_RE)
    if not config:
        return result
    fields = parse_mdcore(config)
    wurl = absolutize(str(fields.get("wurl") or ""))
    if not wurl or not wurl.lower().startswith("https:"):
        result["status"] = "unknown"
        result["notes"].append("MDCore.wurl is absent or not an https endpoint")
        return result
    result["final_url"] = wurl
    result["poster_url"] = absolutize(str(fields.get("poster") or ""))
    result["vfile"] = str(fields.get("vfile") or "")
    result["vserver"] = str(fields.get("vserver") or "")
    for item in fields.get("sublangs") or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            result["subtitles"].append({"language": item[0], "url": absolutize(item[1])})
    subs_param = urllib.parse.parse_qs(urllib.parse.urlsplit(wurl).query).get("subs")
    if subs_param:
        result["subtitles"].append({"language": "subs", "url": absolutize(subs_param[0])})

    # mxdrop publishes one rendition and no label for it; `sources` keeps the
    # same shape as pkembed's so a caller can treat either verdict alike.
    result["sources"] = [{"url": wurl, "mime": "", "label": ""}]

    _expires_at, result["expires_in"] = expiry_from_url(wurl)
    result["signed_params"] = sorted(signature_params(wurl))
    return _finish_media(result, fetch, verify)


def container_magic(body) -> str:
    """
    The video container named by a response's first bytes, or "" when they name none.

    Google Drive serves every file as `application/octet-stream`, so a content-type
    test cannot see the film that is definitely there; what it can see is the
    container header. EBML covers `.mkv` and `.webm` alike, and `ftyp` at offset 4
    is the ISO base-media family (`.mp4`, `.m4v`, `.mov`). Anything else stays
    unrecognised rather than being guessed at from the file name.
    """
    data = body if isinstance(body, bytes) else (body or "").encode("utf-8", "ignore")
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if data[4:8] == b"ftyp":
        return "mp4"
    return ""


def is_hls_stream(content_type: str, magic: str, body: bytes | str) -> bool:
    """
    True when content_type or first bytes indicate an HLS playlist/stream.
    """
    ct = (content_type or "").lower()
    if any(h in ct for h in ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl")):
        return True
    data = body if isinstance(body, bytes) else (body or "").encode("utf-8", "ignore")
    return data.startswith(b"#EXTM3U")


def probe_range(url: str, size: int = RANGE_PROBE_BYTES,
                fetch=http_request, req_headers: dict | None = None) -> dict:
    """
    Ask the byte endpoint for the first `size` bytes and report what came back.

    206 + video/* is the answer that matters: the file exists and the signature
    is live. A plain 200 is recorded as `active` too but flagged `full_body`,
    because a host that ignores Range is telling us something a client should
    know before it plans a seek. A `video/*` type is not the only proof of video
    though — see `container_magic`, without which a Drive file can never be
    probed at all however well it streams. An HLS master (`#EXTM3U` / `application/vnd.apple.mpegurl`)
    is also active streaming media.
    """
    h = {"Range": f"bytes=0-{size - 1}"}
    if req_headers:
        h.update(req_headers)
    status, body, headers, final_url = fetch(
        url, headers=h, method="GET")
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    total = None
    content_range = headers.get("content-range") or ""
    match = re.search(r"/(\d+)\s*$", content_range)
    if match:
        total = int(match.group(1))
    if total is None:
        # A host that ignores Range answers 200 with the whole file's
        # length in content-length (photolinx's Workers URL does); the
        # body itself is capped by the fetch layer, so the header is
        # the only true size.
        try:
            total = int(headers.get("content-length") or "")
        except (TypeError, ValueError):
            total = None
    verdict = {"status": "unknown", "http_status": status, "content_type": content_type,
               "size_bytes": total, "final_url": final_url, "reason": ""}
    magic = container_magic(body)
    is_hls = is_hls_stream(content_type, magic, body)
    if status == 0:
        verdict["status"] = "error"
        verdict["reason"] = str(body)[:200]
    elif status == 206:
        if content_type.startswith("video/") or magic or is_hls:
            verdict["status"] = "active"
            if content_type.startswith("video/"):
                verdict["reason"] = ""
            elif is_hls:
                verdict["reason"] = f"206 {content_type} holds an HLS stream"
            else:
                verdict["reason"] = f"206 {content_type} holds a {magic} container"
        else:
            verdict["reason"] = f"206 {content_type}"
    elif status == 200:
        if content_type.startswith("video/") or magic or is_hls:
            verdict["status"] = "active"
            if content_type.startswith("video/"):
                verdict["reason"] = "full_body"
            elif is_hls:
                verdict["reason"] = f"full_body, {content_type} holds an HLS stream"
            else:
                verdict["reason"] = f"full_body, {content_type} holds a {magic} container"
            if total is None:
                verdict["size_bytes"] = len(body) if isinstance(body, (bytes, str)) else None
        else:
            verdict["status"] = "blocked"
            verdict["reason"] = f"200 {content_type}"
    elif status in (401, 403, 429):
        verdict["status"] = "blocked"
        verdict["reason"] = f"HTTP {status}"
    elif status in (404, 410):
        verdict["status"] = "dead"
        verdict["reason"] = f"HTTP {status}"
    elif 500 <= status <= 599:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    else:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    return verdict


def probe_head(url: str, fetch=http_request) -> dict:
    """
    HEAD-only existence check: status, content-type and content-length
    from the headers, no body at all.

    Some byte endpoints ignore Range and stream the whole file on a GET
    (photolinx's Cloudflare Workers URL does — a Range probe there once
    read 136,902,018 B before a 25 s cut), so they must never be probed
    with GET. HEAD is the proof for those; a 405/501 (HEAD refused)
    comes back as `head_refused` and the caller falls back to the
    capped `probe_range` instead of guessing.
    """
    status, _body, headers, final_url = fetch(url, method="HEAD")
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    total = None
    try:
        total = int(headers.get("content-length") or "")
    except (TypeError, ValueError):
        total = None
    verdict = {"status": "unknown", "http_status": status,
               "content_type": content_type, "size_bytes": total,
               "final_url": final_url, "reason": ""}
    if status == 0:
        verdict["status"] = "error"
        verdict["reason"] = str(_body)[:200]
    elif status == 200:
        if content_type.startswith("video/"):
            verdict["status"] = "active"
            verdict["reason"] = "HEAD 200 video/*"
        else:
            verdict["status"] = "blocked"
            verdict["reason"] = f"HEAD 200 {content_type}"
    elif status in (401, 403, 429):
        verdict["status"] = "blocked"
        verdict["reason"] = f"HTTP {status}"
    elif status in (404, 410):
        verdict["status"] = "dead"
        verdict["reason"] = f"HTTP {status}"
    elif status in (405, 501):
        verdict["status"] = "head_refused"
        verdict["reason"] = f"HEAD {status}"
    elif 500 <= status <= 599:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    else:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    return verdict


def host_is_alive(poster_url: str, fetch=http_request) -> bool | None:
    """
    True / False from the host's own poster, None when the poster cannot answer.

    The poster is unsigned, so it separates "the signature expired" (poster 200,
    media 403) from "the host went away" (neither answers).
    """
    if not poster_url:
        return None
    status, _body, headers, _final = fetch(poster_url)
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    return status == 200 and (content_type.startswith("image/") or not content_type)


# ---------------------------------------------------------------------------
# pkembed
# ---------------------------------------------------------------------------

def pkembed_renditions(config: str) -> list[dict]:
    """
    Every `<source>` the unpacked player call publishes, in the host's own order.

    The tags carry the label the host itself uses ("360p 414 kbps"), which is
    worth keeping because it is the only quality statement either host makes.
    When a page carries no `<source>` tags the media URLs are scanned out of the
    script directly, since that is what a different player build on the same
    host was seen to do; a URL is only a rendition if its path ends in a media
    extension, so an ad tag or a poster can never become one.
    """
    renditions = []
    for tag in PK_SOURCE_TAG_RE.findall(config or ""):
        attrs = {name.lower(): value for name, value in PK_ATTR_RE.findall(tag)}
        url = absolutize(attrs.get("src", ""))
        if url and MEDIA_URL_RE.fullmatch(url):
            renditions.append({"url": url, "mime": attrs.get("type", ""),
                               "label": attrs.get("title", "")})
    if renditions:
        return renditions
    scanned = [absolutize(found) for found in MEDIA_URL_RE.findall(config or "")]
    return [{"url": url, "mime": "", "label": ""} for url in dict.fromkeys(scanned)
            if MEDIA_URL_RE.fullmatch(url)]


def select_rendition(renditions: list[dict]) -> dict | None:
    """
    The file to hand back: `_l/l.mp4` first, `_n/n.mp4` next, then whatever came.

    Which rendition is "better" is not ours to decide — on the measured posts
    the `_l` tag was titled 360p and the `_n` tag 480p, so a size ranking would
    pick the opposite file from the one the host's own player loads. The order
    here is the owner's, and every rendition stays in `sources` so the client
    can choose.
    """
    for suffix in ("/l.mp4", "/n.mp4"):
        for item in renditions:
            if urllib.parse.urlsplit(item["url"]).path.lower().endswith(suffix):
                return item
    return renditions[0] if renditions else None


def unwrap_pkembed(embed_url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    Embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Same contract as `unwrap_mxdrop`: the signed media URL is a return value and
    must not be persisted, the embed URL is the durable identifier, and
    `verify=False` unpacks without touching the byte endpoint. The differences
    are the base-36 packer, `<source>` renditions instead of `MDCore.wurl`, and
    an expiry that is `s + e` rather than `e`.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_PKEMBED, embed_url)
    _withheld_referrer(result, referer)
    if not is_pkembed_embed(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a pkembed embed URL")
        return result

    config = _unpack_embed_page(fetch, result)
    if not config:
        return result
    renditions = pkembed_renditions(config)
    if not renditions:
        result["status"] = "unknown"
        result["notes"].append("unpacked script publishes no media URL")
        return result
    chosen = select_rendition(renditions)
    result["final_url"] = chosen["url"]
    result["sources"] = renditions
    result["quality"] = chosen["label"]
    result["poster_url"] = absolutize((PK_POSTER_RE.search(config) or ["", ""])[1])
    for found in PK_SUB_RE.findall(config):
        result["subtitles"].append({"language": "subtitle", "url": absolutize(found)})

    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify)


def _drive_probe(result: dict, fetch) -> dict:
    """
    One bounded probe of the byte endpoint, with Drive's quota read as a quota.

    A 403/429/503 from Google means this file has hit its per-day download limit
    — it says nothing about whether the file exists, and a resolver that retried
    it would spend the whole client's standing on one episode. So the attempt is
    made once and the verdict stops at `unverified`.
    """
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    result = _finish_media(result, fetch, True)
    if result.get("http_status") in (403, 429, 503, 0):
        result["status"] = "unverified"
        result["notes"].append(
            f"HTTP {result['http_status']} from Drive: a per-file download quota or a "
            "transport failure, recorded as unverified rather than retried")
    return result


def unwrap_gdrive(url: str, fetch=None, verify: bool = True,
                  referer: str | None = None) -> dict:
    """
    Drive file URL -> {final_url, service, is_temporary, status, notes, …}.

    The contract is the same as the packer hosts', with two differences that come
    from Drive being a file store rather than a player: `verify=False` sends
    **no request at all** (there is no packer to unpack and the file id is
    already the durable identifier, so a cataloging crawl costs Drive nothing),
    and `verify=True` never spends more than the two requests the interstitial
    needs. The replayed form URL carries a per-page `uuid` and is therefore
    marked temporary; the redirect target of a small public file is not.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_GDRIVE, url)
    _withheld_referrer(result, referer)
    file_id = gdrive_file_id(result["embed_url"])
    if not file_id:
        result["status"] = "unknown"
        result["notes"].append("not a Google Drive file URL")
        return result
    result["file_id"] = file_id
    result["embed_url"] = gdrive_download_url(file_id)
    result["final_url"] = result["embed_url"]
    result["is_temporary"] = False
    if not verify:
        result["notes"].append("file id cataloged without a request: Drive's quota is "
                               "spent by probing, not by storing")
        return result

    status, body, headers, final_url = fetch(result["embed_url"])
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if status in (404, 410):
        result["status"] = "dead"
        result["notes"].append(f"Drive holds no file {file_id} (HTTP {status})")
        return result
    if status in (403, 429, 503) or status == 0:
        result["status"] = "unverified"
        result["notes"].append(f"download endpoint HTTP {status}: a per-file quota or a "
                               "transport failure, not a verdict about the file")
        return result

    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    if "html" in content_type or "<html" in page[:2000].lower():
        replay = drive_confirm_form(page)
        if not replay:
            result["status"] = "blocked"
            result["notes"].append("Drive answered with a page that publishes no "
                                   "download form: the file is not public")
            return result
        result["notes"].append("large file: the download endpoint answered with its "
                               "confirmation page, replayed once")
        result["final_url"] = replay
        result["is_temporary"] = True
        result["sources"] = [{"url": replay, "mime": "application/octet-stream",
                              "label": ""}]
        return _drive_probe(result, fetch)

    # A small public file answers with a redirect to its bytes, so no second
    # request was needed to find the endpoint — the probe below is the one that
    # proves they are video.
    byte_url = absolutize(final_url) or result["embed_url"]
    result["final_url"] = byte_url
    result["sources"] = [{"url": byte_url, "mime": content_type, "label": ""}]
    result["notes"].append("public file: the download endpoint led straight to its bytes")
    return _drive_probe(result, fetch)


# ---------------------------------------------------------------------------
# animahd player — two page GETs and one Range request, no JS engine
# ---------------------------------------------------------------------------

def _page_text(body) -> str:
    return body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")


def animahd_target(page: str) -> tuple[str, str]:
    """
    (`secure page URL`, `file id`) the player page tells its own browser to open.

    The host label is copied out of the page rather than rebuilt: two files on
    this site were measured and they redirect to different hosts
    (`theultimateanimehub` and `animeepisodesandmore`), so a constant here would
    resolve one file and break the next. The TLD rotates too (`.fun` on one load,
    `.online` on another of the same player URL, measured 2026-12-09), so the
    whole host — label and TLD — is read out of the page. `?id=` is the same
    value the catalog row published as `data-fileid`, which is what makes the
    mismatch check in `unwrap_animahd` worth doing at all.
    """
    found = ANIMAHD_TARGET_RE.search(page or "")
    if not found:
        return "", ""
    return f"https://{found.group(1)}/?id={found.group(2)}", found.group(2)


def animahd_renditions(page: str) -> list[dict]:
    """
    The secure page's `<source>` tags that really are byte endpoints.

    "Really are" is a structural test, not a filename test: https, a host under
    `workers.dev`, and a query carrying both `eid` and `token`. The tag's own
    `type="video/mp4"` is kept as `declared_mime` and trusted for nothing — the
    same tag's URL ends in `ext=.mp4` while the host answers `video/x-matroska`
    with EBML bytes, so the extension and the declaration are the two least
    reliable strings on the page.
    """
    renditions = []
    for tag in re.findall(r"<source\b[^>]*>", page or "", re.I | re.S):
        src = ANIMAHD_SOURCE_RE.search(tag)
        if not src:
            continue
        url = absolutize(src.group(1))
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
        if not url.lower().startswith("https:"):
            continue
        if not ANIMAHD_WORKER_RE.search((parts.netloc or "").lower()):
            continue
        if not (query.get("eid") and query.get("token")):
            continue
        declared = re.search(r"""\btype\s*=\s*["']([^"']*)["']""", tag, re.I)
        renditions.append({"url": url, "mime": "", "label": "",
                           "declared_mime": (declared.group(1) if declared else "").lower()})
    return renditions


def animahd_tracks_manifest_url(page: str) -> str:
    """The secure page's `tracksManifestUrl` const, or "" when it names none.

    The host varies per file, so the URL is read out of the page every time
    and never rebuilt: it carries the same per-load `eid`/`token` as the
    byte endpoint, and a rebuilt one would be a guess at both.
    """
    found = ANIMAHD_TRACKS_RE.search(page or "")
    return absolutize(found.group(1)) if found else ""


def animahd_track_entries(entries) -> list[dict]:
    """One manifest list -> [{url, label, lang, raw}].

    Defensive on purpose: the only live sample so far is
    `{"subtitles": [], "audio_tracks": []}`, so a non-empty entry's field
    names are unproven. An entry is kept when it names a URL under any of
    `url` / `src` / `file` / `track` / `href`; label and language are read
    from whichever of `label` / `name` / `lang` / `language` / `code` the
    entry carries. An entry with no URL is dropped, and the raw entry
    rides along so a caller can see what the host actually sent when a
    new field shows up.
    """
    out = []
    if not isinstance(entries, list):
        return out
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = ""
        for key in ("url", "src", "file", "track", "href"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                url = value.strip()
                break
        if not url:
            continue
        label = ""
        for key in ("label", "name", "lang", "language"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                label = value.strip()
                break
        lang = ""
        for key in ("lang", "language", "code"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                lang = value.strip()
                break
        out.append({"url": url, "label": label, "lang": lang, "raw": entry})
    return out


def unwrap_animahd(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    Player URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Same contract as the other resolvers, with one addition worth naming: the
    durable identifier is the *player* URL, because the secure host varies per
    file and the worker URL is re-signed per load. `verify=False` spends nothing
    — the catalog already holds everything that lasts. `verify=True` spends four
    requests and never more: player page, secure page, one Range probe, and one
    `gdrive_tracks` manifest fetch when the secure page names one (the manifest
    is where subtitles live on this host — see `animahd_track_entries` — and a
    missing or unreadable one is status-neutral: it says nothing about the file).
    The result carries `subtitles` / `audio_tracks` lists when the manifest was
    read; a manifest that returns both lists empty is a real answer for that
    episode, recorded as such, not a failure.

    Every request here must carry a User-Agent, which `http_request` supplies.
    The secure host is Referer-gated: measured 2026-11-13 on four live targets,
    the same request answers 403 with a browser UA alone and 200 with the
    player page as Referer, so the secure-page fetch carries
    `Referer: <player URL>` — the page the browser would have come from. An
    earlier note blamed the 403 on a missing User-Agent; that was wrong (the UA
    was always sent) and the note is corrected here, not just the code.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_ANIMAHD, url)
    _withheld_referrer(result, referer)
    if not is_animahd_player(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not an animahd player URL")
        return result
    result["file_id"] = animahd_player_file_id(result["embed_url"])
    if not verify:
        result["final_url"] = result["embed_url"]
        result["notes"].append("player URL cataloged without a request: the byte URL "
                               "is re-signed per play, so this URL is all that lasts")
        return result

    status, body, _headers, _final = fetch(result["embed_url"])
    page = _page_text(body)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"player page HTTP {status}")
        return result

    target, target_id = animahd_target(page)
    if not target:
        result["status"] = "unknown"
        result["notes"].append("player page publishes no <host>.animahd.fun/?id= target")
        return result
    if result["file_id"] and target_id != result["file_id"]:
        result["notes"].append(f"player page redirects to file id {target_id}, which is "
                               f"not the {result['file_id']} the row named")
    result["bridge_url"] = target

    status, body, _headers, _final = fetch(target, headers={"Referer": result["embed_url"]})
    secure = _page_text(body)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(
            f"secure page HTTP {status}"
            + (" — this host answers 403 unless the request carries the player "
               "page as Referer"
               if status in (401, 403) else ""))
        return result

    renditions = animahd_renditions(secure)
    if not renditions:
        result["status"] = "blocked" if ANIMAHD_LOCKED_RE.search(secure) else "unknown"
        result["notes"].append(
            "secure page publishes no byte endpoint"
            + (" — its own words are the Google quota lock, so this file is "
               "rate-limited right now, not gone" if ANIMAHD_LOCKED_RE.search(secure) else ""))
        return result
    result["final_url"] = renditions[0]["url"]
    result["sources"] = renditions

    _expires_at, measured = expiry_from_url(result["final_url"])
    if measured is None:
        result["expires_in"] = ANIMAHD_TOKEN_SECONDS
        result["notes"].append(
            f"the signed query carries no expiry of its own; {ANIMAHD_TOKEN_SECONDS} s "
            "is claimed from the measured window, which is at least 32 minutes and "
            "whose ceiling nobody has observed")
    else:
        result["expires_in"] = measured
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    result = _finish_media(result, fetch, True)

    content_type = (result.get("content_type") or "").lower()
    if content_type.startswith("video/"):
        mime = content_type
    else:
        mime = ANIMAHD_MIME
        if result["status"] != "active":
            result["notes"].append(
                f"mime reported as the measured {ANIMAHD_MIME}: this call did not get a "
                "video content type back from the byte host")
    for item in result["sources"]:
        item["mime"] = mime
    # `content_type` stays whatever the host actually answered, even when that
    # answer is nothing or `text/html`: the caller can then see that the mime in
    # `sources` is the measured one, not a claim about this particular response.

    # A refusal from this host is a token or a quota answer, never a verdict about
    # the file: the token is minted per load and the secure page itself explains
    # that Google's per-file limit can be exhausted. One attempt, no retry — a
    # resolver that hammered it would spend the client's standing on one episode.
    if result.get("http_status") in (403, 429, 503, 0):
        result["status"] = "unverified"
        result["notes"].append(
            f"HTTP {result['http_status']} from the byte host: an expired token, a "
            "Google quota, or a transport failure — recorded unverified, not retried")
    elif result["status"] == "active":
        for item in result["sources"]:
            if item["declared_mime"] and item["declared_mime"] != mime:
                result["notes"].append(
                    f"the page declares {item['declared_mime']}, the host answers {mime}")
                break

    # Subtitles / audio tracks, best-effort and status-neutral: the secure
    # page's tracksManifestUrl names a gdrive_tracks JSON manifest, fetched
    # with the secure page as Referer — the same page a browser's own fetch
    # would come from. A missing const spends no request at all (older pages
    # do not carry one); a manifest that will not parse, or that returns
    # empty lists, is recorded in the notes and changes nothing else.
    tracks_url = animahd_tracks_manifest_url(secure)
    if tracks_url:
        try:
            t_status, t_body, _t_headers, _t_final = fetch(
                tracks_url, headers={"Referer": target})
            manifest = (json.loads(_page_text(t_body))
                        if t_status == 200 else None)
        except Exception:
            manifest = None
            t_status = 0
        if not isinstance(manifest, dict):
            result["notes"].append(
                f"gdrive_tracks manifest unreadable (HTTP {t_status})")
        else:
            subtitles = animahd_track_entries(manifest.get("subtitles"))
            audio = animahd_track_entries(manifest.get("audio_tracks"))
            result["subtitles"] = subtitles
            result["audio_tracks"] = audio
            if subtitles or audio:
                result["notes"].append(
                    f"gdrive_tracks: {len(subtitles)} subtitle track(s), "
                    f"{len(audio)} audio track(s)")
            else:
                result["notes"].append(
                    "gdrive_tracks returned no subtitle or audio tracks "
                    "for this episode")
    return result


# ---------------------------------------------------------------------------
# Vidbolt & Vibuxer
# ---------------------------------------------------------------------------

def unwrap_vibuxer(embed_url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    Embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Vibuxer serves an embed page containing packed JavaScript (Dean Edwards).
    Unpacking the script yields a JSON object with HLS master playlist URL(s)
    and subtitle tracks.
    """
    fetch = fetch or http_request
    clean_url = (embed_url or "").replace("\t", "").strip()
    result = _new_result(SERVICE_VIBUXER, clean_url)
    _withheld_referrer(result, referer)
    if not is_vibuxer_embed(clean_url):
        result["status"] = "unknown"
        result["notes"].append("not a vibuxer embed URL")
        return result

    config = _unpack_embed_page(fetch, result)
    if not config:
        return result

    m3u8s = re.findall(
        r"""["'](https?://[^\s"'<>]+\.m3u8[^\s"'<>]*)["']""",
        config,
        re.I,
    )
    if not m3u8s:
        result["status"] = "unknown"
        result["notes"].append("unpacked script publishes no m3u8 media URL")
        return result

    result["final_url"] = m3u8s[0]
    result["sources"] = [{"url": u, "mime": "application/vnd.apple.mpegurl", "label": "HLS"} for u in dict.fromkeys(m3u8s)]
    result["quality"] = "HLS"
    for found in PK_SUB_RE.findall(config):
        result["subtitles"].append({"language": "subtitle", "url": absolutize(found)})

    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify)


#: One variant line of an inline HLS master playlist: the
#: `#EXT-X-STREAM-INF:` attributes, then the variant URL on the next line.
VIDBOLT_MASTER_STREAM_RE = re.compile(
    r"""#EXT-X-STREAM-INF:([^\n]*)\n([^\s#][^\n]*)""")
#: One subtitle rendition line of an inline HLS master playlist.
VIDBOLT_MASTER_SUB_RE = re.compile(
    r"""#EXT-X-MEDIA:TYPE=SUBTITLES,([^\n]*)""")


def vidbolt_parse_master(master: str, base_url: str = "") -> dict:
    """``{"variants": [...], "subtitles": [...]}`` from an inline HLS master.

    The resolve response embeds the whole master playlist (variants +
    subtitle renditions) in ``stream.sources[0].master``, so the client
    never fetches the ``.m3u8`` first. Variant URLs are resolved against
    ``base_url`` (the source URL) when relative. A master that parses to
    nothing yields empty lists, never an exception.
    """
    variants: list[dict] = []
    subtitles: list[dict] = []
    text = master if isinstance(master, str) else ""
    for match in VIDBOLT_MASTER_STREAM_RE.finditer(text):
        attrs, url = match.group(1), match.group(2).strip()
        bandwidth = re.search(r"BANDWIDTH=(\d+)", attrs)
        resolution = re.search(r"RESOLUTION=(\d+x\d+)", attrs)
        name = re.search(r"""NAME="([^"]*)\"""", attrs)
        height = ""
        if resolution:
            height = resolution.group(1).split("x")[-1]
        label = (name.group(1) if name else "") or (
            f"{height}p" if height else "HLS")
        variants.append({
            "url": urllib.parse.urljoin(base_url, url),
            "mime": "application/vnd.apple.mpegurl",
            "label": label,
            "bandwidth": int(bandwidth.group(1)) if bandwidth else 0,
            "resolution": resolution.group(1) if resolution else "",
        })
    for match in VIDBOLT_MASTER_SUB_RE.finditer(text):
        attrs = match.group(1)
        name = re.search(r"""NAME="([^"]*)\"""", attrs)
        uri = re.search(r"""URI="([^"]*)\"""", attrs)
        if uri:
            subtitles.append({
                "language": name.group(1) if name else "",
                "url": urllib.parse.urljoin(base_url, uri.group(1)),
            })
    return {"variants": variants, "subtitles": subtitles}


def _vidbolt_fresh_seconds(stream: dict) -> int | None:
    """Seconds until ``freshUntil``, or None when it is absent/unparseable.

    Accepts an epoch (seconds or milliseconds), a digit string, or an
    ISO-8601 timestamp; anything else is None, never an exception.
    """
    raw = (stream or {}).get("freshUntil", (stream or {}).get("fresh_until"))
    if raw is None or raw == "":
        return None
    try:
        if isinstance(raw, (int, float)):
            epoch = float(raw)
        elif str(raw).strip().isdigit():
            epoch = float(str(raw).strip())
        else:
            epoch = datetime.fromisoformat(
                str(raw).strip().replace("Z", "+00:00")).timestamp()
        if epoch > 1e12:
            epoch /= 1000.0
        return max(0, int(epoch - time.time()))
    except Exception:
        return None


def unwrap_vidbolt(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    Embed or movie/tv URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Vidbolt resolves streams via JSON API (netcap rollout §7, proven live
    from Frankfurt; BLOCKED from the Mumbai VM — the homepage and the
    resolve endpoint both answer Cloudflare 403 "Attention Required!"
    there, re-probed 2026-12-09 for ids 1007757 and 1582770 with the
    player Referer and with a fuller Chrome header set alike):

        GET /api/resolve?type=<movie|tv>&id=<tmdb_id>&hevc=0[&season=S&episode=E]
        Referer: https://vidbolt.xyz/movie/<tmdb_id>   (the player URL)

    The player route itself 404s on direct navigation but 200s in an
    iframe — the site was never dead, just Referer-gated. The response
    is ``{stream: {server: "orion", sources: [{kind: "hls", quality:
    "1080p", url: "https://img.rousav.tech/media/<id>/index.m3u8?
    api_key=<present>", master: <inline #EXTM3U>}], thumbnails,
    resolvedAt, freshUntil}}``: the inline master carries 3 variants
    (1080p 5 Mbps, 720p 2 Mbps, 480p 800k) + 12+ subtitle languages, so
    the client never fetches the ``.m3u8`` first. The master URL stays
    ``final_url`` (the player needs the master, not one variant); the
    parsed variants and subtitles ride along in the verdict.
    """
    fetch = fetch or http_request
    # Capped fetch for this chain only (see VIDBOLT_FETCH_* above): the
    # module's `http_request` defaults would let one slow resolve run
    # ~200 s. `functools.partial` keeps the fetch protocol — the probe in
    # `_finish_media` and the poster check call it with url/headers only —
    # so the API call and the media probe below both run under the cap.
    fetch = functools.partial(
        fetch, timeout=VIDBOLT_FETCH_TIMEOUT_SECONDS,
        transport_retries=VIDBOLT_FETCH_RETRIES)
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_VIDBOLT, clean_url)
    _withheld_referrer(result, referer)
    parsed = vidbolt_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a vidbolt embed or content URL")
        return result

    tmdb_id = parsed["tmdb_id"]
    content_type = parsed["type"]
    if content_type == "tv":
        season = parsed["season"] or "1"
        episode = parsed["episode"] or "1"
        player_url = f"https://vidbolt.xyz/tv/{tmdb_id}/{season}/{episode}"
        api_path = (f"/api/resolve?type=tv&id={tmdb_id}"
                    f"&season={season}&episode={episode}&hevc=0")
    else:
        player_url = f"https://vidbolt.xyz/movie/{tmdb_id}"
        api_path = f"/api/resolve?type=movie&id={tmdb_id}&hevc=0"

    api_url = f"https://vidbolt.xyz{api_path}"
    result["bridge_url"] = api_url
    status, body, headers, final_url = fetch(api_url, headers={"Referer": player_url})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"vidbolt api HTTP {status}")
        return result

    try:
        data = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else body)
    except Exception as e:
        result["status"] = "unknown"
        result["notes"].append(f"vidbolt api JSON parse error: {e}")
        return result

    stream = data.get("stream")
    if not stream or not isinstance(stream, dict):
        result["status"] = "dead"
        result["notes"].append("vidbolt api returned no stream for this content")
        return result

    raw_sources = stream.get("sources", [])
    if not raw_sources:
        result["status"] = "dead"
        result["notes"].append("vidbolt api returned empty sources list")
        return result

    renditions = []
    for s in raw_sources:
        if isinstance(s, dict) and s.get("url"):
            renditions.append({
                "url": s["url"],
                "mime": "application/vnd.apple.mpegurl" if (s.get("kind") == "hls" or ".m3u8" in s["url"]) else "video/mp4",
                "label": s.get("quality") or s.get("kind") or "HLS",
            })

    if not renditions:
        result["status"] = "dead"
        result["notes"].append("vidbolt api sources contained no valid URLs")
        return result

    result["final_url"] = renditions[0]["url"]
    result["sources"] = renditions
    result["quality"] = renditions[0]["label"]
    server = str(stream.get("server") or "")
    if server:
        result["notes"].append(f"vidbolt server {server}")
    # The inline master (variants + subtitle languages) rides in the
    # first source that carries one; without it the verdict keeps the
    # master URL alone, which is still the playable handle.
    for s in raw_sources:
        if isinstance(s, dict) and s.get("master"):
            parsed_master = vidbolt_parse_master(str(s["master"]), renditions[0]["url"])
            if parsed_master["variants"]:
                result["variants"] = parsed_master["variants"]
            if parsed_master["subtitles"]:
                result["subtitles"] = parsed_master["subtitles"]
            break

    fresh = _vidbolt_fresh_seconds(stream)
    if fresh is not None:
        result["expires_in"] = fresh
    else:
        _expires_at, measured_exp = duration_expiry_from_url(result["final_url"])
        result["expires_in"] = measured_exp if measured_exp is not None else VIDBOLT_DEFAULT_EXPIRY_SECONDS
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify)


def _decompress_body(body, headers):
    """Undo a Content-Encoding the caller advertised (gzip/deflate).

    urllib does not decompress: a host that answers gzip to our
    `Accept-Encoding: gzip, deflate` hands back raw gzip bytes, which no
    parser can read. Returns the body unchanged when the encoding is
    absent, unknown, or the bytes do not decompress (never raise here —
    a bad body is the caller's evidence, not a crash).
    """
    if not isinstance(body, (bytes, bytearray)) or not body:
        return body
    encoding = ""
    for key, value in (headers or {}).items():
        if key.lower() == "content-encoding":
            encoding = (value or "").lower()
            break
    try:
        if "gzip" in encoding:
            return gzip.decompress(bytes(body))
        if "deflate" in encoding:
            return zlib.decompress(bytes(body))
    except Exception:
        return body
    return body


def unwrap_vidrift(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    Vidrift embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Embed page holds `var embedMeta = {...};` containing `orionStreams` (HLS/MP4)
    and subtitle tracks. Cloudflare gates the host (2026-11-23): the embed
    fetch and the media probe both need the full Chrome header set
    (`VIDRIFT_BROWSER_HEADERS`); the probe also carries
    `Referer: https://embed.vidrift.net/`.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_VIDRIFT, clean_url)
    _withheld_referrer(result, referer)
    parsed = vidrift_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a vidrift embed URL")
        return result

    status, body, headers, final_url = fetch(
        clean_url, headers=dict(VIDRIFT_BROWSER_HEADERS))
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"vidrift embed page HTTP {status}")
        return result

    body = _decompress_body(body, headers)
    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    m = re.search(r"var\s+embedMeta\s*=\s*(\{.*?\});", page, re.DOTALL)
    if not m:
        result["status"] = "unknown"
        result["notes"].append("vidrift page holds no embedMeta")
        return result

    try:
        meta = json.loads(m.group(1))
    except Exception as e:
        result["status"] = "unknown"
        result["notes"].append(f"vidrift embedMeta JSON error: {e}")
        return result

    orion_streams = meta.get("orionStreams", [])
    if not orion_streams:
        result["status"] = "dead"
        result["notes"].append("vidrift publishes no active streams for this title")
        return result

    renditions = []
    for s in orion_streams:
        s_url = s.get("url") or ""
        if s_url.startswith("/"):
            s_url = f"https://embed.vidrift.net{s_url}"
        mime = "application/vnd.apple.mpegurl" if (s.get("type") == "hls" or ".m3u8" in s_url) else "video/mp4"
        renditions.append({
            "url": s_url,
            "mime": mime,
            "label": s.get("name") or s.get("type", "stream").upper(),
        })

    primary = next((r for r in renditions if r["mime"] == "application/vnd.apple.mpegurl"), renditions[0])
    result["final_url"] = primary["url"]
    result["sources"] = renditions
    result["quality"] = primary["label"]

    for sub in meta.get("bigbangSubtitles", []):
        sub_url = sub.get("url")
        if sub_url:
            result["subtitles"].append({
                "language": sub.get("label") or sub.get("lang") or "subtitle",
                "url": f"https://embed.vidrift.net{sub_url}" if sub_url.startswith("/") else sub_url,
            })

    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify,
                         req_headers={**VIDRIFT_BROWSER_HEADERS,
                                      "Referer": VIDRIFT_EMBED_REFERER})


def doodstream_parse_url(url: str) -> dict | None:
    """
    Parse a Doodstream URL: returns {"id": str} or None.

    Both published shapes name the same file: /d/<id> (the file page) and
    /e/<id> (the embed page). The chain runs from the embed page either way.
    """
    clean = (url or "").strip()
    parts = urllib.parse.urlsplit(clean if "://" in clean else f"https:{clean}")
    host = (parts.hostname or "").lower()
    if not host or not DOODSTREAM_HOST_RE.search(host):
        return None
    match = DOODSTREAM_CONTENT_RE.match(parts.path or "/")
    if not match:
        return None
    return {"id": match.group(1)}


def is_doodstream_url(url: str) -> bool:
    return doodstream_parse_url(url) is not None


def is_photojin_url(url: str) -> bool:
    """True for any photojin.<TLD> URL — the label rotates TLDs."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    return bool(host and PHOTOJIN_HOST_RE.search(host))


def is_photolinx_url(url: str) -> bool:
    """True for a photolinx.<TLD>/download/<id> file page."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
    except Exception:
        return False
    return bool(host and PHOTOLINX_HOST_RE.search(host)
                and PHOTOLINX_PATH_RE.search(parts.path or ""))


# fastilinks (repo-learnings item 4, 2026-12-09): a mirror-hub bridge
# that rotates TLDs like photojin/photolinx, so the host match is any
# TLD on the fastilinks label and the unlock POST goes to the form
# action resolved against the FINAL origin, never the input one. The
# "Unlock Links" click opens only ad tabs; the session form POST is the
# real path (world4ufree Jailer 2 chain, verified live 2026-11-08:
# unlock POST 200, 14 anchors).
FASTILINKS_HOST_RE = re.compile(r"""(?:^|\.)fastilinks\.[a-z]{2,}$""", re.I)
#: The unlock form on a fastilinks view page: its action is the unlock
#: endpoint and its hidden inputs carry the session token.
FASTILINKS_FORM_RE = re.compile(
    r"""<form\s+[^>]*action=["']([^"']*)["'][^>]*>(.*?)</form>""",
    re.I | re.S)
#: Hidden inputs of that form, name before value (the shape the live
#: pages carry).
FASTILINKS_INPUT_RE = re.compile(
    r"""<input\s+[^>]*name=["']([^"']+)["'][^>]*value=["']([^"']*)["']""",
    re.I)
#: Every anchor on the unlocked mirror page, in page order.
FASTILINKS_ANCHOR_RE = re.compile(
    r"""<a\s+[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
#: Mirror-page anchors that are site furniture, not mirrors.
FASTILINKS_JUNK_MARKERS = (
    "/money", "/faqs", "/contact", "/page/", "/login", "/register",
    "fastilinks",
)


def is_fastilinks_url(url: str) -> bool:
    """True for a fastilinks view URL on any front: /view/<id>."""
    try:
        parts = urllib.parse.urlsplit(url or "")
        host = (parts.hostname or "").lower()
    except Exception:
        return False
    return bool(host and FASTILINKS_HOST_RE.search(host)
                and (parts.path or "").startswith("/view/"))


#: MediaFire file-page URL: ``/file/<id>/`` with an optional filename tail.
#: The download button's href is the direct file URL
#: ``https://downloadNNNN.mediafire.com/<token>/<fileid>/<filename>``.
MEDIAFIRE_FILE_RE = re.compile(
    r"""^https?://(?:www\.)?mediafire\.com/file/[A-Za-z0-9]+(?:/[^?#]*)?$""",
    re.I)
MEDIAFIRE_DIRECT_RE = re.compile(
    r"""https://download\d+\.mediafire\.com/[^"'<\s]+""")

#: Page-fetch headers for MediaFire (verified live 2026-12-09 from the
#: Oracle VM): a bare browser UA answers 403 on the file page, while
#: this fuller browser set answers 200 with the download href in the
#: HTML. The download endpoint itself needs no Referer.
MEDIAFIRE_PAGE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
    "Referer": "https://www.mediafire.com/",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Upgrade-Insecure-Requests": "1",
}


def is_mediafire_file(url: str) -> bool:
    """True for a ``mediafire.com/file/<id>`` page URL."""
    return bool(MEDIAFIRE_FILE_RE.match((url or "").strip()))


def unwrap_doodstream(url: str, fetch=None, verify: bool = True,
                      referer: str | None = None) -> dict:
    """
    Doodstream URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (the documented CloudStream/JDownloader chain; NO live file was found
    in the 2026-11-13 sample to read the literal page shape from, so the two
    published `pass_md5` forms both match and the live yield below is the
    honest check): /d/<id> or /e/<id> -> the embed page (the host redirects to
    its current brand host, playmogo.com as measured) -> the page's `pass_md5`
    token -> GET /pass_md5/<token> on the host the embed fetch landed on,
    with the embed page as Referer -> the response body is the direct video
    URL, which is then Range-probed like every other byte endpoint. The
    direct URL carries its own token/expiry query, so it is re-resolved per
    play and never served from storage. `verify=False` stops after the
    pass_md5 answer (status `unverified`).
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_DOODSTREAM, clean_url)
    _withheld_referrer(result, referer)
    parsed = doodstream_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a doodstream URL")
        return result

    host = (urllib.parse.urlsplit(
        clean_url if "://" in clean_url else f"https:{clean_url}").hostname or "")
    embed_url = f"https://{host}/e/{parsed['id']}"
    status, body, _headers, final_url = fetch(embed_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"doodstream embed page HTTP {status}")
        return result
    page = _page_text(body)
    if DOODSTREAM_REMOVED_RE.search(page):
        result["status"] = "dead"
        result["notes"].append("doodstream says the resource has been removed")
        return result

    m = DOODSTREAM_PASS_MD5_RE.search(page)
    if not m:
        result["status"] = "unknown"
        result["notes"].append("doodstream embed page publishes no pass_md5")
        return result
    md5 = m.group(1) or m.group(2)
    # The pass_md5 endpoint lives on the host the embed fetch landed on (the
    # redirect target), not the host the catalog row named.
    landed = final_url or embed_url
    pass_url = urllib.parse.urljoin(landed, f"/pass_md5/{md5}")
    status, body, _headers, _final = fetch(pass_url, headers={"Referer": landed})
    direct = _page_text(body).strip()
    if status != 200 or not direct.startswith("http"):
        result["status"] = "unknown"
        result["notes"].append(
            f"doodstream pass_md5 HTTP {status}"
            + (" — the answer was not a direct URL" if status == 200 else ""))
        return result

    result["final_url"] = direct
    result["sources"] = [{"url": direct, "mime": "video/mp4", "label": ""}]
    _expires_at, result["expires_in"] = duration_expiry_from_url(direct)
    result["signed_params"] = sorted(signature_params(direct))
    return _finish_media(result, fetch, verify,
                         req_headers={"Referer": landed})


# ---------------------------------------------------------------------------
# direct media (Phase 5, 2026-11-29)
# ---------------------------------------------------------------------------

#: Path suffixes that make a stored URL the media itself (no page to
#: unwrap): an HLS master or a single video file. The list is deliberately
#: narrow — a bare `.mp4` on an unknown host is still a claim the Range
#: probe must prove, and anything without a suffix here is "unknown",
#: never a file.
DIRECT_MEDIA_SUFFIX_RE = re.compile(r"\.(?:m3u8|mp4|mkv|webm|mov)$", re.I)

_DIRECT_MEDIA_MIME = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
}


def unwrap_direct_media(url: str, fetch=None, verify: bool = True,
                        referer: str | None = None) -> dict:
    """
    Direct-media URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    The stored URL IS the media: an HLS master (aryzap-vod, `.m3u8`) or a
    signed MP4 (bcdnxw, `?sign=…&t=…`). There is no page to unwrap and no
    token to mint — the resolver is the identity function plus the Range
    probe every other unwrapper ends with (`probe_range` already counts
    an HLS master as active streaming media). A URL whose path names no
    media suffix is "unknown" (never served as a file); a 404/410 on the
    probe is "dead" (signature expired or file gone); a 403/429 is
    "blocked" (signature or rate limit, never death). Expiry is read off
    the signed query best-effort (`duration_expiry_from_url`); a URL that
    carries no parsable expiry keeps `expires_in` None and says so in
    `notes`, exactly like the other unwrappers. `verify=False` stops
    after the identity step (status `unverified`).
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result("direct-media", clean_url)
    _withheld_referrer(result, referer)
    path = (urllib.parse.urlsplit(
        clean_url if "://" in clean_url else f"https:{clean_url}").path or "")
    m = DIRECT_MEDIA_SUFFIX_RE.search(path)
    if not m:
        result["status"] = "unknown"
        result["notes"].append("not a direct media URL (no media suffix)")
        return result
    suffix = m.group(0).lower()
    result["final_url"] = clean_url
    result["sources"] = [{"url": clean_url,
                          "mime": _DIRECT_MEDIA_MIME.get(suffix, ""),
                          "label": ""}]
    _expires_at, result["expires_in"] = duration_expiry_from_url(clean_url)
    result["signed_params"] = sorted(signature_params(clean_url))
    return _finish_media(result, fetch, verify)


def unwrap_vidout(url: str, fetch=None, verify: bool = True,
                  referer: str | None = None) -> dict:
    """
    Vidout page URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-11-13, Phase C item 3): the vidout player
    resolves a title through a public TMDB lookup and a public GitHub API.
    vidout.pages.dev/<movie|tv>/<imdb> -> GET db.wecollege.net/3/find/<imdb>
    ?external_source=imdb_id (TMDB JSON; movie_results[0].id / tv_results[0].id)
    -> GET raw.githubusercontent.com/Watchout2025/api/refs/heads/main/hls/movie/<tmdb>
    (plain-text master.txt URL) or hls/tv/<tmdb>/S<season>.json (JSON
    episode -> master.txt URL). The /tv/<tmdb>/s<s>/e<e> page shape already
    carries the TMDB id, so it skips the find step and goes straight to the
    GitHub API. The master is an HLS playlist on a rotating
    CDN host, Referer-gated: a bare GET 404s, with the vidout page as Referer
    it answers 200 #EXTM3U — so every request in the chain carries the page
    as Referer, and the resolver MUST re-resolve per play and NEVER cache
    the master URL. The master URL is time-limited (a HAR title's master was
    200 at 08:36 PKT; the URL family rotates), so a master that 404s is
    "unknown" (stale URL — the API may refresh it), never "dead".
    verify=True goes one step further than the master: the highest variant
    playlist is fetched and its first segment Range-probed (200/206) — a
    master alone proves the playlist exists, the segment proves the video
    does. The segments wear a .woff2 name (disguised MPEG-TS, served as
    video/MP2T) and are Referer-gated too, so the segment is found by the
    first bare line of the variant playlist, not by a .ts-only match. The
    segment is MPEG-TS (video/mp2t or 0x47 sync) on the urlset masters, or
    fMP4 (.m4s, Shaka Packager on CloudFront) on the TV masters, so both
    shapes count as active.
    (sw5.aurorionacademy.site) does not complete a TLS handshake from the
    Oracle VM egress (curl 000, urllib SSL EOF), so TV verifies as "unknown"
    (transport) from there until that host is reachable again.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_VIDOUT, clean_url)
    _withheld_referrer(result, referer)
    parsed = vidout_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a vidout page URL")
        return result

    kind = parsed["type"]
    imdb_id = parsed["imdb_id"]
    tmdb_id = parsed["tmdb_id"]
    season = parsed["season"] or "1"
    episode = parsed["episode"] or "1"
    page_url = clean_url

    # Step 1: IMDb -> TMDB id via the public wecollege find API. A page URL
    # that already carries a TMDB id (/tv/<tmdb>/s<s>/e<e>) skips this step.
    if not tmdb_id:
        find_url = WECOLLEGE_FIND_URL.format(imdb=imdb_id)
        result["bridge_url"] = find_url
        status, body, _headers, _final = fetch(find_url)
        if status != 200:
            result["status"] = ("unknown" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"wecollege find HTTP {status}")
            return result
        try:
            data = json.loads(_page_text(body))
        except Exception as e:
            result["status"] = "unknown"
            result["notes"].append(f"wecollege find JSON parse error: {e}")
            return result
        results_key = "movie_results" if kind == "movie" else "tv_results"
        matches = data.get(results_key) if isinstance(data, dict) else None
        if matches and isinstance(matches, list) and isinstance(matches[0], dict):
            tmdb_id = str(matches[0].get("id") or "").strip()
        if not tmdb_id:
            result["status"] = "unknown"
            result["notes"].append(f"wecollege find returned no {kind} match for {imdb_id}")
            return result

    # Step 2: TMDB id -> master.txt URL via the public GitHub API.
    if kind == "movie":
        api_url = f"{VIDOUT_API_BASE}/movie/{tmdb_id}"
    else:
        api_url = f"{VIDOUT_API_BASE}/tv/{tmdb_id}/S{season}.json"
    result["bridge_url"] = api_url
    status, body, _headers, _final = fetch(api_url)
    if status != 200:
        result["status"] = ("unknown" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(
            f"vidout api HTTP {status} (title not in the API)"
            if status in (404, 410) else f"vidout api HTTP {status}")
        return result
    master = ""
    if kind == "movie":
        master = _page_text(body).strip().lstrip("\ufeff")
        if not master.startswith("http") or ".txt" not in master.split("?")[0]:
            result["status"] = "unknown"
            result["notes"].append("vidout api answer is not a master URL")
            return result
    else:
        try:
            episodes = json.loads(_page_text(body))
        except Exception as e:
            result["status"] = "unknown"
            result["notes"].append(f"vidout tv api JSON parse error: {e}")
            return result
        if isinstance(episodes, dict):
            master = str(episodes.get(str(episode)) or "").strip()
        if not master.startswith("http"):
            result["status"] = "unknown"
            result["notes"].append(
                f"vidout tv api has no master URL for S{season}E{episode}")
            return result

    result["final_url"] = master
    result["sources"] = [{"url": master, "mime": "application/vnd.apple.mpegurl",
                          "label": "hls"}]
    result["notes"].append(
        "master URL is time-limited and rotates; re-resolve per play, never cache")
    if not verify:
        result["notes"].append("master only; the byte endpoint was not probed")
        return result

    # Step 3: verify the manifest — a ranged GET with the vidout page as
    # Referer (a bare GET 404s on the CDN). The first 1 KB carries the
    # #EXT-X-STREAM-INF lines for the observed playlists; if it does not,
    # re-fetch the whole (small) master for the variant list.
    status, body, headers, _final = fetch(
        master,
        headers={"Range": "bytes=0-1023", "Referer": page_url},
        method="GET")
    if status not in (200, 206):
        result["status"] = ("unknown" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"master playlist HTTP {status}")
        return result
    master_body = _page_text(body)
    if not master_body.startswith("#EXTM3U"):
        result["status"] = "unknown"
        result["notes"].append("master answer is not a playlist")
        return result
    result["http_status"] = status
    result["content_type"] = (headers.get("content-type") or "").split(";")[0].strip().lower()
    result["size_bytes"] = len(body) if isinstance(body, bytes) else None
    variants = _m3u8_variants(master_body, master)
    if not variants:
        status, body, _headers, _final = fetch(
            master, headers={"Referer": page_url}, method="GET")
        if status == 200 and _page_text(body).startswith("#EXTM3U"):
            variants = _m3u8_variants(_page_text(body), master)
    if not variants:
        result["status"] = "unknown"
        result["notes"].append("master playlist names no variant")
        return result
    height, variant_url = max(variants, key=lambda item: item[0])
    if height > 0:
        result["quality"] = f"{height}p"

    # Step 4: the highest variant playlist, then its first segment
    # (a .ts or a disguised .woff2 — see _first_media_segment).
    status, body, _headers, _final = fetch(
        variant_url, headers={"Referer": page_url}, method="GET")
    if status != 200:
        result["status"] = ("unknown" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"variant playlist HTTP {status}")
        return result
    segment_url = _first_media_segment(_page_text(body), variant_url)
    if not segment_url:
        result["status"] = "unknown"
        result["notes"].append("variant playlist names no segment")
        return result
    status, body, headers, _final = fetch(
        segment_url,
        headers={"Range": f"bytes=0-{RANGE_PROBE_BYTES - 1}",
                 "Referer": page_url},
        method="GET")
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if status in (200, 206) and (_ts_segment_ok(body, content_type)
                                 or _is_fmp4_segment(body)):
        result["status"] = "active"
        return result
    result["status"] = ("unknown" if status in (404, 410)
                        else "blocked" if status in (401, 403, 429)
                        else "unknown")
    result["notes"].append(
        f"segment probe HTTP {status} {content_type or 'no content-type'}")
    return result


def _decode_mresult(mresult) -> dict | None:
    """A base64 mresult -> the mirror-code map, or None.

    The helper answers a list (an empty one, ``W10=``, when the file
    has no mirrors) with None instead of crashing on ``.get`` — the
    AttributeError that used to kill unwrap_iqsmart on that answer.
    A value that is not base64 JSON, or JSON that is not a map, is also
    None: the caller names it and moves on instead of dying on it.
    """
    try:
        decoded = json.loads(
            base64.b64decode(mresult or "").decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - a bad mresult is a verdict, not a crash
        return None
    return decoded if isinstance(decoded, dict) else None


def _hanerix_m3u8s(fetch, code: str, referer: str):
    """hanerix.com/e/<code> -> (m3u8s, http_status, note).

    The packed-config hop shared by the iqsmart and theneozen chains:
    fetch the embed page, unpack the Dean Edwards block with the
    repo's own unpacker, read the HLS masters out of it. m3u8s is []
    when the page gives none; http_status is the embed page's status
    when that is the failure, else None; note names what happened
    ("" when the list is usable).
    """
    han_url = f"https://hanerix.com/e/{code}"
    status, body, _headers, _final = fetch(
        han_url, headers={"Referer": referer})
    if status != 200:
        return [], status, f"hanerix embed HTTP {status}"
    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    unpacked = find_packed_config(page)
    if not unpacked:
        return [], None, "hanerix embed page holds no packed config"
    m3u8s = re.findall(
        r"""["'](https?://[^\s"'<>]+\.m3u8[^\s"'<>]*)["']""",
        unpacked,
        re.I,
    )
    if not m3u8s:
        return [], None, "hanerix script publishes no m3u8 stream"
    return m3u8s, None, ""


def _post_form(fetch, url: str, fields: dict, headers: dict):
    """POST urlencoded fields, tolerating a fetch that takes no data kwarg."""
    payload = urllib.parse.urlencode(fields).encode("utf-8")
    post_headers = dict(headers or {})
    post_headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        return fetch(url, headers=post_headers, method="POST", data=payload)
    except TypeError:
        return fetch(url, headers=post_headers, method="POST")


def unwrap_iqsmart(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    iqsmart embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    iqsmart resolves via:
    1. /mymovieapi or /myseriesapi -> fileslug
    2. https://pro.iqsmartgames.com/embedhelper2.php -> base64 mresult
    3. Decode mresult -> Hanerix slug (smwh)
    4. Fetch Hanerix embed -> Dean Edwards unpack -> .m3u8 HLS master
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_IQSMART, clean_url)
    _withheld_referrer(result, referer)
    parsed = iqsmart_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not an iqsmart embed URL")
        return result

    title_id = parsed["id"]
    id_param = "imdbid" if title_id.startswith("tt") else "tmdbid"
    key = parsed["key"]
    if parsed["type"] == "tv":
        season = parsed["season"] or "1"
        episode = parsed["episode"] or "1"
        api_url = f"https://streams.iqsmartgames.com/myseriesapi?{id_param}={title_id}&season={season}&epname={episode}&key={key}"
    else:
        api_url = f"https://streams.iqsmartgames.com/mymovieapi?{id_param}={title_id}&key={key}"

    result["bridge_url"] = api_url
    status, body, headers, final_url = fetch(
        api_url, headers={"Referer": "https://streams.iqsmartgames.com/"})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"iqsmart api HTTP {status}")
        return result

    try:
        api_data = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else body)
    except Exception as e:
        result["status"] = "unknown"
        result["notes"].append(f"iqsmart api JSON error: {e}")
        return result

    data_list = api_data.get("data", [])
    if not data_list or not isinstance(data_list, list):
        result["status"] = "dead"
        result["notes"].append("iqsmart api returned no media data for this title")
        return result

    fileslug = data_list[0].get("fileslug")
    if not fileslug:
        result["status"] = "dead"
        result["notes"].append("iqsmart api data item missing fileslug")
        return result

    helper_url = "https://pro.iqsmartgames.com/embedhelper2.php"
    helper_payload = urllib.parse.urlencode({
        "sid": fileslug,
        "UserFavSite": "",
        "currentDomain": '["pro.iqsmartgames.com"]',
    }).encode("utf-8")
    try:
        h_status, h_body, h_headers, _ = fetch(
            helper_url,
            headers={
                "Referer": "https://pro.iqsmartgames.com/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
            data=helper_payload,
        )
    except TypeError:
        h_status, h_body, h_headers, _ = fetch(
            helper_url,
            headers={
                "Referer": "https://pro.iqsmartgames.com/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
    if h_status != 200:
        result["status"] = "dead" if h_status in (404, 410) else "unknown"
        result["notes"].append(f"iqsmart embedhelper2 HTTP {h_status}")
        return result

    try:
        h_json = json.loads(h_body.decode("utf-8", "replace") if isinstance(h_body, (bytes, bytearray)) else h_body)
    except Exception as e:
        result["status"] = "unknown"
        result["notes"].append(f"iqsmart helper JSON error: {e}")
        return result

    mresult = h_json.get("mresult")
    if not mresult:
        result["status"] = "dead"
        result["notes"].append("iqsmart embedhelper2 returned no mresult")
        return result

    decoded_map = _decode_mresult(mresult)
    if decoded_map is None:
        result["status"] = "unknown"
        result["notes"].append("iqsmart mresult is not a mirror map")
        return result

    han_id = decoded_map.get("smwh")
    if not han_id:
        result["status"] = "unknown"
        result["notes"].append(
            f"iqsmart mresult contains no hanerix backend (keys: {sorted(decoded_map.keys())})")
        return result

    m3u8s, han_status, han_error = _hanerix_m3u8s(
        fetch, han_id, "https://pro.iqsmartgames.com/")
    if not m3u8s:
        result["status"] = "dead" if han_status in (404, 410) else "unknown"
        result["notes"].append(han_error)
        return result

    result["final_url"] = m3u8s[0]
    result["sources"] = [{"url": u, "mime": "application/vnd.apple.mpegurl", "label": "HLS"} for u in dict.fromkeys(m3u8s)]
    result["quality"] = "HLS"

    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify, req_headers={"Referer": "https://hanerix.com/"})


def _theneozen_parse_size(text: str) -> int:
    """'3.94 GB' / '1.19 GB' / '700 MB' -> bytes; 0 when unparsable."""
    match = re.match(r"\s*([\d.]+)\s*(gb|mb|kb|b)\s*$", (text or "").strip(), re.I)
    if not match:
        return 0
    mult = {"gb": 1024 ** 3, "mb": 1024 ** 2, "kb": 1024, "b": 1}[match.group(2).lower()]
    try:
        return int(float(match.group(1)) * mult)
    except ValueError:
        return 0


def _theneozen_file_score(item: dict) -> tuple:
    """The file-index ranking: release print first (WEB-DL > WEBRip >
    HDTV > HDTC/HDTS/CAM), then resolution, then size. The filenames
    carry the print, so the best copy is picked before any byte moves."""
    name = str(item.get("filename") or "").lower()
    if "web-dl" in name or "webdl" in name or "web dl" in name:
        print_rank = 4
    elif "webrip" in name or "web-rip" in name:
        print_rank = 3
    elif "hdtv" in name:
        print_rank = 2
    elif any(token in name for token in (
            "hdtc", "hdts", "hdcam", "telesync", " cam", "camrip", "hd-cam")):
        print_rank = 1
    else:
        print_rank = 0
    match = re.search(r"(\d{3,4})p", name)
    resolution = int(match.group(1)) if match else 0
    return (print_rank, resolution, _theneozen_parse_size(str(item.get("fsize") or "")))


def _theneozen_rank_files(data) -> list:
    """The file-index rows, best copy first (see _theneozen_file_score)."""
    rows = [item for item in (data or []) if isinstance(item, dict)
            and str(item.get("fileslug") or "").strip()]
    rows.sort(key=_theneozen_file_score, reverse=True)
    return rows


def unwrap_theneozen(url: str, fetch=None, verify: bool = True,
                     referer: str | None = None) -> dict:
    """
    theneozen embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09, netcap multimovies §5 + a VM
    replay of every hop): the multimovies GD-mirror embed URL carries
    the IMDb/TMDb id and a key; GET /mymovieapi (movies) or
    /myseriesapi (series) on the streams host WITH Referer = the embed
    page — without it the API answers 403 "Invalid dg" — and the file
    index answers: real release filenames + fileslugs + sizes, so
    HDTC vs WEB-DL is visible before any byte moves. The best file
    (WEB-DL over HDTC/CAM, then higher resolution, then larger size)
    is loaded as pro host /evid/<fileslug>, which 302s to a minted
    /svid/<token> player page; POST /embedhelper2.php
    (sid=<fileslug>, UserFavSite empty, currentDomain=[streams host,
    pro host], Referer = the svid page) answers sources + a base64
    mresult of per-mirror codes. The streamhg mirror
    (hanerix.com/e/<code>) is resolved through its packed config to
    an HLS master and Range-probed; the health check POST
    /embeds/check_st_strm.php carries that mirror's
    encryptedValue/encryptedSiteName/encryptedApiKey from the helper
    answer (opaque per-mint values, forwarded, never stored) and its
    "Online" answer is recorded — a non-Online answer is a note, the
    Range probe is the verdict. The insertunit default mirror from
    the old checkup did NOT appear in the live session
    (contradiction C7); this flow is the live path and insertunit is
    never assumed. The other mirrors in the helper answer (byse,
    earnvids) are separate players and are named, not resolved here.
    The TV path (/myseriesapi) follows the iqsmart sibling's shape
    and is NOT yet live-proven for theneozen.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_THENEOZEN, clean_url)
    _withheld_referrer(result, referer)
    parsed = theneozen_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a theneozen embed URL")
        return result
    title_id = parsed["id"]
    id_param = "imdbid" if title_id.startswith("tt") else "tmdbid"
    key = parsed["key"]
    if not key:
        result["status"] = "unknown"
        result["notes"].append("theneozen embed URL carries no key")
        return result
    if parsed["type"] == "tv":
        season = parsed["season"] or "1"
        episode = parsed["episode"] or "1"
        api_url = (f"https://{THENEOZEN_STREAMS_HOST}/myseriesapi"
                   f"?{id_param}={title_id}&season={season}&epname={episode}&key={key}")
    else:
        api_url = (f"https://{THENEOZEN_STREAMS_HOST}/mymovieapi"
                   f"?{id_param}={title_id}&key={key}")
    result["bridge_url"] = api_url
    status, body, _headers, _final = fetch(
        api_url, headers={"Referer": clean_url})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"theneozen file-index API HTTP {status}")
        return result
    try:
        api_data = json.loads(_page_text(body))
    except Exception:  # noqa: BLE001 - a bad file-index answer must not crash
        result["status"] = "unknown"
        result["notes"].append("theneozen file-index answer is not JSON")
        return result
    ranked = _theneozen_rank_files((api_data or {}).get("data"))
    if not ranked:
        result["status"] = "dead"
        result["notes"].append("theneozen file index returned no media data for this title")
        return result
    result["files"] = [{"filename": str(item.get("filename") or ""),
                        "fsize": str(item.get("fsize") or "")}
                       for item in ranked]
    streams_root = f"https://{THENEOZEN_STREAMS_HOST}/"
    pro_root = f"https://{THENEOZEN_PRO_HOST}/"
    for item in ranked:
        fileslug = str(item.get("fileslug") or "").strip()
        result["file"] = {"filename": str(item.get("filename") or ""),
                          "fsize": str(item.get("fsize") or "")}
        # The evid page 302s to the minted svid player page; the
        # Location header is lowercase on the live host, so the lookup
        # is case-insensitive (the real transport lowercases header
        # keys; a mock may not).
        evid_url = f"https://{THENEOZEN_PRO_HOST}/evid/{fileslug}"
        status, _body, headers, _final = fetch(
            evid_url, headers={"Referer": streams_root}, follow=False)
        location = {str(k).lower(): v for k, v in (headers or {}).items()}.get("location") or ""
        svid_url = str(location).strip()
        if status not in (301, 302, 303, 307, 308) or not svid_url:
            result["notes"].append(
                f"theneozen evid HTTP {status} for {fileslug}: no svid redirect")
            continue
        if not svid_url.lower().startswith("http"):
            svid_url = pro_root + svid_url.lstrip("/")
        status, _body, _headers, _final = fetch(
            svid_url, headers={"Referer": streams_root})
        if status != 200:
            result["notes"].append(f"theneozen svid page HTTP {status}")
            continue
        helper_url = f"https://{THENEOZEN_PRO_HOST}/embedhelper2.php"
        status, body, _headers, _final = _post_form(
            fetch, helper_url,
            {"sid": fileslug, "UserFavSite": "",
             "currentDomain": f'["{THENEOZEN_STREAMS_HOST}","{THENEOZEN_PRO_HOST}"]'},
            {"Referer": svid_url, "Origin": pro_root.rstrip("/")})
        if status != 200:
            result["notes"].append(f"theneozen embedhelper2 HTTP {status}")
            continue
        try:
            helper = json.loads(_page_text(body))
        except Exception:  # noqa: BLE001 - a bad helper answer costs this file only
            result["notes"].append("theneozen embedhelper2 answer is not JSON")
            continue
        if helper.get("domain_blocked"):
            result["notes"].append("theneozen helper reports the domain blocked")
            continue
        decoded = _decode_mresult(helper.get("mresult"))
        if decoded is None:
            result["notes"].append("theneozen mresult is not a mirror map")
            continue
        han_id = decoded.get("smwh")
        if not han_id:
            alternates = sorted(
                str(((helper.get("sources") or {}).get(code) or {}).get("friendlyName") or code)
                for code in decoded.keys())
            result["notes"].append(
                "theneozen mresult has no streamhg mirror "
                f"(alternates: {', '.join(alternates) or 'none'})")
            continue
        source = (helper.get("sources") or {}).get("smwh") or {}
        if source.get("encryptedValue") and source.get("encryptedSiteName") \
                and source.get("encryptedApiKey"):
            check_status, check_body, _h, _f = _post_form(
                fetch, f"https://{THENEOZEN_PRO_HOST}/embeds/check_st_strm.php",
                {"fileCode": source["encryptedValue"],
                 "siteName": source["encryptedSiteName"],
                 "key": source["encryptedApiKey"]},
                {"Referer": svid_url, "Origin": pro_root.rstrip("/")})
            check_text = _page_text(check_body).strip()
            result["notes"].append(
                f"theneozen stream health check: HTTP {check_status} {check_text[:40] or 'empty'}")
        else:
            result["notes"].append(
                "theneozen helper carries no encrypted health-check fields; skipping the check")
        m3u8s, han_status, han_error = _hanerix_m3u8s(
            fetch, han_id, pro_root)
        if not m3u8s:
            result["notes"].append(han_error)
            continue
        result["final_url"] = m3u8s[0]
        result["sources"] = [
            {"url": u, "mime": "application/vnd.apple.mpegurl", "label": "HLS"}
            for u in dict.fromkeys(m3u8s)]
        result["quality"] = "HLS"
        _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
        result["signed_params"] = sorted(signature_params(result["final_url"]))
        return _finish_media(result, fetch, verify, req_headers={"Referer": "https://hanerix.com/"})
    result["status"] = "unknown"
    result["notes"].append("theneozen file index gave no resolvable file")
    return result


def unwrap_filmu(url: str, fetch=None, verify: bool = True,
                 referer: str | None = None) -> dict:
    """
    Filmu/Vidly embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Filmu embed redirects or renders via Vidly, publishing a signed HLS stream URL.
    Probing media endpoints requires `Referer: https://vidly.pro/`.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_FILMU, clean_url)
    _withheld_referrer(result, referer)
    parsed = filmu_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a filmu or vidly embed URL")
        return result

    status, body, headers, final_url = fetch(
        clean_url, headers={"Referer": "https://vidly.pro/"})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"filmu page HTTP {status}")
        return result

    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    m3u8s = re.findall(r"""https?://[^\s"'<>]+\.m3u8[^\s"'<>]*""", page)
    if not m3u8s:
        result["status"] = "dead"
        result["notes"].append("filmu page publishes no m3u8 stream")
        return result

    clean_m3u8 = m3u8s[0].replace(r"\u0026", "&").replace("&amp;", "&").rstrip("\\")
    result["final_url"] = clean_m3u8
    result["sources"] = [{"url": clean_m3u8, "mime": "application/vnd.apple.mpegurl", "label": "HLS"}]
    result["quality"] = "HLS"

    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    return _finish_media(result, fetch, verify, req_headers={"Referer": "https://vidly.pro/"})


def unwrap_cineverse(url: str, fetch=None, verify: bool = True,
                     referer: str | None = None) -> dict:
    """
    Cineverse embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Cineverse uses proxy.php (Bingr/Vidrift backend) to resolve streams.
    If direct Vidrift stream is available, resolves it.
    If Vidbolt fallback embed is offered, resolves via unwrap_vidbolt.

    Per-title sub-server parse (2026-12-09 double-verify correction):
    the modiplay sub-server set is per-title (3–4 observed; vsembed is
    absent on some titles, e.g. Pirates 2011) — so the embed page's
    proxy.php list is parsed fresh on every resolve instead of assuming
    a fixed set. A listed vsembed entry is tried first (true 1080p
    direct mp4, via unwrap_vsembed); when vsembed is absent — or its
    chain fails — the bingr/vidrift chain below runs unchanged.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_CINEVERSE, clean_url)
    _withheld_referrer(result, referer)
    parsed = cineverse_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a cineverse embed URL")
        return result

    tmdb_id = parsed["tmdb_id"]
    if parsed["type"] == "tv":
        s = parsed["season"] or "1"
        e = parsed["episode"] or "1"
        c_param = f"{tmdb_id}:tv:{s}:{e}"
    else:
        c_param = f"{tmdb_id}:movie:0:0"

    # Per-title sub-server parse (see docstring): fetch the embed page
    # and read its proxy.php list fresh. A listed vsembed entry is tried
    # first (via unwrap_vsembed); when it is absent, or its chain fails,
    # fall through to the bingr/vidrift chain below — never return the
    # failure. (Vidara chaining waits on fix/vidara-resolver landing;
    # unwrap_vidara does not exist on this branch.)
    embed_status, embed_body, _h, _u = fetch(clean_url)
    if embed_status == 200:
        embed_page = _page_text(embed_body)
        servers: dict[str, str] = {}
        for server, code in re.findall(
                r"/proxy\.php\?p=([a-z0-9]+)(?:&amp;|&)c=([^\"&]+)", embed_page):
            servers.setdefault(server, code)
        if "vsembed" in servers:
            origin = (
                f"{urllib.parse.urlsplit(clean_url).scheme}://"
                f"{urllib.parse.urlsplit(clean_url).netloc}")
            vs_verdict = unwrap_vsembed(
                f"{origin}/proxy.php?p=vsembed&c={servers['vsembed']}",
                fetch=fetch, verify=verify)
            if vs_verdict.get("status") == "active":
                vs_verdict["service"] = SERVICE_CINEVERSE
                vs_verdict["notes"].insert(
                    0, "cineverse chained through vsembed "
                    "(per-title server list)")
                return vs_verdict

    proxy_url = f"https://rozgarlelo.modiplay.xyz/proxy.php?p=bingr&c={c_param}&noredirect=1"
    result["bridge_url"] = proxy_url
    status, body, headers, _ = fetch(proxy_url, headers={"Referer": clean_url})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"cineverse proxy HTTP {status}")
        return result

    page = body if isinstance(body, str) else (body or b"").decode("utf-8", "replace")
    m_src = re.search(r"""var\s+(?:directSrc|src)\s*=\s*['"]([^'"]+)['"]""", page)
    if m_src:
        src = m_src.group(1).replace(r"\/", "/")
        full_src = urllib.parse.urljoin(proxy_url, src)
        if "vidrift.net" in full_src or "/stream_proxy.php" in full_src or ".m3u8" in full_src:
            result["final_url"] = full_src
            result["sources"] = [{"url": full_src, "mime": "application/vnd.apple.mpegurl", "label": "HLS"}]
            result["quality"] = "HLS"
            _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
            result["signed_params"] = sorted(signature_params(result["final_url"]))
            return _finish_media(result, fetch, verify,
                         req_headers={**VIDRIFT_BROWSER_HEADERS,
                                      "Referer": VIDRIFT_EMBED_REFERER})

    # The proxy's current shape (measured 2026-11-13): a wrapper page with an
    # <iframe> to the vidrift embed instead of a directSrc or EMBED_URL. The
    # iframe is the player the page actually shows, so it is tried before the
    # older EMBED_URL fallback. Chain through the vidrift unwrapper and keep
    # the cineverse service label.
    m_iframe = CINEVERSE_VIDRIFT_IFRAME_RE.search(page)
    if m_iframe and is_vidrift_embed(m_iframe.group(1)):
        vr_verdict = unwrap_vidrift(m_iframe.group(1), fetch=fetch, verify=verify)
        vr_verdict["service"] = SERVICE_CINEVERSE
        vr_verdict["notes"].insert(0, f"cineverse chained through vidrift: {m_iframe.group(1)}")
        return vr_verdict

    # Check fallback EMBED_URL (e.g. vidbolt)
    m_embed = re.search(r"""var\s+EMBED_URL\s*=\s*['"]([^'"]+)['"]""", page)
    if m_embed:
        embed_target = m_embed.group(1).replace(r"\/", "/")
        if is_vidbolt_embed(embed_target):
            vb_verdict = unwrap_vidbolt(embed_target, fetch=fetch, verify=verify)
            vb_verdict["service"] = SERVICE_CINEVERSE
            vb_verdict["notes"].insert(0, f"cineverse chained through vidbolt: {embed_target}")
            return vb_verdict

    # A proxy page that carries none of the three known offers is a shape that
    # moved again, not a dead file: the title may still be on the backend.
    result["status"] = "unknown"
    result["notes"].append("cineverse proxy page carries no vidrift stream, vidrift "
                           "embed, or supported fallback embed")
    return result


def unwrap_vsembed(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    vsembed code -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09, Multimovies §2.6, movie code ``zl1it``
    and episode code ``skugn``): ``GET vsembed.com/api/download/tiers?s=<code>``
    answers 200 JSON ``{"data": {"tiers": [{"file": "1080p", "size_bytes": …},
    …]}}``; ``GET vsembed.com/api/download/get?s=<code>&t=<tier>`` answers
    302 to a bare-IP mp4 (``/e/<epoch>/…``, epoch ≈ now + 5 h). No auth.
    The 1080p size 2,338,305,997 B matched the known value exactly, and a
    Range probe of the minted file answers 206 video/mp4.

    Cache the CODE, never the file URL: the mint expires in ~5 h, so a
    banked URL is stale by the next play while the code re-mints. The
    resolver picks the tallest tier and records the other tiers in `notes`.

    Timing (double-verify, fresh Sinners probe 2026-12-09): tiers 0.69 s
    + get 0.87 s ≈ 1.6 s to the file URL, ~2.2 s to first bytes — NOT
    under 1 s, despite the earlier claim.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_VSEMBED, clean_url)
    _withheld_referrer(result, referer)
    parsed = vsembed_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a vsembed URL")
        return result

    code = parsed["code"]
    page_url = f"https://vsembed.com/{code}"
    tiers_url = ("https://vsembed.com/api/download/tiers?s="
                 + urllib.parse.quote(code))
    status, body, _headers, _final = fetch(
        tiers_url, headers={"Referer": page_url})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"vsembed tiers HTTP {status}")
        return result
    try:
        payload = json.loads(_page_text(body))
    except Exception as e:
        result["status"] = "unknown"
        result["notes"].append(f"vsembed tiers JSON parse error: {e}")
        return result
    tiers = ((payload or {}).get("data") or {}).get("tiers") or []
    ranked = []
    for tier in tiers:
        label = str((tier or {}).get("file") or "").strip()
        match = re.fullmatch(r"(\d+)p", label)
        if not match:
            continue
        ranked.append((int(match.group(1)), label,
                       (tier or {}).get("size_bytes")))
    if not ranked:
        result["status"] = "dead"
        result["notes"].append("vsembed tiers lists no file for this code")
        return result
    ranked.sort(reverse=True)
    height, label, size_bytes = ranked[0]
    result["notes"].append(
        "tiers: " + ", ".join(
            f"{name} ({size} B)" if isinstance(size, int) else name
            for _h, name, size in ranked))

    get_url = ("https://vsembed.com/api/download/get?s="
               + urllib.parse.quote(code) + "&t=" + urllib.parse.quote(label))
    status, _body, headers, _final = fetch(
        get_url, headers={"Referer": page_url}, follow=False)
    if status not in (301, 302, 303, 307, 308):
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"vsembed get HTTP {status} (no redirect to a file)")
        return result
    location = ((headers or {}).get("location") or "").strip()
    if not location:
        result["status"] = "unknown"
        result["notes"].append("vsembed get answered without a redirect Location")
        return result
    final_url = urllib.parse.urljoin(get_url, location)
    result["final_url"] = final_url
    result["sources"] = [{"url": final_url, "mime": "video/mp4",
                          "label": label, "size_bytes": size_bytes}]
    result["quality"] = label
    _expires_at, result["expires_in"] = _vsembed_expiry_from_url(final_url)
    result["signed_params"] = sorted(signature_params(final_url))
    result["notes"].append(
        "re-mint per play: cache the code, never the file URL (5h expiry)")
    return _finish_media(result, fetch, verify)


def _gofile_website_token(account_token: str, window_offset: int = 0) -> str:
    """sha256(UA :: language :: accountToken :: 4h-window :: salt)."""
    window = int(time.time() // GOFILE_WT_WINDOW_SECONDS) + window_offset
    raw = (f"{GOFILE_USER_AGENT}::{GOFILE_LANGUAGE}::{account_token}::"
           f"{window}::{GOFILE_WT_SALT}")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _gofile_content_id(url: str) -> str:
    """The content id out of a gofile page URL, or the bare id itself."""
    match = GOFILE_ID_RE.search(url or "")
    if match:
        return match.group(1)
    candidate = (url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9]{6,}", candidate):
        return candidate
    return ""


def _gofile_pick_child(children) -> dict | None:
    """The file to hand back: a video file first (biggest), else the largest file."""
    if isinstance(children, dict):
        files = list(children.values())
    elif isinstance(children, list):
        files = children
    else:
        files = []
    files = [c for c in files if isinstance(c, dict) and c.get("link")
             and (c.get("type") or "file") == "file"]
    if not files:
        return None
    videos = [c for c in files
              if (c.get("name") or "").lower().endswith(GOFILE_VIDEO_EXTS)]
    pool = videos if videos else files
    return max(pool, key=lambda c: int(c.get("size") or 0))


def _gofile_contents(fetch, content_id: str, token: str,
                     window_offset: int = 0):
    """One /contents call: (status, parsed-json-or-None, error-string)."""
    headers = {
        "Authorization": "Bearer " + token,
        "X-Website-Token": _gofile_website_token(token, window_offset),
        "X-BL": GOFILE_LANGUAGE,
        "User-Agent": GOFILE_USER_AGENT,
        "Accept": "*/*",
        "Origin": "https://gofile.io",
        "Referer": "https://gofile.io/",
    }
    url = (f"{GOFILE_API}/contents/{content_id}?page=1&pageSize=1000"
           "&sortField=createTime&sortDirection=-1")
    status, body, _headers, _final = fetch(url, headers=headers,
                                            timeout=GOFILE_TIMEOUT)
    if status == 0:
        return 0, None, str(body)[:200]
    try:
        return status, json.loads(_page_text(body)), ""
    except Exception:
        return status, None, "contents answer is not JSON"


def unwrap_gofile(url: str, fetch=None, verify: bool = True) -> dict:
    """
    gofile page URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Light-speed chain (verified live 2026-11-08): POST /accounts for a guest
    token, GET /contents/<id> with the computed website token in the
    X-Website-Token header, one auth'd Range probe of the picked file. No page
    fetch, no JS. The bare direct link 302s without the Authorization header,
    so the probe that proves the file MUST carry it — a bare probe is not a
    proof here, it is a redirect. The token is never persisted: the next press
    re-unwraps with a fresh guest token (the cached bare link 302s and is
    treated as stale, exactly like any other expired signature).

    A folder with no video file answers `unknown` (nothing playable), never a
    zip as a "playable" file: the resolver's verdict contract only accepts
    `active`, and a zip never probes active.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_GOFILE, url)
    content_id = _gofile_content_id(result["embed_url"])
    if not content_id:
        result["status"] = "unknown"
        result["notes"].append("not a gofile content URL")
        return result
    result["file_id"] = content_id

    status, body, _headers, _final = fetch(
        f"{GOFILE_API}/accounts", method="POST",
        headers={"User-Agent": GOFILE_USER_AGENT, "Origin": "https://gofile.io"},
        timeout=GOFILE_TIMEOUT)
    token = ""
    if status == 200:
        try:
            token = (json.loads(_page_text(body)).get("data") or {}).get("token") or ""
        except Exception:
            token = ""
    if not token:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"guest account HTTP {status}")
        return result

    data = None
    for offset in (0, -1):
        status, parsed, error = _gofile_contents(fetch, content_id, token, offset)
        if status == 200 and isinstance(parsed, dict) and parsed.get("status") == "ok":
            data = parsed.get("data") or {}
            break
        if isinstance(parsed, dict) and parsed.get("status") == "error-notFound":
            result["status"] = "dead"
            result["notes"].append("gofile: content not found (folder deleted)")
            return result
        if isinstance(parsed, dict) and parsed.get("status") == "error-notPremium":
            continue  # previous 4h window, then the salt has rotated
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"contents HTTP {status}" + (f": {error}" if error else ""))
        return result
    if data is None:
        result["status"] = "unknown"
        result["notes"].append(
            "contents answers error-notPremium on both 4h windows: the website-token "
            "salt has rotated — update GOFILE_WT_SALT from the live wt.obf.js")
        return result

    child = _gofile_pick_child(data.get("children"))
    if child is None:
        result["status"] = "unknown"
        result["notes"].append("folder holds no file with a direct link")
        return result
    result["final_url"] = absolutize(str(child.get("link") or ""))
    result["sources"] = [{"url": result["final_url"], "mime": "",
                          "label": str(child.get("name") or "")}]
    if not result["final_url"].lower().startswith("https:"):
        result["status"] = "unknown"
        result["notes"].append("picked child carries no https direct link")
        return result
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result

    def _authed_fetch(url2, headers=None, timeout=DEFAULT_TIMEOUT,
                      method="GET", follow=True):
        merged = dict(headers or {})
        merged["Authorization"] = "Bearer " + token
        return fetch(url2, headers=merged, timeout=timeout,
                     method=method, follow=follow)

    return _finish_media(result, _authed_fetch, True)


# ---------------------------------------------------------------------------
# filepress / filebee — the FileBee download API chain + the prepare/download
# (attempts) chain
# ---------------------------------------------------------------------------
#
# Measured state, 2026-11-24 (Oracle VM egress; probes paced ~1 req/s,
# 1-byte Range / capped bodies only, no live writes):
#
#   * Direct Oracle egress: EVERYTHING is Cloudflare-403 — the file page,
#     /prepare/?f=<id>&m=gpixelFastDownload, and both JSON APIs. The
#     prepare/download browser flow (file page -> Fast Download -> ~2 min
#     server-side prep -> /download/?d=<token> -> Google user-content URL,
#     proven 19:34 23 Nov in the user's residential home browser) cannot
#     run from this egress at all.
#   * Tor egress: the file page is still 403, but /prepare/ serves the SPA
#     shell (200) and the JSON APIs answer. The old downlaod API answers
#     telegramDownload with a live tgfiles deep link; gpixelDownload
#     answers 403 Forbidden; indexDownlaod is DEAD (METHOD_HIDDEN, since
#     23 Nov) and publicDownlaod is dead (METHOD_NOT_FOUND).
#   * WARP egress (23 Nov): the attempts API answers; the old API answers
#     the same as Tor. WARP is NOT connected on the VM now, and connecting
#     it mid-gate is out of scope — the plumbing (warp_proxy,
#     RADD_WARP_PROXY) already exists and the resolver inherits whatever
#     egress the process runs on; nothing here selects an egress.
#
# The current API is the RTK-Query attempts flow (mined from the live bundle
# assets/index-D7Ty4rhA.js, the same file the /prepare/ shell loads):
#
#   POST {origin}/api/downloads/attempts
#     {"fileId": "<24-hex>", "method": "cloudR2Downlaod",
#      "idempotencyKey": "<uuid4>"}
#     -> {"status": true, "data": {"kind": "CHALLENGE",
#          "attemptId": "<32-hex>", "state": "CHALLENGE_PENDING",
#          "challenge": {"profileId", "siteKey", "mode", "action",
#          "cData"}, "tries": 0}}
#   GET  {origin}/api/downloads/attempts/{attemptId}   (WITH the fp_dl cookie
#     the create response sets, else data=null)
#     -> the attempt view; states CHALLENGE_PENDING -> PREPARING -> READY /
#        AUTHORIZED -> LINK_ISSUED (terminal: REFUSED / FALLBACK / ABANDONED /
#        EXPIRED).
#   POST {origin}/api/downloads/attempts/{attemptId}/link  {}
#     -> the minted link (a direct file URL, or a /download/?d=<token> URL
#        that 302s to one). State-gated: while CHALLENGE_PENDING it answers
#        200 status=False err=ATTEMPT_STATE.
#
# The challenge is Cloudflare Turnstile (challenges.cloudflare.com). The
# resolver NEVER attempts it: a CHALLENGE_PENDING attempt returns at once
# with status "blocked" and a challenge_required note. No token is minted,
# no challenge endpoint is called, no clearance is forged or replayed.
# The ~2 min server-side prep is polled ONLY while the attempt says
# PREPARING (i.e. the challenge already passed on this egress), on a
# bounded budget the caller sets — the press path gets a short one, the
# background prefetch pass gets the long one, so a play request never
# blocks on a prep. A poll that runs out of budget is "unknown" with a
# transient marker, never a failure record: the job was still warming.
#
# The old two-POST chain (downlaod / downlaod2, method indexDownlaod) is
# kept as the FIRST hop: mirrors on the older build still answer it, and
# the existing tests pin its behaviour. When it fails softly
# (METHOD_HIDDEN / http:400 / empty answer — never when it is blocked),
# the attempts chain runs. A Telegram deep link (tgfiles.space) is NOT
# playable media: it is reported as telegram-only and never served, and
# never fed to downlaod2 (which 400s on it).
#
# The minted link is a direct file on Google user content (proven 19:34
# 23 Nov: 200 video/mkv, 1.43 GB) or, on the old chain, aws.flapdoodle.cyou
# (522-prone). Either way verify=True Range-probes it and only a 206 with
# real video bytes is "active". Expiry is read off the minted URL itself
# (Google X-Goog-Date + X-Goog-Expires, R2 presigned, or e/s+e) and is
# None when the URL carries none — never invented.
FILEPRESS_API_BASE = "https://new4.filepress.lat"
FILEPRESS_METHOD = "indexDownlaod"
FILEPRESS_TIMEOUT = 15
#: The attempts method behind the prepare surface ("Fast Download" /
#: gpixelFastDownload in the UI is a label, not an API method — the
#: gpixelDownload spelling answers 403 Forbidden on the old API).
FILEPRESS_ATTEMPTS_METHOD = "cloudR2Downlaod"
#: Default poll budget for one prepare: the ~2 min server-side copy plus
#: margin. The press path passes a shorter budget (see fast_fetch
#: FILEPRESS_PRESS_POLL_BUDGET_SECONDS); the background prefetch pass
#: passes this one.
FILEPRESS_POLL_BUDGET_SECONDS = 150.0
#: Seconds between prepare polls — one GET per interval, far inside the
#: ~1 req/s pacing the host is probed at.
FILEPRESS_POLL_INTERVAL_SECONDS = 10.0
_FILEPRESS_ID_RE = re.compile(r"^[0-9a-f]{24}$")
#: Attempt states that may mint a link.
_FILEPRESS_ATTEMPT_READY = frozenset(
    {"READY", "AUTHORIZED", "LINK", "LINK_ISSUED"})
#: Attempt states that end the job without a link.
_FILEPRESS_ATTEMPT_TERMINAL = frozenset(
    {"REFUSED", "FALLBACK", "ABANDONED", "EXPIRED"})


def _filepress_extract_id(url: str) -> str:
    """The 24-hex file id out of a filepress/filebee page URL, or ""."""
    if not url:
        return ""
    u = url.strip()
    # /file/<id>/..., /<id>/, or a bare id
    m = re.search(r"/(?:file/)?([0-9a-f]{24})(?:[/?#]|$)", u)
    if m:
        return m.group(1)
    if _FILEPRESS_ID_RE.match(u):
        return u
    return ""


def _filepress_encode_filename(url: str) -> str:
    """Percent-encode the last path segment of a minted link (spaces,
    brackets and friends break HTTP clients otherwise). The query
    string is left verbatim: a signed URL's `X-Goog-Expires` / signature
    parameters must reach the host exactly as minted — encoding `?`/`&`
    would break the signature. Unquote first so an already-encoded
    segment is not double-encoded."""
    if not url:
        return url
    parts = urllib.parse.urlsplit(url)
    head, sep, tail = parts.path.rpartition("/")
    if not sep:
        return url
    encoded_path = head + sep + urllib.parse.quote(
        urllib.parse.unquote(tail), safe=".-_~")
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, encoded_path,
         parts.query, parts.fragment))


def _filepress_api_call(fetch, endpoint: str, payload_id: str):
    """One FileBee API POST. Returns (ok, data_or_error_note).

    ok=True  -> data is the parsed "data" field (token str, or [link]).
    ok=False -> data is a short machine-readable note for the verdict.
    """
    body = json.dumps({
        "id": payload_id,
        "method": FILEPRESS_METHOD,
        "captchaValue": None,
    }).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Referer": FILEPRESS_API_BASE,
        "User-Agent": USER_AGENT,
    }
    try:
        status, raw, _hdrs, _url = fetch(
            FILEPRESS_API_BASE + endpoint,
            headers=headers, timeout=FILEPRESS_TIMEOUT,
            method="POST", follow=False, data=body,
        )
    except Exception as exc:  # network-level failure: unknown, not dead
        return False, "fetch_error:%s" % type(exc).__name__
    if status in (403, 429):
        return False, "blocked:%d" % status
    if status in (404, 410):
        return False, "dead:%d" % status
    if status != 200:
        return False, "http:%d" % status
    try:
        parsed = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return False, "bad_json"
    if not isinstance(parsed, dict):
        return False, "bad_json"
    if parsed.get("status") is not True:
        # The API's own error vocabulary, verbatim:
        #   METHOD_NOT_FOUND / METHOD_HIDDEN / INDEX_CLONE_FAILED /
        #   INVALID_REQUEST. METHOD_HIDDEN is misleading — it means the
        #   FILE is not in this mirror's index, not that the method is bad.
        return False, str(parsed.get("data") or parsed.get("message") or "api_error")
    return True, parsed.get("data")


def _filepress_google_expiry(url: str) -> tuple[int | None, int | None]:
    """(expires_at epoch, seconds-from-now) for a Google signed URL.

    Google signs with `X-Goog-Date` (the generation instant, UTC,
    `YYYYMMDDTHHMMSSZ`) plus `X-Goog-Expires` (a LIFETIME in seconds) —
    the same shape as R2 presigned, under Google's names. A URL without
    both returns (None, None): no expiry is invented.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    date_raw = (query.get("X-Goog-Date") or [""])[0]
    lifetime_raw = (query.get("X-Goog-Expires") or [""])[0]
    if not date_raw or not lifetime_raw.isdigit():
        return None, None
    try:
        issued = datetime.strptime(date_raw, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None, None
    expires_at = int(issued) + int(lifetime_raw)
    return expires_at, expires_at - int(time.time())


def _filepress_minted_expiry(url: str) -> tuple[int | None, int | None]:
    """(expires_at, seconds) for a minted file URL, or (None, None).

    Tries the shapes the minted hosts actually sign, in order: Google
    X-Goog-Date + X-Goog-Expires, R2/S3 presigned, mxdrop-style absolute
    `e`, pkembed-style `s` + `e`. Nothing parsable is (None, None).
    """
    for reader in (_filepress_google_expiry, r2_presigned_expiry,
                   expiry_from_url, duration_expiry_from_url):
        try:
            expires_at, seconds = reader(url)
        except Exception:
            continue
        if expires_at is not None:
            return expires_at, seconds
    return None, None


def _filepress_parse_envelope(raw) -> tuple[bool | None, object, str]:
    """(ok, data, note) for one FileBee JSON envelope.

    ok=True  -> data is the envelope's "data" field.
    ok=False -> data is the raw "data" field, note names the failure
                (err first: ATTEMPT_STATE / CHALLENGE_REQUIRED /
                METHOD_HIDDEN are the API's own words).
    ok=None  -> not JSON at all (note "bad_json").
    """
    try:
        parsed = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None, None, "bad_json"
    if not isinstance(parsed, dict):
        return None, None, "bad_json"
    if parsed.get("status") is not True:
        note = (parsed.get("err") or parsed.get("data")
                or parsed.get("statusText") or parsed.get("message")
                or "api_error")
        return False, parsed.get("data"), str(note)
    return True, parsed.get("data"), ""


def _filepress_attempts_headers(origin: str) -> dict:
    """The Chrome set the attempts API expects (VidRift lesson: a full
    browser set, no Brotli — stdlib cannot decode it)."""
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Referer": origin + "/",
        "Origin": origin,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "User-Agent": USER_AGENT,
    }


def _filepress_cookie_from(headers, jar: dict) -> dict:
    """Fold a Set-Cookie fp_dl value into the jar (mutated, returned).

    The attempts API is session-bound: a view GET without the cookie the
    create set answers data=null. One cookie per header in this module's
    fetch shape (a dict collapses duplicates); fp_dl is the only session
    cookie the API sets.
    """
    raw = ""
    if isinstance(headers, dict):
        raw = headers.get("set-cookie") or ""
    if not raw:
        return jar
    first = str(raw).split(";")[0].strip()
    if first.startswith("fp_dl="):
        jar["fp_dl"] = first[len("fp_dl="):]
    return jar


def _filepress_cookie_header(jar: dict) -> dict:
    if not jar.get("fp_dl"):
        return {}
    return {"Cookie": "fp_dl=%s" % jar["fp_dl"]}


def _filepress_attempt_create(fetch, file_id: str):
    """One attempts create POST. Returns (attempt_dict_or_None, note, jar).

    A 403/429 is the Cloudflare gate on this egress, not a dead file; a
    404/410 is a mirror without the attempts route; anything else
    non-200 is an HTTP note. Never raises.
    """
    body = json.dumps({
        "fileId": file_id,
        "method": FILEPRESS_ATTEMPTS_METHOD,
        "idempotencyKey": str(uuid.uuid4()),
    }).encode("utf-8")
    jar: dict = {}
    try:
        status, raw, headers, _url = fetch(
            FILEPRESS_API_BASE + "/api/downloads/attempts",
            headers=_filepress_attempts_headers(FILEPRESS_API_BASE),
            timeout=FILEPRESS_TIMEOUT, method="POST", follow=True, data=body)
    except Exception as exc:  # network-level failure: unknown, not dead
        return None, "fetch_error:%s" % type(exc).__name__, jar
    jar = _filepress_cookie_from(headers, jar)
    if status == 0:
        return None, "transport", jar
    if status in (403, 429):
        return None, "blocked:%d" % status, jar
    if status in (404, 410):
        return None, "dead:%d" % status, jar
    if status != 200:
        return None, "http:%d" % status, jar
    ok, data, note = _filepress_parse_envelope(raw)
    if ok is not True or not isinstance(data, dict):
        return None, note or "bad_envelope", jar
    return data, "", jar


def _filepress_attempt_view(fetch, attempt_id: str, jar: dict):
    """One attempt-view GET, with the fp_dl cookie. Returns
    (view_dict_or_None, note, jar). A view without the cookie answers
    data=null, which is the session binding proving itself — note
    "no_session_cookie", not a JSON error."""
    try:
        status, raw, headers, _url = fetch(
            FILEPRESS_API_BASE + "/api/downloads/attempts/" + attempt_id,
            headers={**_filepress_attempts_headers(FILEPRESS_API_BASE),
                     **_filepress_cookie_header(jar)},
            timeout=FILEPRESS_TIMEOUT, method="GET", follow=True)
    except Exception as exc:
        return None, "fetch_error:%s" % type(exc).__name__, jar
    jar = _filepress_cookie_from(headers, jar)
    if status == 0:
        return None, "transport", jar
    if status in (403, 429):
        return None, "blocked:%d" % status, jar
    if status in (404, 410):
        return None, "dead:%d" % status, jar
    if status != 200:
        return None, "http:%d" % status, jar
    ok, data, note = _filepress_parse_envelope(raw)
    if ok is not True:
        return None, note or "bad_envelope", jar
    if data is None:
        return None, "no_session_cookie", jar
    if not isinstance(data, dict):
        return None, "bad_envelope", jar
    return data, "", jar


def _filepress_attempt_link(fetch, attempt_id: str, jar: dict):
    """One link-mint POST ({}). Returns (data_or_None, note). The server
    gates this on state: while CHALLENGE_PENDING it answers 200
    status=False err=ATTEMPT_STATE, which is a note, not a link."""
    try:
        status, raw, _headers, _url = fetch(
            FILEPRESS_API_BASE + "/api/downloads/attempts/"
            + attempt_id + "/link",
            headers={**_filepress_attempts_headers(FILEPRESS_API_BASE),
                     **_filepress_cookie_header(jar)},
            timeout=FILEPRESS_TIMEOUT, method="POST", follow=True, data=b"{}")
    except Exception as exc:
        return None, "fetch_error:%s" % type(exc).__name__
    if status == 0:
        return None, "transport"
    if status in (403, 429):
        return None, "blocked:%d" % status
    if status in (404, 410):
        return None, "dead:%d" % status
    if status != 200:
        return None, "http:%d" % status
    ok, data, note = _filepress_parse_envelope(raw)
    if ok is not True:
        return None, note or "bad_envelope"
    return data, ""


def _filepress_extract_minted(data) -> str:
    """The playable-or-download URL out of a link answer, or "".

    The link answer is a bare URL string on the proven shape; a dict is
    read defensively (url/link/download_url/downloadUrl/href first, then
    a bare token under d/token/downloadToken, which names
    /download/?d=<token>).
    """
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, dict):
        for key in ("url", "link", "download_url", "downloadUrl", "href"):
            value = data.get(key)
            if isinstance(value, str) and value.strip().startswith("http"):
                return value.strip()
        for key in ("d", "token", "downloadToken"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return (FILEPRESS_API_BASE + "/download/?d="
                        + urllib.parse.quote(value.strip())
                        + "&m=gpixelFastDownload")
    return ""


def _filepress_is_download_hop(url: str) -> bool:
    """True when a minted URL is the FileBee /download/?d=<token> hop
    (the browser flow's last step), not a file. The host + exact path +
    `d` param all have to match: a flapdoodle file URL also starts with
    /download/, but on another host and without the token param."""
    parts = urllib.parse.urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if "filepress" not in host and "filebee" not in host:
        return False
    if (parts.path or "") != "/download/":
        return False
    return "d" in urllib.parse.parse_qs(parts.query)


def _filepress_follow_download(fetch, url: str) -> str:
    """Follow a /download/?d=<token> URL one hop, no-follow: the 302
    Location is the minted file. Returns the Location, or "" when the
    hop does not redirect to a file (a 200 here is the SPA shell — a
    browser step, not a link)."""
    try:
        status, _raw, headers, _url = fetch(
            url, headers={"Referer": FILEPRESS_API_BASE + "/",
                          "User-Agent": USER_AGENT},
            timeout=FILEPRESS_TIMEOUT, method="GET", follow=False)
    except Exception:
        return ""
    if status in (301, 302, 303, 307, 308):
        location = ""
        if isinstance(headers, dict):
            location = (headers.get("location") or "").strip()
        return location
    return ""


def _filepress_legacy_chain(fetch, file_id: str, result: dict, verify: bool):
    """The old two-POST downlaod/downlaod2 chain (method indexDownlaod).

    Returns a verdict dict, or None when the old API is not usable here
    and the attempts chain should run. A verdict is returned for: a
    minted link (whatever the Range probe says — the mint succeeded, so
    the probe is the evidence), a Telegram-only answer, and a block (the
    new API answers the same challenge from the same egress, so retrying
    it spends a request to learn nothing). Soft failures append their
    note to result["notes"] and return None, so the attempts verdict
    still names what the old API said.
    """
    ok, token = _filepress_api_call(fetch, "/api/file/downlaod/", file_id)
    if ok and isinstance(token, str) and token.startswith("http"):
        # The API sometimes answers the first call with a Telegram
        # deep-link (https://tgfiles.space?start=...) instead of a mint
        # token — that file is served via Telegram on this call, and
        # downlaod2 rejects the URL (400 Cast to ObjectId). The same
        # file returns a bare token on a later call (measured 2026-11-20
        # on one filebee.top row: tgfiles, token, tgfiles, token across
        # four calls), so retry the first call once before giving up.
        ok, token = _filepress_api_call(fetch, "/api/file/downlaod/",
                                        file_id)
    if not ok:
        if isinstance(token, str) and token.startswith("blocked:"):
            result["status"] = "blocked"
            result["notes"].append("downlaod: %s" % token)
            return result
        result["notes"].append("downlaod: %s" % token)
        return None
    if not isinstance(token, str) or not token:
        result["notes"].append("downlaod: empty token")
        return None
    if token.startswith("http") and "tgfiles.space" in token:
        # Telegram-only after the retry: a deep link, not playable media.
        # Never fed to downlaod2 (400) and never served as a file.
        result["status"] = "unknown"
        result["notes"].append(
            "telegram deep link only (tgfiles.space): not playable media, "
            "no direct file minted")
        return result

    ok, links = _filepress_api_call(fetch, "/api/file/downlaod2/", token)
    if not ok:
        if isinstance(links, str) and links.startswith("blocked:"):
            result["status"] = "blocked"
            result["notes"].append("downlaod2: %s" % links)
            return result
        result["notes"].append("downlaod2: %s" % links)
        return None
    if not isinstance(links, list) or not links or not links[0]:
        result["notes"].append("downlaod2: empty link list")
        return None

    direct = _filepress_encode_filename(str(links[0]))
    result["final_url"] = direct
    result["status"] = "active"
    result["notes"].append("minted via FileBee downlaod/downlaod2")
    return _finish_media(result, fetch, verify)


def _filepress_attempts_chain(fetch, file_id: str, result: dict,
                             verify: bool, poll_budget_seconds: float,
                             poll_interval_seconds: float,
                             _sleep, _monotonic):
    """The prepare/download (attempts) chain. Returns the verdict dict.

    Create -> (challenge? stop) -> poll while PREPARING, bounded by the
    caller's budget -> mint -> follow /download/ when needed -> Range
    probe. The Turnstile challenge is never attempted: CHALLENGE_PENDING
    returns at once as "blocked" with a challenge_required note.
    """
    attempt, note, jar = _filepress_attempt_create(fetch, file_id)
    if attempt is None:
        if isinstance(note, str) and note.startswith("blocked:"):
            result["status"] = "blocked"
        else:
            result["status"] = "unknown"
        result["notes"].append("attempts: %s" % note)
        return result
    attempt_id = str((attempt or {}).get("attemptId") or "")
    if not attempt_id:
        result["status"] = "unknown"
        result["notes"].append("attempts: create answered without an attemptId")
        return result

    # Poll loop: the create may already be READY (an already-prepared
    # file), PREPARING (poll), or CHALLENGE_PENDING (stop at once).
    # The first iteration reads the create's own view — no extra GET.
    deadline = _monotonic() + max(0.0, float(poll_budget_seconds))
    view = attempt
    while True:
        state = str((view or {}).get("state") or "").strip().upper()
        if state in _FILEPRESS_ATTEMPT_READY:
            break
        if state == "CHALLENGE_PENDING":
            result["status"] = "blocked"
            result["notes"].append(
                "challenge_required: the attempt needs Turnstile "
                "verification, a browser step stdlib cannot perform; "
                "no challenge was attempted")
            return result
        if state in _FILEPRESS_ATTEMPT_TERMINAL:
            result["status"] = "unknown"
            result["notes"].append("attempt %s" % state.lower())
            return result
        if state and state != "PREPARING":
            result["status"] = "unknown"
            result["notes"].append("attempt state %s" % state)
            return result
        # PREPARING (or a stateless create): out of budget means the job
        # is still warming — transient, never a failure record.
        if _monotonic() >= deadline:
            result["status"] = "unknown"
            result["transient"] = True
            result["notes"].append(
                "preparing: server-side copy still warming after "
                "%.0fs; retry, or wait for the background warm"
                % float(poll_budget_seconds))
            return result
        _sleep(min(float(poll_interval_seconds),
                   max(0.0, deadline - _monotonic())))
        view, note, jar = _filepress_attempt_view(fetch, attempt_id, jar)
        if view is None:
            if isinstance(note, str) and note.startswith("blocked:"):
                result["status"] = "blocked"
            else:
                result["status"] = "unknown"
            result["notes"].append("attempt poll: %s" % note)
            return result

    data, note = _filepress_attempt_link(fetch, attempt_id, jar)
    if data is None:
        if isinstance(note, str) and note.startswith("blocked:"):
            result["status"] = "blocked"
        else:
            result["status"] = "unknown"
        result["notes"].append("attempt link: %s" % note)
        return result
    minted = _filepress_extract_minted(data)
    if not minted:
        result["status"] = "unknown"
        result["notes"].append("attempt link: minted answer carries no URL")
        return result
    if "tgfiles.space" in minted:
        result["status"] = "unknown"
        result["notes"].append(
            "telegram deep link only (tgfiles.space): not playable media, "
            "no direct file minted")
        return result
    if _filepress_is_download_hop(minted):
        followed = _filepress_follow_download(fetch, minted)
        if followed:
            minted = followed
        else:
            result["status"] = "unknown"
            result["notes"].append(
                "download hop did not redirect to a file (browser step)")
            return result

    direct = _filepress_encode_filename(minted)
    result["final_url"] = direct
    _expires_at, seconds = _filepress_minted_expiry(direct)
    if seconds is not None:
        result["expires_in"] = float(seconds)
    result["status"] = "active"
    result["notes"].append("minted via FileBee attempts prepare/download")
    return _finish_media(result, fetch, verify)


def unwrap_filepress(url, fetch=None, verify=True,
                     poll_budget_seconds=FILEPRESS_POLL_BUDGET_SECONDS,
                     poll_interval_seconds=FILEPRESS_POLL_INTERVAL_SECONDS,
                     _sleep=time.sleep, _monotonic=time.monotonic):
    """Resolve a filepress/filebee page URL to a direct file link.

    Returns a verdict dict like the other unwrap_* resolvers. Two chains,
    in order: the old downlaod/downlaod2 API (mirrors on the older build
    still answer it), then the current attempts prepare/download flow
    (create -> poll while PREPARING -> mint -> follow /download/ when
    needed). With verify=True the minted link is Range-probed and only a
    206 with real video bytes is "active". A dead download origin (522,
    timeout) is "error"/"unknown" — never "dead" on one probe, and never
    served. A Turnstile challenge is "blocked" with a challenge_required
    note — never attempted. A prepare that outruns `poll_budget_seconds`
    is "unknown" with `transient` set, so the caller does not record it
    as a failure: the job was still warming.

    `fetch` defaults to the keep-alive pool (one reused connection per
    host, same egress the process runs on). `poll_budget_seconds` bounds
    the prepare poll: the press path passes a short budget so a play
    request never blocks on a ~2 min prep, the background prefetch pass
    passes the long one. `_sleep` / `_monotonic` are injectable for
    tests; production passes the real clock.
    """
    fetch = fetch or keepalive_fetch
    result = _new_result(SERVICE_FILEPRESS, url)
    file_id = _filepress_extract_id(url)
    if not file_id:
        result["status"] = "unknown"
        result["notes"].append("no file id in url")
        return result

    legacy = _filepress_legacy_chain(fetch, file_id, result, verify)
    if legacy is not None:
        return legacy
    # The old API is not usable here (METHOD_HIDDEN / http:400 / empty
    # answer — its note already rides in result["notes"]): the current
    # attempts chain decides.
    return _filepress_attempts_chain(
        fetch, file_id, result, verify, poll_budget_seconds,
        poll_interval_seconds, _sleep, _monotonic)


# ---------------------------------------------------------------------------
# uploadever (Joken family)
# ---------------------------------------------------------------------------

#: Any uploadever.<TLD> host (the label rotates TLDs: .com, .in, ...),
#: including its ww<N> hop hosts, which are subdomains of the same label.
UPLOADEVER_HOST_RE = re.compile(r"""(?:^|\.)uploadever\.[a-z]{2,}$""", re.I)

#: The Joken shell's only script: location.replace('https://<host>/?ch=1&js=<JWT>&sid=<uuid>').
UPLOADEVER_CH1_RE = re.compile(
    r"""location\.replace\(\s*['"](?P<url>https?://[^'"]*?[?&]ch=1[^'"]*)['"]\s*\)""",
    re.I)

#: A direct media URL on a page the ww<N> hop returns (best effort: the
#: hop-2 page shape has not been observed live yet — see unwrap_uploadever).
UPLOADEVER_FILE_LINK_RE = re.compile(
    r"""(?P<url>https?://[^\s"'<>]+\.(?:mp4|mkv|webm|mov|avi)(?:\?[^\s"'<>]*)?)""",
    re.I)

#: The ww<N> hop's "this file is gone" wording, matched against the page
#: text: when it hits, the verdict is "dead".
UPLOADEVER_NOT_FOUND_RE = re.compile(
    r"""(?:file\s+not\s+found|file\s+has\s+been\s+(?:removed|deleted)|no\s+such\s+file)""",
    re.I)

#: The ParkLogic "Redirecting..." page (uploadever.in): the fingerprint
#: payload is a base64 JSON whose text starts with '{"parameters":...'.
#: It is the first argument to the inner async function, not an atob()
#: literal — atob(e) decodes the variable.
UPLOADEVER_PARKLOGIC_PAYLOAD_RE = re.compile(
    r"""["'](eyJwYXJhbWV0ZXJz[A-Za-z0-9+/=]{100,})["']""")

#: The ParkLogic router POST target (the first argument to the XHR IIFE).
UPLOADEVER_PARKLOGIC_ROUTER_RE = re.compile(
    r"""(https://router\.parklogic\.com[^\s"'\)]+)""")


def is_uploadever_url(url: str) -> bool:
    """True for any uploadever.<TLD> URL (stored links are /d/<id>)."""
    try:
        host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except Exception:
        return False
    return bool(host and UPLOADEVER_HOST_RE.search(host))


def _uploadever_http_status(result: dict, status: int, hop: str) -> dict:
    """Map one hop's HTTP status onto the result verdict (shared by hops 0-2)."""
    if status in (404, 410):
        result["status"] = "dead"
    elif status in (401, 403, 429):
        result["status"] = "blocked"
    else:
        result["status"] = "unknown"
    result["notes"].append(f"uploadever {hop} HTTP {status}")
    return result


def _uploadever_joken_chain(fetch, result: dict, ch1_url: str,
                            verify: bool) -> dict:
    """The Joken chain from the ?ch=1 URL: 302 to ww<N>, then the file page.

    Hop 2 (the ww<N> host) is the live blocker: it 401s a stdlib/curl
    navigation even with the session cookie and full browser headers, on
    HTTP/1.1 and HTTP/2. A 401 there is "blocked" with a joken_challenge
    note — never "dead", never "no_unwrapper".
    """
    # Hop 1: the ?ch=1 URL, no redirect follow — the 302 Location is the ww hop.
    status, _body, headers, _final = fetch(ch1_url, follow=False)
    if status == 429:
        result["status"] = "blocked"
        result["notes"].append("uploadever hop 1 HTTP 429 (egress rate-limited)")
        return result
    if status not in (301, 302, 303, 307, 308):
        return _uploadever_http_status(result, status, "hop 1")
    ww_url = (headers or {}).get("location", "")
    if not ww_url:
        result["status"] = "unknown"
        result["notes"].append("uploadever hop 1 redirect carries no Location")
        return result

    # Hop 2: the ww<N> URL (cookies carried by the jar).
    status, body, _headers, _final = fetch(ww_url)
    if status == 401:
        result["status"] = "blocked"
        result["notes"].append(
            "joken_challenge: ww host refused the hop-2 request (401); "
            "a browser capture of the hop-2 request is needed to unlock it")
        return result
    if status != 200:
        return _uploadever_http_status(result, status, "hop 2")
    page = _page_text(body)
    link_match = UPLOADEVER_FILE_LINK_RE.search(page)
    if not link_match:
        if UPLOADEVER_NOT_FOUND_RE.search(page):
            result["status"] = "dead"
            result["notes"].append("uploadever ww page says the file cannot be found")
        else:
            result["status"] = "unknown"
            result["notes"].append("uploadever ww page carries no file link")
        return result
    link = link_match.group("url")
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": ""}]
    _expires_at, result["expires_in"] = expiry_from_url(link)
    result["signed_params"] = sorted(signature_params(link))
    return _finish_media(result, fetch, verify)


def _uploadever_parklogic_chain(fetch, result: dict, page: str,
                                verify: bool) -> dict:
    """The ParkLogic chain (uploadever.in): fingerprint POST, then the redirect.

    The page is a ParkLogic "Redirecting..." page. Its JS builds a
    fingerprint JSON (uuid, egress IP, geo, path, tenant, domain) plus
    browser signals (ad-block, iframe, referrer, timezone, webdriver,
    GPU) and POSTs it to router.parklogic.com/d/<id>. The router
    answers with a redirect URL (starts with "http") or HTML. The
    redirect is followed; a media link on the landing page is
    Range-probed, and a landing page with no media link (a parked-domain
    monetization portal, e.g. a news portal) is "dead" — the domain is
    parked and serves no file. Measured live 2026-12-08: three .in file
    ids all redirect to the same news portal.
    """
    payload_match = UPLOADEVER_PARKLOGIC_PAYLOAD_RE.search(page)
    router_match = UPLOADEVER_PARKLOGIC_ROUTER_RE.search(page)
    if not payload_match or not router_match:
        result["status"] = "unknown"
        result["notes"].append("uploadever ParkLogic page carries no payload or router")
        return result
    try:
        payload = json.loads(base64.b64decode(payload_match.group(1)).decode("utf-8"))
        params = payload.get("parameters", {})
    except Exception:
        result["status"] = "unknown"
        result["notes"].append("uploadever ParkLogic payload is not valid JSON")
        return result
    # The browser signals the page's JS adds. A stdlib client has no
    # webdriver/GPU/ad-block state, so these are the "not a bot" values
    # the router accepted live (2026-12-08). The timezone comes from
    # the payload's own geo so it stays consistent with the egress.
    params["adBlockingDetected"] = False
    params["isIframe"] = False
    params["refererBrowser"] = ""
    params["timezoneBrowser"] = params.get("timezoneGeo") or "UTC"
    params["timezoneOffset"] = 0
    params["webdriver"] = False
    params["gpu"] = None
    router_url = router_match.group(1)
    status, body, _headers, _final = fetch(
        router_url, method="POST",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "text/plain"})
    if status != 200:
        return _uploadever_http_status(result, status, "parklogic router")
    answer = _page_text(body).strip()
    if not answer.startswith("http"):
        # The router answered HTML instead of a URL: it may itself
        # carry a file link, otherwise the chain is unproven.
        link_match = UPLOADEVER_FILE_LINK_RE.search(answer)
        if not link_match:
            result["status"] = "unknown"
            result["notes"].append("uploadever ParkLogic router answered HTML with no file link")
            return result
        link = link_match.group("url")
        result["final_url"] = link
        result["sources"] = [{"url": link, "mime": "", "label": ""}]
        _expires_at, result["expires_in"] = expiry_from_url(link)
        result["signed_params"] = sorted(signature_params(link))
        return _finish_media(result, fetch, verify)
    redirect_url = answer.split()[0]
    status, body, _headers, _final = fetch(redirect_url)
    if status != 200:
        return _uploadever_http_status(result, status, "parklogic redirect")
    page = _page_text(body)
    link_match = UPLOADEVER_FILE_LINK_RE.search(page)
    if not link_match:
        result["status"] = "dead"
        result["notes"].append(
            "parked domain: ParkLogic redirects to a monetization page "
            "with no file (news portal, not a file host)")
        return result
    link = link_match.group("url")
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": ""}]
    _expires_at, result["expires_in"] = expiry_from_url(link)
    result["signed_params"] = sorted(signature_params(link))
    return _finish_media(result, fetch, verify)


def unwrap_uploadever(url, fetch=None, verify=True) -> dict:
    """Resolve an uploadever page URL to a direct file link.

    Two live flows, measured 2026-12-08 (Frankfurt egress, clean; the
    Mumbai egress is 429 rate-limited on this host). Hop 0 decides which
    one a URL takes:

    JOKEN (uploadever.com — the real file host):

        hop 0  GET uploadever.com/d/<id>              200, a 482 B shell
               (Server: Cowboy, title Loading...) whose only script is
               location.replace('https://<host>/d/<id>?ch=1&js=<JWT>&sid=<uuid>')
        hop 1  GET the ?ch=1 URL, no redirect follow
                                                302 to ww<N>/?tkn=<8-char>
        hop 2  GET the ww<N> URL (cookies carried)
                                                the file page, or 401

    Hop 2 is the live blocker: the ww<N> host (an Express server,
    `vary: Origin` + `access-control-allow-credentials: true`) answers
    401 Forbidden to a stdlib/curl navigation even with the session
    cookie carried and a full browser header set + Referer, on both
    HTTP/1.1 and HTTP/2; a sibling ww host times out. So a 401 here is
    "blocked" with a joken_challenge note — NOT "dead" and NOT
    "no_unwrapper": the host is up and the chain is real, it just
    refuses a non-browser hop-2 request. Unlocking it needs a browser
    capture of what the browser sends at hop 2 that stdlib does not.
    Until then this resolver fails fast with that verdict instead of
    burning the caller's budget on a host with no unwrapper.

    PARKLOGIC (uploadever.in — a PARKED domain; this is where the
    stored links live):

        hop 0  GET uploadever.in/d/<id>               200, a 5,594 B
               "Redirecting..." page (Server: openresty) whose JS
               fingerprints the browser and POSTs it to
               router.parklogic.com/d/<id>
        hop 1  POST the fingerprint to the router    200, a redirect URL
        hop 2  GET the redirect URL                  a news portal
               (HeadlineLogic), not a file

    Three .in file ids (3fAl, 3fAu, 3fAt) all redirect to the same
    news portal, so a .in link is "dead" with a parked-domain note:
    the domain serves monetization, not files. The fingerprint POST
    itself works from stdlib (the router accepted a fabricated
    fingerprint live), so the "dead" verdict is proven, not assumed.

    TLS (2026-12-08): the stored links are on uploadever.in, whose leaf
    is signed by the Let's Encrypt YE1 intermediate (chain leaf <- YE1
    <- Root YE <- ISRG Root X2). The server sends only leaf + YE1 and
    Root YE is not yet in the system CA store, so the default context
    fails it (verify code 20, "unable to get local issuer certificate").
    `_build_ssl_context` loads the bundled LE Y-hierarchy chain
    (certs/le-y-chain.pem) as additional trust anchors, which makes
    hop 0 verify. uploadever.com uses YR1 and already verified.

    With verify=True a minted link is Range-probed and only a 206 with
    real video bytes is "active". `fetch` defaults to the cookie-jar
    fetch (one jar for the whole chain — the sid cookie set at hop 0
    must ride hops 1 and 2); an injected fetch must honour
    follow=False for hop 1 and method/data for the ParkLogic POST.
    """
    fetch = fetch or _cookie_jar_fetch()
    result = _new_result(SERVICE_UPLOADEVER, url)
    if not is_uploadever_url(url):
        result["status"] = "unknown"
        result["notes"].append("not an uploadever URL")
        return result

    # Hop 0: the file page. Its shape decides the flow.
    status, body, _headers, _final = fetch(url)
    if status != 200:
        return _uploadever_http_status(result, status, "hop 0")
    page = _page_text(body)
    ch1_match = UPLOADEVER_CH1_RE.search(page)
    if ch1_match:
        return _uploadever_joken_chain(fetch, result, ch1_match.group("url"), verify)
    if (UPLOADEVER_PARKLOGIC_PAYLOAD_RE.search(page)
            and UPLOADEVER_PARKLOGIC_ROUTER_RE.search(page)):
        return _uploadever_parklogic_chain(fetch, result, page, verify)
    if UPLOADEVER_NOT_FOUND_RE.search(page):
        result["status"] = "dead"
        result["notes"].append("uploadever page says the file cannot be found")
    else:
        result["status"] = "unknown"
        result["notes"].append("uploadever page carries no Joken challenge or ParkLogic payload")
    return result


# ---------------------------------------------------------------------------
# streamtape
# ---------------------------------------------------------------------------

def _streamtape_rebuild_link(page: str) -> str:
    """
    The true signed get_video URL out of the embed page, or "".

    The page's script rebuilds `#norobotlink` (and `#captchalink`) with
    substring surgery; the raw `#ideoooolink` div is a decoy whose id is
    wrong and whose URL answers {"status":500}. Only the rebuilt links are
    ever read, norobotlink first, captchalink second, and the `#robotlink`
    rebuild last — the live page stopped publishing the first two on at
    least one capture (2026-12-09), where only `#botlink`/`#robotlink`
    rebuilds remained.
    """
    found = {}
    for match in STREAMTAPE_LINK_RE.finditer(page or ""):
        name, prefix, piece, first, second = (
            match.group(1), match.group(2), match.group(3),
            int(match.group(4)), match.group(5))
        rebuilt = piece[first:]
        if second:
            rebuilt = rebuilt[int(second):]
        found[name] = prefix + rebuilt
    for name in ("norobotlink", "captchalink", "robotlink"):
        url = found.get(name) or ""
        if url.startswith("//"):
            return "https:" + url
        if url.startswith("/"):
            return "https:/" + url
    return ""


def _streamtape_stream_variant(link: str) -> str:
    """
    The same signed get_video URL with `&stream=1` appended.

    The host serves the file on the plain signed URL or on the
    stream-marked one, and only a Range probe says which — so the
    resolver tries the marked form first and falls back to the plain
    one. The separator follows the URL: the signed URL always carries
    a query string, but a bare `?` keeps this honest if it ever does not.
    """
    return link + ("&stream=1" if "?" in link else "?stream=1")


def unwrap_streamtape(embed_url: str, fetch=None, verify: bool = True) -> dict:
    """
    streamtape embed/view URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Light-speed chain (verified live 2026-11-08): 1 GET of the embed page,
    evaluate the norobotlink JS rebuild, one bare Range probe of the signed
    get_video URL (206 video/mp4, no Referer needed). No wait, no captcha —
    the token is minted server-side into the page. The signed URL carries an
    `expires` timestamp, so it is used at once and never cached past expiry.

    Two later refinements: the probe is an A/B — the `&stream=1` form is
    tried first and the plain form is the fallback, so whichever form the
    host answers 206 on is the one served (both 206ing prefers the
    stream-marked form); and when the page carries no norobotlink or
    captchalink rebuild, the `#robotlink` rebuild is read instead.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_STREAMTAPE, embed_url)
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    link = _streamtape_rebuild_link(_page_text(body))
    if not link:
        result["status"] = "unknown"
        result["notes"].append("embed page carries no rebuildable get_video link")
        return result
    final = link
    winning_probe = None
    if verify:
        stream_url = _streamtape_stream_variant(link)
        stream_probe = probe_range(stream_url, fetch=fetch)
        if stream_probe["status"] == "active":
            final = stream_url
            winning_probe = stream_probe
        else:
            plain_probe = probe_range(link, fetch=fetch)
            winning_probe = plain_probe
            if plain_probe["status"] == "active":
                result["notes"].append(
                    "stream=1 variant refused "
                    f"(HTTP {stream_probe['http_status']}); plain form used")
    result["final_url"] = final
    result["sources"] = [{"url": final, "mime": "", "label": ""}]
    _expires_at, result["expires_in"] = expiry_from_url(final)
    result["signed_params"] = sorted(signature_params(final))
    return _finish_media(result, fetch, verify, probe=winning_probe)


# ---------------------------------------------------------------------------
# Packer HLS hosts of the streamwish family (stream / streamwish)
# ---------------------------------------------------------------------------

def _probe_playlist_or_file(url: str, fetch, referer: str,
                          origin: str | None = None) -> dict:
    """
    The Range probe for a host whose answer may be a playlist, not a file.

    `probe_range` only calls a 206 `active` when the answer is video/* or a
    recognised container — an HLS master (206 application/vnd.apple.mpegurl,
    body starting #EXTM3U) is real playable media too, so it is accepted
    here with `is_playlist` set. Anything else follows probe_range's own
    status map, so a dead file and a blocked host are named the same way.

    `origin` is sent only when the caller supplies it: some CDNs key the
    grant on the page origin as well as the Referer, and a caller that
    knows its embed origin passes it so the probe looks like the player.
    """
    headers = {"Range": f"bytes=0-{RANGE_PROBE_BYTES - 1}",
               "Referer": referer}
    if origin:
        headers["Origin"] = origin
    status, body, headers, final_url = fetch(
        url, headers=headers, method="GET")
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    total = None
    match = re.search(r"/(\d+)\s*$", headers.get("content-range") or "")
    if match:
        total = int(match.group(1))
    verdict = {"status": "unknown", "http_status": status,
               "content_type": content_type, "size_bytes": total,
               "final_url": final_url, "reason": "", "is_playlist": False}
    data = body if isinstance(body, bytes) else (body or "").encode("utf-8", "ignore")
    if status == 0:
        verdict["status"] = "error"
        verdict["reason"] = str(body)[:200]
    elif status in (200, 206):
        if "mpegurl" in content_type or "m3u8" in content_type \
                or data[:7] == b"#EXTM3U":
            verdict["status"] = "active"
            verdict["is_playlist"] = True
            verdict["reason"] = "HLS master playlist"
            if total is None:
                verdict["size_bytes"] = len(data)
        elif content_type.startswith("video/") or container_magic(data):
            verdict["status"] = "active"
            verdict["reason"] = ""
        else:
            verdict["reason"] = f"{status} {content_type}"
    elif status in (401, 403, 429):
        verdict["status"] = "blocked"
        verdict["reason"] = f"HTTP {status}"
    elif status in (404, 410):
        verdict["status"] = "dead"
        verdict["reason"] = f"HTTP {status}"
    elif 500 <= status <= 599:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    else:
        verdict["status"] = "error"
        verdict["reason"] = f"HTTP {status}"
    return verdict


def unwrap_packer_hls(embed_url: str, service: str, fetch=None,
                      verify: bool = True) -> dict:
    """
    Packer embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    One GET of the embed page, unpack the P.A.C.K.E.R. block with the repo's
    own unpacker, read the HLS master out of the decoded JS (`hls2` first,
    then a domainless `hls4` rebuilt against the embed host, then a `file`
    URL), one Range probe carrying Referer: the embed URL. The probe accepts
    an HLS master as playable media — that is the whole point of these hosts.
    `service` is the catalog's own label for the row ("stream",
    "streamwish"), so the verdict files under the name the DB already uses.
    """
    fetch = fetch or http_request
    result = _new_result(service, embed_url)
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429) else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    page = _page_text(body)
    config = find_packed_config(page)
    if not config:
        result["status"] = "unknown"
        result["notes"].append("embed page carries no recognisable packed config")
        return result
    media = ""
    match = PACKER_HLS2_RE.search(config)
    if match:
        media = match.group(1)
    if not media:
        match = PACKER_HLS4_RE.search(config)
        if match:
            raw = match.group(1)
            media = raw if raw.startswith("http") else (
                urllib.parse.urlsplit(result["embed_url"]).scheme + "://"
                + urllib.parse.urlsplit(result["embed_url"]).netloc + raw)
    if not media:
        match = PACKER_FILE_RE.search(config)
        if match:
            media = match.group(1)
    if not media:
        result["status"] = "unknown"
        result["notes"].append("unpacked config carries no hls2 / hls4 / file URL")
        return result
    result["final_url"] = absolutize(media)
    result["sources"] = [{"url": result["final_url"], "mime": "",
                          "label": "hls" if result["final_url"].endswith(".m3u8")
                          else ""}]
    _expires_at, result["expires_in"] = expiry_from_url(result["final_url"])
    if result["expires_in"] is None:
        _expires_at, result["expires_in"] = duration_param_expiry(
            result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = _probe_playlist_or_file(result["final_url"], fetch,
                                    result["embed_url"])
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


#: A lplaygo.com file page: the host plus a bare file code path.
LPLAYGO_HOST_RE = re.compile(r"(?:^|www\.)lplaygo\.com$", re.I)
LPLAYGO_PATH_RE = re.compile(r"^/[A-Za-z0-9_-]+/?$", re.I)


def is_lplaygo_url(url: str) -> bool:
    """True for an lplaygo.com file page URL."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not LPLAYGO_HOST_RE.match(host):
        return False
    return bool(LPLAYGO_PATH_RE.match(parts.path or ""))
# ---------------------------------------------------------------------------
# upbolt — embed page -> sources file -> signed HLS master
# ---------------------------------------------------------------------------
# Chain (verified live 2026-12-09 from the Mumbai VM, re-verify §5.12 /
# Lane B item 33): a desiserials episode page carries the iframe
# https://upbolt.to/emb-<code> in its HTML (no JS). GET of the embed
# answers 200 (~170 KB) and prints the file in plain JS:
#   sources: [{file:"https://<sNNN>.upbolt.to/hls2/01/<id>/,<a>_l,<a>_n,
#              <a>_h,.urlset/master.m3u8?t=<signed>&s=<epoch>&e=86400&v=..."}]
# The master is a 1,692 B #EXTM3U (640x360 + 852x480 renditions) and
# probes 200. The signed URL is minted per page load: `s` is the issue
# epoch, `e` is the lifetime in seconds (86400 = 24 h), read by
# duration_expiry_from_url. The media host is a rotating sNNN subdomain
# of upbolt.to — never hardcoded; only the embed host upbolt.to is
# matched. The embed also prints a subtitle track
# (https://i.upbolt.to/<code>_sli.vtt), surfaced when present.
UPBOLT_HOST_RE = re.compile(r"""(?:^|\.)upbolt\.to$""", re.I)
UPBOLT_EMBED_RE = re.compile(r"""^/emb-[A-Za-z0-9_-]+$""", re.I)
UPBOLT_SOURCES_RE = re.compile(
    r"""sources\s*:\s*\[\s*\{\s*file\s*:\s*["']([^"']+\.m3u8(?:\?[^"']*)?)["']""",
    re.I)
UPBOLT_SUBTITLE_RE = re.compile(
    r"""["'](https?://[^"']+\.vtt(?:\?[^"']*)?)["']""", re.I)
UPBOLT_RENDITION_RE = re.compile(
    r"""#EXT-X-STREAM-INF:[^\n]*RESOLUTION=(\d+)x(\d+)[^\n]*\n([^\n#][^\n]*)""",
    re.I)


def is_upbolt_embed(url: str) -> bool:
    """upbolt.to/emb-<code> — the desiserials episode player (Server 1)."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return bool(UPBOLT_HOST_RE.search(parts.hostname or "")
                and UPBOLT_EMBED_RE.match(parts.path or ""))


def unwrap_lplaygo(embed_url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    lplaygo.com page -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (verified live 2026-12-09, re-verify Lane C): the page is a
    Lulustream embed holding one P.A.C.K.E.R. block; the repo's own
    unpacker (`find_packed_config`) opens it to a jwplayer setup whose
    `file` is the Lulustream HLS master
    ``https://<host>.tnmr.org/hls2/<xx>/<id>/<filecode>_h/master.m3u8
    ?t=<token>&s=<epoch>&e=28800&f=<id>&i=0.3&sp=0``. The live proof:
    master 200 (292 B, 720p variant) and variant 200 (37,100 B, VOD,
    AES-128, 204 segments); `e=28800` is an 8-hour lifetime from the
    `s` issue epoch. The master URL is minted per load, so it is a
    result, never stored durably; the resolver re-unwraps on every
    press.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_LPLAYGO, embed_url)
    _withheld_referrer(result, referer)
    if not is_lplaygo_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not an lplaygo.com URL")
        return result
    result = unwrap_packer_hls(result["embed_url"], SERVICE_LPLAYGO,
                               fetch=fetch, verify=verify)
    if result["final_url"]:
        # The Lulustream master carries both the issue epoch (`s`) and
        # the lifetime (`e=28800`), so the exact remaining window is
        # `s + e - now` — the generic fallback counts the lifetime from
        # now instead, overstating it by the mint's age.
        _expires_at, exact = duration_expiry_from_url(result["final_url"])
        if exact is not None:
            result["expires_in"] = exact
        result["notes"].append(
            "Lulustream embed: packed player JS unpacks to an HLS master")
    return result
def upbolt_master_url(embed_html: str) -> str:
    """The signed HLS master the upbolt embed page prints, or "" when it prints none."""
    m = UPBOLT_SOURCES_RE.search(embed_html or "")
    return m.group(1) if m else ""


def upbolt_subtitle_url(embed_html: str) -> str:
    """The .vtt subtitle track the upbolt embed page prints, or ""."""
    m = UPBOLT_SUBTITLE_RE.search(embed_html or "")
    return m.group(1) if m else ""


def upbolt_renditions(master_text: str, master_url: str) -> list:
    """[{url, mime, label}] for each #EXT-X-STREAM-INF rendition in a master."""
    renditions = []
    for m in UPBOLT_RENDITION_RE.finditer(master_text or ""):
        width, height, rel = m.group(1), m.group(2), m.group(3).strip()
        renditions.append({
            "url": urllib.parse.urljoin(master_url, rel),
            "mime": "application/vnd.apple.mpegurl",
            "label": f"{height}p",
        })
    return renditions


def _upbolt_fetch(url, headers=None, timeout=None, method="GET", follow=True,
                  data=None, transport_retries=None):
    """http_request-shaped fetch over the ALPN-enabled context (see _ALPN_CONTEXT).

    upbolt.to's Cloudflare challenge 403s the pool's ALPN-less hello, so
    this host is fetched through the repo's own urllib transport with the
    ALPN context instead of `http_request` (measured 2026-12-09: stock
    urllib answers 200, the pool answers 403, same headers/IP/URL).
    """
    return _http_request_urllib(
        url, headers=headers,
        timeout=DEFAULT_TIMEOUT if timeout is None else timeout,
        method=method, follow=follow, data=data,
        transport_retries=(TRANSPORT_RETRIES if transport_retries is None
                           else transport_retries),
        context=_ALPN_CONTEXT)


def unwrap_upbolt(url: str, fetch=None, verify: bool = True) -> dict:
    """
    upbolt embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    GET the embed page, read the signed HLS master out of its plain-JS
    `sources: [{file: ...}]`, Range-probe the master (Referer: the embed
    page) — an HLS master is accepted as playable media — then fetch the
    master body (a ~1.7 KB text playlist) to list its renditions. Expiry
    comes from the master's own s= (issue epoch) + e= (lifetime) params.
    A page that prints no master is "unknown", never "dead": the file
    step is a mint, and only the mint can say the file is gone. The fetch
    defaults to the ALPN transport (`_upbolt_fetch`): the keep-alive pool
    is 403-challenged on this host.
    """
    fetch = fetch or _upbolt_fetch
    result = _new_result(SERVICE_UPBOLT, url)
    if not is_upbolt_embed(url):
        result["status"] = "unknown"
        result["notes"].append("not an upbolt embed URL")
        return result
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    page = _page_text(body)
    master = upbolt_master_url(page)
    if not master:
        result["status"] = "unknown"
        result["notes"].append("embed page prints no HLS master")
        return result
    result["final_url"] = absolutize(master)
    subtitle = upbolt_subtitle_url(page)
    if subtitle:
        result["subtitles"] = [{"language": "subtitle", "url": subtitle}]
    _expires_at, result["expires_in"] = duration_expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    if not verify:
        result["notes"].append("extracted only; the master was not probed")
        return result
    probe = _probe_playlist_or_file(result["final_url"], fetch,
                                    result["embed_url"])
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    if probe["status"] == "active" and probe.get("is_playlist"):
        # The Range probe only reads the first 512 bytes; fetch the whole
        # master (a ~1.7 KB text playlist) to list its renditions.
        mstatus, mbody, _mheaders, _mfinal = fetch(result["final_url"])
        if mstatus in (200, 206):
            master_text = _page_text(mbody)
            renditions = upbolt_renditions(master_text, result["final_url"])
            if renditions:
                result["sources"] = renditions
                best = max(renditions,
                           key=lambda r: int(r["label"].rstrip("p") or 0))
                result["quality"] = best["label"]
                result["size_bytes"] = len(master_text.encode("utf-8"))
    if not result["sources"]:
        result["sources"] = [{"url": result["final_url"],
                              "mime": "application/vnd.apple.mpegurl",
                              "label": ""}]
    return result


def unwrap_streamwish(url: str, fetch=None, verify: bool = True,
                      referer: str | None = None) -> dict:
    """
    Streamwish URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (HAR-proven 2026-11-13 on hglink.to/g70gj3eith1c, "Rescue Dawn"):

        GET https://hglink.to/<id>                     200, 819-byte JS loader
            (no HTTP redirect — /main.js navigates the browser onward)
        GET https://vibuxer.com/<id>                   200, ~22 KB, packed script
            find_packed_config unpacks a JWPlayer setup:
            var links={"hls4":"/stream/<tok>/…/master.m3u8",
                       "hls2":"https://<cdn-centaurus>/hls2/…/master.m3u8"
                              "?s=<epoch>&e=129600&…",
                       "hls3":"https://<personalvisibility.cyou>/…/hls3/…/master.txt"};
            jwplayer("vplayer").setup({sources:
                [{file:links.hls4||links.hls3||links.hls2, type:"hls"}]})
        Probe each candidate in the player's own order (hls4 -> hls3 -> hls2)
        with a Referer-carrying Range probe that accepts an HLS master.

    The media hosts answer 403/stall from Oracle egress (cdn-centaurus and
    personalvisibility.cyou), so a verify failure is "unknown", never "dead":
    the prefetch must not discard a link that may play fine for a user on
    another IP. A loader or vibuxer page that 404s is dead — the page is the
    gateway, the media is not. The hls2 signature carries s (issue epoch)
    + e (lifetime, 129600 = 36 h), read by duration_expiry_from_url.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_STREAMWISH, clean_url)
    _withheld_referrer(result, referer)
    vibuxer_url = streamwish_vibuxer_url(clean_url)
    if not vibuxer_url:
        result["status"] = "unknown"
        result["notes"].append("not a streamwish loader or vibuxer URL")
        return result
    # The loader is a JS page, not an HTTP redirect: confirm it is live,
    # then resolve the same id on vibuxer.com.
    if is_hglink_loader(clean_url):
        status, _body, _headers, _final = fetch(clean_url)
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"hglink loader HTTP {status}")
            return result
    page_headers = {"Referer": clean_url} if is_hglink_loader(clean_url) else None
    status, body, _headers, _final = fetch(vibuxer_url, headers=page_headers)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"vibuxer page HTTP {status}")
        return result
    config = find_packed_config(_page_text(body))
    if not config:
        result["status"] = "unknown"
        result["notes"].append("vibuxer page carries no recognisable packed config")
        return result
    candidates: list[dict] = []
    match = PACKER_HLS4_RE.search(config)
    if match:
        raw = match.group(1)
        candidates.append({
            "url": (raw if raw.startswith("http") else
                    urllib.parse.urljoin(vibuxer_url, raw)),
            "mime": "application/vnd.apple.mpegurl", "label": "hls4"})
    match = PACKER_HLS3_RE.search(config)
    if match:
        candidates.append({
            "url": match.group(1),
            "mime": "application/vnd.apple.mpegurl", "label": "hls3"})
    match = PACKER_HLS2_RE.search(config)
    if match:
        candidates.append({
            "url": match.group(1),
            "mime": "application/vnd.apple.mpegurl", "label": "hls2"})
    if not candidates:
        result["status"] = "unknown"
        result["notes"].append(
            "unpacked config carries no hls4 / hls3 / hls2 URL")
        return result
    result["bridge_url"] = vibuxer_url
    result["sources"] = [{"url": cand["url"], "mime": cand["mime"],
                          "label": cand["label"]} for cand in candidates]
    result["final_url"] = candidates[0]["url"]
    quality = PACKER_QUALITY_LABEL_RE.search(config)
    result["quality"] = quality.group(1) if quality else "HLS"
    signed = next((cand for cand in candidates if cand["label"] == "hls2"),
                  candidates[0])
    _expires_at, result["expires_in"] = duration_expiry_from_url(signed["url"])
    if result["expires_in"] is None:
        _expires_at, result["expires_in"] = expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(signed["url"]))
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    first_probe = None
    for cand in candidates:
        probe = _probe_playlist_or_file(cand["url"], fetch, vibuxer_url)
        if first_probe is None:
            first_probe = probe
        if probe["status"] == "active":
            result["final_url"] = cand["url"]
            result["http_status"] = probe["http_status"]
            result["content_type"] = probe["content_type"]
            result["size_bytes"] = probe["size_bytes"]
            result["status"] = "active"
            if probe["reason"]:
                result["notes"].append(f"{cand['label']}: {probe['reason']}")
            return result
        result["notes"].append(
            f"{cand['label']}: {probe['reason'] or probe['status']}")
    if first_probe is not None:
        result["http_status"] = first_probe["http_status"]
        result["content_type"] = first_probe["content_type"]
        result["size_bytes"] = first_probe["size_bytes"]
    # The media hosts refuse this egress (403/stall), so no probe outcome
    # here proves the file is gone — the link stays unknown, never dead.
    result["status"] = "unknown"
    result["notes"].append(
        "no candidate verified; the media hosts refuse this egress, "
        "so the failure is unproven, not a dead link")
    return result


# VOE (voe.sx + mirrors such as shannoncoldalready.com): the embed page
# carries an obfuscated payload (a base64-ish code) plus an external loader
# script holding the LUTs; the decode is pure stdlib (re + base64 + json).
# Flow ported from mhdzumair/mediaflow-proxy's VoeExtractor (which cites
# Gujal00/ResolveURL's voesx.py). Verified live 2026-11-08: the decoded
# `source` is an HLS master that Range-probes 206 application/vnd.apple.
# mpegurl. The voe.sx page itself is a JS redirect (window.location.href)
# to the mirror — followed once, the same way mediaflow-proxy does.
#
# The loader script's LUTs are drawn from one small fixed set of
# two-character pairs: the same seven showed up on two unrelated videos
# sharing one loader build (loader.a40897e.js, live 2026-12-09), so the
# decode is tried against that fixed set FIRST — when it works the loader
# script is never fetched and the unwrap costs one request instead of
# two. The loader fetch stays as the fallback for any video whose LUTs
# fall outside the fixed set.
VOE_FIXED_PATTERNS = ("@$", "^^", "~@", "%?", "*~", "!!", "#&")
VOE_PAYLOAD_RE = re.compile(
    r"""json">\["([^"]+)"]</script>\s*<script\s*src="([^"]+)""", re.DOTALL)
VOE_LUTS_RE = re.compile(r"""(\[(?:'\W{2}'[,\]]){1,9})""", re.DOTALL)
VOE_REDIRECT_RE = re.compile(r"""window\.location\.href\s*=\s*'([^']+)""")


def voe_decode(code: str, luts: str) -> dict:
    """Undo VOE's obfuscation: ROT-shift the letters, strip the LUT
    characters, base64-decode, shift every char back by 3, reverse,
    base64-decode again. Returns the decoded JSON (which carries `source`)."""
    lut = ["".join([("\\" + x) if x in ".*+?^${}()|[]\\" else x for x in i])
           for i in luts[2:-2].split("','")]
    txt = ""
    for ch in code:
        x = ord(ch)
        if 64 < x < 91:
            x = (x - 52) % 26 + 65
        elif 96 < x < 123:
            x = (x - 84) % 26 + 97
        txt += chr(x)
    for entry in lut:
        txt = re.sub(entry, "", txt)
    decoded = base64.b64decode(txt).decode("utf-8")
    shifted = "".join(chr(ord(c) - 3) for c in decoded)
    return json.loads(base64.b64decode(shifted[::-1]).decode("utf-8"))


def _voe_decode_fixed(code: str) -> dict:
    """First decode attempt: strip the fixed pair set (VOE_FIXED_PATTERNS)
    instead of the loader script's LUTs. Raises exactly like voe_decode
    when the payload's real pairs fall outside the fixed set, so the
    caller falls back to fetching the loader script."""
    luts = "[" + ",".join("'%s'" % pair for pair in VOE_FIXED_PATTERNS) + "]"
    return voe_decode(code, luts)


def _voe_media_url(value) -> str:
    """A decoded VOE value is a media URL only as a non-empty string.
    Live payloads carry `fallback` as an empty list, not a string, and a
    list must never be treated as a URL — take its first string item, or
    nothing at all."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def _voe_source_entry(url: str) -> dict:
    """One entry for the unwrapper's `sources` list, in the shape the
    other multi-source unwrappers use: the HLS master is labelled hls,
    a direct mp4 carries its mime."""
    path = urllib.parse.urlparse(url).path.lower()
    return {"url": url,
            "mime": "video/mp4" if path.endswith(".mp4") else "",
            "label": "hls" if path.endswith(".m3u8") else ""}


def unwrap_voe(embed_url: str, fetch=None, verify: bool = True) -> dict:
    """
    VOE embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    One GET of the embed page (following the voe.sx JS redirect to the
    mirror once), then the decode: the fixed pair set is tried first, and
    the loader script the page names is fetched only when that attempt
    fails. One Range probe of the decoded source (an HLS master; the probe
    accepts it as playable media) carrying the player page as Referer and
    its origin. The decoded JSON also carries `direct_access_url` (a
    direct mp4) and a `fallback` mp4: the first present of `source`,
    `direct_access_url`, `fallback` is the primary URL, and any other
    present one is emitted as a second source instead of being dropped.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_VOE, embed_url)
    page_url = result["embed_url"]
    for _hop in range(2):
        status, body, _headers, _final = fetch(page_url)
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"embed page HTTP {status}")
            return result
        page = _page_text(body)
        match = VOE_PAYLOAD_RE.search(page)
        if match:
            break
        redir = VOE_REDIRECT_RE.search(page)
        if not redir:
            result["status"] = "unknown"
            result["notes"].append(
                "embed page carries no VOE payload and no redirect")
            return result
        page_url = urllib.parse.urljoin(page_url, redir.group(1))
        result["notes"].append("followed the voe.sx redirect to its mirror")
    else:
        result["status"] = "unknown"
        result["notes"].append("VOE payload not found after the mirror redirect")
        return result
    code, script_src = match.group(1), match.group(2)
    try:
        data = _voe_decode_fixed(code)
        if not any(_voe_media_url(data.get(key)) for key in
                   ("source", "direct_access_url", "fallback")):
            # A decode that yields no media URL is not a usable decode:
            # let the loader-script path have its turn.
            data = None
        else:
            result["notes"].append("decoded with the fixed pair set; "
                                   "the loader script was not fetched")
    except Exception:  # noqa: BLE001 - the loader fallback owns the verdict
        data = None
    if data is None:
        script_url = urllib.parse.urljoin(page_url, script_src)
        status, body, _headers, _final = fetch(script_url)
        if status != 200:
            result["status"] = "unknown"
            result["notes"].append(f"loader script HTTP {status}")
            return result
        luts_match = VOE_LUTS_RE.search(_page_text(body))
        if not luts_match:
            result["status"] = "unknown"
            result["notes"].append("loader script carries no LUTs")
            return result
        try:
            data = voe_decode(code, luts_match.group(1))
        except Exception as exc:  # noqa: BLE001 - a bad payload must not crash
            result["status"] = "unknown"
            result["notes"].append(f"VOE decode failed: {exc}")
            return result
    candidates = []
    for key in ("source", "direct_access_url", "fallback"):
        url = _voe_media_url(data.get(key))
        if url and url not in candidates:
            candidates.append(url)
    if not candidates:
        result["status"] = "unknown"
        result["notes"].append("decoded VOE payload carries no source URL")
        return result
    result["final_url"] = absolutize(candidates[0])
    result["sources"] = [_voe_source_entry(absolutize(url))
                         for url in candidates]
    _expires_at, result["expires_in"] = expiry_from_url(result["final_url"])
    if result["expires_in"] is None:
        _expires_at, result["expires_in"] = duration_param_expiry(
            result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    if not verify:
        result["notes"].append("decoded only; the byte endpoint was not probed")
        return result
    page_origin = urllib.parse.urlparse(page_url)
    origin = f"{page_origin.scheme}://{page_origin.netloc}/"
    probe = _probe_playlist_or_file(result["final_url"], fetch, page_url,
                                    origin=origin)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# Vidhide rows point at filesforever.link/embed/<id>, which 302s to a
# pro.iqsmartgames.com /svid/ page carrying a `const sid`; one POST to
# embedhelper2.php (the same helper the StreamHG flow uses) returns the
# hanerix page URL, and the hanerix page carries a P.A.C.K.E.R. block
# whose hls2 is the master playlist.
VIDHIDE_SID_RE = re.compile(r"""const sid\s*=\s*"([^"]+)""")
VIDHIDE_HELPER_URL = "https://pro.iqsmartgames.com/embedhelper2.php"


def unwrap_vidhide(embed_url: str, fetch=None, verify: bool = True) -> dict:
    """
    Vidhide embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Five requests, no browser: GET the embed (302 to the /svid/ page),
    POST the sid to embedhelper2.php, GET the hanerix page it names,
    unpack the P.A.C.K.E.R. block, Range-probe the hls2 master. The
    hanerix page also lists other mirrors (rpmhub, p2pplay, uns.bio,
    morencius) — only the hanerix one carries the packer, so only it is
    followed. Verified live 2026-11-08 on row su9ss0k: Range probe 206
    application/vnd.apple.mpegurl. (The first row tried, y3b3kvy, maps
    the same chain but its master 502s — that file's CDN copy is dead,
    not the method.)
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_VIDHIDE, embed_url)
    status, body, _headers, final_url = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    sid_match = VIDHIDE_SID_RE.search(_page_text(body))
    if not sid_match:
        result["status"] = "unknown"
        result["notes"].append("svid page carries no sid")
        return result
    form = urllib.parse.urlencode({
        "sid": sid_match.group(1), "UserFavSite": "",
        "currentDomain": json.dumps(["pro.iqsmartgames.com",
                                     "pro.iqsmartgames.com"])}).encode()
    status, body, _headers, _final = fetch(
        VIDHIDE_HELPER_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Referer": final_url},
        method="POST", data=form)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embedhelper HTTP {status}")
        return result
    try:
        payload = json.loads(_page_text(body))
        decoded = json.loads(base64.b64decode(
            payload.get("mresult") or "").decode("utf-8"))
    except Exception:  # noqa: BLE001 - a bad helper answer must not crash
        result["status"] = "unknown"
        result["notes"].append("embedhelper answer is not the expected JSON")
        return result
    hanerix = ""
    for code, source in (payload.get("sources") or {}).items():
        site_url = (source or {}).get("siteUrl") or ""
        if "hanerix.com" in site_url and decoded.get(code):
            hanerix = site_url + decoded[code]
            break
    if not hanerix:
        result["status"] = "unknown"
        result["notes"].append("embedhelper answer carries no hanerix page")
        return result
    status, body, _headers, _final = fetch(
        hanerix, headers={"Referer": final_url})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"hanerix page HTTP {status}")
        return result
    config = find_packed_config(_page_text(body))
    if not config:
        result["status"] = "unknown"
        result["notes"].append(
            "hanerix page carries no recognisable packed config")
        return result
    media = ""
    match = PACKER_HLS2_RE.search(config)
    if match:
        media = match.group(1)
    if not media:
        match = PACKER_HLS4_RE.search(config)
        if match:
            raw = match.group(1)
            media = raw if raw.startswith("http") else (
                urllib.parse.urlsplit(hanerix).scheme + "://"
                + urllib.parse.urlsplit(hanerix).netloc + raw)
    if not media:
        match = PACKER_FILE_RE.search(config)
        if match:
            media = match.group(1)
    if not media:
        result["status"] = "unknown"
        result["notes"].append("unpacked config carries no hls2 / hls4 / file URL")
        return result
    result["final_url"] = absolutize(media)
    result["sources"] = [{"url": result["final_url"], "mime": "",
                          "label": "hls" if result["final_url"].endswith(".m3u8")
                          else ""}]
    _expires_at, result["expires_in"] = expiry_from_url(result["final_url"])
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    if not verify:
        result["notes"].append("decoded only; the byte endpoint was not probed")
        return result
    probe = _probe_playlist_or_file(result["final_url"], fetch, hanerix)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# uploadflix — generic XFS doFree
# ---------------------------------------------------------------------------

def _xfs_form_fields(body: str) -> dict | None:
    """The hidden fields of the first XFS download form on the page, or None.

    The form's `op` decides the step: download1 (free) or download2 (final).
    Name and value are read separately per input tag because the attribute
    order is the page's choice, not ours.
    """
    attr_re = re.compile(r"""\b(name|value)\s*=\s*["']([^"']*)["']""", re.I)
    for match in UPLOADFLIX_FORM_RE.finditer(body or ""):
        fields = {}
        for tag in re.finditer(r"<input\b[^>]*>", match.group("body"), re.I):
            attrs = dict(attr_re.findall(tag.group(0)))
            if attrs.get("name"):
                fields[attrs["name"]] = attrs.get("value") or ""
        if fields.get("op") in ("download1", "download2") and fields.get("id"):
            return fields
    return None


def _uploadflix_dllink(page: str, page_host: str) -> str:
    """The storage-host dllink anchor out of a file page, or "".

    The anchor lives on a host other than the file host (the storage host),
    path /d/<long token>/<filename>. A video extension wins when several
    anchors are present; otherwise the first match. The href carries spaces
    in the filename, so the whole quoted value is read and quoted before
    any request is made with it.
    """
    candidates = []
    for match in UPLOADFLIX_DLLINK_RE.finditer(page or ""):
        url = match.group("url")
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host and host != page_host:
            candidates.append(url)
    if not candidates:
        return ""
    for url in candidates:
        if urllib.parse.urlsplit(url).path.lower().endswith(UPLOADFLIX_VIDEO_EXTS):
            return urllib.parse.quote(url, safe="/:#?&=@!$'()*+,;%")
    return urllib.parse.quote(candidates[0], safe="/:#?&=@!$'()*+,;%")


def unwrap_uploadflix(url: str, fetch=None, verify: bool = True) -> dict:
    """
    uploadflix file URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Generic XFS doFree (verified live 2026-11-08): GET the file page
    (dl.uploadflix.com/<id> 302s to 1uploadflix.net/f/<id>), read the
    storage-host dllink anchor off the page, one Range probe of it over an
    unverified-SSL fetch (the storage host's certificate is self-signed).
    When the page shows a download form instead of the anchor, the form is
    POSTed the JD way — download1 first (method_free set, method_premium
    dropped), then download2 (adblock_detected=0) — and the anchor is read
    off the answer. No countdown is ever slept: the waits are client-side
    theatre. The dllink token rotates on every page load, so the link is a
    result, never stored durably; the resolver re-unwraps on every press.
    """
    page_fetch = fetch or _cookie_jar_fetch()
    result = _new_result(SERVICE_UPLOADFLIX, url)
    page_url = result["embed_url"]
    status, body, _headers, final_url = page_fetch(page_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    page = _page_text(body)
    page_url = final_url or page_url
    page_host = (urllib.parse.urlsplit(page_url).hostname or "").lower()
    link = _uploadflix_dllink(page, page_host)
    # The form fallback: a page that shows download1/download2 first.
    for _attempt in range(2):
        if link:
            break
        fields = _xfs_form_fields(page)
        if not fields:
            break
        if fields.get("op") == "download1":
            fields["method_free"] = fields.get("method_free") or "Free Download"
            fields.pop("method_premium", None)
        else:
            fields["adblock_detected"] = "0"
            fields.pop("method_premium", None)
        data = urllib.parse.urlencode(fields).encode()
        status, body, _headers, _final = page_fetch(
            page_url,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Referer": page_url},
            method="POST", data=data)
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"download form HTTP {status}")
            return result
        page = _page_text(body)
        link = _uploadflix_dllink(page, page_host)
    if not link:
        result["status"] = "unknown"
        result["notes"].append("file page carries no storage-host direct link")
        return result
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": ""}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    # The probe must travel over the unverified context: the storage host's
    # certificate is self-signed, and the verified default would fail the
    # handshake and call a live file dead. An injected fetch (tests) is
    # used as-is — it plays the probe itself.
    probe_fetch = fetch or _unverified_fetch
    probe = probe_range(link, fetch=probe_fetch)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# photojin — hidden /action JSON API (Phase 5 follow-up)
# ---------------------------------------------------------------------------

def unwrap_photojin(url: str, fetch=None, verify: bool = True) -> dict:
    """
    photojin.<any-TLD> gateway URL -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (verified live 2026-11-30 from the Oracle VM, WARP egress):
    GET the file page (photojin.study 301s to photojin.garden — the
    fetch follows, and every later step uses the FINAL origin), read
    the landing form's access_token, POST it to the form action, read
    the per-load generate_url uid + token off the answer, POST
    {"type": "DOWNLOAD_GENERATE", "payload": {"uid", "access_token"}}
    as JSON to {final-origin}/action, and take its download_url — a
    Google CDN link (lh3.googleusercontent.com/pw/...). One Range
    probe of it is the gate evidence (live file: HTTP 200 video/mkv,
    538,146,123 B). No countdown is ever slept: the landing button is
    disabled in the HTML until a client-side timer fires, but the
    endpoints answer immediately. The uid/token rotate on every page
    load, so the link is a result, never stored durably; the resolver
    re-unwraps on every press.
    """
    page_fetch = fetch or _cookie_jar_fetch()
    result = _new_result(SERVICE_PHOTOJIN, url)
    status, body, _headers, final_url = page_fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    landing = _page_text(body)
    page_url = final_url or result["embed_url"]
    page_origin = _origin_of(page_url)
    form_m = PHOTOJIN_FORM_RE.search(landing)
    if not form_m:
        result["status"] = "unknown"
        result["notes"].append("landing page carries no download form")
        return result
    action, form_body = form_m.groups()
    token_m = PHOTOJIN_TOKEN_RE.search(form_body)
    if not token_m:
        result["status"] = "unknown"
        result["notes"].append("landing form carries no access_token")
        return result
    post_url = urllib.parse.urljoin(page_url, action)
    data = urllib.parse.urlencode(
        {"access_token": token_m.group(1)}).encode("utf-8")
    status, body, _headers, final_url2 = page_fetch(
        post_url,
        headers={"Origin": page_origin, "Referer": page_url,
                 "Content-Type": "application/x-www-form-urlencoded"},
        method="POST", data=data)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"landing form HTTP {status}")
        return result
    gen_page = _page_text(body)
    uid_m = PHOTOJIN_UID_RE.search(gen_page)
    token2_m = PHOTOJIN_GEN_TOKEN_RE.search(gen_page)
    if not uid_m or not token2_m:
        result["status"] = "unknown"
        result["notes"].append("generate page carries no generate_url token")
        return result
    # The API lives on the origin the landing redirect landed on — the
    # input origin 301s to a stale host whose /action 404s.
    api_url = final_url2 or post_url
    api_origin = _origin_of(api_url)
    payload = json.dumps({
        "type": "DOWNLOAD_GENERATE",
        "payload": {"uid": uid_m.group(1),
                    "access_token": token2_m.group(1)},
    }).encode("utf-8")
    status, body, _headers, _final = page_fetch(
        f"{api_origin}/action",
        headers={"Content-Type": "application/json; charset=UTF-8",
                 "X-Requested-With": "xmlhttprequest",
                 "Referer": api_url, "Origin": api_origin,
                 "Cache-Control": "no-cache"},
        method="POST", data=payload)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"generate API HTTP {status}")
        return result
    try:
        answer = json.loads(_page_text(body))
    except Exception:
        result["status"] = "unknown"
        result["notes"].append("generate API answer is not JSON")
        return result
    link = (answer or {}).get("download_url") or ""
    if not link.startswith(("http://", "https://")):
        result["status"] = "unknown"
        result["notes"].append("generate API answer carries no download_url")
        return result
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": ""}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = probe_range(link, fetch=fetch or http_request)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


def unwrap_photolinx(url: str, fetch=None, verify: bool = True,
                     referer: str | None = None) -> dict:
    """
    photolinx.<any-TLD>/download/<id> -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (verified live 2026-12-09, re-verify Lane B §S2, from the Oracle
    VM): GET the file page (linked from a fastilinks bridge), read the
    `generate_url` element's uid + access_token, POST
    {"type": "DOWNLOAD_GENERATE", "payload": {"uid", "access_token"}} as
    JSON to {final-origin}/action, and take its download_url — a
    Cloudflare Workers direct file (workers.dev). Live file: HTTP 200
    video/mkv, 4,439,109,321 B. The uid/token rotate on every page load,
    so the link is a result, never stored durably; the resolver
    re-unwraps on every press.

    The probe is HEAD-first on purpose: Workers ignores Range and streams
    the whole file on a GET, so a Range probe once read 136,902,018 B
    before a 25 s cut. Only when HEAD is refused (405/501) or
    inconclusive — measured 2026-12-09, this Workers script 500s HEAD
    while serving the file on GET — does the resolver fall back to the
    capped `probe_range` (the fetch layer caps bodies at 200,000 B, so
    even a full-body stream is bounded; the true size then comes from
    the 200's content-length header).
    """
    page_fetch = fetch or _cookie_jar_fetch()
    result = _new_result(SERVICE_PHOTOLINX, url)
    if not is_photolinx_url(url):
        result["status"] = "unknown"
        result["notes"].append("not a photolinx.com download URL")
        return result
    status, body, _headers, final_url = page_fetch(
        result["embed_url"],
        headers={"Referer": referer or "https://fastilinks.beauty/"})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    landing = _page_text(body)
    page_url = final_url or result["embed_url"]
    page_origin = _origin_of(page_url)
    uid_m = PHOTOJIN_UID_RE.search(landing)
    token_m = PHOTOJIN_GEN_TOKEN_RE.search(landing)
    if not uid_m or not token_m:
        result["status"] = "unknown"
        result["notes"].append("file page carries no generate_url token")
        return result
    # The API lives on the origin the landing redirect landed on — the
    # input origin 301s to a stale host whose /action 404s (photojin
    # precedent, same template).
    payload = json.dumps({
        "type": "DOWNLOAD_GENERATE",
        "payload": {"uid": uid_m.group(1),
                    "access_token": token_m.group(1)},
    }).encode("utf-8")
    status, body, _headers, _final = page_fetch(
        f"{page_origin}/action",
        headers={"Content-Type": "application/json; charset=UTF-8",
                 "X-Requested-With": "xmlhttprequest",
                 "Referer": page_url, "Origin": page_origin,
                 "Cache-Control": "no-cache"},
        method="POST", data=payload)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"generate API HTTP {status}")
        return result
    try:
        answer = json.loads(_page_text(body))
    except Exception:
        result["status"] = "unknown"
        result["notes"].append("generate API answer is not JSON")
        return result
    link = (answer or {}).get("download_url") or ""
    if not (link.startswith(("http://", "https://"))
            and ("workers.dev" in link
                 or "googleusercontent.com" in link)):
        result["status"] = "unknown"
        result["notes"].append("generate API answer carries no accepted download_url")
        return result
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": ""}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = probe_head(link, fetch=fetch or http_request)
    if probe["status"] in ("head_refused", "error"):
        # HEAD is not a contract this Workers script keeps: measured
        # 2026-12-09 it 500s HEAD while serving the file on GET. A dead
        # (404/410) or blocked (401/403/429) HEAD is a verdict, not a
        # refusal — only an inconclusive HEAD falls back.
        result["notes"].append(
            f"HEAD inconclusive ({probe['reason']}); "
            "fell back to a capped Range probe")
        probe = probe_range(link, fetch=fetch or http_request)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# fastilinks — session-form bridge: view page -> mirror list
# ---------------------------------------------------------------------------

def unwrap_fastilinks(url: str, fetch=None, verify: bool = True,
                      referer: str | None = None) -> list[dict]:
    """
    fastilinks.<any-TLD>/view/<id> -> the mirror rows behind it.

    Chain (world4ufree Jailer 2 chain, verified live 2026-11-08; the
    "Unlock Links" click opens only ad tabs, the form POST is the real
    path): GET the view page with a cookie jar — the landing sets the
    session cookie the unlock POST must carry — read the page's form
    action and its hidden inputs (the session token among them), POST
    them back to the action, and parse the mirror anchors the answer
    carries (GDFlix, GoFile, MediaFire, DriveHub, 1fichier, BuzzHeavier,
    Send.now / UsersDrive / VikingFile, and photolinx, which is expanded
    here into its direct Cloudflare Workers file).

    This is the standalone promotion of
    ``World4uFreeClient.unwrap_fastilinks`` (import_world4ufree): the
    same technique, rewritten for this module — that method is bound to
    the world4ufree client (its opener, its base URL) and reachable only
    from world4ufree posts, so a fastilinks URL from any other site
    answered no_unwrapper at serve time. This one takes any view URL.

    Returns a LIST of source rows in page order, like
    ``fast_fetch.unwrap_linkszilla``: the mirrors still need their own
    resolvers, so the caller resolves each row further and serves the
    first mirror that proves a direct file. A view page that does not
    answer, carries no form, or lists no mirrors returns [] — never a
    bridge row: a caller that needs the bridge banked must do so itself.
    A photolinx row carries its unwrapper's verdict under "verdict", so
    the caller can take the already-probed file as gate evidence instead
    of re-probing a Workers URL bare.
    """
    fetch = fetch or _cookie_jar_fetch()
    if not is_fastilinks_url(url):
        return []
    origin = _origin_of(url)
    status, body, _headers, final_url = fetch(
        url, headers={"Referer": referer or origin})
    if status != 200:
        return []
    landing = _page_text(body)
    form_m = FASTILINKS_FORM_RE.search(landing)
    if not form_m:
        return []
    action, form_body = form_m.groups()
    inputs = dict(FASTILINKS_INPUT_RE.findall(form_body))
    if not inputs:
        return []
    post_url = urllib.parse.urljoin(final_url or url, action)
    payload = urllib.parse.urlencode(inputs).encode("utf-8")
    status, body, _headers, _final = fetch(
        post_url,
        headers={"Origin": _origin_of(final_url or url),
                 "Referer": final_url or url,
                 "Content-Type": "application/x-www-form-urlencoded"},
        method="POST", data=payload)
    if status != 200:
        return []
    page = _page_text(body)
    results: list[dict] = []

    def _row(service, name, href, resource_id=None):
        return {
            "source_name": name,
            "service": service,
            "resource_id": (resource_id
                            or href.rstrip("/").split("/")[-1]),
            "source_url": href,
            "final_url": href,
            "is_temporary": 0,
        }

    for href, _text in FASTILINKS_ANCHOR_RE.findall(page):
        href = html.unescape((href or "").strip())
        if not href:
            continue
        low = href.lower()
        # A fragment-only href or a javascript: href is furniture; a real
        # link that merely carries a fragment stays a link (the Mega
        # lesson from unwrap_linkszilla: the key rides after "#").
        if (low.startswith(("#", "javascript:"))
                or any(mark in low for mark in FASTILINKS_JUNK_MARKERS)):
            continue
        if "photolinx." in low:
            verdict = unwrap_photolinx(href, verify=verify,
                                       referer=final_url or url)
            direct = (verdict.get("final_url") or ""
                      if verdict.get("status") in ("active", "unverified")
                      else "")
            if direct:
                row = _row("cloudflare_worker",
                           "⚡ Cloudflare Worker [10Gbps Direct Stream]",
                           direct, href.rstrip("/").split("/")[-1])
                row["source_url"] = href
                row["is_temporary"] = 1
                row["verdict"] = verdict
                results.append(row)
            continue
        if "mediafire.com" in low:
            results.append(_row(
                "mediafire", "⚡ Mediafire [Direct Download]", href,
                href.rstrip("/").split("/")[-2]
                if "/file/" in href else None))
        elif "gdflix" in low:
            results.append(_row(
                "gdflix", "⚡ GDFlix [Google Drive Fast Server]", href))
        elif "gofile.io" in low:
            results.append(_row(
                "gofile", "⚡ GoFile [Cloud High-Speed]", href))
        elif "drivehub" in low:
            results.append(_row(
                "drivehub", "⚡ DriveHub [Fast Mirror]", href))
        elif "1fichier.com" in low:
            results.append(_row(
                "1fichier", "⚡ 1fichier [High-Speed]", href,
                href.split("?")[-1].replace("3n0", "")
                if "?" in href else None))
        elif "buzzheavier" in low:
            results.append(_row(
                "buzzheavier", "⚡ BuzzHeavier [Direct Stream]", href))
        elif "send.now" in low or "usersdrive" in low or "vikingfile" in low:
            svc = ("usersdrive" if "usersdrive" in low
                   else "vikingfile" if "vikingfile" in low else "sendnow")
            results.append(_row(
                svc, f"⚡ {svc.title()} [Mirror]", href))
        # Any other host is left out: a mirror with no resolver behind it
        # is not a source row, it is a dead end the caller would serve as
        # a page.
    return results


# ---------------------------------------------------------------------------
# mediafire — file page -> Download button href -> direct file
# ---------------------------------------------------------------------------

def unwrap_mediafire(url: str, fetch=None, verify: bool = True,
                     referer: str | None = None) -> dict:
    """
    mediafire.com file page -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM, world4ufree
    Dark S01E01 chain, report §16): GET the file page with browser-like
    headers — a bare UA answers 403, the fuller set answers 200 — and
    read the Download button's href, the direct file URL
    ``https://downloadNNNN.mediafire.com/<token>/<fileid>/<filename>``.
    One Range probe of it is the gate evidence (live file: HTTP 206
    video/x-matroska, 1,166,506,558 B). A deleted file answers 404, so
    it is dead, not unknown. The token is minted per page load (two
    fetches of the same file page returned different tokens for the
    same file id), so the link is a result, never stored durably; the
    resolver re-unwraps on every press.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MEDIAFIRE, url)
    _withheld_referrer(result, referer)
    if not is_mediafire_file(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a mediafire file page URL")
        return result
    status, body, _headers, _final = fetch(
        result["embed_url"], headers=dict(MEDIAFIRE_PAGE_HEADERS))
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    page = _page_text(body)
    hrefs = MEDIAFIRE_DIRECT_RE.findall(page)
    if not hrefs:
        result["status"] = "unknown"
        result["notes"].append("file page carries no download link")
        return result
    link = hrefs[0]
    result["final_url"] = link
    filename = urllib.parse.unquote(
        urllib.parse.urlsplit(link).path.rstrip("/").split("/")[-1] or "")
    result["sources"] = [{"url": link, "mime": "", "label": filename}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = probe_range(link, fetch=fetch)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# transfer.it — MEGA's no-encryption file-transfer front
# ---------------------------------------------------------------------------

#: A transfer.it share page: the transfer id is the single path segment
#: after /t/. The id is the `x` the API calls below carry.
TRANSFERIT_PAGE_RE = re.compile(
    r"""^https?://(?:www\.)?transfer\.it/t/([A-Za-z0-9_-]+)(?:/)?(?:[?#].*)?$""",
    re.I)

#: The MEGA API endpoint the transfer front talks to. `x` is the
#: transfer id, `bc=1` asks for the byte count on each node.
TRANSFERIT_API_URL = "https://g.api.mega.co.nz/cs?x={transfer_id}&bc=1"

#: The Referer the file endpoint demands on the byte request: a bare
#: Range probe of the minted address answers 403 without it. The same
#: value is what per_url_headers serves to the app for the play.
TRANSFERIT_REFERER = "https://transfer.it/"


def is_transferit_url(url: str) -> bool:
    """True for a transfer.it share page."""
    return bool(TRANSFERIT_PAGE_RE.match((url or "").strip()))


def transferit_extract_id(url: str) -> str:
    """The transfer id of a transfer.it share URL, or "" when it has none."""
    match = TRANSFERIT_PAGE_RE.match((url or "").strip())
    return match.group(1) if match else ""


def _transferit_api_answer(body) -> dict:
    """One MEGA API answer as a dict, whether it arrived bare or as the
    single element of a one-command response array."""
    try:
        payload = json.loads(_page_text(body))
    except Exception:
        return {}
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    return payload if isinstance(payload, dict) else {}


def unwrap_transferit(url: str, fetch=None, verify: bool = True,
                      referer: str | None = None) -> dict:
    """
    transfer.it share page -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (audit 2026-12-09, re-implemented from the technique in my
    own code — no third-party client was read for the chain): the share
    page names only a transfer id, and the file lives behind MEGA's
    JSON API. POST ``[{"a":"f","c":1,"r":1}]`` to list the transfer's
    nodes and take the first file node (``t == 0`` — folders are
    ``t == 1``), then POST ``[{"a":"g","n":<handle>,"pt":1,"g":1,
    "ssl":1}]`` for that node's download address and append
    ``/video.mp4`` so the player sees a media suffix. Both calls are
    plain JSON over urllib (stdlib only, no requests). The minted
    address carries a per-transfer token, so the link is a result,
    never stored durably; the resolver re-unwraps on every press. The
    byte request carries ``Referer: https://transfer.it/`` — the file
    endpoint 403s a bare probe — and the probe IS the gate evidence.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_TRANSFERIT, url)
    _withheld_referrer(result, referer)
    transfer_id = transferit_extract_id(result["embed_url"])
    if not transfer_id:
        result["status"] = "unknown"
        result["notes"].append("not a transfer.it share URL")
        return result
    api_url = TRANSFERIT_API_URL.format(transfer_id=transfer_id)
    headers = {"Content-Type": "application/json",
               "User-Agent": USER_AGENT}
    status, body, _headers, _final = fetch(
        api_url, headers=headers, method="POST",
        data=json.dumps([{"a": "f", "c": 1, "r": 1}]).encode())
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"transfer node list HTTP {status}")
        return result
    listing = _transferit_api_answer(body)
    nodes = listing.get("f") or []
    handle = next((n.get("h") for n in nodes
                   if isinstance(n, dict) and n.get("t") == 0
                   and n.get("h")), None)
    if not handle:
        result["status"] = "unknown"
        result["notes"].append("transfer lists no file node")
        return result
    status, body, _headers, _final = fetch(
        api_url, headers=headers, method="POST",
        data=json.dumps([{"a": "g", "n": handle, "pt": 1, "g": 1,
                          "ssl": 1}]).encode())
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"transfer download address HTTP {status}")
        return result
    address = _transferit_api_answer(body).get("g")
    if not address or not isinstance(address, str):
        result["status"] = "unknown"
        result["notes"].append("transfer answer carries no download address")
        return result
    link = address.rstrip("/") + "/video.mp4"
    result["final_url"] = link
    result["sources"] = [{"url": link, "mime": "", "label": "video.mp4"}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = probe_range(link, fetch=fetch,
                        req_headers={"Referer": TRANSFERIT_REFERER})
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result



# megaup.net — file page -> download.megaup.net token link -> real file
# ---------------------------------------------------------------------------

#: A megaup file page: ``megaup.net/<id>`` with an optional ``/<filename>``
#: tail. The id is the site's own short code (hex or mixed case); the
#: filename tail, when present, is the uploaded file's name.
MEGAUP_PAGE_RE = re.compile(
    r"""^https?://(?:www\.)?megaup\.net/[A-Za-z0-9_-]+(?:/[^?#]*)?$""", re.I)

#: The download link the file page already carries in its static HTML:
#: ``https://download.megaup.net/?url=<token>``. The token is minted
#: server-side per page load (a fresh load mints a fresh token), so the
#: link is a result of this call, never stored durably. The token is one
#: opaque query value — base64-looking, a few hundred chars — so the
#: match runs to the next quote, ampersand or whitespace, never to a
#: fixed length.
MEGAUP_DOWNLOAD_RE = re.compile(
    r"""https://download\.megaup\.net/\?url=[^"'&\s<>]+""")

#: The site's own dead-file wording on a 200 page: "File Not Found — The
#: file you are trying to download is no longer available!"
MEGAUP_NOT_FOUND_RE = re.compile(r"File Not Found|no longer available", re.I)

#: Page-fetch headers for megaup (the shape MediaFire needed: a bare
#: browser UA answers 403 on the file page, the fuller browser set
#: answers 200 with the download link in the HTML).
MEGAUP_PAGE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}


def is_megaup_url(url: str) -> bool:
    """True for a ``megaup.net/<id>`` file page URL."""
    return bool(MEGAUP_PAGE_RE.match((url or "").strip()))


def unwrap_megaup(url: str, fetch=None, verify: bool = True,
                  referer: str | None = None) -> dict:
    """
    megaup.net file page -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (measured live 2026-11-21/22 from the hatch egress, and
    re-confirmed in the 2026-12-09 host re-crack report §10): GET the
    file page with browser-like headers — a bare UA answers 403 — and
    read the download link the page already carries in its static HTML,
    ``https://download.megaup.net/?url=<token>``. No JS runs, no click
    is needed: the 2-second countdown only reveals in the browser what
    the HTML already holds, and the token is minted server-side per
    page load, so the link is re-unwrapped on every press, never
    stored. Following the token link answers 302 to the real file (or
    the file itself); one Range probe of that is the gate evidence. A
    file page that answers 404, lands on error.html, or says the file
    is no longer available is dead. A 403 on the token link is blocked,
    not dead: the endpoint is fingerprint-gated and refuses plain
    server fetches while the same link works in a real browser — the
    token link is still returned as final_url for a client-side fetch.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MEGAUP, url)
    _withheld_referrer(result, referer)
    if not is_megaup_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a megaup file page URL")
        return result
    status, body, _headers, final_url = fetch(
        result["embed_url"], headers=dict(MEGAUP_PAGE_HEADERS))
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    if (final_url or "").rstrip("/").endswith("error.html"):
        result["status"] = "dead"
        result["notes"].append("megaup landed on its error page: file removed")
        return result
    page = _page_text(body)
    if MEGAUP_NOT_FOUND_RE.search(page):
        result["status"] = "dead"
        result["notes"].append("megaup says the file is no longer available")
        return result
    match = MEGAUP_DOWNLOAD_RE.search(page)
    if not match:
        result["status"] = "unknown"
        result["notes"].append("file page carries no download link")
        return result
    link = match.group(0)
    result["final_url"] = link
    segments = [seg for seg in
                urllib.parse.urlsplit(result["embed_url"]).path.split("/")
                if seg]
    filename = urllib.parse.unquote(segments[-1]) if len(segments) > 1 else ""
    result["sources"] = [{"url": link, "mime": "", "label": filename}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    hop_status, _hop_body, hop_headers, _hop_final = fetch(
        link, headers={"Range": "bytes=0-0", "User-Agent": USER_AGENT,
                       "Referer": result["embed_url"]}, follow=False)
    if hop_status in (301, 302, 303, 307, 308):
        loc = {str(k).lower(): v for k, v in (hop_headers or {}).items()}.get(
            "location", "")
        if not isinstance(loc, str) or not loc.strip():
            result["status"] = "unknown"
            result["notes"].append("download link answered 302 with no Location")
            return result
        final = urllib.parse.urljoin(link, loc.strip())
    elif hop_status in (200, 206):
        final = link
    elif hop_status in (401, 403, 429):
        # The endpoint is fingerprint-gated: it refuses the server's
        # fetch while the same link works in a real browser, so the
        # token link stays the answer for a client-side fetch.
        result["status"] = "blocked"
        result["notes"].append(
            f"download endpoint HTTP {hop_status}: refused the server fetch; "
            "token link returned for client-side use")
        return result
    elif hop_status in (404, 410):
        result["status"] = "dead"
        result["notes"].append(f"download link HTTP {hop_status}")
        return result
    else:
        result["status"] = "unknown"
        result["notes"].append(f"download link HTTP {hop_status}")
        return result
    result["final_url"] = final
    result["sources"] = [{"url": final, "mime": "", "label": filename}]
    probe = probe_range(final, fetch=fetch, req_headers={"Referer": link})
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# bfdl.link — Bollyflix bridge: download page -> /go/ tokens -> moviesdl file
# ---------------------------------------------------------------------------

#: A signed redirect token on a bfdl.link download page or /go/ link:
#: base64("<slug>:<server>:<n>") + "." + signature. The live download
#: page prints the tokens as ROOT-RELATIVE anchors (``href="/go/<token>"``,
#: measured live 2026-12-09 on the Gunmaaster G9 page — the absolute
#: ``bfdl.link/go/`` form the first version matched appears nowhere on
#: it), so the host part is optional; the absolute form still matches.
#: The match runs only on a bfdl.link page (``is_bfdl_url`` gates the
#: unwrap), and a token that does not redirect is skipped, so a stray
#: ``/go/`` path elsewhere on the page buys nothing.
BFDL_GO_RE = re.compile(r"""(?:https?://bfdl\.link)?/go/([A-Za-z0-9+/=_.-]+)""")
#: Redirect hops followed for one /go/ token; the live chain is two
#: (bfdl -> go.moviesdl.site -> dl1.moviesdl.site).
BFDL_MAX_HOPS = 5


def is_bfdl_url(url: str) -> bool:
    """True for a bfdl.link download page or /go/ link."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except Exception:
        return False
    host = (parts.hostname or "").lower()
    if host != "bfdl.link":
        return False
    path = parts.path or ""
    return path.startswith("/download/") or path.startswith("/go/")


def _follow_redirect_chain(fetch, url: str, max_hops: int = 5) -> str | None:
    """Follow a redirect chain to its landing URL, or None.

    Every hop is a redirect-disabled request carrying a Range header,
    so a hop that answers the file itself (no further redirect) comes
    back 206 with a header-sized slice — the chain never downloads a
    body. The fetch layer additionally caps every body at
    ``PROBE_READ_BYTES``. Shared by the bridge resolvers whose final
    hop is a 302 to the file (bfdl, gdxfiles, multicloudlinks).
    """
    current = url
    for _ in range(max_hops):
        status, _body, headers, _final = fetch(
            current, headers={"Range": "bytes=0-0", "User-Agent": USER_AGENT},
            follow=False)
        if status in (301, 302, 303, 307, 308):
            loc = {str(k).lower(): v for k, v in (headers or {}).items()}.get(
                "location", "")
            if not isinstance(loc, str) or not loc.strip():
                return None
            current = urllib.parse.urljoin(current, loc.strip())
            continue
        if status in (200, 206):
            return current
        return None
    return None


def _bfdl_follow(fetch, go_url: str) -> str | None:
    """Follow one /go/ link's redirect chain to its file URL, or None."""
    return _follow_redirect_chain(fetch, go_url, BFDL_MAX_HOPS)
    return None


def unwrap_bfdl(url: str, fetch=None, verify: bool = True,
                referer: str | None = None) -> dict:
    """
    bfdl.link URL -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (verified live 2026-12-09 from HATCH, Bollyflix Gunmaaster G9
    chain, report §11): GET the download page, read its /go/ tokens in
    page order (Server 1 first), follow each token's redirect chain —
    ``bfdl.link/go/<token>`` 302s to ``go.moviesdl.site/d/<slug>/<file>``
    which 302s to ``dl1.moviesdl.site/dl/<slug>/<file>?md5=…&expires=…``
    — and Range-probe the landing URL. The live file: HTTP 206
    video/x-matroska, 1,186,193,011 B, matching the page's "1.10 GB".
    The final URL is signed (md5 + expires), so the link is a result,
    never stored durably; the resolver re-unwraps on every press. A
    /go/ link given directly skips the page fetch.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_BFDL, url)
    _withheld_referrer(result, referer)
    if not is_bfdl_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a bfdl.link URL")
        return result
    tokens: list[str] = []
    if "/go/" in urllib.parse.urlsplit(result["embed_url"]).path:
        tokens = [urllib.parse.urlsplit(result["embed_url"]).path.split("/go/")[-1]]
    else:
        status, body, _headers, _final = fetch(result["embed_url"])
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"download page HTTP {status}")
            return result
        seen: set[str] = set()
        for token in BFDL_GO_RE.findall(_page_text(body)):
            if token not in seen:
                seen.add(token)
                tokens.append(token)
        if not tokens:
            result["status"] = "unknown"
            result["notes"].append("download page carries no server link")
            return result
    for token in tokens:
        final = _bfdl_follow(fetch, f"https://bfdl.link/go/{token}")
        if not final:
            result["notes"].append(f"server {token[:12]}… did not redirect")
            continue
        result["final_url"] = final
        _expires_at, expires_in = expiry_from_url(final)
        result["expires_in"] = expires_in
        if not verify:
            result["notes"].append("unpacked only; the byte endpoint was not probed")
            return result
        probe = probe_range(final, fetch=fetch)
        result["http_status"] = probe["http_status"]
        result["content_type"] = probe["content_type"]
        result["size_bytes"] = probe["size_bytes"]
        result["status"] = probe["status"]
        if probe["status"] == "active":
            result["sources"] = [{"url": final, "mime": "", "label": ""}]
            if probe["reason"]:
                result["notes"].append(probe["reason"])
            return result
        result["notes"].append(
            f"server {token[:12]}… probed {probe['status']}: "
            f"{probe['reason'] or probe['http_status']}")
    result["status"] = "unknown"
    result["notes"].append("no server link resolved to a live file")
    return result


# ---------------------------------------------------------------------------
# cm7.online / MovCloud — download page -> ?source=f1&go=1 -> R2 presigned file
# ---------------------------------------------------------------------------

#: A cm7 download page: the id is the only variable part; the f1 hop is a
#: fixed query, not a token read off the page.
CM7_DOWNLOAD_RE = re.compile(r"""^/download/([A-Za-z0-9_-]+)/?$""", re.I)
#: Redirect hops followed for one f1 link; the live chain is two
#: (cm7 -> R2 presigned URL).
CM7_MAX_HOPS = 5


def is_cm7_url(url: str) -> bool:
    """True for a ``cm7.online/download/<id>`` page URL (query ignored)."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except Exception:
        return False
    if (parts.hostname or "").lower() != "cm7.online":
        return False
    return bool(CM7_DOWNLOAD_RE.match(parts.path or ""))


def _cm7_file_id(url: str) -> str:
    """The download id of a cm7 URL, or "" when it is not one."""
    try:
        match = CM7_DOWNLOAD_RE.match(
            urllib.parse.urlsplit(url or "").path or "")
    except Exception:
        return ""
    return match.group(1) if match else ""


def _cm7_follow(fetch, go_url: str) -> str | None:
    """Follow one f1 link's redirect chain to its file URL, or None.

    Every hop is a redirect-disabled request carrying a Range header,
    so a hop that answers the file itself (no further redirect) comes
    back 206 with a header-sized slice — the chain never downloads a
    body. A hop that answers with a terminal status (403 on an expired
    signature, 404 on a deleted file) is still a landing: the URL is
    returned and the caller's Range probe names the verdict, so an
    expired mint reads "blocked" and a deleted file reads "dead"
    instead of both collapsing to "unknown". Only a redirect without
    a Location, a transport failure, or a 5xx ends the chain with None.
    The fetch layer additionally caps every body at
    ``PROBE_READ_BYTES``.
    """
    url = go_url
    for _ in range(CM7_MAX_HOPS):
        status, _body, headers, _final = fetch(
            url, headers={"Range": "bytes=0-0", "User-Agent": USER_AGENT},
            follow=False)
        if status in (301, 302, 303, 307, 308):
            loc = {str(k).lower(): v for k, v in (headers or {}).items()}.get(
                "location", "")
            if not isinstance(loc, str) or not loc.strip():
                return None
            url = urllib.parse.urljoin(url, loc.strip())
            continue
        if status == 0 or 500 <= status <= 599:
            return None
        return url
    return None


def unwrap_cm7(url: str, fetch=None, verify: bool = True,
               referer: str | None = None) -> dict:
    """
    cm7.online URL -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM egress, bolly4u
    Bloodlines S01E01 720p, host-recrack report §3.5): GET the download
    page ``cm7.online/download/<id>`` — it offers "Fast Cloud Download
    ?source=f1" — then follow ``?source=f1&go=1``. That hop redirects
    straight to the file: a Cloudflare R2 presigned URL
    (``<acct>.r2.cloudflarestorage.com/cm8/1/<file>?X-Amz-Expires=3600``,
    HTTP 206 video/x-matroska, Range works). The signature lives one
    hour, so the link is a result, never stored durably; the resolver
    re-mints it on every press. No signature is ever forged here — the
    presigned URL is harvested fresh from the redirect, per play.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_CM7, url)
    _withheld_referrer(result, referer)
    file_id = _cm7_file_id(result["embed_url"])
    if not file_id:
        result["status"] = "unknown"
        result["notes"].append("not a cm7 download URL")
        return result
    page_url = f"https://cm7.online/download/{file_id}"
    status, _body, _headers, _final = fetch(page_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"download page HTTP {status}")
        return result
    final = _cm7_follow(fetch, f"{page_url}?source=f1&go=1")
    if not final:
        result["status"] = "unknown"
        result["notes"].append("?source=f1&go=1 did not redirect to a file")
        return result
    result["final_url"] = final
    _expires_at, expires_in = r2_presigned_expiry(final)
    result["expires_in"] = expires_in
    if expires_in is None:
        result["notes"].append(
            "final URL carries no parsable presigned expiry — treat as short-lived")
    else:
        result["notes"].append(
            "presigned URL minted fresh; expires in ~%d s — re-mint per play, "
            "never store" % expires_in)
    filename = urllib.parse.unquote(
        urllib.parse.urlsplit(final).path.rstrip("/").split("/")[-1] or "")
    result["sources"] = [{"url": final, "mime": "", "label": filename}]
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    probe = probe_range(final, fetch=fetch)
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# filesdl — filmiyin / moviecok bridge: mirror page -> Pixeldrain (verified)
# ---------------------------------------------------------------------------

#: A filesdl front: any new<N>.filesdl.<tld> (fronts rotate new1/2/5/6 x
#: .co/.in/.site/.top — never hardcode one) plus botdrivea.filesdl.in,
#: which 302s to a new<N>.filesdl.top/cloud/<id> mirror page.
FILESDL_HOST_RE = re.compile(
    r"""(?:^|\.)filesdl\.(?:co|in|site|top)$""", re.I)
#: Pixeldrain mirror on a filesdl mirror page: the page carries the
#: iwebp.store indirection (aws_amzdlbuket.iwebp.store/u/<id> 302s to
#: pixeldrain.dev/u/<id>), never the /api/file/ URL itself.
FILESDL_IWEBP_RE = re.compile(
    r"""aws_amzdlbuket\.iwebp\.store/u/([A-Za-z0-9_-]+)""")
#: A Pixeldrain file id already in pixeldrain form, if a page ever carries it.
FILESDL_PIXELDRAIN_RE = re.compile(
    r"""pixeldrain\.dev/(?:u|api/file)/([A-Za-z0-9_-]+)""")
#: Every href on the mirror page, for the unprobed mirror set.
FILESDL_HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.I)


def is_filesdl_url(url: str) -> bool:
    """True for a filesdl mirror-page URL on any rotating front."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except Exception:
        return False
    if not FILESDL_HOST_RE.search(parts.hostname or ""):
        return False
    path = parts.path or ""
    return (path.startswith("/cloud/") or path.startswith("/drive/")
            or path.startswith("/xfile.php"))


def _filesdl_mirrors(page: str, base_url: str) -> tuple[list[str], list[dict]]:
    """(pixeldrain api URLs, mirror source rows) parsed from a mirror page.

    Pixeldrain ids come from the iwebp.store indirection first, then from
    any pixeldrain.dev link already on the page. Every other http(s) href
    that is not the filesdl page itself is kept as an unprobed mirror row,
    in page order, deduped — HubCloud and GoFile among them, for the
    downstream unwrappers that know those hosts.
    """
    pixeldrain_ids: list[str] = []
    for pid in FILESDL_IWEBP_RE.findall(page or ""):
        if pid not in pixeldrain_ids:
            pixeldrain_ids.append(pid)
    for pid in FILESDL_PIXELDRAIN_RE.findall(page or ""):
        if pid not in pixeldrain_ids:
            pixeldrain_ids.append(pid)
    api_urls = [f"https://pixeldrain.dev/api/file/{pid}"
                for pid in pixeldrain_ids]

    sources: list[dict] = []
    seen: set[str] = set()
    try:
        page_host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    except Exception:
        page_host = ""
    for href in FILESDL_HREF_RE.findall(page or ""):
        href = href.strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        try:
            host = (urllib.parse.urlsplit(abs_url).hostname or "").lower()
        except Exception:
            continue
        if not abs_url.startswith(("http://", "https://")):
            continue
        if host == page_host:
            # The mirror page's own host (navigation / self links) — but
            # other filesdl subdomains ARE mirrors (fffast, gdflix, bmf),
            # so only the page host itself is skipped.
            continue
        if "pixeldrain.dev" in host or "iwebp.store" in host:
            continue
        if abs_url in seen:
            continue
        seen.add(abs_url)
        sources.append({"url": abs_url, "mime": "", "label": ""})
    return api_urls, sources


def unwrap_filesdl(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    filesdl mirror-page URL -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (verified live 2026-12-09 from the VM, filmiyin sample
    new6.filesdl.top/cloud/3jwaZ6JStR): GET the mirror page — the entry
    front 302s to the .top mirror page, so the fetch follows redirects —
    read the mirror list, then prefer Pixeldrain: the page carries
    aws_amzdlbuket.iwebp.store/u/<id>, whose id mints
    pixeldrain.dev/api/file/<id>; a Range probe of that URL answers
    206 video/x-matroska (652,015,503 B for the traced id). The iwebp hop
    itself is not followed — from the VM it answers 0 while the api URL
    built from its id answers 206. HubCloud / GoFile / the rest of the
    mirror list are returned unprobed in `sources`, for the unwrappers
    that know those hosts. The fffast "Direct Download (10Gbps)" mirror
    answered 000 from the VM in the trace and is never preferred.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_FILESDL, url)
    _withheld_referrer(result, referer)
    if not is_filesdl_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a filesdl URL")
        return result
    status, body, _headers, final_url = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"mirror page HTTP {status}")
        return result
    page = _page_text(body)
    api_urls, sources = _filesdl_mirrors(page, final_url or result["embed_url"])
    result["sources"] = sources
    if not api_urls:
        result["status"] = "unknown"
        result["notes"].append(
            "mirror page carries no Pixeldrain mirror; the unprobed "
            "mirror set is in sources")
        return result
    if not verify:
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result
    for api_url in api_urls:
        probe = probe_range(api_url, fetch=fetch)
        result["http_status"] = probe["http_status"]
        result["content_type"] = probe["content_type"]
        result["size_bytes"] = probe["size_bytes"]
        result["status"] = probe["status"]
        if probe["status"] == "active":
            result["final_url"] = api_url
            result["sources"] = ([{"url": api_url, "mime": "", "label": ""}]
                                 + sources)
            if probe["reason"]:
                result["notes"].append(probe["reason"])
            return result
        result["notes"].append(
            f"pixeldrain {api_url.split('/')[-1]} probed {probe['status']}: "
            f"{probe['reason'] or probe['http_status']}")
    result["status"] = "unknown"
    result["notes"].append("no Pixeldrain mirror resolved to a live file")
    return result


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
NEXUS_HOST_RE = re.compile(r"(?:^|\.)moviesnexus\.fun$", re.I)
NEXUS_MOVIE_RE = re.compile(r"^/movie/([0-9]+)/?$", re.I)
#: The hex-URL decoder in the site's own JS chunk: each hex byte XORed
#: with the next char of a key string, cycling. The key string itself is
#: read out of the chunk on every resolve (see `nexus_find_decode_key`)
#: — it is a per-build site constant, never a value this module stores.
NEXUS_HEX_DECODE_RE = re.compile(
    r"""parseInt\(\w+\.substring\(\w+,\w+\+2\),16\)\^(\w+)\.charCodeAt""")
#: The server action that mints the PoW challenge: its id is a per-build
#: hash in the same chunk family, read live per resolve.
NEXUS_ACTION_REF_RE = re.compile(
    r"""createServerReference.{0,8}\("([0-9a-f]{32,64})"[^)]*?"getSecureExtractionToken\"""")

# Nexus (moviesnexus.fun) — PoW challenge -> /api/extract -> hex URLs
# ---------------------------------------------------------------------------

#: Proof-of-work bound from the site's own solver: it tries counters
#: 0..199,999 and returns "0" when none matches.
NEXUS_POW_MAX_TRIES = 200_000
#: Default PoW difficulty when the challenge carries none (the live
#: challenge says "000").
NEXUS_POW_DEFAULT_DIFFICULTY = "000"
#: Chunk fetches per resolve: the page lists ~13 chunks; the decode key
#: and the action id usually sit in the first few, and a miss on every
#: chunk is a changed site, not a reason to fetch forever.
NEXUS_MAX_CHUNKS = 16
#: The page itself, the challenge POST and the extract GET run under the
#: same small budget a JSON API call needs; the media probes use
#: probe_range's own fetch.
NEXUS_FETCH_TIMEOUT = 15
#: Headers for the Nexus page + API calls (the minimal set that answered
#: 200 live 2026-12-09; a fuller Chrome set 403'd the challenge POST
#: once, so no sec-ch-ua / Sec-Fetch headers are sent here).
NEXUS_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
NEXUS_CHUNK_RE = re.compile(r"""/_next/static/chunks/[A-Za-z0-9_/%.\-]+\.js""")
NEXUS_PAGE_CHUNK_SRC_RE = re.compile(
    r"""src=["'](/_next/static/chunks/[^"']+\.js)["']""")


def nexus_parse_url(url: str) -> dict | None:
    """Parse a Nexus movie page URL into {"tmdb_id": str}, or None."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except Exception:
        return None
    host = (parts.hostname or "").lower()
    if not host or not NEXUS_HOST_RE.search(host):
        return None
    match = NEXUS_MOVIE_RE.match(parts.path or "/")
    if not match:
        return None
    return {"tmdb_id": match.group(1)}


def is_nexus_embed(url: str) -> bool:
    return nexus_parse_url(url) is not None


def nexus_solve_pow(challenge_seed: str, difficulty: str = NEXUS_POW_DEFAULT_DIFFICULTY) -> str:
    """The site's proof-of-work, reproduced from its own solver.

    Returns the counter (as a string) whose ``sha256("<seed>:<n>")``
    hex digest starts with ``difficulty`` — "000" live — or "0" when
    no counter below ``NEXUS_POW_MAX_TRIES`` matches. Pure ``hashlib``.
    """
    difficulty = (difficulty or NEXUS_POW_DEFAULT_DIFFICULTY).strip() or NEXUS_POW_DEFAULT_DIFFICULTY
    seed = challenge_seed or ""
    for n in range(NEXUS_POW_MAX_TRIES):
        if hashlib.sha256(f"{seed}:{n}".encode("utf-8")).hexdigest().startswith(difficulty):
            return str(n)
    return "0"


def nexus_decode_hex(hex_str: str, key: str) -> str:
    """Decode one hex-encoded Nexus URL with the chunk's XOR key.

    Each hex byte is XORed with the next char of ``key``, cycling
    (``key[i % len(key)]``); a bad hex string comes back unchanged so a
    plain URL survives the decode path untouched.
    """
    if not hex_str or not key:
        return hex_str or ""
    text = (hex_str or "").strip()
    if len(text) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", text):
        return text
    try:
        return "".join(
            chr(int(text[i:i + 2], 16) ^ ord(key[(i // 2) % len(key)]))
            for i in range(0, len(text), 2))
    except Exception:
        return text


def nexus_find_decode_key(chunk_js: str) -> str | None:
    """The hex-decode key, read out of one Nexus JS chunk.

    Locates the decoder by its shape (``parseInt(x.substring(y,y+2),16)
    ^ KEY.charCodeAt``), then reads the ``KEY="<value>"`` assignment in
    the same chunk. Returns None when the chunk carries no decoder —
    the caller moves on to the next chunk. The key is a per-build site
    value: it is derived here on every resolve, never stored.
    """
    match = NEXUS_HEX_DECODE_RE.search(chunk_js or "")
    if not match:
        return None
    var = match.group(1)
    key_match = re.search(re.escape(var) + r"""=["']([^"']+)["']""",
                          chunk_js or "")
    return key_match.group(1) if key_match else None


def nexus_find_action_id(chunk_js: str) -> str | None:
    """The ``getSecureExtractionToken`` server-action id from a chunk.

    The id is a per-build hash; it is read live on every resolve, never
    stored. Returns None when the chunk carries no such reference.
    """
    match = NEXUS_ACTION_REF_RE.search(chunk_js or "")
    return match.group(1) if match else None


def nexus_parse_challenge(flight_text: str) -> dict | None:
    """The PoW challenge out of a Next.js Flight response.

    The action's return value arrives as a ``1:{...}`` line; the parse
    falls back to the first JSON object in the text that carries a
    ``challengeSeed``. Returns None when no challenge is present.
    """
    text = flight_text if isinstance(flight_text, str) else _page_text(flight_text)
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("1:"):
            try:
                data = json.loads(line[2:])
            except Exception:
                continue
            if isinstance(data, dict) and "challengeSeed" in data:
                return data
    match = re.search(r"""\{[^{}]*"challengeSeed"\s*:\s*"[^"]*"[^{}]*\}""", text or "")
    if match:
        try:
            data = json.loads(match.group(0))
        except Exception:
            return None
        if isinstance(data, dict) and "challengeSeed" in data:
            return data
    return None


def nexus_page_chunks(page_html: str) -> list[str]:
    """The ``/_next/static/chunks/*.js`` URLs listed on a Nexus page, in order."""
    seen: list[str] = []
    for src in NEXUS_PAGE_CHUNK_SRC_RE.findall(page_html or ""):
        if src not in seen:
            seen.append(src)
    if not seen:
        for src in NEXUS_CHUNK_RE.findall(page_html or ""):
            if src not in seen:
                seen.append(src)
    return seen


def _nexus_fetch_chunk(fetch, base: str, chunk_path: str):
    """(status, text) for one chunk, tolerating a transport failure as a miss."""
    try:
        status, body, _headers, _final = fetch(
            urllib.parse.urljoin(base, chunk_path),
            headers=dict(NEXUS_HEADERS), timeout=NEXUS_FETCH_TIMEOUT)
    except Exception as exc:
        return 0, ""
    if status != 200:
        return status, ""
    return status, _page_text(body)


def unwrap_nexus(url: str, fetch=None, verify: bool = True,
                 referer: str | None = None) -> dict:
    """
    Nexus movie page URL -> {final_url, service, is_temporary,
    expires_in, status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM, netcap
    multimovies §6): GET the movie page, read its JS chunks for the
    hex-decode key and the ``getSecureExtractionToken`` action id (both
    derived live per resolve, never stored), POST the server action for
    the PoW challenge, solve it (SHA-256 ``"<seed>:<n>"`` starting with
    the challenge difficulty, "000" live), GET ``/api/extract`` with the
    challenge fields, hex-decode the servers' URLs with the live key,
    and probe them. The decoded URLs are rotating Workers subdomains
    (``*.workers.dev``) minted per play — a result, never stored
    durably; the resolver re-runs the whole chain on every press.

    What verified live: the 1080p HLS master answers 200 with a real
    ``#EXTM3U`` playlist (3 variants). The multi-audio mp4 and the 4K /
    Alpha masters answer the Workers relay's 2-byte "OK" health reply
    to a stdlib fetch — the same endpoints the browser run left pending
    without bytes — so they are returned as shape-verified sources, not
    as the verified ``final_url``. The 1080p variant relay itself 403s
    from the VM, exactly as the netcap run saw.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_NEXUS, url)
    _withheld_referrer(result, referer)
    parsed = nexus_parse_url(result["embed_url"])
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not a Nexus movie page URL (movies only; tv unproven)")
        return result
    tmdb_id = parsed["tmdb_id"]
    base = "https://www.moviesnexus.fun"
    page_url = f"{base}/movie/{tmdb_id}?sv=multi-audio"
    status, body, _headers, _final = fetch(
        page_url, headers=dict(NEXUS_HEADERS), timeout=NEXUS_FETCH_TIMEOUT)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"nexus movie page HTTP {status}")
        return result
    page = _page_text(body)
    decode_key: str | None = None
    action_id: str | None = None
    for chunk_path in nexus_page_chunks(page)[:NEXUS_MAX_CHUNKS]:
        _st, chunk = _nexus_fetch_chunk(fetch, base, chunk_path)
        if not chunk:
            continue
        if decode_key is None:
            decode_key = nexus_find_decode_key(chunk)
        if action_id is None:
            action_id = nexus_find_action_id(chunk)
        if decode_key and action_id:
            break
    if not decode_key:
        result["status"] = "unknown"
        result["notes"].append("nexus chunks carry no hex-decode key")
        return result
    if not action_id:
        result["status"] = "unknown"
        result["notes"].append("nexus chunks carry no extract action id")
        return result
    challenge_headers = dict(NEXUS_HEADERS)
    challenge_headers.update({
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
        "Next-Action": action_id,
        "Referer": page_url,
    })
    challenge_body = json.dumps([tmdb_id, "movie"]).encode("utf-8")
    status, body, _headers, _final = fetch(
        page_url, headers=challenge_headers, timeout=NEXUS_FETCH_TIMEOUT,
        method="POST", data=challenge_body)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"nexus challenge POST HTTP {status}")
        return result
    challenge = nexus_parse_challenge(body)
    if not challenge:
        result["status"] = "unknown"
        result["notes"].append("nexus challenge response carries no challengeSeed")
        return result
    answer = nexus_solve_pow(
        str(challenge.get("challengeSeed") or ""),
        str(challenge.get("difficulty") or NEXUS_POW_DEFAULT_DIFFICULTY))
    query = {
        "mediaType": "movie",
        "tmdbId": tmdb_id,
        "token": str(challenge.get("token") or ""),
        "nonce": str(challenge.get("nonce") or ""),
        "timestamp": str(challenge.get("timestamp") or ""),
        "challengeSeed": str(challenge.get("challengeSeed") or ""),
        "challengeAnswer": answer,
    }
    extract_url = f"{base}/api/extract?" + urllib.parse.urlencode(query)
    # The endpoint only: the query carries the live challenge token,
    # which never belongs in a verdict (or a log, a doc, or a test).
    result["bridge_url"] = f"{base}/api/extract"
    extract_headers = dict(NEXUS_HEADERS)
    extract_headers["Referer"] = page_url
    status, body, _headers, _final = fetch(
        extract_url, headers=extract_headers, timeout=NEXUS_FETCH_TIMEOUT)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"nexus extract HTTP {status}")
        return result
    try:
        data = json.loads(body.decode("utf-8", "replace")
                          if isinstance(body, (bytes, bytearray)) else body)
    except Exception as exc:
        result["status"] = "unknown"
        result["notes"].append(f"nexus extract JSON parse error: {exc}")
        return result
    if not isinstance(data, dict) or not data.get("success"):
        result["status"] = "unknown"
        result["notes"].append("nexus extract answered without success")
        return result
    servers = data.get("servers") or []
    if not isinstance(servers, list) or not servers:
        result["status"] = "dead"
        result["notes"].append("nexus extract returned no servers for this title")
        return result
    decoded: list[dict] = []
    for server in servers:
        if not isinstance(server, dict):
            continue
        entry = {
            "id": str(server.get("id") or ""),
            "name": str(server.get("name") or ""),
            "type": str(server.get("type") or ""),
            "quality": str(server.get("quality") or ""),
            "headers": dict(server.get("headers") or {}),
            "url": nexus_decode_hex(str(server.get("url") or ""), decode_key),
            "fallback_url": nexus_decode_hex(str(server.get("fallbackUrl") or ""), decode_key),
            "subtitles": [],
            "audio_tracks": [],
        }
        for sub in server.get("subtitles") or []:
            if isinstance(sub, dict) and sub.get("url"):
                entry["subtitles"].append({
                    "language": str(sub.get("label") or sub.get("lang") or ""),
                    "url": str(sub.get("url")),
                })
        for track in server.get("audioTracks") or []:
            if isinstance(track, dict) and track.get("url"):
                entry["audio_tracks"].append({
                    "label": str(track.get("label") or ""),
                    "url": nexus_decode_hex(str(track.get("url")), decode_key),
                })
        decoded.append(entry)
    result["sources"] = [
        {"url": entry["url"], "mime": (
            "application/vnd.apple.mpegurl" if entry["type"] == "m3u8"
            else "video/mp4" if entry["type"] == "mp4" else ""),
         "label": entry["quality"] or entry["name"]}
        for entry in decoded if entry["url"].startswith("https://")]
    if not result["sources"]:
        result["status"] = "unknown"
        result["notes"].append("nexus extract servers decoded to no https URL")
        return result
    if not verify:
        result["notes"].append("unpacked only; the byte endpoints were not probed")
        return result
    # Probe every decoded server in extract order; the first one whose
    # endpoint answers with real media becomes final_url. An HLS master
    # (200 + #EXTM3U) is the proven path; the Workers relay's 2-byte
    # "OK" health reply (200 text/plain) is not media, so probe_range
    # reports it "blocked" and the loop moves on.
    for entry in decoded:
        for candidate in (entry["url"], entry["fallback_url"]):
            if not candidate.startswith("https://"):
                continue
            probe = probe_range(candidate, fetch=fetch,
                                req_headers=entry["headers"] or None)
            if probe["status"] == "active":
                result["final_url"] = candidate
                result["http_status"] = probe["http_status"]
                result["content_type"] = probe["content_type"]
                result["size_bytes"] = probe["size_bytes"]
                result["quality"] = entry["quality"] or entry["name"]
                # Subtitles / audio come from the verified server when it
                # carries them, else from the richest server that does —
                # the multi-audio server holds the 9 audio tracks and the
                # 19 subtitles while the HLS servers carry one subtitle.
                subs = entry["subtitles"]
                if not subs:
                    subs = next((e["subtitles"] for e in decoded if e["subtitles"]), [])
                result["subtitles"] = subs
                tracks = entry["audio_tracks"]
                if not tracks:
                    tracks = next((e["audio_tracks"] for e in decoded if e["audio_tracks"]), [])
                if tracks:
                    result["audio_tracks"] = tracks
                result["status"] = "active"
                _expires_at, result["expires_in"] = expiry_from_url(candidate)
                result["signed_params"] = sorted(signature_params(candidate))
                if probe["reason"]:
                    result["notes"].append(probe["reason"])
                result["notes"].append(
                    f"verified server {entry['id'] or entry['name']}")
                return result
            result["notes"].append(
                f"server {entry['id'] or entry['name']} probed "
                f"{probe['status']}: {probe['reason'] or probe['http_status']}")
    result["status"] = "unknown"
    result["notes"].append(
        "nexus extract succeeded but no server endpoint proved from stdlib")
    return result


# argon — _juicycodes payload decoder -> groovy.monster HLS master
# ---------------------------------------------------------------------------

#: The embed host. The subdomain of the stream host rotates per mint, so it
#: is never matched here — only the embed page's own host is.
ARGON_HOST_RE = re.compile(r"(?:^|\.)argon\.razorshell\.space$", re.I)
ARGON_EMBED_PATH_RE = re.compile(r"^/embed/[A-Za-z0-9_-]+/?$", re.I)

#: The ten symbols the decoded payload is written in, in digit order.
#: The payload's own player bundle names this list `symbolMap`.
JUICYCODE_SYMBOLS = ("`", "%", "-", "+", "*", "$", "!", "_", "^", "=")
_JUICYCODE_INDEX = {sym: str(i) for i, sym in enumerate(JUICYCODE_SYMBOLS)}

#: `var config = {...}` in the decoded player script.
_JUICYCODE_CONFIG_RE = re.compile(r"var\s+config\s*=\s*\{", re.S)


def is_argon_embed(url: str) -> bool:
    """True for an argon embed page URL."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not ARGON_HOST_RE.match(host):
        return False
    return bool(ARGON_EMBED_PATH_RE.match(parts.path or ""))


def decode_juicycodes(payload: str) -> str:
    """Decode a `_juicycodes` payload to the player script it hides.

    The transform, as the page's own player bundle performs it (rebuilt
    here in our own code from the observed behaviour, never copied):

    1. the last three characters are the salt: each one's code point
       minus 100, concatenated as decimal text (``"hgj"`` -> ``"436"``);
    2. the rest is URL-safe base64; decoding it yields a string written
       only in the ten ``JUICYCODE_SYMBOLS`` (the bundle's ROT13 step
       around this point is an identity on that alphabet — it holds no
       letters — so it is not replayed);
    3. each symbol becomes its index digit, the digits are read in
       groups of four, and each group gives one character:
       ``chr(int(group) % 1000 - salt)``.

    Verified against two independent live payloads (2026-12-09,
    re-verify Lanes B + C): the 7,811-char Wistoria S01E01 payload
    decodes byte-for-byte to the 1,464-char player script (title,
    360/720/1080 labels, groovy.monster master URL), and the 8,267-char
    S01E11 payload decodes to its own setup (same title/file/labels).
    Anything that does not fit the shape raises ValueError — a
    half-decoded config is worse than none.
    """
    if not isinstance(payload, str) or len(payload) <= 3:
        raise ValueError("juicycodes payload is too short")
    try:
        salt = int("".join(str(ord(ch) - 100) for ch in payload[-3:]))
    except ValueError:
        raise ValueError("juicycodes salt is not numeric") from None
    body = payload[:-3]
    padded = body + "=" * (-len(body) % 4)
    try:
        symbols = base64.urlsafe_b64decode(padded.encode("ascii")).decode("latin-1")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("juicycodes payload is not URL-safe base64") from None
    try:
        digits = "".join(_JUICYCODE_INDEX[ch] for ch in symbols)
    except KeyError as exc:
        raise ValueError(
            "base64-decoded payload holds a character outside the symbol map"
        ) from exc
    if len(digits) % 4:
        raise ValueError("symbol digits do not divide into groups of four")
    out = []
    for start in range(0, len(digits), 4):
        code = int(digits[start:start + 4]) % 1000 - salt
        if code < 0 or code > 0x10FFFF:
            raise ValueError("decoded character code is out of range")
        out.append(chr(code))
    return "".join(out)


def _extract_juicycodes_payload(page: str) -> str:
    """The `_juicycodes(...)` argument of an embed page, or "".

    The argument is one quoted string, or several quoted chunks joined
    with ``+`` (the S01E11 page carries 170 of them); both spellings
    join to the same payload. A call whose argument is not a string
    literal is not a payload this decoder understands.
    """
    text = page or ""
    call = text.find("_juicycodes")
    if call < 0:
        return ""
    pos = text.find("(", call)
    if pos < 0:
        return ""
    pos += 1
    parts: list[str] = []
    while True:
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
        if pos >= len(text) or text[pos] not in ("'", '"'):
            return ""
        quote = text[pos]
        pos += 1
        buf: list[str] = []
        while pos < len(text):
            ch = text[pos]
            if ch == "\\" and pos + 1 < len(text):
                buf.append(text[pos + 1])
                pos += 2
                continue
            if ch == quote:
                break
            buf.append(ch)
            pos += 1
        if pos >= len(text):
            return ""
        parts.append("".join(buf))
        pos += 1
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
        if pos < len(text) and text[pos] == "+":
            pos += 1
            continue
        if pos < len(text) and text[pos] == ")":
            return "".join(parts)
        return ""


def _parse_juicycodes_config(decoded: str) -> dict:
    """The `var config = {...}` object of a decoded player script."""
    match = _JUICYCODE_CONFIG_RE.search(decoded or "")
    if not match:
        raise ValueError("decoded script carries no player config")
    start = match.end() - 1
    depth = 0
    pos = start
    in_string = False
    escaped = False
    while pos < len(decoded):
        ch = decoded[pos]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
        pos += 1
    if depth != 0:
        raise ValueError("player config braces do not balance")
    try:
        config = json.loads(decoded[start:pos + 1])
    except json.JSONDecodeError:
        raise ValueError("player config is not valid JSON") from None
    if not isinstance(config, dict):
        raise ValueError("player config is not an object")
    return config


def _argon_config_file(config: dict) -> tuple[str, dict]:
    """(master .m3u8 URL, {height: label}) from a decoded player config.

    The live shape is a `sources` object with a `file` and a `labels`
    map (``{"1080": "1080P FHD", ...}``); a `sources` list keeps the
    same reading, first file wins.
    """
    sources = config.get("sources") or {}
    labels: dict = {}
    file_url = ""
    if isinstance(sources, dict):
        file_url = sources.get("file") or ""
        raw_labels = sources.get("labels") or {}
        if isinstance(raw_labels, dict):
            labels = {str(k): str(v) for k, v in raw_labels.items()}
    elif isinstance(sources, list):
        for item in sources:
            if isinstance(item, dict) and item.get("file"):
                file_url = item["file"]
                raw_labels = item.get("labels") or {}
                if isinstance(raw_labels, dict):
                    labels = {str(k): str(v) for k, v in raw_labels.items()}
                break
    return str(file_url), labels


def unwrap_argon(embed_url: str, fetch=None, verify: bool = True,
                 referer: str | None = None) -> dict:
    """
    argon embed URL -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (decoded live 2026-12-09, re-verify Lanes B + C, two
    independent payloads): GET the embed page, read its `_juicycodes`
    payload, decode it with `decode_juicycodes` to the jwplayer setup,
    and take the HLS master out of `sources.file` — a groovy.monster
    ``.m3u8`` with 360/720/1080 labels and ``application/x-mpegURL``
    type. The master URL is minted per load (a long token in its path),
    so it is a result, never stored durably; the resolver re-unwraps
    on every press.

    PLAY PROOF OWED: the decoded master could not be fetched from any
    headless egress (VM direct 000, WARP 000/502, text-fetch failed) —
    the decode is proven, playback is not. Do not ship this resolver
    as "plays" until a browser opens the master and it plays.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_ARGON, embed_url)
    _withheld_referrer(result, referer)
    if not is_argon_embed(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not an argon embed URL")
        return result
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    payload = _extract_juicycodes_payload(_page_text(body))
    if not payload:
        result["status"] = "unknown"
        result["notes"].append("embed page carries no _juicycodes payload")
        return result
    try:
        decoded = decode_juicycodes(payload)
    except ValueError as exc:
        result["status"] = "unknown"
        result["notes"].append(f"undecodable _juicycodes payload: {exc}")
        return result
    try:
        config = _parse_juicycodes_config(decoded)
    except ValueError as exc:
        result["status"] = "unknown"
        result["notes"].append(f"decoded script is not a player config: {exc}")
        return result
    file_url, labels = _argon_config_file(config)
    if not file_url or not urllib.parse.urlsplit(file_url).path.endswith(".m3u8"):
        result["status"] = "unknown"
        result["notes"].append("decoded config carries no .m3u8 file")
        return result
    result["final_url"] = file_url
    title = config.get("title") or ""
    if title:
        result["notes"].append(f"title: {title}")
    if labels:
        ordered = sorted(labels.items(), key=lambda item: int(item[0])
                         if item[0].isdigit() else 0)
        result["notes"].append("labels: " + " / ".join(
            label for _height, label in ordered))
    result["sources"] = [{"url": file_url, "mime": "application/x-mpegURL",
                          "label": "hls"}]
    if not verify:
        result["notes"].append("decoded only; the master was not probed")
        return result
    probe = _probe_playlist_or_file(file_url, fetch, result["embed_url"])
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result

# moviezzwaphd.xyz — MoviezWap direct MP4 (signed, expiring)
# ---------------------------------------------------------------------------

#: The per-quality hop on a MoviezWap post page: /dwload.php?file=<id>.
MOVIEZZWAP_DWLOAD_RE = re.compile(
    r"""href=["'](/dwload\.php\?file=[0-9]+)["']""", re.I)
#: The second hop on a dwload page: /download.php?file=<id>.
MOVIEZZWAP_DOWNLOAD_HREF_RE = re.compile(
    r"""href=["'](/download\.php\?file=[0-9]+)["']""", re.I)
#: The direct file href on a download.php page: a moviezzwaphd host, an
#: .mp4 path that carries literal spaces (the category folder is e.g.
#: "Telugu (2026) Movies"), signed ?st=<token>&e=<epoch>.
MOVIEZZWAPHD_MP4_RE = re.compile(
    r"""href=["'](https?://[A-Za-z0-9.-]*moviezzwaphd\.[A-Za-z0-9.-]+/[^"'<>]+?\.mp4\?[^"'<>]*)["']""",
    re.I)
#: Quality label carried in the file name: ...-320p-HQ.mp4, ...-480p-HQ.mp4.
MOVIEZZWAPHD_QUALITY_RE = re.compile(r"""-(\d{3,4}p)[-.]""", re.I)


def _moviezzwap_file_id(url: str) -> str:
    """The file=<id> of a dwload/download URL, or "" when it has none."""
    try:
        ids = urllib.parse.parse_qs(
            urllib.parse.urlsplit(url or "").query).get("file") or []
    except Exception:
        return ""
    return ids[0] if ids and ids[0].isdigit() else ""


def is_moviezzwaphd_url(url: str) -> bool:
    """True for a MoviezWap hop URL or a direct moviezzwaphd .mp4 URL.

    The site domain rotates (moviezwap.tours served the traced chain;
    the file host answered a bare-UA probe with a 301 to moviezwap.yachts),
    so the match is on the family name + the hop path shape, never on one
    literal domain. The file host's subdomain rotates per file too
    (10g1, 10g4 seen for two qualities of one title), so it is matched
    the same way and read off the page at resolve time.
    """
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except Exception:
        return False
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    if "moviezzwaphd" in host:
        return path.lower().endswith(".mp4")
    if "moviezwap" not in host:
        return False
    return path in ("/dwload.php", "/download.php") and bool(
        _moviezzwap_file_id(url))


def _moviezzwaphd_quote(url: str) -> str:
    """Percent-encode a moviezzwaphd file URL's path (it carries literal spaces).

    The query is already encoded by the host and is left untouched, so the
    signature is never double-encoded.
    """
    parts = urllib.parse.urlsplit(url or "")
    path = urllib.parse.quote(parts.path or "", safe="/%")
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def unwrap_moviezzwaphd(url: str, fetch=None, verify: bool = True,
                        referer: str | None = None) -> dict:
    """
    MoviezWap link -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM, Modern Missamma
    2026 post, file ids 85224/85225): the post page carries one
    /dwload.php?file=<id> per quality; GET it (200) and read the
    /download.php?file=<id> link; GET that (200) and read the direct
    .mp4 href on a moviezzwaphd host, signed ?st=<token>&e=<epoch>
    (e is an absolute epoch, ~19 h out at mint). The subdomain rotates
    per file and is read off the page, never stored. The file answers
    Range bytes=0-511 with 206 video/mp4 (ftypisom) — but only with a
    full browser UA: the short "Mozilla/5.0" UA answers 301 to the site
    root, so the probe goes through the module's default fetch, whose
    USER_AGENT is a full Chrome string. The signed URL is a result,
    never stored durably; the resolver re-resolves on every press.
    A direct moviezzwaphd .mp4 URL skips the page hops and probes directly.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MOVIEZZWAPHD, url)
    _withheld_referrer(result, referer)
    if not is_moviezzwaphd_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a moviezwap hop or moviezzwaphd file URL")
        return result
    entry = result["embed_url"]
    parts = urllib.parse.urlsplit(entry)
    host = (parts.hostname or "").lower()
    if "moviezzwaphd" in host:
        link = _moviezzwaphd_quote(entry)
    else:
        if parts.path == "/dwload.php":
            status, body, _headers, _final = fetch(entry)
            if status != 200:
                result["status"] = ("dead" if status in (404, 410)
                                    else "blocked" if status in (401, 403, 429)
                                    else "unknown")
                result["notes"].append(f"dwload page HTTP {status}")
                return result
            hop = MOVIEZZWAP_DOWNLOAD_HREF_RE.search(_page_text(body))
            if not hop:
                result["status"] = "unknown"
                result["notes"].append("dwload page carries no download link")
                return result
            entry = urllib.parse.urljoin(entry, hop.group(1))
        status, body, _headers, _final = fetch(entry)
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"download page HTTP {status}")
            return result
        hrefs = MOVIEZZWAPHD_MP4_RE.findall(_page_text(body))
        if not hrefs:
            result["status"] = "unknown"
            result["notes"].append("download page carries no direct file link")
            return result
        link = _moviezzwaphd_quote(hrefs[0])
    result["final_url"] = link
    filename = urllib.parse.unquote(
        urllib.parse.urlsplit(link).path.rstrip("/").split("/")[-1] or "")
    quality = MOVIEZZWAPHD_QUALITY_RE.search(filename)
    result["quality"] = quality.group(1) if quality else ""
    result["sources"] = [{"url": link, "mime": "", "label": filename}]
    _expires_at, result["expires_in"] = expiry_from_url(link)
    result["signed_params"] = sorted(signature_params(link))
    return _finish_media(result, fetch, verify)

# modlist.in / mmodlist.org — MoviesMod link-list hubs: landing page -> ?type=
# ---------------------------------------------------------------------------

#: The two hub domains (twins: same template, same type mapping).
MODLIST_HOSTS = ("modlist.in", "mmodlist.org")
#: A ?type= button on a hub landing page. The live hrefs are unquoted
#: (``href =https://modlist.in/?type=gamesleech``) except the first
#: (telegram, quoted) — the pattern accepts both.
MODLIST_TYPE_LINK_RE = re.compile(
    r"""<a\s[^>]*?href\s*=\s*["']?https?://(?:www\.)?(?:modlist\.in|mmodlist\.org)/\?type=([a-z0-9]+)["']?[^>]*>(.*?)</a>""",
    re.I | re.S)
#: The badge above each button, naming the destination site.
MODLIST_BADGE_RE = re.compile(
    r"""<span\s[^>]*?class=["'][^"']*badge[^"']*["'][^>]*>(https?://[^<\s]+)</span>""",
    re.I)
#: A meta-refresh tag on a ?type= page.
MODLIST_META_TAG_RE = re.compile(r"""<meta[^>]*>""", re.I)
#: The target inside a refresh tag's content attribute.
MODLIST_REFRESH_URL_RE = re.compile(
    r"""url\s*=\s*["']?([^"'\s>]+)""", re.I)


def _modlist_host(url: str) -> str:
    """The hub host of a modlist URL, or "" when it is not one."""
    try:
        host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host if host in MODLIST_HOSTS else ""


def _modlist_type(url: str) -> str:
    """The ?type= value of a modlist URL, or "" when it has none."""
    try:
        values = urllib.parse.parse_qs(
            urllib.parse.urlsplit(url or "").query).get("type") or []
    except Exception:
        return ""
    return values[0] if values and re.fullmatch(r"[a-z0-9]+", values[0]) else ""


def is_modlist_url(url: str) -> bool:
    """True for a modlist hub landing page or a ?type= redirect page."""
    if not _modlist_host(url):
        return False
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except Exception:
        return False
    if (parts.path or "/") not in ("/", ""):
        return False
    if not parts.query:
        return True
    return bool(_modlist_type(url))


def modlist_hub_links(html: str) -> list[dict]:
    """[{type, label, site}] for every ?type= button on a hub landing page.

    The badge above each button names its destination site (badge and
    redirect target agree on every measured type); the telegram button
    is an image link with no badge, so its site is "" — the target is
    known only from its ?type= page. Pure parsing, no network.
    """
    text = html or ""
    links = [(m.group(1).lower(), m.start(), m.group(2))
             for m in MODLIST_TYPE_LINK_RE.finditer(text)]
    # A badge names the destination of the button that follows it in the
    # document; the telegram image link has no badge, so pairing is by
    # position, not by count.
    site_by_type: dict[str, str] = {}
    for badge in MODLIST_BADGE_RE.finditer(text):
        following = [item for item in links if item[1] > badge.end()]
        if following:
            site_by_type[following[0][0]] = badge.group(1).strip()
    out = []
    for type_name, _pos, inner in links:
        label = re.sub(r"""\s+""", " ",
                       re.sub(r"""<[^>]+>""", " ", inner)).strip()
        out.append({"type": type_name, "label": label,
                    "site": site_by_type.get(type_name, "")})
    return out


def modlist_redirect_target(html: str) -> str:
    """The meta-refresh target of a ?type= page, or "" when it has none.

    Attribute order inside the tag is not assumed: the refresh tag is
    found first, then its url= is read.
    """
    for tag in MODLIST_META_TAG_RE.findall(html or ""):
        if "refresh" not in tag.lower():
            continue
        match = MODLIST_REFRESH_URL_RE.search(tag)
        if match:
            return match.group(1).strip()
    return ""


def unwrap_modlist(url: str, fetch=None, verify: bool = True,
                   referer: str | None = None) -> dict:
    """
    modlist hub URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    A ?type= page is a 1-second meta-refresh redirect to a fixed
    destination site (measured live 2026-12-09 from the Oracle VM,
    all seven types on both domains: telegram -> telegram.dog/
    moviesmod_2025, gamesleech -> gamesleech.com, softleech ->
    softwareleech.com, uhdmovies -> uhdmovies.ceo, bollywood ->
    moviesleech.help, animeflix -> animeflix.dad, hollywood ->
    moviesmod.free). The unwrapper fetches the page and returns the
    target as final_url. A landing page instead returns its ?type=
    entries in sources (one per button, with the badge site where the
    page names one). These are site-navigation redirects, not media:
    nothing is Range-probed, so the verdict stays "unverified" and
    is_temporary is False — the mapping is stable, not signed.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MODLIST, url)
    _withheld_referrer(result, referer)
    if not is_modlist_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a modlist hub or ?type= URL")
        return result
    result["is_temporary"] = False
    entry = result["embed_url"]
    status, body, _headers, _final = fetch(entry)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"hub page HTTP {status}")
        return result
    page = _page_text(body)
    if _modlist_type(entry):
        target = modlist_redirect_target(page)
        if not target:
            result["status"] = "unknown"
            result["notes"].append("redirect page carries no refresh target")
            return result
        result["final_url"] = target
        result["notes"].append(
            "redirect target extracted; the destination site was not probed")
        return result
    links = modlist_hub_links(page)
    if not links:
        result["status"] = "unknown"
        result["notes"].append("hub page carries no ?type= links")
        return result
    result["sources"] = [{"url": item["site"] or
                          urllib.parse.urljoin(entry, "?type=" + item["type"]),
                          "mime": "", "label": item["type"]}
                         for item in links]
    result["notes"].append(
        f"hub page: {len(links)} destinations listed in sources")
    return result


# gdxfiles.com — Joya9tv mirror-list file host: file page -> R2 direct file
# ---------------------------------------------------------------------------

#: A gdxfiles file page: /file/<id> (ids are short alphanumerics).
GDXFILES_FILE_RE = re.compile(
    r"""^https?://(?:www\.)?gdxfiles\.com/file/[A-Za-z0-9]+/?$""", re.I)
#: The Direct Download hop on a file page: /file/r2/<id>?hash=<32 hex>.
#: (The page also lists GoFile / PixelDrain mirrors and a Watch Online
#: link — those are other resolvers' shapes, and the watch page is
#: JS-driven, so this resolver follows the r2 direct file only.)
GDXFILES_R2_HREF_RE = re.compile(
    r"""href=["']([^"'<>]*?/file/r2/[A-Za-z0-9]+\?hash=[0-9a-f]{32})["']""",
    re.I)
#: The final hop on the r2 interstitial page:
#: /file/r2/<id>/download?hash=<32 hex>.
GDXFILES_R2_DOWNLOAD_HREF_RE = re.compile(
    r"""href=["']([^"'<>]*?/file/r2/[A-Za-z0-9]+/download\?hash=[0-9a-f]{32})["']""",
    re.I)
#: Quality label carried in the file name: "...-1080p.mkv" or
#: "... 1080p.mkv" (the live file names use a space, not a dash).
GDXFILES_QUALITY_RE = re.compile(r"""[\s\-](\d{3,4}p)[-.]""", re.I)


def is_gdxfiles_file(url: str) -> bool:
    """True for a ``gdxfiles.com/file/<id>`` page URL."""
    return bool(GDXFILES_FILE_RE.match((url or "").strip()))


def unwrap_gdxfiles(url: str, fetch=None, verify: bool = True,
                    referer: str | None = None) -> dict:
    """
    gdxfiles file URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM, Joya9tv Bagheera
    2024 1080p, file id 5vaqxgro6pfr): GET the file page (200, title is
    the file name) and read the Direct Download hop
    ``/file/r2/<id>?hash=<32 hex>``; GET it (200, interstitial) and read
    ``/file/r2/<id>/download?hash=<same>``; GET that and follow its 302
    to the R2 presigned URL (``X-Amz-Expires=86400``, 24 h), which
    answers Range bytes=0-511 with 206 video/x-matroska (EBML magic,
    5,791,284,010 B total). The hash is per file and read off the page;
    the presigned URL is a result, never stored durably; the resolver
    re-resolves on every press.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_GDXFILES, url)
    _withheld_referrer(result, referer)
    if not is_gdxfiles_file(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a gdxfiles file page URL")
        return result
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"file page HTTP {status}")
        return result
    r2 = GDXFILES_R2_HREF_RE.search(_page_text(body))
    if not r2:
        result["status"] = "unknown"
        result["notes"].append("file page carries no direct-download link")
        return result
    r2_url = urllib.parse.urljoin(result["embed_url"], r2.group(1))
    status, body, _headers, _final = fetch(r2_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"direct-download page HTTP {status}")
        return result
    dl = GDXFILES_R2_DOWNLOAD_HREF_RE.search(_page_text(body))
    if not dl:
        result["status"] = "unknown"
        result["notes"].append("direct-download page carries no download link")
        return result
    dl_url = urllib.parse.urljoin(r2_url, dl.group(1))
    final = _follow_redirect_chain(fetch, dl_url)
    if not final:
        result["status"] = "unknown"
        result["notes"].append("download link did not redirect to a file")
        return result
    result["final_url"] = final
    filename = urllib.parse.unquote(
        urllib.parse.urlsplit(final).path.rstrip("/").split("/")[-1] or "")
    quality = GDXFILES_QUALITY_RE.search(filename)
    result["quality"] = quality.group(1) if quality else ""
    result["sources"] = [{"url": final, "mime": "", "label": filename}]
    _expires_at, result["expires_in"] = r2_presigned_expiry(final)
    result["signed_params"] = sorted(signature_params(final))
    return _finish_media(result, fetch, verify)


# ---------------------------------------------------------------------------
# multicloudlinks.com — Joya9tv mirror-list bridge: /view/<id> -> Turbo R2 file
# ---------------------------------------------------------------------------

#: A multicloudlinks mirror-list page: <sub>.multicloudlinks.com/view/<id>.
#: (The /player.php/?v=<id> player shape is a different resolver — it lives
#: in fast_fetch.unwrap_multicloudlinks, not here.)
MULTICLOUDLINKS_VIEW_RE = re.compile(
    r"""^https?://(?:[a-z0-9-]+\.)?multicloudlinks\.com/view/[A-Za-z0-9]+/?$""",
    re.I)
#: The Turbo Download (R2) mirror on a /view/ page: the direct file.
MULTICLOUDLINKS_TURBO_RE = re.compile(
    r"""href=["'](https?://[A-Za-z0-9.-]*multidownload\.cyou/d/[A-Za-z0-9]+[^"'<>]*)["']""",
    re.I)
#: The other mirrors on a /view/ page, named for the verdict note so the
#: importer can route them to their own resolvers (filepress, pixeldrain).
MULTICLOUDLINKS_MIRROR_RES = (
    ("filepress", re.compile(r"""filebee\.live/file/[0-9a-f]{24}""", re.I)),
    ("pixeldrain", re.compile(
        r"""pixeldra\.multicloudlinks\.com/\?pid=[A-Za-z0-9]+""", re.I)),
    ("vikingfile", re.compile(
        r"""viking\.multicloudlinks\.com/\?vid=[A-Za-z0-9]+""", re.I)),
    ("gdbazar", re.compile(r"""gdbazar\.com/file/[A-Za-z0-9]+""", re.I)),
)


def is_multicloudlinks_view(url: str) -> bool:
    """True for a ``multicloudlinks.com/view/<id>`` mirror-list URL."""
    return bool(MULTICLOUDLINKS_VIEW_RE.match((url or "").strip()))


def unwrap_multicloudlinks_view(url: str, fetch=None, verify: bool = True,
                                referer: str | None = None) -> dict:
    """
    multicloudlinks /view/ URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09 from the Oracle VM, Joya9tv Bagheera
    2024 1080p, view id v956jl): GET the /view/<id> page — the transport
    follows its 302 to /view/<hash>?c=<id>&exp=<epoch>&token=<token> —
    and read the Turbo Download mirror
    ``dr1.multidownload.cyou/d/<id>?exp=<epoch>&token=<token>&eid=<id>``;
    follow its 302 (same URL + ``&action=download``) to the file, which
    answers Range bytes=0-511 with 206 video/matroska (EBML magic).
    The signed mirror links are minted per page load, so the file URL is
    a result, never stored durably; the resolver re-resolves on every
    press. The page's other mirrors (FilePress, PixelDrain, VikingFile,
    GDbazar) are named in the verdict note when the turbo link is absent
    — they are other resolvers' shapes, routed by the importer, not
    followed here. The Instant Download mirror is an interstitial page,
    not a file, and is skipped the same way.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MULTICLOUDLINKS, url)
    _withheld_referrer(result, referer)
    if not is_multicloudlinks_view(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a multicloudlinks /view/ URL")
        return result
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"mirror-list page HTTP {status}")
        return result
    page = _page_text(body)
    mirrors = sorted({name for name, rx in MULTICLOUDLINKS_MIRROR_RES
                      if rx.search(page)})
    turbo = MULTICLOUDLINKS_TURBO_RE.search(page)
    if not turbo:
        result["status"] = "unknown"
        note = "mirror-list page carries no turbo download link"
        if mirrors:
            note += f"; mirrors on the page: {', '.join(mirrors)}"
        result["notes"].append(note)
        return result
    # The href is HTML-escaped (&amp;); the token query must reach the
    # host unescaped or the signature breaks.
    turbo_url = turbo.group(1).replace("&amp;", "&")
    final = _follow_redirect_chain(fetch, turbo_url)
    if not final:
        result["status"] = "unknown"
        result["notes"].append("turbo download link did not redirect to a file")
        return result
    result["final_url"] = final
    # The turbo file URL carries an opaque id, not a file name — no label
    # is invented for it; the file name lives on the Joya9tv page.
    result["sources"] = [{"url": final, "mime": "", "label": ""}]
    _expires_at, result["expires_in"] = expiry_from_url(final)
    result["signed_params"] = sorted(signature_params(final))
    return _finish_media(result, fetch, verify)


# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 1xplayer — playlist POST + CSRF key
# ---------------------------------------------------------------------------

def _m3u8_variants(body: str, base_url: str) -> list[tuple[int, str]]:
    """(resolution height, absolute URL) for each variant in a master playlist."""
    out = []
    for match in XPLAYER_VARIANT_RE.finditer(body or ""):
        out.append((int(match.group(1)),
                    urllib.parse.urljoin(base_url, match.group(2).strip())))
    if not out:
        for line in (body or "").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and line.endswith(".m3u8"):
                out.append((0, urllib.parse.urljoin(base_url, line)))
    return out


def _first_media_segment(body: str, base_url: str) -> str:
    """First segment URI of an HLS media playlist, whatever its extension."""
    for match in XPLAYER_SEGMENT_RE.finditer(body or ""):
        return urllib.parse.urljoin(base_url, match.group(1))
    # A media playlist's bare lines ARE segment URIs — vidout's segments
    # wear a .woff2 name (disguised MPEG-TS, served as video/MP2T), so the
    # .ts-only shape above finds nothing for them.
    for line in (body or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return urllib.parse.urljoin(base_url, line)
    return ""


def _ts_segment_ok(body, content_type: str) -> bool:
    """Whether a Range slice is real MPEG-TS: video/mp2t, or the 0x47 sync."""
    data = body if isinstance(body, bytes) else (body or "").encode("utf-8", "ignore")
    if (content_type or "").split(";")[0].strip().lower().startswith("video/"):
        return True
    return len(data) >= 189 and data[0:1] == b"\x47" and data[188:189] == b"\x47"


def _is_fmp4_segment(body) -> bool:
    """Whether a Range slice is a real fMP4 (CMAF/DASH) segment: an ISO-BMFF
    box at offset 0 whose type is a known segment box (ftyp/styp for the
    type box, moof for a media fragment, mdat for media data)."""
    data = body if isinstance(body, bytes) else (body or "").encode("utf-8", "ignore")
    if len(data) < 8:
        return False
    if data[4:8] not in (b"ftyp", b"styp", b"moof", b"mdat"):
        return False
    size = int.from_bytes(data[0:4], "big")
    return size in (0, 1) or 8 <= size <= 16_000_000


def _hls_audio_languages(master_body: str) -> tuple[list[str], str | None]:
    """(audio languages, default language) from an HLS master playlist.

    Reads the ``#EXT-X-MEDIA:TYPE=AUDIO`` lines: ``LANGUAGE="…"`` is the
    track, ``DEFAULT=YES`` marks the default. The ranker needs this —
    a master whose only audio is Russian sits below one with English.
    """
    languages: list[str] = []
    default: str | None = None
    for line in (master_body or "").splitlines():
        line = line.strip()
        if not line.startswith("#EXT-X-MEDIA:") or "TYPE=AUDIO" not in line:
            continue
        match = re.search(r'LANGUAGE="([^"]+)"', line)
        if not match:
            continue
        language = match.group(1)
        if language not in languages:
            languages.append(language)
        if default is None and "DEFAULT=YES" in line:
            default = language
    return languages, default


def _verify_hls(result: dict, fetch, master_url: str, referer: str,
                req_headers: dict | None = None) -> dict:
    """Master playlist -> tallest variant -> first segment probe.

    The shared verify step for the HLS resolvers (Vidara, insertunit —
    same shape as unwrap_vidout's inline steps 3–4, factored out so
    the two do not drift). The master is fetched whole (these
    playlists are a few KB; a Range cut once truncated Vidara's 1080p
    line off the end of its 1,283 B master). Sets `quality` from the
    tallest variant, `audio_languages` (+ a note naming the default)
    from the master's audio groups, and `status` "active" only when a
    segment of the tallest variant answers 200/206 as real media.
    `req_headers` (extra headers, when a host needs them) rides on
    every hop.
    """
    headers = dict(req_headers or {})
    if referer and "Referer" not in headers:
        headers["Referer"] = referer
    status, body, resp_headers, _final = fetch(
        master_url, headers=headers, method="GET")
    if status not in (200, 206):
        result["status"] = ("unknown" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"master playlist HTTP {status}")
        return result
    master_body = _page_text(body)
    if not master_body.startswith("#EXTM3U"):
        result["status"] = "unknown"
        result["notes"].append("master answer is not a playlist")
        return result
    result["http_status"] = status
    result["content_type"] = (resp_headers.get("content-type") or "").split(";")[0].strip().lower()
    result["size_bytes"] = len(body) if isinstance(body, bytes) else None
    languages, default_language = _hls_audio_languages(master_body)
    if languages:
        result["audio_languages"] = languages
        result["notes"].append(
            "audio: " + ", ".join(languages)
            + (f" (default {default_language})" if default_language else ""))
    variants = _m3u8_variants(master_body, master_url)
    if not variants:
        status, body, _headers, _final = fetch(
            master_url, headers=headers, method="GET")
        if status == 200 and _page_text(body).startswith("#EXTM3U"):
            variants = _m3u8_variants(_page_text(body), master_url)
    if not variants:
        result["status"] = "unknown"
        result["notes"].append("master playlist names no variant")
        return result
    height, variant_url = max(variants, key=lambda item: item[0])
    if height > 0:
        result["quality"] = f"{height}p"
    status, body, _headers, _final = fetch(
        variant_url, headers=headers, method="GET")
    if status != 200:
        result["status"] = ("unknown" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"variant playlist HTTP {status}")
        return result
    segment_url = _first_media_segment(_page_text(body), variant_url)
    if not segment_url:
        result["status"] = "unknown"
        result["notes"].append("variant playlist names no segment")
        return result
    status, body, seg_headers, _final = fetch(
        segment_url,
        headers={**headers, "Range": f"bytes=0-{RANGE_PROBE_BYTES - 1}"},
        method="GET")
    content_type = (seg_headers.get("content-type") or "").split(";")[0].strip().lower()
    if status in (200, 206) and (_ts_segment_ok(body, content_type)
                                 or _is_fmp4_segment(body)):
        result["status"] = "active"
        return result
    result["status"] = ("unknown" if status in (404, 410)
                        else "blocked" if status in (401, 403, 429)
                        else "unknown")
    result["notes"].append(
        f"segment probe HTTP {status} {content_type or 'no content-type'}")
    return result


def _insertunit_expiry_from_url(url: str) -> tuple[int | None, int | None]:
    """(expires_at, seconds-from-now) from the master's `t=` query epoch.

    Verified live 2026-12-09: `t` is the expiry epoch, ~10 days out
    (fresh probes 36 min apart carried `t` values 2,169 s apart — the
    window is re-minted per load, not fixed to the title).
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    raw = (query.get("t") or [""])[0]
    if not re.fullmatch(r"\d{9,11}", raw or ""):
        return None, None
    expires_at = int(raw)
    return expires_at, expires_at - int(time.time())


def insertunit_parse_url(url: str) -> dict | None:
    """api.insertunit.ws/embed/imdb/<tt> -> {"imdb_id": ...} or None.

    Movie form only: the TV form is unverified, so no season/episode
    shape is invented here.
    """
    if not isinstance(url, str):
        return None
    match = re.match(
        r"https?://(?:www\.)?api\.insertunit\.ws/embed/imdb/(tt\d{7,8})/?$",
        (url or "").strip())
    if not match:
        return None
    return {"imdb_id": match.group(1)}


def is_insertunit_embed(url: str) -> bool:
    """Whether `url` is an insertunit embed page."""
    return insertunit_parse_url(url) is not None


def unwrap_insertunit(url: str, fetch=None, verify: bool = True,
                      referer: str | None = None) -> dict:
    """
    insertunit embed URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-12-09, Multimovies §2.3.2, title
    ``tt35866986``): ``GET https://api.insertunit.ws/embed/imdb/<tt>``
    answers 200 HTML carrying the HLS master URL on ``*.interkh.com``
    straight in the page (fresh signed params every load; ``t=`` expiry
    ~10 days) → master → tallest variant → first segment probe via the
    shared `_verify_hls`. No auth. The failover CDN ``x-bc.interkh.com``
    mirrors every variant inside the master; when the page lists both
    hosts, the primary (non-``x-bc``) master URL is preferred.

    Audio tracks and variant rungs are per-title — read the manifest
    per title, never assumed. The sampled title carried Russian-default
    + Ukrainian audio and 2 variants (1258x680 @1.47 Mbps, 666x360
    @651 kbps); Sinners carries English (eng8) among 9 tracks with
    different rungs. `audio_languages` is surfaced on the verdict so
    the ranker can place a master with no English audio below
    vsembed/Vidara. The master is re-signed per load: cache the IMDb id,
    never the master URL. Movie form only.
    """
    fetch = fetch or http_request
    clean_url = (url or "").strip()
    result = _new_result(SERVICE_INSERTUNIT, clean_url)
    _withheld_referrer(result, referer)
    parsed = insertunit_parse_url(clean_url)
    if not parsed:
        result["status"] = "unknown"
        result["notes"].append("not an insertunit URL")
        return result

    embed_url = f"https://api.insertunit.ws/embed/imdb/{parsed['imdb_id']}"
    status, body, _headers, _final = fetch(embed_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"insertunit embed HTTP {status}")
        return result
    page = _page_text(body)
    candidates = re.findall(
        r"""https?://[A-Za-z0-9.-]*\.?interkh\.com/[^"'<> \s]+?master\.m3u8[^"'<> \s]*""",
        page)
    if not candidates:
        result["status"] = "unknown"
        result["notes"].append(
            "insertunit embed page carries no master playlist URL")
        return result
    master_url = next(
        (c.replace("&amp;", "&") for c in candidates
         if "x-bc.interkh.com" not in c),
        candidates[0].replace("&amp;", "&"))
    result["final_url"] = master_url
    result["is_temporary"] = True
    expires_at, expires_in = _insertunit_expiry_from_url(master_url)
    if expires_at is not None:
        result["expires_at"] = expires_at
        result["expires_in"] = expires_in
    result["notes"].append(
        "insertunit master is re-signed per load; cache the IMDb id, "
        "never the master URL")
    if verify is False:
        result["status"] = "unverified"
        return result
    return _verify_hls(result, fetch, master_url, referer=embed_url)


def unwrap_1xplayer(url: str, fetch=None, verify: bool = True) -> dict:
    """
    1xplayer play URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-11-08): GET the play page (vd.1xplayer.com
    302s to a rotating host), read the per-load `p3.file` (starts `~`) and
    `p3.key` (64 chars) out of the inline player config, POST
    /playlist/<file-minus-~>.txt with X-CSRF-TOKEN = key, which answers
    one signed master URL. The master, its variants and its segments are
    signed to the requesting IP (~2h) AND gated on Referer: the play page
    — a bare master GET 404s, with the Referer it answers 200 #EXTM3U
    with 4 variants — so every request in the chain carries the play page
    as Referer, and the resolver MUST re-resolve per play and NEVER cache
    the master URL. verify=True goes one step further than the master: the
    highest variant playlist is fetched and its first .ts segment
    Range-probed (206 video/mp2t, 0x47 sync) — a master alone proves the
    playlist exists, the segment proves the video does.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_1XPLAYER, url)
    status, body, _headers, final_url = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"play page HTTP {status}")
        return result
    page = _page_text(body)
    play_url = final_url or result["embed_url"]
    file_match = XPLAYER_FILE_RE.search(page)
    key_match = XPLAYER_KEY_RE.search(page)
    if not file_match or not key_match:
        result["status"] = "unknown"
        result["notes"].append("play page carries no p3 file/key config")
        return result
    file_value, key_value = file_match.group(1), key_match.group(1)
    if not file_value.startswith("~") or not 60 <= len(key_value) <= 70:
        result["status"] = "unknown"
        result["notes"].append("p3 file/key are not in the expected shape")
        return result
    host = urllib.parse.urlsplit(play_url).netloc
    playlist_url = f"https://{host}/playlist/{file_value[1:]}.txt"
    status, body, _headers, _final = fetch(
        playlist_url,
        headers={"X-CSRF-TOKEN": key_value,
                 "Content-Type": "application/x-www-form-urlencoded",
                 "Referer": play_url},
        method="POST", data=b"")
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"playlist POST HTTP {status}")
        return result
    master = _page_text(body).strip()
    if not master.startswith("http") or ".m3u8" not in master.split("?")[0]:
        result["status"] = "unknown"
        result["notes"].append("playlist answer is not a master URL")
        return result
    result["final_url"] = master
    result["sources"] = [{"url": master, "mime": "application/vnd.apple.mpegurl",
                          "label": "hls"}]
    expiry = XPLAYER_MASTER_EXPIRY_RE.search(master)
    if expiry:
        result["expires_in"] = max(0, int(expiry.group(1)) - int(time.time()))
    if not verify:
        result["notes"].append("playlist only; the byte endpoint was not probed")
        return result
    # The master is Referer-gated: a bare GET 404s, with the play page as
    # Referer it answers 200 #EXTM3U. The same Referer rides the variant
    # and the segment below.
    status, body, headers, _final = fetch(
        master, headers={"Referer": play_url}, method="GET")
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"master playlist HTTP {status}")
        return result
    master_body = _page_text(body)
    if not master_body.startswith("#EXTM3U"):
        result["status"] = "unknown"
        result["notes"].append("master answer is not a playlist")
        return result
    result["http_status"] = status
    result["content_type"] = (headers.get("content-type") or "").split(";")[0].strip().lower()
    result["size_bytes"] = len(body) if isinstance(body, bytes) else None
    variants = _m3u8_variants(master_body, master)
    if not variants:
        result["status"] = "unknown"
        result["notes"].append("master playlist names no variant")
        return result
    _height, variant_url = max(variants, key=lambda item: item[0])
    status, body, _headers, _final = fetch(
        variant_url, headers={"Referer": play_url}, method="GET")
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"variant playlist HTTP {status}")
        return result
    segment_url = ""
    for match in XPLAYER_SEGMENT_RE.finditer(_page_text(body)):
        segment_url = urllib.parse.urljoin(variant_url, match.group(1))
        break
    if not segment_url:
        result["status"] = "unknown"
        result["notes"].append("variant playlist names no segment")
        return result
    status, body, headers, _final = fetch(
        segment_url,
        headers={"Range": f"bytes=0-{RANGE_PROBE_BYTES - 1}",
                 "Referer": play_url},
        method="GET")
    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if status == 206 and _ts_segment_ok(body, content_type):
        result["status"] = "active"
        return result
    result["status"] = ("dead" if status in (404, 410)
                        else "blocked" if status in (401, 403, 429)
                        else "unknown")
    result["notes"].append(
        f"segment probe HTTP {status} {content_type or 'no content-type'}")
    return result


# ---------------------------------------------------------------------------
# MovieBox — signed play API (themoviebox.xyz + 123moviesfree.club)
# ---------------------------------------------------------------------------

def _moviebox_resolution(item: dict) -> int:
    """The tier of one play/download item: ``resolution`` (singular, the
    download endpoint) with a ``resolutions`` fallback (plural, the play
    endpoint). 0 when neither parses."""
    for key in ("resolution", "resolutions"):
        try:
            value = int(str(item.get(key) or "0"))
        except ValueError:
            continue
        if value:
            return value
    return 0


def _moviebox_free_streams(streams) -> list:
    """The free MP4 streams, highest resolution first: MP4 format,
    vipLocked false, URL present. The play endpoint's own flags decide —
    see the module comment for why 1080p is sometimes in this list."""
    free = []
    for item in streams or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("format") or "").upper() != "MP4":
            continue
        if item.get("vipLocked"):
            continue
        url = str(item.get("url") or "").strip()
        if not url.lower().startswith("https:"):
            continue
        free.append(item)
    free.sort(key=_moviebox_resolution, reverse=True)
    return free


def _moviebox_pick_stream(streams) -> dict | None:
    """The best free MP4 stream: highest resolution, vipLocked false, URL present."""
    free = _moviebox_free_streams(streams)
    return free[0] if free else None


def _moviebox_captions(data: dict) -> list:
    """The download endpoint's captions[] as subtitle records.

    SRT per language (en, ur, hi, ar, …), CloudFront-signed, so they are
    re-minted with the download call and never stored."""
    out = []
    for item in (data or {}).get("captions") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.lower().startswith("https:"):
            continue
        record = {"language": str(item.get("lan") or "").strip(), "url": url}
        name = str(item.get("lanName") or "").strip()
        if name:
            record["language_name"] = name
        out.append(record)
    return out


def _moviebox_downloads(data: dict) -> list:
    """The download endpoint's free downloads[] as download records.

    Same signed MP4s as the play endpoint (identical sizes), labelled by
    resolution; the vipLocked 1080p entry carries no URL and is dropped."""
    out = []
    for item in (data or {}).get("downloads") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("format") or "").upper() != "MP4":
            continue
        if item.get("vipLocked"):
            continue
        url = str(item.get("url") or "").strip()
        if not url.lower().startswith("https:"):
            continue
        record = {"url": url, "mime": "video/mp4",
                  "label": f"{_moviebox_resolution(item)}p"}
        try:
            size = int(str(item.get("size") or "0"))
        except ValueError:
            size = 0
        if size:
            record["size_bytes"] = size
        out.append(record)
    out.sort(key=lambda r: int(r["label"][:-1] or 0), reverse=True)
    return out


def _moviebox_trailer(subject: dict) -> dict | None:
    """The detail payload's trailer as a trailer record — never a play link.

    ``subject.trailer.videoAddress.url`` (macdn mp4) plus the subject cover
    jpg. None when the payload names no trailer URL."""
    trailer = (subject or {}).get("trailer") or {}
    address = trailer.get("videoAddress") or {}
    url = str(address.get("url") or "").strip()
    if not url.lower().startswith("https:"):
        return None
    record = {"url": url}
    cover = (subject.get("cover") or {}).get("url") or ""
    if str(cover).strip().lower().startswith("https:"):
        record["cover_url"] = str(cover).strip()
    for key, source in (("duration_seconds", "duration"),
                        ("width", "width"), ("height", "height")):
        try:
            value = int(address.get(source))
        except (TypeError, ValueError):
            continue
        if value:
            record[key] = value
    return record


def unwrap_moviebox(url: str, fetch=None, verify: bool = True) -> dict:
    """
    MovieBox detail URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-11-08 on both skins; re-proven 2026-12-09
    by the netcap rollout, themoviebox + themoviebox-play runs): the
    stored detail URL gives the slug; GET the detail API for the numeric
    subjectId, the subjectType (1=movie, 2=TV), the trailer and the cover;
    GET the play API with Referer = the /movies/ player-page URL — that
    Referer is the whole discriminator (the same call from /detail/
    returns streams:[], and no cookies are needed at all) — and take the
    free MP4 streams (vipLocked:false, non-empty URL), highest resolution
    first. DASH is vipLocked and needs an Edge-Cache-Cookie + X-MB-Token,
    so it is never taken. The play endpoint's own flags decide the top
    tier: 1080p is vipLocked with an empty URL in one session and
    vipLocked:false with a URL that Range-probes 206 in another, so the
    client never hardcodes a cap — it Range-probes the candidates in
    order and serves the first that answers active. A second call to
    /subject/download with the same Referer supplies the captions[]
    (SRT per language) and the free downloads[]; a failure there is a
    note, not a failed resolve — the play stream is the result. The
    signed MP4 URL is probed with GET Range only — never HEAD, which
    the CDN answers 429 — with the player page as Referer, and
    re-resolved on every press: sign+t are stable per resource
    short-term, but the resolver never serves a stored one.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_MOVIEBOX, url)
    parsed = urllib.parse.urlsplit(result["embed_url"])
    base = f"{parsed.scheme}://{parsed.netloc}"
    host = (parsed.hostname or "").lower()
    if not MOVIEBOX_HOST_RE.search(host):
        result["status"] = "unknown"
        result["notes"].append("not a MovieBox detail URL")
        return result
    detail = MOVIEBOX_DETAIL_RE.search(parsed.path or "")
    if not detail:
        result["status"] = "unknown"
        result["notes"].append("MovieBox URL carries no detail slug")
        return result
    slug = detail.group(1)
    query = urllib.parse.parse_qs(parsed.query or "")
    season_q = (query.get("se") or query.get("detailSe") or [None])[0]
    episode_q = (query.get("ep") or query.get("detailEp") or [None])[0]
    status, body, _headers, _final = fetch(
        f"{base}/wefeed-h5api-bff/detail?detailPath={urllib.parse.quote(slug)}")
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"detail API HTTP {status}")
        return result
    try:
        detail_json = json.loads(_page_text(body))
        subject = (detail_json.get("data") or {}).get("subject") or {}
        subject_id = subject.get("subjectId")
        subject_type = subject.get("subjectType")
    except Exception:  # noqa: BLE001 - a bad detail answer must not crash
        subject = {}
        subject_id = None
        subject_type = None
    if not subject_id:
        result["status"] = "unknown"
        result["notes"].append("detail API carries no subjectId")
        return result
    # TV needs se+ep (1-based; S1E1 is the default when the stored URL
    # names none — the download endpoint's rule); movies use 0/0.
    try:
        is_tv = int(str(subject_type or "0")) == 2
    except ValueError:
        is_tv = False
    season = season_q if season_q is not None else ("1" if is_tv else "0")
    episode = episode_q if episode_q is not None else ("1" if is_tv else "0")
    trailer = _moviebox_trailer(subject)
    if trailer is not None:
        result["trailer"] = trailer
    referer = (f"{base}/movies/{slug}?id={subject_id}"
               "&type=/movie/detail&detailSe=&detailEp=&lang=en")
    play_url = (f"{base}/wefeed-h5api-bff/subject/play"
                f"?subjectId={subject_id}&se={season}&ep={episode}"
                f"&detailPath={urllib.parse.quote(slug)}")
    status, body, _headers, _final = fetch(
        play_url, headers={"Referer": referer})
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"play API HTTP {status}")
        return result
    try:
        play_json = json.loads(_page_text(body))
        play_data = play_json.get("data") or {}
        streams = play_data.get("streams")
    except Exception:  # noqa: BLE001 - a bad play answer must not crash
        play_data = {}
        streams = None
    if streams is None:
        result["status"] = "unknown"
        result["notes"].append("play API answer is not JSON")
        return result
    free = _moviebox_free_streams(streams)
    if not free:
        result["status"] = "unknown"
        result["notes"].append("play API offers no free MP4 stream")
        return result
    picked = free[0]
    if play_data.get("limited"):
        result["notes"].append("play API reports limited free access "
                               f"(freeNum={play_data.get('freeNum')})")
    sign_key = str(picked.get("signHeaderKey") or "").strip()
    if picked.get("signCookie"):
        result["notes"].append(
            "picked stream carries a signCookie"
            + (f" (header {sign_key})" if sign_key else ""))
    result["final_url"] = str(picked["url"])
    # Sources keep the play answer's own order (the existing test pins
    # it); the sorted free list above is only the probe order.
    result["sources"] = [
        {"url": str(item.get("url") or ""), "mime": "video/mp4",
         "label": f"{_moviebox_resolution(item)}p"}
        for item in streams
        if isinstance(item, dict)
        and str(item.get("format") or "").upper() == "MP4"
        and not item.get("vipLocked")
        and str(item.get("url") or "").startswith("https:")]
    try:
        result["size_bytes"] = int(str(picked.get("size") or "0")) or None
    except ValueError:
        result["size_bytes"] = None
    # The download endpoint is the captions + download source; it answers
    # with the same Referer, and a failure here costs the extras, not the
    # play stream. Without that Referer it answers a silent empty
    # (downloads:[], captions:[], hasResource:false), not an error.
    dl_url = (f"{base}/wefeed-h5api-bff/subject/download"
              f"?subjectId={subject_id}&se={season}&ep={episode}"
              f"&detailPath={urllib.parse.quote(slug)}")
    status, body, _headers, _final = fetch(
        dl_url, headers={"Referer": referer})
    if status == 200:
        try:
            dl_data = json.loads(_page_text(body)).get("data") or {}
        except Exception:  # noqa: BLE001 - a bad download answer costs the extras only
            dl_data = {}
        result["subtitles"] = _moviebox_captions(dl_data)
        result["downloads"] = _moviebox_downloads(dl_data)
    else:
        result["notes"].append(f"download API HTTP {status}: no captions/downloads")
    if not verify:
        result["notes"].append("play API only; the byte endpoint was not probed")
        return result
    # GET Range only, with the player page as Referer — the CDN answers 429
    # to HEAD, and the replay that proved the URL carried the same Referer.
    # Probe the free tiers in order: the top tier's flags say free, but
    # only the bytes prove it, so a refusal falls through to the next tier.
    first_probe = None
    for candidate in free:
        probe = _probe_playlist_or_file(str(candidate["url"]), fetch, referer)
        if first_probe is None:
            first_probe = probe
        if probe["status"] == "active":
            result["final_url"] = str(candidate["url"])
            result["http_status"] = probe["http_status"]
            result["content_type"] = probe["content_type"]
            if probe["size_bytes"] is not None:
                result["size_bytes"] = probe["size_bytes"]
            result["status"] = "active"
            if probe["reason"]:
                result["notes"].append(probe["reason"])
            return result
        result["notes"].append(
            f"{_moviebox_resolution(candidate)}p refused ({probe['reason'] or probe['status']}); trying next free tier")
    probe = first_probe or {"http_status": 0, "content_type": "",
                            "size_bytes": None, "status": "unknown", "reason": ""}
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    if probe["size_bytes"] is not None:
        result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


def is_castle_page(url: str) -> bool:
    """True for a bulwik.com movie/series page (the Castle re-extract target)."""
    try:
        parsed = urllib.parse.urlsplit(url or "")
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if not CASTLE_HOST_RE.search(host):
        return False
    return bool(CASTLE_PAGE_RE.search(parsed.path or ""))


def _castle_unescape(raw: str) -> str:
    """JSON-unescape a signed URL as embedded in page JSON.

    The page sometimes carries the URL up to an escaped closing quote
    (``...expire=1234\\``), so a trailing backslash is stripped first —
    without that, the JSON parse fails and the caller gets a truncated
    URL that the CDN 403s.
    """
    raw = raw.rstrip("\\")
    try:
        return json.loads('"%s"' % raw.replace('"', '\\"'))
    except Exception:
        return raw.replace("\\u0026", "&").replace("\\/", "/")


def unwrap_castle(url: str, fetch=None, verify: bool = True) -> dict:
    """
    Castle (bulwik.com) movie/series page -> {final_url, service,
    is_temporary, expires_in, status, notes, …}.

    Chain (verified live 2026-11-10): GET the page, take the first
    ``img01.tlnob.com/video/<hash>/index_401.m3u8`` or
    ``img1.tlnob.com/video/<hash>/index_365.m3u8`` (``?auth_key=…&expire=…``,
    JSON-unescaped — the raw page text carries ``\\u0026`` for ``&`` and a
    truncated URL 403s), then Range-probe the playlist with the page URL
    as Referer. The signature lives ~3h, so the result is always
    ``is_temporary`` and the caller must re-resolve per press, never serve
    a stored one. A page whose signature is already expired answers 403
    on the probe and comes back ``blocked`` with the reason named.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_CASTLE, url)
    if not is_castle_page(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a Castle (bulwik.com) movie/series page")
        return result
    status, body, _headers, _final = fetch(result["embed_url"])
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"Castle page HTTP {status}")
        return result
    page = _page_text(body)
    signed = None
    for raw in CASTLE_M3U8_RE.findall(page):
        candidate = _castle_unescape(raw)
        if "index_" in candidate and ".m3u8" in candidate:
            signed = candidate
            break
    if not signed:
        result["status"] = "unknown"
        result["notes"].append("Castle page carries no signed stream")
        return result
    result["final_url"] = signed
    expire_m = CASTLE_EXPIRE_RE.search(signed)
    if expire_m:
        try:
            result["expires_in"] = max(
                0, int(int(expire_m.group(1)) / 1000 - time.time()))
        except ValueError:
            result["expires_in"] = None
    if not verify:
        result["notes"].append("page only; the byte endpoint was not probed")
        return result
    probe = _probe_playlist_or_file(result["final_url"], fetch,
                                    result["embed_url"])
    result["http_status"] = probe["http_status"]
    result["content_type"] = probe["content_type"]
    if probe["size_bytes"] is not None:
        result["size_bytes"] = probe["size_bytes"]
    result["status"] = probe["status"]
    if probe["reason"]:
        result["notes"].append(probe["reason"])
    return result


# ---------------------------------------------------------------------------
# linkshub — kuttymovies bridge: url.php -> continue.php -> server list
# ---------------------------------------------------------------------------

#: The continue hop on a linkshub url.php page: continue.php?id=<numeric>.
LINKSHUB_CONTINUE_RE = re.compile(r"""continue\.php\?id=(\d+)""")
#: Server anchors on a linkshub continue.php page, with their labels.
LINKSHUB_ANCHOR_RE = re.compile(
    r"""<a\b[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def is_linkshub_url(url: str) -> bool:
    """True for a linkshub.website url.php or continue.php page."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except Exception:
        return False
    if (parts.hostname or "").lower() != "linkshub.website":
        return False
    return (parts.path or "") in ("/url.php", "/continue.php")


def unwrap_linkshub(url: str, fetch=None, verify: bool = True,
                    referer: str | None = None) -> dict:
    """
    linkshub bridge URL -> {final_url, service, is_temporary, expires_in,
    status, notes, …}.

    Chain (verified live 2026-12-09 from the VM, kuttymovies Monty Bubly
    1080p): GET url.php?id=<7-hex> -> read continue.php?id=<numeric> ->
    GET it -> the server list, in page order: frdl, katfile, luluvdo,
    megaup, mixdrop, send.now, vikingfile, vinovo, voe (plus araplhn).
    No captcha headlessly, no countdown, no page script — the old
    "30-second countdown + robot check" verdict was wrong. This resolver
    is page-level only: it returns the server set in `sources` and leaves
    `final_url` empty, because downstream resolution follows each host's
    own unwrapper (`verify` therefore probes nothing here). The megaup
    link on a fresh hop connection-resets from the VM (not a 404) — its
    liveness is unproven from the VM, not dead, and the resolver never
    treats a reset as a verdict: the link is returned unprobed like the
    rest. A continue.php URL given directly skips the first fetch.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_LINKSHUB, url)
    _withheld_referrer(result, referer)
    if not is_linkshub_url(result["embed_url"]):
        result["status"] = "unknown"
        result["notes"].append("not a linkshub.website URL")
        return result
    path = urllib.parse.urlsplit(result["embed_url"]).path or ""
    page_url = result["embed_url"]
    if path == "/url.php":
        status, body, _headers, _final = fetch(page_url)
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"url.php HTTP {status}")
            return result
        cont_m = LINKSHUB_CONTINUE_RE.search(_page_text(body))
        if not cont_m:
            result["status"] = "unknown"
            result["notes"].append("url.php carries no continue.php link")
            return result
        page_url = urllib.parse.urljoin(
            page_url, f"/continue.php?id={cont_m.group(1)}")
    status, body, _headers, _final = fetch(page_url)
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"continue.php HTTP {status}")
        return result
    sources: list[dict] = []
    seen: set[str] = set()
    for href, label in LINKSHUB_ANCHOR_RE.findall(_page_text(body)):
        href = (href or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        abs_url = urllib.parse.urljoin(page_url, href)
        if not abs_url.startswith(("http://", "https://")):
            continue
        try:
            host = (urllib.parse.urlsplit(abs_url).hostname or "").lower()
        except Exception:
            continue
        if host == "linkshub.website":
            continue
        if abs_url in seen:
            continue
        seen.add(abs_url)
        plain = re.sub(r"<[^>]+>", "", label or "")
        plain = re.sub(r"\s+", " ", plain).strip()
        sources.append({"url": abs_url, "mime": "",
                        "label": plain[:80]})
    if not sources:
        result["status"] = "unknown"
        result["notes"].append("continue.php carries no server link")
        return result
    result["sources"] = sources
    result["notes"].append(
        "server set is unprobed; each host resolves through its own "
        "unwrapper")
    return result


# ---------------------------------------------------------------------------
# hubcloud (drive pages -> gamerxyt -> R2)
# ---------------------------------------------------------------------------

_HUBCLOUD_ANCHOR_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
_HUBCLOUD_ATTR_RE = re.compile(r"""([\w-]+)\s*=\s*["']([^"']*)["']""", re.I)
_HUBCLOUD_CARD_HEADER_RE = re.compile(
    r"""<div\b[^>]*\bclass\s*=\s*["'][^"']*\bcard-header\b[^"']*["'][^>]*>(.*?)</div>""",
    re.I | re.S)
_HUBCLOUD_QUALITY_RE = re.compile(r"(\d{3,4})[pP]")

# Button dispatch, in serve order. The id is checked first: the live page
# names its buttons `s3` (FSLv2), `fsl` (FSL) and `pxl-1` (PixelServer), and
# those ids are unambiguous where the text is a wrapper
# ("Download [FSLv2 Server]"). Buttons without an id fall back to the text,
# which is CloudStream core HubCloud.kt's dispatch. "Download File" is
# HubCloud.kt's direct-file case, slotted after FSL: it is a plain href to
# a file, so it belongs with the direct-file group, and the named order
# (FSLv2, FSL, PixelServer, S3, Buzz, Mega, PDL) is preserved. There is no
# 10Gbps kind (dropped 2026-11-24): its anchor 302s to
# rohitkiskk.workers.dev and ends at HTTP 400 "404 !" or an HTML page —
# never video bytes — so the button is ignored, not probed or banked.
_HUBCLOUD_ID_DISPATCH = {"s3": "fslv2", "fsl": "fsl",
                         "pxl-1": "pixel", "pxl": "pixel"}
_HUBCLOUD_LABELS = {
    "fslv2": "FSLv2", "fsl": "FSL", "download": "Download",
    "pixel": "PixelServer", "s3": "S3", "buzz": "Buzz",
    "mega": "Mega", "pdl": "PDL",
    "zipdisk": "ZipDisk",
}
_HUBCLOUD_PRIORITY = ("fslv2", "fsl", "download", "pixel", "s3", "buzz",
                      "mega", "pdl", "zipdisk")


def _hubcloud_anchors(page: str) -> list[tuple[dict, str]]:
    """(attrs, inner text) for every <a> in the page, in order."""
    out = []
    for attrs_raw, inner in _HUBCLOUD_ANCHOR_RE.findall(page or ""):
        attrs = {name.lower(): value
                 for name, value in _HUBCLOUD_ATTR_RE.findall(attrs_raw)}
        text = re.sub(r"<[^>]+>", "", inner or "").strip()
        out.append((attrs, text))
    return out


def _hubcloud_abs(url: str, base: str) -> str:
    """Absolute URL for a possibly relative href (HubCloud.kt resolves the same way)."""
    text = absolutize(url)
    if text.startswith("http"):
        return text
    return urllib.parse.urljoin(base, text)


def _hubcloud_download_href(page: str) -> str:
    """The gamerxyt URL from a drive page's <a id="download">, or ""."""
    anchors = _hubcloud_anchors(page)
    for attrs, _text in anchors:
        if attrs.get("id", "").lower() == "download" and attrs.get("href"):
            return attrs["href"]
    for attrs, _text in anchors:
        href = attrs.get("href", "")
        if "hubcloud.php" in href:
            return href
    return ""


def _hubcloud_dispatch(attrs: dict, text: str) -> str:
    """The candidate kind a gamerxyt button is, or "" when it is not a file button."""
    kind = _HUBCLOUD_ID_DISPATCH.get((attrs.get("id") or "").lower())
    if kind:
        return kind
    low = (text or "").lower()
    if "fslv2" in low:
        return "fslv2"
    if "fsl" in low:
        return "fsl"
    if "pixel" in low or "pixeldra" in low:
        return "pixel"
    if "download file" in low:
        return "download"
    # ZipDisk has no button id (measured live 2026-11-23 on a season-pack
    # zip): text "Download [ZipDisk Server]", href on
    # storage.googleapis.com/photos-web-downloads-anonymous. It serves a
    # zip archive, not a video stream — last in priority so a video server
    # on the same page always wins.
    if "zipdisk" in low or "photos-web-downloads-anonymous" in (
            attrs.get("href") or "").lower():
        return "zipdisk"
    if "s3" in low:
        return "s3"
    if "buzz" in low:
        return "buzz"
    if "mega" in low:
        return "mega"
    if "pdl" in low:
        return "pdl"
    return ""


def _hubcloud_pixel_url(href: str) -> str:
    """The byte URL for a PixelServer button.

    CloudStream's HubCloud.kt rule: a link that already carries `download`
    is used as-is, otherwise `<base>/api/file/<last-segment>?download`.
    """
    if "download" in href.lower():
        return href
    parts = urllib.parse.urlsplit(href)
    last = (parts.path or "/").rstrip("/").rsplit("/", 1)[-1]
    if not last:
        return href
    return f"{parts.scheme}://{parts.netloc}/api/file/{last}?download"


def _hubcloud_buzz_url(fetch, link: str, referer: str) -> str:
    """The file URL a BuzzServer button redirects to, or "".

    CloudStream's rule: GET `$link/download` without following redirects
    and read the `hx-redirect` response header. The hop is extraction,
    not a media probe, so it runs even when the caller asked for
    verify=False.
    """
    _status, _body, headers, _final = fetch(
        link.rstrip("/") + "/download",
        headers={"Referer": referer}, follow=False)
    target = (headers or {}).get("hx-redirect", "")
    return target.strip() if isinstance(target, str) else ""


def _hubcloud_candidates(fetch, page: str, page_url: str) -> tuple[list[dict], list[str]]:
    """Ordered file candidates from a gamerxyt page, plus notes about what was skipped.

    Each candidate is {"kind", "label", "url"}. Buttons that are not file
    servers (Watch Online, Telegram, Gofile, ads) are ignored and named in
    the notes so the verdict explains itself instead of silently dropping
    them. Only btn-class anchors are read: on the live template those are
    exactly the server buttons (verified 2026-11-13 against the saved
    2026-11-12 gamerxyt page).
    """
    found: dict[str, dict] = {}
    ignored: list[str] = []
    for attrs, text in _hubcloud_anchors(page):
        if "btn" not in (attrs.get("class") or "").lower():
            continue
        href = (attrs.get("href") or "").strip()
        if not href:
            continue
        kind = _hubcloud_dispatch(attrs, text)
        if not kind:
            label = text or attrs.get("id") or href
            if label not in ignored:
                ignored.append(label)
            continue
        if kind in found:
            continue
        url = _hubcloud_abs(href, page_url)
        if kind == "pixel":
            url = _hubcloud_pixel_url(url)
        elif kind == "buzz":
            url = _hubcloud_buzz_url(fetch, url, page_url)
            if not url:
                ignored.append("BuzzServer (no hx-redirect)")
                continue
        found[kind] = {"kind": kind, "label": _HUBCLOUD_LABELS[kind], "url": url}
    ordered = [found[kind] for kind in _HUBCLOUD_PRIORITY if kind in found]
    notes = []
    if ignored:
        notes.append("ignored non-file buttons: " + ", ".join(ignored[:6]))
    return ordered, notes


def _hubcloud_quality(page: str) -> str:
    """The quality tag from the gamerxyt card header (the file name), or ""."""
    match = _HUBCLOUD_CARD_HEADER_RE.search(page or "")
    if not match:
        return ""
    header = re.sub(r"<[^>]+>", "", match.group(1))
    found = _HUBCLOUD_QUALITY_RE.search(header)
    return f"{found.group(1)}p" if found else ""


def unwrap_hubcloud(url: str, fetch=None, verify: bool = True,
                    referer: str | None = None) -> dict:
    """
    HubCloud drive URL -> {final_url, service, is_temporary, expires_in, status, notes, …}.

    Chain (cracked 2026-11-12, re-verified live 2026-11-13 against a stored
    hubcloud.pw drive URL; cross-checked against CloudStream core
    HubCloud.kt, which implements the same chain):

        GET https://hubcloud.pw/drive/<id>                  200, ~19 KB
            <a id="download" href="https://gamerxyt.com/hubcloud.php
            ?host=hubcloud&id=<id>&token=<60-char>">
        GET that gamerxyt URL (Referer: drive page, Cookie: xla=s4t)
            200, ~17-20 KB; server buttons are <a class="btn …"> anchors
            dispatched by id/text: FSLv2 (#s3) -> FSL (#fsl) -> PixelServer
            (#pxl-1) -> S3 -> Buzz (GET $link/download, hx-redirect) ->
            Mega -> PDL -> ZipDisk (zip archives only; 206 application/x-zip).
            The 10Gbps button is skipped outright (dropped 2026-11-24):
            its anchor 302s to rohitkiskk.workers.dev and ends at HTTP 400
            "404 !" or an HTML page, never at video bytes.
        Range-probe each candidate in that order; the first 206 with real
        video bytes is the file. A ZipDisk candidate is served when its
        probe is 206 application/x-zip: the bytes prove the archive even
        though probe_range cannot call a zip "active" (container_magic
        only knows video containers), and the verdict notes say plainly
        that it is a download, not a video stream.

    The gamerxyt token is per page load and expires, so the drive page is
    fetched fresh on every call and its URL is never stored; the R2
    presigned URL dies in 5 h (FSLv2 and FSL — fresh mints measure
    18000s, DOC-01 2026-11-24), so the final URL is a
    result, never catalog data. A drive page that 404s is dead; a failed
    unwrap is "unknown", never "dead" — FSL/FSLv2 liveness flaps per R2
    account (one file's FSL was 403 NotEntitled while its FSLv2 was 206).

    Two traps this code does not fall into, both measured on the live pages:
    the gamerxyt HTML always contains a `swal({title: "Token Expired!"…})`
    script — it is a static template that fires only when the size reads
    `NAN`, so the string is never used as a dead-token signal; the retry
    trigger is an empty button list instead. And CloudStream's
    `div.card-body h2 a.btn` selector is stale as written — the live
    template wraps the whole card in one <h2>, so the buttons are read as
    btn-class anchors and dispatched by id/text.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_HUBCLOUD, url)
    _withheld_referrer(result, referer)
    clean_url = (url or "").strip()
    drive_id = hubcloud_drive_id(clean_url)
    bridge_url = ""
    if is_hubcloud_bridge(clean_url):
        bridge_url = clean_url
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(clean_url).query)
        drive_id = params.get("id", [""])[0]
    elif not drive_id:
        result["status"] = "unknown"
        result["notes"].append("not a hubcloud drive URL")
        return result

    candidates: list[dict] = []
    skip_notes: list[str] = []
    gx_page = ""
    gx_url = bridge_url
    for _attempt in range(2):
        if not gx_url:
            drive_url = result["embed_url"]
            status, body, _headers, _final = fetch(drive_url)
            if status != 200:
                result["status"] = ("dead" if status in (404, 410)
                                    else "blocked" if status in (401, 403, 429)
                                    else "unknown")
                result["notes"].append(f"hubcloud drive page HTTP {status}")
                return result
            drive_page = _page_text(body)
            download_href = _hubcloud_download_href(drive_page)
            if not download_href:
                result["status"] = "unknown"
                result["notes"].append("hubcloud drive page carries no download link")
                return result
            gx_url = _hubcloud_abs(download_href, drive_url)
        referer_url = (f"https://hubcloud.ist/drive/{drive_id}" if bridge_url
                       else result["embed_url"])
        status, body, _headers, _final = fetch(
            gx_url, headers={"Referer": referer_url, "Cookie": "xla=s4t"})
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"gamerxyt page HTTP {status}")
            return result
        gx_page = _page_text(body)
        candidates, skip_notes = _hubcloud_candidates(fetch, gx_page, gx_url)
        if candidates or bridge_url:
            break
        # No server buttons on a drive-derived page: the token the drive
        # page minted is already dead, so the page renders the expiry alert
        # instead of buttons. One fresh drive fetch, then stop — a second
        # empty page is a real unknown, not a reason to loop.
        gx_url = ""
    result["notes"].extend(skip_notes)
    if not candidates:
        result["status"] = "unknown"
        result["notes"].append("gamerxyt page publishes no server buttons")
        return result

    result["bridge_url"] = gx_url
    result["quality"] = _hubcloud_quality(gx_page)
    # One-round refresh (2026-11-23): every button is published, not
    # just the winner — the caller banks the siblings from this one
    # page instead of re-resolving the same drive per button. `kind`
    # is the dispatch key the caller maps to a ledger service;
    # `expires_at` is the presigned R2 expiry per candidate (None
    # where the URL carries no signed lifetime), parsed by the same
    # reader as the winner's `expires_in` below.
    result["sources"] = [{"url": cand["url"], "mime": "",
                          "label": cand["label"], "kind": cand["kind"],
                          "expires_at": r2_presigned_expiry(cand["url"])[0]}
                         for cand in candidates]
    result["final_url"] = candidates[0]["url"]
    if not verify:
        _expires_at, result["expires_in"] = r2_presigned_expiry(result["final_url"])
        if result["expires_in"] is None:
            result["notes"].append("signed query carries no parsable expiry")
        result["signed_params"] = sorted(signature_params(result["final_url"]))
        result["notes"].append("unpacked only; the byte endpoint was not probed")
        return result

    probe_statuses: list[str] = []
    first_probe = None
    for cand in candidates:
        probe = probe_range(cand["url"], fetch=fetch)
        probe_statuses.append(probe["status"])
        if first_probe is None:
            first_probe = probe
        if probe["status"] == "active":
            result["final_url"] = cand["url"]
            result["http_status"] = probe["http_status"]
            result["content_type"] = probe["content_type"]
            result["size_bytes"] = probe["size_bytes"]
            result["status"] = "active"
            if probe["reason"]:
                result["notes"].append(f"{cand['label']}: {probe['reason']}")
            _expires_at, result["expires_in"] = r2_presigned_expiry(cand["url"])
            if result["expires_in"] is None:
                result["notes"].append("signed query carries no parsable expiry")
            result["signed_params"] = sorted(signature_params(cand["url"]))
            return result
        if (cand["kind"] == "zipdisk" and probe["http_status"] == 206
                and probe["content_type"] == "application/x-zip"):
            # ZipDisk serves a zip archive, not a video stream. The 206
            # still proves the file is really there (live 2026-11-23:
            # 206, 10,050,698,259 bytes, PK magic, Accept-Ranges) — it
            # is served as a download, with the download nature explicit
            # in the label and the notes. The URL is time-limited (Google
            # anonymous download), so it is resolved fresh per press and
            # never banked as durable.
            result["final_url"] = cand["url"]
            result["http_status"] = probe["http_status"]
            result["content_type"] = probe["content_type"]
            result["size_bytes"] = probe["size_bytes"]
            result["status"] = "active"
            result["notes"].append(
                "ZipDisk: 206 application/x-zip holds a zip archive "
                "(download, not a video stream)")
            result["notes"].append(
                "ZipDisk URL is time-limited - resolve fresh per press, "
                "never bank")
            return result
        result["notes"].append(
            f"{cand['label']}: {probe['reason'] or probe['status']}")
    if first_probe is not None:
        result["http_status"] = first_probe["http_status"]
        result["content_type"] = first_probe["content_type"]
        result["size_bytes"] = first_probe["size_bytes"]
    _expires_at, result["expires_in"] = r2_presigned_expiry(result["final_url"])
    if result["expires_in"] is None:
        result["notes"].append("signed query carries no parsable expiry")
    result["signed_params"] = sorted(signature_params(result["final_url"]))
    # Every copy gone is dead; any other failure flaps and stays unknown.
    result["status"] = ("dead" if probe_statuses
                        and all(s == "dead" for s in probe_statuses)
                        else "unknown")
    return result


# ---------------------------------------------------------------------------
# filmyzilla /verified/ -> rotating Cloudflare Workers file
# ---------------------------------------------------------------------------
#
# Chain (verified live 2026-12-09, host-recrack investigation §3.6,
# "How to Rob a Bank" 2026, 480p): a filmyzilla server page
# (/server/<id>/<filename>.html, the address the filmyzilla extractor
# stores per quality) offers "Start Download Now" buttons, each a
# /verified/<token>/server_<n>/ hop; following the hop redirects
# straight to the file on a rotating Cloudflare Workers subdomain
# (<random-words>.<random-words>.workers.dev/<n>/<token>/<filename>),
# Range 206, 485,969,328 B. The subdomain and the first path number
# rotate per request — the long token does not — so the /verified/ URL
# is followed live on every press and the Workers URL is never stored
# or hardcoded. The row is temporary and re-resolved per press.
#
# This is a DIFFERENT path from unwrap_fzsdl (importers/unwrap_fzsdl.py):
# that resolver serves the mfilmyzilla template's fzsdl.xyz cloud links
# (Cloud Direct R2 / fffast Google Drive) and explicitly does not cover
# /verified/. The two never share an input shape.
#
# The /verified/ hop IS the file, so it is followed WITHOUT following
# redirects: a normal GET would stream the whole file body (the fetch
# layer caps the read, but 200 KB of a 486 MB file is still waste).
# The Location header of the no-follow hop is the answer.

#: A filmyzilla host: the site rotates its number (filmyzilla74.com
#: today, filmyzilla95.com at the trace), so the match is the label
#: stem on any host that carries it, never one literal domain.
_FILMYZILLA_HOST_RE = re.compile(r"filmyzilla", re.I)
#: A /verified/ hop: /verified/<token>/server_<n>/ — the token is short
#: (5ru on the traced post); the server number picks one of the page's
#: download buttons.
_FILMYZILLA_VERIFIED_RE = re.compile(
    r"^/verified/[A-Za-z0-9_-]+/server_\d+/?(?:[?#].*)?$", re.I)
#: A filmyzilla server page: /server/<id>/<filename>.html.
_FILMYZILLA_SERVER_RE = re.compile(r"^/server/\d+/[^/?#]+\.html?$", re.I)
#: Any /verified/ href on a server page, absolute or relative.
_FILMYZILLA_VERIFIED_HREF_RE = re.compile(
    r"""href\s*=\s*["'](?P<href>[^"'\s]*?/verified/[A-Za-z0-9_-]+/server_\d+/?[^"'\s]*)["']""",
    re.I)
#: The final file host: a rotating Cloudflare Workers subdomain. It is
#: NEVER hardcoded — it comes from the /verified/ hop's own redirect,
#: live, per request — and it is the only host accepted as a file.
_FILMYZILLA_WORKERS_SUFFIX = ".workers.dev"
#: The /verified/ hop is followed at most this many redirects; the trace
#: shows one (hop -> Workers file), the budget covers a Workers-side
#: re-point without chasing an open-redirect loop.
_FILMYZILLA_MAX_HOPS = 5
#: A server page offers at most this many /verified/ buttons (4 on the
#: traced post); each is tried in page order until one probes active.
_FILMYZILLA_MAX_BUTTONS = 8


def is_filmyzilla_verified_url(url: str) -> bool:
    """True for a /verified/<token>/server_<n>/ URL on a filmyzilla host."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.netloc or "").lower()
    return bool(_FILMYZILLA_HOST_RE.search(host)
                and _FILMYZILLA_VERIFIED_RE.match(parts.path))


def is_filmyzilla_server_page(url: str) -> bool:
    """True for a filmyzilla /server/<id>/<file>.html page."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.netloc or "").lower()
    return bool(_FILMYZILLA_HOST_RE.search(host)
                and _FILMYZILLA_SERVER_RE.match(parts.path))


def _is_filmyzilla_resolvable(url: str) -> bool:
    """Shape routing: a /verified/ hop or a server page on a filmyzilla host."""
    return (is_filmyzilla_verified_url(url)
            or is_filmyzilla_server_page(url))


def filmyzilla_verified_links(page_html: str, page_url: str) -> list[str]:
    """The /verified/ hrefs of a server page, in page order, deduped.

    Hrefs are HTML-unescaped and resolved against the page URL when
    relative; anything that is not a /verified/ hop after resolving is
    dropped, so an ad anchor can never smuggle its own destination in.
    """
    links: list[str] = []
    seen: set[str] = set()
    for match in _FILMYZILLA_VERIFIED_HREF_RE.finditer(page_html or ""):
        href = html_lib.unescape(match.group("href")).strip()
        href = urllib.parse.urljoin(page_url, href)
        if href in seen:
            continue
        seen.add(href)
        if is_filmyzilla_verified_url(href):
            links.append(href)
    return links[:_FILMYZILLA_MAX_BUTTONS]


def _filmyzilla_location(headers) -> str:
    """The Location of a no-follow answer, whatever the header casing."""
    if not headers:
        return ""
    try:
        value = headers.get("location") or headers.get("Location")
    except (AttributeError, TypeError):
        return ""
    return (value or "").strip()


def _filmyzilla_follow_verified(fetch, verified_url: str):
    """Follow one /verified/ hop to its file URL without downloading it.

    Returns ``(file_url, hop_status, note)``. ``file_url`` is the address
    the redirect chain ends at — the probe's job, not this hop's, is to
    decide whether that address serves media, so a 404/403 on the last
    hop still returns the address (with its status) instead of "". Only
    a hop with no address to probe — no Location, a transport failure,
    a redirect loop — returns "" with a note. Each hop is a no-follow
    GET, so the Location header IS the answer: following the redirect
    with a normal GET would stream the file body. The chain stops the
    moment a hop points at a Workers file — that address is the file
    (the trace shows one hop, hop -> Workers 206), so fetching it here
    would pull file bytes for no reason; the Range probe proves it.
    """
    url = verified_url
    for _hop in range(_FILMYZILLA_MAX_HOPS):
        status, _body, headers, _final = fetch(url, follow=False)
        if status in (301, 302, 303, 307, 308):
            location = _filmyzilla_location(headers)
            if not location:
                return "", 0, "verified hop redirects with no Location"
            nxt = urllib.parse.urljoin(url, location)
            nhost = (urllib.parse.urlsplit(nxt).hostname or "").lower()
            if nhost.endswith(_FILMYZILLA_WORKERS_SUFFIX):
                return nxt, status, ""
            url = nxt
            continue
        if status == 0:
            return "", 0, "verified hop transport failure"
        return url, status, ""
    return "", 0, "verified hop exceeded the redirect budget"


def unwrap_filmyzilla_workers(url: str, fetch=None,
                              verify: bool = True) -> dict:
    """
    filmyzilla server page or /verified/ hop -> {final_url, service,
    is_temporary, expires_in, status, notes, …}.

    Two inputs: a server page (its /verified/ buttons are tried in page
    order until one Range-probes active) or a /verified/ URL directly.
    The final URL must be a *.workers.dev host — the rotating subdomain
    the hop itself names — and the Range probe must prove media; a hop
    that lands anywhere else, or a probe that fails, is "unknown", never
    a dressed-up bridge URL. The Workers URL carries no parsable expiry
    and rotates per request, so the row is temporary and re-resolved per
    press; the durable identifier is the server page / /verified/ URL.
    """
    fetch = fetch or http_request
    result = _new_result(SERVICE_FILMYZILLA, url)
    if is_filmyzilla_verified_url(url):
        verified = [url]
    elif is_filmyzilla_server_page(url):
        status, body, _headers, final_url = fetch(result["embed_url"])
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"server page HTTP {status}")
            return result
        verified = filmyzilla_verified_links(_page_text(body),
                                             final_url or result["embed_url"])
        if not verified:
            result["status"] = "unknown"
            result["notes"].append(
                "server page carries no /verified/ download buttons")
            return result
    else:
        result["status"] = "unknown"
        result["notes"].append(
            "not a filmyzilla server page or /verified/ URL")
        return result
    first_probe = None
    probe_statuses: list[str] = []
    for hop_url in verified:
        file_url, hop_status, note = _filmyzilla_follow_verified(fetch, hop_url)
        if note:
            result["notes"].append(f"{hop_url}: {note}")
            continue
        host = (urllib.parse.urlsplit(file_url).hostname or "").lower()
        if not host.endswith(_FILMYZILLA_WORKERS_SUFFIX):
            if hop_status in (404, 410):
                # The hop itself is gone (dead token), not a file that
                # moved: the button is dead, and the probe never runs.
                probe_statuses.append("dead")
                result["notes"].append(
                    f"{hop_url}: verified hop HTTP {hop_status}")
            else:
                result["notes"].append(
                    f"{hop_url}: hop lands off Workers "
                    f"({host or 'no host'})")
            continue
        if not verify:
            result["final_url"] = file_url
            result["sources"] = [{"url": file_url, "mime": "", "label": ""}]
            result["notes"].append(
                "unpacked only; the byte endpoint was not probed")
            return result
        probe = probe_range(file_url, fetch=fetch)
        probe_statuses.append(probe["status"])
        if first_probe is None:
            first_probe = probe
        if probe["status"] == "active":
            result["final_url"] = file_url
            result["sources"] = [{"url": file_url, "mime": "",
                                  "label": "workers"}]
            result["http_status"] = probe["http_status"]
            result["content_type"] = probe["content_type"]
            result["size_bytes"] = probe["size_bytes"]
            result["status"] = "active"
            if probe["reason"]:
                result["notes"].append(probe["reason"])
            _expires_at, result["expires_in"] = expiry_from_url(file_url)
            if result["expires_in"] is None:
                result["notes"].append(
                    "signed query carries no parsable expiry")
            result["signed_params"] = sorted(signature_params(file_url))
            return result
        result["notes"].append(
            f"{hop_url}: {probe['reason'] or probe['status']}")
    if first_probe is not None:
        result["http_status"] = first_probe["http_status"]
        result["content_type"] = first_probe["content_type"]
        result["size_bytes"] = first_probe["size_bytes"]
    # Every button gone is dead; any other failure flaps and stays unknown.
    result["status"] = ("dead" if probe_statuses
                        and all(s == "dead" for s in probe_statuses)
                        else "unknown")
    return result


# ---------------------------------------------------------------------------
# Central dispatcher (Phase C item 4)
#
# The single source of truth for "which unwrapper handles this service or
# URL". Before item 4 the routing lived as an elif chain in main() and as a
# second, longer elif chain in fast_fetch.resolve_live_source, and the two
# could drift: streamwish called the old packer, hubcloud used the old
# inline drive unwrapper, and vidout had no serve branch at all. The tables
# below are the authority; main() and the serve path both route through
# them. Every unwrapper is called as fn(url, verify=verify).
# ---------------------------------------------------------------------------


def _is_streamwish_loader(url: str) -> bool:
    """hglink.to loader or a bare-id vibuxer.com page — the streamwish chain."""
    return is_hglink_loader(url) or bool(streamwish_vibuxer_url(url))


def _is_hubcloud_page(url: str) -> bool:
    """A hubcloud drive page or its gamerxyt bridge intermediate."""
    return is_hubcloud_drive(url) or is_hubcloud_bridge(url)


#: URL-shape routing, in the exact precedence of the old main() elif chain.
#: The last entry is the catch-all: any URL that matches no shape is fed to
#: the mxdrop packer, which returns "unknown" when it cannot unpack it.
SERVICE_RESOLVERS = (
    (SERVICE_PKEMBED, is_pkembed_embed, unwrap_pkembed),
    (SERVICE_STREAMWISH, _is_streamwish_loader, unwrap_streamwish),
    (SERVICE_VIBUXER, is_vibuxer_embed, unwrap_vibuxer),
    (SERVICE_VIDBOLT, is_vidbolt_embed, unwrap_vidbolt),
    (SERVICE_VIDRIFT, is_vidrift_embed, unwrap_vidrift),
    (SERVICE_VIDOUT, is_vidout_page, unwrap_vidout),
    (SERVICE_IQSMART, is_iqsmart_embed, unwrap_iqsmart),
    (SERVICE_THENEOZEN, is_theneozen_embed, unwrap_theneozen),
    (SERVICE_FILMU, is_filmu_embed, unwrap_filmu),
    (SERVICE_CINEVERSE, is_cineverse_embed, unwrap_cineverse),
    (SERVICE_VSEMBED, is_vsembed_embed, unwrap_vsembed),
    (SERVICE_FILMYZILLA, _is_filmyzilla_resolvable, unwrap_filmyzilla_workers),
    (SERVICE_DOODSTREAM, is_doodstream_url, unwrap_doodstream),
    (SERVICE_GDRIVE, is_gdrive_link, unwrap_gdrive),
    (SERVICE_ANIMAHD, is_animahd_player, unwrap_animahd),
    (SERVICE_CASTLE, is_castle_page, unwrap_castle),
    (SERVICE_LINKSHUB, is_linkshub_url, unwrap_linkshub),
    (SERVICE_HUBCLOUD, _is_hubcloud_page, unwrap_hubcloud),
    (SERVICE_PHOTOJIN, is_photojin_url, unwrap_photojin),
    (SERVICE_PHOTOLINX, is_photolinx_url, unwrap_photolinx),
    (SERVICE_MEDIAFIRE, is_mediafire_file, unwrap_mediafire),
    (SERVICE_MEGAUP, is_megaup_url, unwrap_megaup),
    (SERVICE_BFDL, is_bfdl_url, unwrap_bfdl),
    (SERVICE_GDXFILES, is_gdxfiles_file, unwrap_gdxfiles),
    (SERVICE_MULTICLOUDLINKS, is_multicloudlinks_view,
     unwrap_multicloudlinks_view),
    (SERVICE_CM7, is_cm7_url, unwrap_cm7),
    (SERVICE_ARGON, is_argon_embed, unwrap_argon),
    (SERVICE_FILESDL, is_filesdl_url, unwrap_filesdl),
    (SERVICE_LPLAYGO, is_lplaygo_url, unwrap_lplaygo),
    (SERVICE_NEXUS, is_nexus_embed, unwrap_nexus),

    (SERVICE_MOVIEZZWAPHD, is_moviezzwaphd_url, unwrap_moviezzwaphd),

    (SERVICE_MODLIST, is_modlist_url, unwrap_modlist),

    (SERVICE_UPBOLT, is_upbolt_embed, unwrap_upbolt),
    (SERVICE_TRANSFERIT, is_transferit_url, unwrap_transferit),
    (SERVICE_UPLOADEVER, is_uploadever_url, unwrap_uploadever),
    (SERVICE_INSERTUNIT, is_insertunit_embed, unwrap_insertunit),
    (SERVICE_MXDROP, lambda url: True, unwrap_mxdrop),
)


#: Service name -> unwrapper, for callers that know the row's service but
#: not its URL shape. The packer services (stream, vidmoly) share
#: unwrap_packer_hls with the service bound. hubcdn is NOT here: its
#: unwrapper lives in fast_fetch (unwrap_hubcdn), not in this module.
RESOLVER_BY_SERVICE = {
    SERVICE_MXDROP: unwrap_mxdrop,
    SERVICE_PKEMBED: unwrap_pkembed,
    SERVICE_GDRIVE: unwrap_gdrive,
    SERVICE_ANIMAHD: unwrap_animahd,
    SERVICE_GOFILE: unwrap_gofile,
    SERVICE_STREAMTAPE: unwrap_streamtape,
    SERVICE_STREAM: lambda url, verify=True: unwrap_packer_hls(
        url, SERVICE_STREAM, verify=verify),
    SERVICE_STREAMWISH: unwrap_streamwish,
    SERVICE_VOE: unwrap_voe,
    SERVICE_VIDHIDE: unwrap_vidhide,
    SERVICE_VIDMOLY: lambda url, verify=True: unwrap_packer_hls(
        url, SERVICE_VIDMOLY, verify=verify),
    SERVICE_UPLOADFLIX: unwrap_uploadflix,
    SERVICE_1XPLAYER: unwrap_1xplayer,
    SERVICE_MOVIEBOX: unwrap_moviebox,
    SERVICE_CASTLE: unwrap_castle,
    SERVICE_LINKSHUB: unwrap_linkshub,
    SERVICE_PHOTOJIN: unwrap_photojin,
    SERVICE_PHOTOLINX: unwrap_photolinx,
    SERVICE_MEDIAFIRE: unwrap_mediafire,
    SERVICE_MEGAUP: unwrap_megaup,
    SERVICE_BFDL: unwrap_bfdl,
    SERVICE_GDXFILES: unwrap_gdxfiles,
    SERVICE_MULTICLOUDLINKS: unwrap_multicloudlinks_view,
    SERVICE_CM7: unwrap_cm7,
    SERVICE_ARGON: unwrap_argon,
    SERVICE_FILESDL: unwrap_filesdl,
    SERVICE_LPLAYGO: unwrap_lplaygo,
    SERVICE_NEXUS: unwrap_nexus,

    SERVICE_MOVIEZZWAPHD: unwrap_moviezzwaphd,

    SERVICE_MODLIST: unwrap_modlist,

    SERVICE_UPBOLT: unwrap_upbolt,
    SERVICE_TRANSFERIT: unwrap_transferit,
    SERVICE_UPLOADEVER: unwrap_uploadever,
    SERVICE_HUBCLOUD: unwrap_hubcloud,
    SERVICE_VIDBOLT: unwrap_vidbolt,
    SERVICE_VIBUXER: unwrap_vibuxer,
    SERVICE_VIDRIFT: unwrap_vidrift,
    SERVICE_IQSMART: unwrap_iqsmart,
    SERVICE_THENEOZEN: unwrap_theneozen,
    SERVICE_FILMU: unwrap_filmu,
    SERVICE_CINEVERSE: unwrap_cineverse,
    SERVICE_VSEMBED: unwrap_vsembed,
    SERVICE_FILMYZILLA: unwrap_filmyzilla_workers,
    SERVICE_DOODSTREAM: unwrap_doodstream,
    SERVICE_VIDOUT: unwrap_vidout,
    SERVICE_INSERTUNIT: unwrap_insertunit,
    # Phase 5 (2026-11-29): direct-media identity rows — the stored URL
    # is the media, so both labels share the identity unwrapper. NOT in
    # SERVICE_RESOLVERS (shape routing): a bare direct URL must stay
    # label-gated, or the manual dispatcher would claim every .mp4 on
    # any host.
    SERVICE_ARYZAP_VOD: unwrap_direct_media,
    SERVICE_BCDNXW: unwrap_direct_media,
}


def resolver_for_service(service: str):
    """The unwrapper for a service name, or None when it has none."""
    return RESOLVER_BY_SERVICE.get((service or "").strip().lower())


def resolve_service(service: str, url: str, verify: bool = True) -> dict:
    """Route one (service, URL) pair to its unwrapper.

    Returns the unwrapper's verdict. A service with no unwrapper returns
    {"status": "unknown", "reason": "no_unwrapper"} — never "dead": an
    unrouted link is unproven, not a dead link.
    """
    fn = resolver_for_service(service)
    if fn is None:
        return {"status": "unknown", "reason": "no_unwrapper",
                "service": service, "url": url}
    return fn(url, verify=verify)


def resolve_url(url: str, verify: bool = True) -> dict:
    """Route one URL to its unwrapper by shape (the central dispatcher).

    The first matching shape wins; the catch-all is the mxdrop packer.
    Returns the unwrapper's verdict. A verify failure is the unwrapper's
    own verdict ("unknown" for a transport or unproven failure) — it is
    never rewritten to "dead" here.
    """
    for service, predicate, fn in SERVICE_RESOLVERS:
        if predicate(url):
            try:
                verdict = fn(url, verify=verify)
            except Exception as exc:  # an unwrapper that raises is a transport failure
                return {"status": "unknown", "reason": "unwrapper_error",
                        "error": str(exc), "service": service, "url": url}
            if isinstance(verdict, dict):
                verdict.setdefault("service", service)
                return verdict
            return {"status": "unknown", "reason": "bad_verdict",
                    "service": service, "url": url}
    return {"status": "unknown", "reason": "no_unwrapper", "url": url}


def main(argv: list[str] | None = None) -> int:
    """One URL in, one JSON verdict out — a manual check of the chain."""
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print(__doc__.strip().splitlines()[0])
        print("usage: host_resolvers.py <embed-url> [--no-verify]")
        return 2
    verdict = resolve_url(args[0], verify="--no-verify" not in args)
    print(json.dumps(verdict, indent=2, ensure_ascii=False))
    return 0 if verdict["status"] in ("active", "unverified") else 1


if __name__ == "__main__":
    sys.exit(main())
