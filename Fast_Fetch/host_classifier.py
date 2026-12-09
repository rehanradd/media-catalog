#!/usr/bin/env python3
"""
Fast_Fetch/host_classifier.py — Phase 1: classify a resolved link by host and
attach the request-header rules each host family actually requires.
════════════════════════════════════════════════════════════════════
Every link in the ledger belongs to one of three kinds, and the kinds need
different treatment downstream:

* **Category A — direct file.** The URL serves media bytes (MP4/MKV or a
  resumable stream endpoint): Cloudflare R2, FastDL (fastdl.beer), the Google
  Drive family, GoFile, PixelDrain. Playable and downloadable as-is, subject
  to each host's header rules.
* **Category B — HLS/embed player.** The URL is an embed page or a master
  playlist that needs (or already is) an HLS chain: Vidrift, StreamHG /
  hanerix (iqsmart's proven backend), Vidly (filmu), Modiplay / Cineverse,
  Vidbolt, and the classic embed families. Watch-only; segments are never a
  download candidate.
* **Category C — bridge.** The URL is an HTML landing / generation page that
  hides the real file (HubCloud, NexDrive, MobileJSR, Linkszilla, GreenMotors,
  GDFlix, FileBee/FilePress, HubCDN, VCloud...). Worthless without unwrapping.

Two rules from the host-knowledge docs drive the design:

1. **Classify by link host, never by service label.** The multimovies rows
   labelled ``gd-mirror`` / ``gdmirror`` / ``filesforever-mirror`` (~87,700
   rows) are all iqsmart watch pages. The label is a lie; the hostname is
   evidence. A URL is authoritative; a service label is only a fallback when
   no URL is available.
2. **Rank by backend, not front-end.** Modiplay's ``bingr`` server IS Vidrift
   and its ``streamhg`` server IS the same hanerix/StreamHG backend as
   iqsmart. ``classify(url=vidrift_link, service="cineverse")`` therefore
   returns backend ``vidrift``, so two copies of one file never count as two
   independent backups.

PixelDrain special case (measured failure, 2026-11-04): opening a saved
``/u/<id>`` link without the right headers answers ``hotlink_detected`` —
PixelDrain rejects a foreign ``Referer``/``Origin``. The fix implemented here
is two-part: rewrite ``/u/`` and ``/d/`` pages to the ``/api/file/<id>``
direct endpoint, and strip any non-pixeldrain ``Referer`` (plus ``Origin``)
from the request. Vidrift has the mirror-image rule: its master fetches
**require** ``Referer: https://embed.vidrift.net/`` (403 without it — proven
on the modiplay/bingr path).

⚠ TAXONOMY COLLISION (Phase-1 integration ruling, 2026-11-04): the letters
``A``/``B``/``C``/``?`` in :data:`CATEGORY_LABELS` name the **host kind**.
``resolved_cache.category`` reuses the same letters for a **different axis**
— the cache-horizon trust class its ``_derive_category`` computes. They are
NOT interchangeable and no caller may ever pass a :data:`CATEGORY_LABELS`
value into ``resolved_cache.category``; gating a store happens through
:func:`is_direct_file` / :func:`is_playable_category` (bools), never through
letters. Since the crown-order-hubcloud fix (2026-11-05) the horizon rule is
an AND: a row earns horizon A only when a trusted direct-file **service
label** from :data:`_SERVICE_TABLE` AND a direct-file **host** agree — a
label alone (hubcloud's old 24h trust) or a URL shape alone (bare
``pixeldrain.com/u/…`` with no label → conservative 6h) cannot mint it. The
kind-C/horizon-A reversal that once made hubcloud the sharpest collision
case now collapses into agreement (C here, capped B there). See
``test_host_classifier.py`` ``TestCategoryACrossCheckWithResolvedCache`` for
the full measured table.

And per Crown-Prince order qoder14 (Task A): this table is now the **single
authority for hoster classification** — ``site_scout.DEFAULT_HOSTER_KINDS``
is built from :func:`as_scout_hoster_kinds` with the legacy scout rows
appended as never-deleted fallback, not maintained beside it.

And per Crown-Prince order qoder14 (Task A): this table is now the **single
authority for hoster classification** — ``site_scout.DEFAULT_HOSTER_KINDS``
is built from :func:`as_scout_hoster_kinds` with the legacy scout rows
appended as never-deleted fallback, not maintained beside it.

Python standard library only. No I/O in this module: it classifies and
prepares headers, it never fetches.
"""

from __future__ import annotations

import base64
import html
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

CATEGORY_DIRECT_FILE = "direct_file"      # Category A
CATEGORY_HLS_EMBED = "hls_embed"          # Category B
CATEGORY_BRIDGE = "bridge"                # Category C
CATEGORY_UNKNOWN = "unknown"

CATEGORY_LABELS = {
    CATEGORY_DIRECT_FILE: "A",
    CATEGORY_HLS_EMBED: "B",
    CATEGORY_BRIDGE: "C",
    CATEGORY_UNKNOWN: "?",
}

# ---------------------------------------------------------------------------
# Host table — (hostname marker, category, canonical backend)
#
# Marker semantics are STRICT host matching, never substring (crown order
# qoder14_repin item 3): a dotted marker is a registrable domain and matches
# only the host itself or one of its subdomains ("pixeldrain.com" accepts
# pixeldrain.com and embed.example.pixeldrain.com but rejects pixeldrain.dev,
# xpixeldrain.com and pixeldrain.com.attacker.tld); a bare-label marker is a
# second-level domain and matches <label>.<any-tld> plus subdomains of it —
# reserved for the TLD-rotating families the docs prove to move across TLDs
# (hubcloud.ist/.foo, gdflix's dozens of domains, bingr, vidly...). A bare
# label is NOT used where the docs prove a stable registered domain: that is
# precisely how pixeldrain.dev could buy Category A's 24h trust under the old
# substring matcher. First match wins, so more specific rows come first.
# ---------------------------------------------------------------------------

def _host_matches(marker: str, host: str) -> bool:
    """Registrable-domain (dotted marker) or exact-SLD (bare marker) match.
    Never substring: an attacker-controlled suffix can never imitate a
    trusted label."""
    if "." in marker:
        return host == marker or host.endswith("." + marker)
    parts = host.split(".")
    return len(parts) >= 2 and parts[-2] == marker


_HOST_TABLE: Tuple[Tuple[str, str, str], ...] = (
    # --- Category A: direct file hosts (all proven single registered
    # domains — an unexpected TLD means an unexpected service) ---
    ("pixeldrain.com", CATEGORY_DIRECT_FILE, "pixeldrain"),
    ("drive.google.com", CATEGORY_DIRECT_FILE, "gdrive"),
    ("googleusercontent.com", CATEGORY_DIRECT_FILE, "gdrive"),
    ("drive.usercontent.google.com", CATEGORY_DIRECT_FILE, "gdrive"),
    ("firebasestorage.googleapis.com", CATEGORY_DIRECT_FILE, "gdrive"),
    ("r2.dev", CATEGORY_DIRECT_FILE, "r2"),
    ("r2.cloudflarestorage.com", CATEGORY_DIRECT_FILE, "r2"),
    ("cloudflarestorage.com", CATEGORY_DIRECT_FILE, "r2"),
    ("fastdl.beer", CATEGORY_DIRECT_FILE, "fastdl"),
    ("gofile.io", CATEGORY_DIRECT_FILE, "gofile"),
    ("1fichier.com", CATEGORY_DIRECT_FILE, "1fichier"),
    ("megaup.net", CATEGORY_DIRECT_FILE, "megaup"),
    # superduperload.site is bbupload's file host: the getdownload ajax
    # mints https://superduperload.site/get/<token>, which serves the
    # file itself (measured 2026-11-21, Oracle egress).
    ("superduperload.site", CATEGORY_DIRECT_FILE, "bbupload"),
    ("vikingfile.com", CATEGORY_DIRECT_FILE, "vikingfile"),
    ("desiupload.co", CATEGORY_DIRECT_FILE, "desiupload"),
    ("hexload.com", CATEGORY_DIRECT_FILE, "hexload"),
    ("dailyuploads.net", CATEGORY_DIRECT_FILE, "dailyuploads"),
    ("frdl.to", CATEGORY_DIRECT_FILE, "frdl"),
    ("mega.nz", CATEGORY_DIRECT_FILE, "mega"),

    # --- Category B: HLS streams / embed players ---
    # vidrift.net is the proven embed + api/orion master domain (vidrift.md,
    # verified twice on two networks); bingr/hanerix/vibuxer/streamhg move
    # across TLDs/CDNs, so they keep exact-SLD matching.
    ("vidrift.net", CATEGORY_HLS_EMBED, "vidrift"),
    ("bingr", CATEGORY_HLS_EMBED, "vidrift"),
    ("hanerix", CATEGORY_HLS_EMBED, "streamhg"),
    ("vibuxer", CATEGORY_HLS_EMBED, "streamhg"),
    ("streamhg", CATEGORY_HLS_EMBED, "streamhg"),
    ("multimoviesshg", CATEGORY_HLS_EMBED, "streamhg"),
    ("callistanise", CATEGORY_HLS_EMBED, "earnvids"),
    ("minochinos", CATEGORY_HLS_EMBED, "earnvids"),
    ("morencius", CATEGORY_HLS_EMBED, "earnvids"),
    ("earnvids", CATEGORY_HLS_EMBED, "earnvids"),
    ("iqsmartgames.com", CATEGORY_HLS_EMBED, "streamhg"),
    ("modiplay.xyz", CATEGORY_HLS_EMBED, "modiplay"),
    ("vidbolt", CATEGORY_HLS_EMBED, "vidbolt"),
    ("vidly", CATEGORY_HLS_EMBED, "vidly"),
    ("filmu", CATEGORY_HLS_EMBED, "vidly"),
    ("vidmoly", CATEGORY_HLS_EMBED, "vidmoly"),
    ("streamtape", CATEGORY_HLS_EMBED, "streamtape"),
    ("mixdrop", CATEGORY_HLS_EMBED, "mixdrop"),
    ("dood", CATEGORY_HLS_EMBED, "dood"),
    ("voe.sx", CATEGORY_HLS_EMBED, "voe"),
    ("vupload", CATEGORY_HLS_EMBED, "vupload"),
    ("vidoza", CATEGORY_HLS_EMBED, "vidoza"),
    ("filemoon", CATEGORY_HLS_EMBED, "filemoon"),
    ("vidsrc", CATEGORY_HLS_EMBED, "vidsrc"),
    ("vixsrc", CATEGORY_HLS_EMBED, "vixsrc"),
    ("vidhide", CATEGORY_HLS_EMBED, "vidhide"),
    ("autoembed", CATEGORY_HLS_EMBED, "autoembed"),
    # 5movierulz stream hosts (trace §1.2.32, lane-J, 2026-12-09): the
    # post HTML carries the hrefs directly (no click). Each marker is the
    # single registered domain proven live; the bare-label treatment is
    # NOT used — no TLD rotation is proven for any of them. The backend
    # is the service label the 5movierulz importer already stamps
    # (PROVIDER_BY_HOST), so a classified row and an imported row agree.
    # minochinos is NOT listed here: its bare-label EarnVids row above
    # (first-match-wins) already covers minochinos.com — the host 301s
    # to callistanise.com, an EarnVids host (parent-verified live
    # 2026-12-09), and the importer stamps "earnvids" for it. A
    # minochinos.com row here would be shadowed AND contradictory.
    ("vcdnlare.com", CATEGORY_HLS_EMBED, "streamlare"),
    ("uperbox.cx", CATEGORY_HLS_EMBED, "uperbox"),
    ("easysyncr.me", CATEGORY_HLS_EMBED, "easysyncr"),
    ("streamvin.com", CATEGORY_HLS_EMBED, "streamvin"),
    ("hglink.to", CATEGORY_HLS_EMBED, "streamwish"),

    # --- Category C: bridges (need unwrapping) ---
    # Every family here is documented multi-TLD (host-power-weakness.md:
    # "many domains = many backups", "dozens of domains"), so exact-SLD
    # label matching — any TLD on the SAME label — is the correct strictness.
    ("direct-cloud", CATEGORY_BRIDGE, "direct-cloud"),
    ("hubcloud", CATEGORY_BRIDGE, "hubcloud"),
    ("hubdrive", CATEGORY_BRIDGE, "hubcloud"),
    # hubcdn.io is the hdhub4u/hdtvb gateway: `/cloud/<id>` is an HTML page whose
    # buttons 302 to the real asset. Registered domain, proven stable in every
    # sample (import_hdtvb.py, fast_fetch.py:3595 both hardcode hubcdn.io), so it
    # gets the strict dotted marker — not the bare-label treatment the
    # documented TLD-rotating families get.
    ("hubcdn.io", CATEGORY_BRIDGE, "hubcdn"),
    # hubcdn.club / hubcdn.wiki are the SAME gateway's other fronts
    # (measured live 2026-12-09, exhaustive trace §1.1.2 + lane E §1.2:
    # hdhub4u posts link hubcdn.club/file/<id>, which 302s to
    # hubcdn.wiki/file/<id> — a redirect shell, not a cloud page — whose
    # inventoryidea ?r= decodes to the public R2 file). Same strict
    # dotted marker: the front moved once (club -> wiki), the label
    # never rotates, and no other path on either host serves bytes.
    ("hubcdn.club", CATEGORY_BRIDGE, "hubcdn"),
    ("hubcdn.wiki", CATEGORY_BRIDGE, "hubcdn"),
    # download.bbupload.to is the bbupload file-page host: a stable
    # registered domain (every catalog row uses it, no TLD rotation
    # proven), so it gets the strict dotted marker — the bridge page
    # needs the getdownload ajax to yield the superduperload file.
    ("download.bbupload.to", CATEGORY_BRIDGE, "bbupload"),
    ("nexdrive", CATEGORY_BRIDGE, "nexdrive"),
    # vega-city.vip — Zeefliz's NexDrive-family bridge (genxfm pages fan
    # out like nexdrive.beer), verified live 2026-12-09.
    ("vega-city", CATEGORY_BRIDGE, "nexdrive"),
    # joya9links.com — Joya9tv's mirror-list bridge (/links/<id>/ 301s
    # to /view/<id>), verified live 2026-12-09.
    ("joya9links", CATEGORY_BRIDGE, "joya9links"),

    # mdrive.sbs — Movies4U's NexDrive-family bridge (mdisk pages fan out
    # to fastdl / filebee / vcloud / vegadrive / hubcloud / gdflix),
    # verified live 2026-12-09. dotflix — EonMovies' share host: no
    # headless resolver (Turnstile-gated mint), but a stored share URL is
    # still a landing page, never a stream.
    ("mdrive", CATEGORY_BRIDGE, "mdrive"),
    ("dotflix", CATEGORY_BRIDGE, "dotflix"),
    ("mobilejsr", CATEGORY_BRIDGE, "mobilejsr"),
    ("linkszilla", CATEGORY_BRIDGE, "linkszilla"),
    ("greenmotors", CATEGORY_BRIDGE, "greenmotors"),
    ("linkrit", CATEGORY_BRIDGE, "greenmotors"),
    ("gdflix", CATEGORY_BRIDGE, "gdflix"),
    ("gdtot", CATEGORY_BRIDGE, "gdflix"),
    ("filebee", CATEGORY_BRIDGE, "filebee"),
    ("filepress", CATEGORY_BRIDGE, "filebee"),
    ("vegadrive", CATEGORY_BRIDGE, "vegadrive"),
    ("gamerxyt", CATEGORY_BRIDGE, "gamerxyt"),
    ("hblinks", CATEGORY_BRIDGE, "hblinks"),
    ("fastilinks", CATEGORY_BRIDGE, "shortener"),
    ("wlinksi", CATEGORY_BRIDGE, "shortener"),
    ("mzgserver", CATEGORY_BRIDGE, "shortener"),
    ("10moviesz", CATEGORY_BRIDGE, "shortener"),
    ("vcloud", CATEGORY_BRIDGE, "vcloud"),
    # cm7.online / MovCloud (host-recrack report §3.5, 2026-12-09): the
    # bolly4u "DIRECT [G-DRIVE]" bridge. cm7.online/download/<id> +
    # ?source=f1&go=1 redirects straight to a Cloudflare R2 presigned
    # URL (1 h life, minted fresh per play). Stable registered domain,
    # so the strict dotted marker. movcloud.click is the same family's
    # successor front (new4.movcloud.click, live linkskeep unlocks) and
    # its fronts rotate, so it keeps the bare-label treatment; its /s/
    # page is JS-gated ("Generate Secure Download Link"), so the label
    # classifies but has no headless unwrapper yet.
    ("cm7.online", CATEGORY_BRIDGE, "cm7"),
    ("movcloud", CATEGORY_BRIDGE, "movcloud"),
    ("mxdrop", CATEGORY_BRIDGE, "mxdrop"),
    ("pkembed", CATEGORY_BRIDGE, "pkembed"),
    # transfer.it (repo-learnings item 5, 2026-12-09): MEGA's transfer
    # front — a share page naming a transfer id, unwrapped by
    # host_resolvers.unwrap_transferit via the MEGA JSON API. Single
    # registered domain, no TLD rotation proven, so the strict dotted
    # marker — the bare-label treatment is for rotating families only.
    ("transfer.it", CATEGORY_BRIDGE, "transferit"),
)

#: Service labels -> (category, backend). Only consulted when there is no URL,
#: and marked as label-derived — labels lie, hostnames don't. The direct-file
#: spellings here also feed resolved_cache._derive_category's AND rule (a
#: horizon-A row needs BOTH a trusted label here AND a direct-file host).
#: "fastdl-beer" is the exact spelling the ledger uses (crown order
#: qoder14_repin item 2): without it, genuine fastdl.beer resolves carried the
#: fastdl-beer service label yet fell to the conservative 6h horizon.
_SERVICE_TABLE: Dict[str, Tuple[str, str]] = {
    "cineverse": (CATEGORY_HLS_EMBED, "modiplay"),
    "modiplay": (CATEGORY_HLS_EMBED, "modiplay"),
    "vidrift": (CATEGORY_HLS_EMBED, "vidrift"),
    "iqsmart": (CATEGORY_HLS_EMBED, "streamhg"),
    "streamhg": (CATEGORY_HLS_EMBED, "streamhg"),
    "earnvids": (CATEGORY_HLS_EMBED, "earnvids"),
    "vidbolt": (CATEGORY_HLS_EMBED, "vidbolt"),
    "vidout": (CATEGORY_HLS_EMBED, "vidout"),
    "filmu": (CATEGORY_HLS_EMBED, "vidly"),
    "pixeldrain": (CATEGORY_DIRECT_FILE, "pixeldrain"),
    "gdrive": (CATEGORY_DIRECT_FILE, "gdrive"),
    "gd-mirror": (CATEGORY_HLS_EMBED, "streamhg"),
    "gdmirror": (CATEGORY_HLS_EMBED, "streamhg"),
    "filesforever-mirror": (CATEGORY_HLS_EMBED, "streamhg"),
    "fsl_r2": (CATEGORY_DIRECT_FILE, "r2"),
    "google_cdn": (CATEGORY_DIRECT_FILE, "gdrive"),
    "vegadrive": (CATEGORY_BRIDGE, "vegadrive"),
    "hubcloud": (CATEGORY_BRIDGE, "hubcloud"),
    "hubcloud_10g": (CATEGORY_BRIDGE, "hubcloud"),
    # filmyzilla (repo-learnings item 3, 2026-12-09): the stored URL is
    # the site's own /server/ page — a bridge whose /verified/ hop
    # resolves to a rotating Workers file. The Workers host itself is
    # NOT in _HOST_TABLE: workers.dev is shared by unrelated hosts
    # (photolinx, animahd, hubcloud 10Gbps), so it can never name a
    # backend; the label fallback is the only honest classification
    # for these rows.
    "filmyzilla": (CATEGORY_BRIDGE, "filmyzilla"),
    # Legacy rows the multimovies importer stamped before the hubcloud
    # service normalisation (trace §1.2.30): hubcloud.ist mirrors read
    # as "hubcloud-ist" from the hostname. Same backend as "hubcloud".
    "hubcloud-ist": (CATEGORY_BRIDGE, "hubcloud"),
    "hubcdn": (CATEGORY_BRIDGE, "hubcdn"),
    # cm7 / MovCloud (host-recrack report §3.5, 2026-12-09): the label
    # fallback for rows whose stored URL carries no recognised host.
    # "cm7" is the service unwrap_cm7 serves; "movcloud" is the label
    # the bolly4u importer already stamps for movcloud.click links.
    "cm7": (CATEGORY_BRIDGE, "cm7"),
    "movcloud": (CATEGORY_BRIDGE, "movcloud"),
    "fastdl": (CATEGORY_DIRECT_FILE, "fastdl"),
    "fastdl-beer": (CATEGORY_DIRECT_FILE, "fastdl"),
    # Hubdrive: same precedent — the label maps direct_file, but the AND
    # rule still caps an unresolved bridge-page row at B; only a row whose
    # final_url is a real file (after the resolver ran) mints A.
    "hubdrive": (CATEGORY_DIRECT_FILE, "hubdrive"),
    # bbupload: same precedent — the label maps direct_file, but the AND
    # rule still caps an unresolved bridge-page row at B; only a row whose
    # final_url is a real file (after the resolver ran) mints A. The
    # superduperload label is the file host the resolver mints.
    "bbupload": (CATEGORY_DIRECT_FILE, "bbupload"),
    "superduperload": (CATEGORY_DIRECT_FILE, "bbupload"),
    "gofile": (CATEGORY_DIRECT_FILE, "gofile"),
    "1fichier": (CATEGORY_DIRECT_FILE, "1fichier"),
    "megaup": (CATEGORY_DIRECT_FILE, "megaup"),
    "vikingfile": (CATEGORY_DIRECT_FILE, "vikingfile"),
    "desiupload": (CATEGORY_DIRECT_FILE, "desiupload"),
    "hexload": (CATEGORY_DIRECT_FILE, "hexload"),
    "dailyuploads": (CATEGORY_DIRECT_FILE, "dailyuploads"),
    "frdl": (CATEGORY_DIRECT_FILE, "frdl"),
    "mega": (CATEGORY_DIRECT_FILE, "mega"),
    "direct-cloud": (CATEGORY_BRIDGE, "direct-cloud"),
    "greenmotors": (CATEGORY_BRIDGE, "greenmotors"),
    "gamerxyt": (CATEGORY_BRIDGE, "gamerxyt"),
    "streamtape": (CATEGORY_HLS_EMBED, "streamtape"),
    "mixdrop": (CATEGORY_HLS_EMBED, "mixdrop"),
    "doodstream": (CATEGORY_HLS_EMBED, "dood"),
    "vidmoly": (CATEGORY_HLS_EMBED, "vidmoly"),
    # 5movierulz stream labels (trace §1.2.32): the label-only fallback
    # for when a stored URL carries no recognised host. The embed step
    # itself is a browser click for streamlare (CF-challenged headlessly)
    # and unproven for the rest — classification is routing, not a play
    # promise; streamwish already routes via unwrap_streamwish.
    "streamlare": (CATEGORY_HLS_EMBED, "streamlare"),
    "uperbox": (CATEGORY_HLS_EMBED, "uperbox"),
    "easysyncr": (CATEGORY_HLS_EMBED, "easysyncr"),
    "filelions": (CATEGORY_HLS_EMBED, "filelions"),
    "streamvin": (CATEGORY_HLS_EMBED, "streamvin"),
    "streamwish": (CATEGORY_HLS_EMBED, "streamwish"),
    # transferit (repo-learnings item 5, 2026-12-09): the label-only
    # fallback for a stored transfer.it URL with no recognised host —
    # the pagalmovies importer already stamps "transferit".
    "transferit": (CATEGORY_BRIDGE, "transferit"),
}

# ---------------------------------------------------------------------------
# PixelDrain
# ---------------------------------------------------------------------------

PIXELDRAIN_FILE_ID_RE = r"/(?:u|d|api/file)/([A-Za-z0-9_-]+)"

# ---------------------------------------------------------------------------
# HubCDN (hdhub4u / hdtvb gateway)
#
# ``https://hubcdn.io/cloud/<id>`` is a Category C bridge: an HTML page whose
# buttons 302 to the real asset. The network half of the unwrap lives in
# ``fast_fetch.unwrap_hubcdn`` — this module never fetches (see the module
# docstring) — but every TRUST decision about what the gateway hands back is
# decided here, by the same authority table that decides every other host, so a
# gateway can never mint Category A for itself.
# ---------------------------------------------------------------------------

#: The page shape that names a hubcdn gateway, as opposed to any other path on
#: the same host (which is not a bridge we know how to unwrap).
HUBCDN_CLOUD_PATH = "/cloud/"

#: Where a hubcdn button href is resolved against when the page prints it
#: root-relative (``/l.php?...``).
HUBCDN_BASE = "https://hubcdn.io"

#: An unwrap's asset role -> the ``service`` label to stamp the result with, so
#: the projector ranks the byte URL by the CDN that actually serves it
#: (``catalog_v2._is_tier1`` knows both spellings). ``"telegram"`` is
#: deliberately absent: a bot deep-link is not a file and must never be
#: stamped with a serving service.
HUBCDN_ASSET_SERVICES = {"stream": "fsl_r2", "download": "google_cdn",
                         "gofile": "gofile"}

#: R2 buckets proven publicly readable (measured live, final-origin map
#: 01:45 PKT 24 Nov 2026): the OLD ``cf_route`` bucket answers Range 206
#: with no token and never expires, so a URL on it may be banked
#: permanent. Any other bucket is UNPROVEN — a freshly minted bucket
#: (``pub-423049f6…``) 403s on Oracle, Tor AND WARP — so its URLs bank
#: temporary and are re-resolved, never served as permanent. The set
#: grows only by measurement, never by assumption.
HUBCDN_PROVEN_R2_BUCKETS = frozenset(
    {"5703108c07374cf4bf82a6a6e2041364"})

#: The Gofile mirror's landing page (``gofile.io/d/<id>``). A page, not a
#: file: it earns its role by exact host + path shape, never by the
#: direct-file gate below, and the caller must still unwrap it with the
#: gofile resolver before it can be served.
_HUBCDN_GOFILE_HOST = "gofile.io"
_HUBCDN_GOFILE_SHAPE = re.compile(r"^/d/[A-Za-z0-9_-]+$", re.I)

#: The Telegram mirror (``t.me/<bot>``). Record-only: a bot deep-link,
#: never a byte URL, so it is collected as evidence and never served.
_HUBCDN_TELEGRAM_HOST = "t.me"
_HUBCDN_TELEGRAM_SHAPE = re.compile(r"^/[A-Za-z0-9_]+$", re.I)

#: ``pub-<bucket-hash>.r2.dev`` is Cloudflare's *public development* endpoint for
#: an R2 bucket. The ``pub-`` label is what makes it a public bucket rather than
#: an S3-compatible API host, and it is required here on purpose: the strict
#: marker alone would let any ``*.r2.dev`` name claim the trust.
_HUBCDN_R2_SHAPE = re.compile(r"^pub-[a-z0-9_-]+\.r2\.dev$", re.I)

#: The Google Cloud front that serves GCS objects as bytes at full speed.
_HUBCDN_GOOGLE_HOST = "video-downloads.googleusercontent.com"

#: The redirect shell's mint: ``inventoryidea.com/?r=<seg1>/<seg2>`` —
#: two URL-safe base64 segments (padding optional on the wire). The
#: pattern stops at the first quote/space so a trailing query or HTML
#: attribute cannot smuggle a longer value in.
_HUBCDN_INVENTORYIDEA_RE = re.compile(
    r"""inventoryidea\.com/\?r=([A-Za-z0-9_\-=]+)/([A-Za-z0-9_\-=]+)""", re.I)


def is_hubcdn_cloud_page(url: str) -> bool:
    """True for a hubcdn gateway page — a bridge, never a playable address."""
    host = _hostname(url)
    if not (host == "hubcdn.io" or host.endswith(".hubcdn.io")):
        return False
    return HUBCDN_CLOUD_PATH in (urllib.parse.urlsplit(str(url or "")).path or "")


#: The second gateway front's page shape: ``hubcdn.club/file/<id>``
#: (302s to the same path on hubcdn.wiki). It is NOT a cloud page — it
#: carries no ``dl-trigger`` buttons — so it gets its own predicate:
#: widening ``is_hubcdn_cloud_page`` to ``/file/`` would also admit
#: ``hubcdn.io/file/<id>``, which the unwrap tests deliberately refuse
#: (a hubcdn row on /file/ must never be walked as if it were a cloud
#: page). Only the club/wiki fronts have a /file/ chain.
HUBCDN_FILE_PATH = "/file/"
HUBCDN_FILE_HOSTS = ("hubcdn.club", "hubcdn.wiki")


def is_hubcdn_file_page(url: str) -> bool:
    """True for a hubcdn.club / hubcdn.wiki file page — a bridge whose
    asset is minted by the inventoryidea decode, never a playable
    address. False for hubcdn.io/file/<id> (no chain there) and for
    any other path on the club/wiki fronts."""
    host = _hostname(url)
    if not (host in HUBCDN_FILE_HOSTS
            or host.endswith(tuple("." + h for h in HUBCDN_FILE_HOSTS))):
        return False
    return HUBCDN_FILE_PATH in (urllib.parse.urlsplit(str(url or "")).path or "")


def hubcdn_asset_role(location: str) -> Optional[str]:
    """The role a redirect target plays, or None when it must not be trusted.

    ``"stream"`` — a public Cloudflare R2 bucket (``pub-*.r2.dev``).
    ``"download"`` — the Google Cloud CDN front (``video-downloads.googleusercontent.com``).
    ``"gofile"`` — the Gofile mirror page (``gofile.io/d/<id>``): a landing
    page the caller must unwrap with the gofile resolver, never a byte
    URL on its own.
    ``"telegram"`` — the Telegram mirror (``t.me/<bot>``): record-only, a
    bot deep-link, never playable.

    The gofile/telegram roles are decided BEFORE the direct-file gate:
    neither target is a direct file, so the gate would refuse both, and
    the exact host + path shape is the trust check for them — the same
    strictness the R2 shape check applies to buckets (a suffix or
    subdomain lookalike buys nothing).
    """
    host = _hostname(location)
    path = urllib.parse.urlsplit(str(location or "")).path or ""
    if host == _HUBCDN_GOFILE_HOST and _HUBCDN_GOFILE_SHAPE.match(path):
        return "gofile"
    if host == _HUBCDN_TELEGRAM_HOST and _HUBCDN_TELEGRAM_SHAPE.match(path):
        return "telegram"
    result = classify(location)
    if result.category != CATEGORY_DIRECT_FILE or not _direct_file_shape_ok(location):
        return None
    host = result.host
    if result.backend == "r2" and _HUBCDN_R2_SHAPE.match(host):
        return "stream"
    if (result.backend == "gdrive"
            and (host == _HUBCDN_GOOGLE_HOST
                 or host.endswith("." + _HUBCDN_GOOGLE_HOST))):
        return "download"
    return None


def hubcdn_asset_service(location: str) -> Optional[str]:
    """The ``service`` label an unwrapped asset should be stamped with, or None.

    Stamping the byte URL with the CDN that serves it (``fsl_r2`` /
    ``google_cdn`` / ``gofile``) instead of the gateway's ``hubcdn`` is what makes the
    mirrors rank differently: the bucket is the streamable copy, the Google front
    is the download copy — both Category A, both tier 1
    (``catalog_v2._is_tier1`` knows both spellings). A Telegram mirror has
    no service: it is not a file, so there is nothing to stamp it with.
    """
    role = hubcdn_asset_role(location)
    return HUBCDN_ASSET_SERVICES.get(role) if role else None


def hubcdn_r2_bucket(url: str) -> Optional[str]:
    """The R2 bucket label of a ``pub-<bucket>.r2.dev`` URL, or None.

    The bucket is the part after ``pub-`` in the hostname — it is what
    permanence is per (API-11): the same path on two buckets is two
    different trust decisions. A non-R2 URL, a bare ``*.r2.dev`` host
    without the ``pub-`` label, or a lookalike suffix has no bucket.
    """
    host = _hostname(url)
    if not host or not _HUBCDN_R2_SHAPE.match(host):
        return None
    return host[len("pub-"):len(host) - len(".r2.dev")]


def hubcdn_r2_bucket_is_proven(url: str) -> bool:
    """True only when the URL's R2 bucket is in the measured-proven set.

    The set (``HUBCDN_PROVEN_R2_BUCKETS``) holds buckets a live probe
    proved publicly readable; membership is the only thing that earns a
    banked R2 URL permanent treatment. An unproven bucket is not dead —
    it may still probe 206 right now — it is simply not trusted past
    this press.
    """
    bucket = hubcdn_r2_bucket(url)
    return bucket is not None and bucket in HUBCDN_PROVEN_R2_BUCKETS


def hubcdn_page_buttons(html: str) -> list:
    """Parse a hubcdn gateway page into ``[(href, label), ...]``.

    Pure text work, no network: the caller (:func:`fast_fetch.unwrap_hubcdn`)
    fetches the page and follows each href for its ``302`` Location. Only anchors
    carrying ``dl-trigger`` are candidates, and the href is taken from whichever
    side of ``class`` the page printed it, because gateway markup reorders it.
    """
    text = str(html or "")
    out = []
    for match in re.finditer(r"<a\b[^>]*>.*?</a>", text, re.S | re.I):
        chunk = match.group(0)
        if "dl-trigger" not in chunk:
            continue
        href_m = re.search(r"""href\s*=\s*["']([^"']+)["']""", chunk, re.I)
        if not href_m:
            continue
        out.append((_html_unescape(href_m.group(1)), _hubcdn_label(chunk)))
    return out


def hubcdn_preparing_target(html: str) -> Optional[str]:
    """The off-gateway target of a "Preparing Download" page, or None.

    A second gateway shape (measured live 2026-11-20, ~8% of stored rows):
    instead of ``dl-trigger`` buttons the page counts down 10 s and then
    reveals ``var targetUrl="https://new1.filesdl.in/drive/<id>"`` — the
    asset lives on filesdl, not on R2/Google. The URL is returned as
    *evidence only*: filesdl answers urllib with a Cloudflare JS challenge
    (202 + ``__CF$cv$params`` slowAES cookie), so no urllib unwrapper can
    serve it — a real browser is the only route, exactly like VidCore.
    The caller reports the page as ``preparing_download`` with this target
    attached, so the population is counted, never mistaken for a broken
    page and never served as a playable address.
    """
    match = re.search(
        r"""var\s+targetUrl\s*=\s*["'](https?://[^"']+)["']""",
        str(html or ""))
    if not match:
        return None
    target = _html_unescape(match.group(1)).strip()
    return target or None


def hubcdn_inventoryidea_url(html_text: str) -> Optional[str]:
    """The R2 file a hubcdn.club/wiki redirect shell mints, or None.

    The shell page (measured live 2026-12-09, exhaustive trace lane E
    §1.2 + §6) holds ``inventoryidea.com/?r=<seg1>/<seg2>``: two
    URL-safe base64 segments, the first decoding to the ``/dl/`` base
    (``https://hubcdn.club/dl/``), the second to
    ``link=https://pub-<bucket>.r2.dev/<hex>``. The segments are joined
    after decoding and the ``link=`` value is extracted — the bucket
    ROTATES per file (``pub-49bc80d5…`` here, ``pub-5703108c…`` on the
    hdtvb cf_route), so the URL is always minted fresh from the page,
    never hardcoded and never cached. The mint is trusted only when
    :func:`hubcdn_asset_role` calls it a stream (public R2 bucket):
    a ``link=`` to any other host buys nothing, and bad base64 decodes
    to nothing at all.
    """
    match = _HUBCDN_INVENTORYIDEA_RE.search(str(html_text or ""))
    if not match:
        return None
    try:
        decoded = []
        for segment in match.groups():
            padded = segment + "=" * (-len(segment) % 4)
            decoded.append(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception:
        return None
    link_m = re.search(r"""link=(https?://[^\s"'<>]+)""", "".join(decoded))
    if not link_m:
        return None
    url = link_m.group(1).strip()
    return url if hubcdn_asset_role(url) == "stream" else None


def hubcdn_resolve_href(href: str, base: str = HUBCDN_BASE) -> str:
    """Absolute form of a button href, keeping the gateway's own host for
    root-relative ``/l.php?...`` targets."""
    return urllib.parse.urljoin(base, str(href or ""))


def hubcdn_with_token(url: str, token: str) -> str:
    """Add the gateway's ``dl_token`` to a button href without disturbing the
    query it already carries (a ``?``-less href must not get a bare ``&``, and an
    ``&amp;``-escaped one is unescaped first)."""
    parts = urllib.parse.urlsplit(str(url or ""))
    query = f"{parts.query}&dl_token={token}" if parts.query else f"dl_token={token}"
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _hubcdn_label(anchor_html: str) -> str:
    body = re.sub(r"<[^>]+>", " ", anchor_html)
    return re.sub(r"\s+", " ", _html_unescape(body)).strip()


def _html_unescape(value: str) -> str:
    return html.unescape(str(value or ""))


# ---------------------------------------------------------------------------
# Result object
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Classification:
    """What a link is, where it lives, and which backend really serves it."""

    url: str
    host: str
    category: str
    backend: str
    source: str = "host"  # "host" (evidence) | "label" (fallback) | "none"
    details: Dict[str, str] = field(default_factory=dict)

    @property
    def letter(self) -> str:
        return CATEGORY_LABELS.get(self.category, "?")

    @property
    def is_direct(self) -> bool:
        return self.category == CATEGORY_DIRECT_FILE

    @property
    def is_hls_embed(self) -> bool:
        return self.category == CATEGORY_HLS_EMBED

    @property
    def is_bridge(self) -> bool:
        return self.category == CATEGORY_BRIDGE


def _hostname(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def pixeldrain_file_id(url: str) -> Optional[str]:
    """Return the PixelDrain file id in ``url`` (``/u/``, ``/d/`` or
    ``/api/file/`` shape), or None if it is not such a link."""
    import re

    m = re.search(PIXELDRAIN_FILE_ID_RE, str(url or ""))
    return m.group(1) if m else None


def is_pixeldrain(url: str) -> bool:
    """Strict registrable-domain check — NOT a substring test.

    ``pixeldrain.dev`` is run by the SAME operators as ``pixeldrain.com``
    (correction flagged by qoder13, crown ruling 2026-11-05), but the refusal
    stands and the ground is now named honestly: the .dev front is where the
    measured ``hotlink_detected`` failure lives, so it must not buy the
    Category A treatment or the /api/file/ rewrite — the ban rests on the
    hotlink-bypass ground, not on a claim of different ownership.
    ``xpixeldrain.com`` and ``pixeldrain.com.attacker.tld`` are different
    services (or hostile hosts) and stay out for the original reason
    (crown order qoder14_repin item 3). Text-only change, no behaviour.
    """
    host = _hostname(url)
    return host == "pixeldrain.com" or host.endswith(".pixeldrain.com")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def classify(url: str = "", service: str = "") -> Classification:
    """Classify a link by its host, falling back to the service label only
    when the URL carries no recognised host.

    >>> classify("https://embed.vidrift.net/embed/movie/533444").letter
    'B'
    >>> classify("https://hubcloud.ist/drive/ABC123").letter
    'C'
    """
    host = _hostname(url)
    if host:
        for marker, category, backend in _HOST_TABLE:
            if _host_matches(marker, host):
                return Classification(
                    url=str(url or ""), host=host, category=category,
                    backend=backend, source="host",
                )
    label = str(service or "").strip().lower()
    if label and label in _SERVICE_TABLE:
        category, backend = _SERVICE_TABLE[label]
        return Classification(
            url=str(url or ""), host=host, category=category,
            backend=backend, source="label",
        )
    return Classification(
        url=str(url or ""), host=host, category=CATEGORY_UNKNOWN,
        backend="unknown", source="none" if not host else "host",
    )


def backend_of(url: str = "", service: str = "") -> str:
    """Canonical backend id — the dedup key for backup independence.

    Two copies of one title with the same backend are ONE backup, never two
    (modiplay/bingr == vidrift, modiplay/streamhg == iqsmart's StreamHG).
    """
    return classify(url, service).backend


# ---------------------------------------------------------------------------
# IP-bound hosts (API-01, full-project checkup F-01)
# ---------------------------------------------------------------------------
# A token minted on one egress 403s from any other, so a banked row for one
# of these hosts is servable only to the IP it was minted for — never
# replayed across client IPs. Proven live 2026-11-23 (final-origin map):
# the same URL answers 200/206 from the Oracle egress and 403/404 from the
# hatch egress, for all six. VOE is /16-bound (its `i=` embeds the minting
# IP's /16, 3 mints confirmed); 1xplayer's path literally embeds the
# minting IP + epoch. The other four are proven bound to *an* IP, with no
# wider scope measured, so they match exact-IP only — the fail-closed
# direction (a too-narrow match costs a re-resolve; a too-wide match
# serves a 403).
#
# Two layers, same rule as `classify`: the final-URL HOST is evidence, the
# service label is the fallback for when the host has rotated. A host is
# added here only on probe evidence of IP-binding (same URL, two egresses,
# one 403) — never on suspicion. NOT IP-bound, proven the same way:
# greenmotors, HubCloud FSL/10g, HubCDN Google, gdrive, pixeldrain,
# bbupload, aryzap, dramadog, gdflix, mediafire, themoviebox (Referer-bound,
# not IP-bound).
#
# Scope values: "ip" — the exact client IP must match; "/16" — the first
# two IPv4 octets must match (VOE only, until another host proves it).

#: Service labels whose minted tokens are IP-bound (pkembed is mixdrop's
#: embed label — same mxcontent.net final host, same binding).
IP_BOUND_LABELS: Dict[str, str] = {
    "mixdrop": "ip",
    "pkembed": "ip",
    "vidhide": "ip",
    "streamtape": "ip",
    "voe": "/16",
    "1xplayer": "ip",
    "mega": "ip",
}

#: Final-URL host suffixes whose minted tokens are IP-bound (matched with
#: `_host_matches`, so subdomains are covered: `<random>.mxcontent.net`,
#: `<digits>.tapecontent.net`, `<random>.cloudwindow-route.com`,
#: `*.cdn-centaurus.com`, `cdn30091.asrmo449ddj.com`,
#: `gfs<N>.userstorage.mega.co.nz`).
IP_BOUND_HOSTS: Dict[str, str] = {
    "mxcontent.net": "ip",
    "tapecontent.net": "ip",
    "cloudwindow-route.com": "/16",
    "cdn-centaurus.com": "ip",
    "asrmo449ddj.com": "ip",
    "userstorage.mega.co.nz": "ip",
}


def ip_binding_scope(url: str = "", service: str = "") -> Optional[str]:
    """The IP-binding scope for a resolved link, or None when it is not
    IP-bound.

    Host first, label second — the same evidence order as `classify`: a
    URL whose host is a proven IP-bound CDN is bound whatever its label
    says (labels lie; the mixdrop family alone files rows under two
    labels), and a label match covers a mint whose final host has rotated
    off the table. Returns "ip" (exact-IP match) or "/16" (VOE's proven
    /16 binding). Pure data lookup, no I/O.
    """
    host = _hostname(url)
    if host:
        for marker, scope in IP_BOUND_HOSTS.items():
            if _host_matches(marker, host):
                return scope
    label = str(service or "").strip().lower()
    if label:
        return IP_BOUND_LABELS.get(label)
    return None


def ip_matches_scope(scope: str, minted_ip: str, client_ip: str) -> bool:
    """True when `client_ip` is the IP a token minted for `minted_ip` may
    be served to, under `scope`.

    "ip" needs the exact address; "/16" needs the same first two IPv4
    octets (VOE). Anything unparseable fails CLOSED — a comparison that
    cannot be proven is a re-resolve, never a serve. IPv6 has no /16
    notion here and matches exact only.
    """
    minted = str(minted_ip or "").strip()
    client = str(client_ip or "").strip()
    if not minted or not client:
        return False
    if scope == "/16":
        m_parts = minted.split(".")
        c_parts = client.split(".")
        if len(m_parts) == 4 and len(c_parts) == 4:
            try:
                if all(0 <= int(p) <= 255 for p in m_parts[:2] + c_parts[:2]):
                    return m_parts[:2] == c_parts[:2]
            except ValueError:
                return False
    # Exact match, case-insensitive (IPv6 hex): normalised through
    # ipaddress so "2001:DB8::1" and "2001:db8:0:0:0:0:0:1" compare equal.
    try:
        import ipaddress
        return (ipaddress.ip_address(minted) == ipaddress.ip_address(client))
    except ValueError:
        return minted.lower() == client.lower()


# ---------------------------------------------------------------------------
# Header rules
# ---------------------------------------------------------------------------

_VIDRIFT_REFERER = "https://embed.vidrift.net/"


def _pop_case_insensitive(headers: Dict[str, str], name: str) -> Optional[str]:
    low = name.lower()
    for key in list(headers):
        if key.lower() == low:
            return headers.pop(key)
    return None


def prepare_request(url: str, headers: Optional[Dict[str, str]] = None,
                    service: str = "") -> Tuple[str, Dict[str, str]]:
    """Apply the per-host header/endpoint rules to a request.

    Returns ``(final_url, final_headers)``. The caller's dict is never
    mutated. Rules implemented (each traceable to a measured failure or a
    proven requirement in the host-knowledge docs):

    * **PixelDrain** — ``/u/<id>`` and ``/d/<id>`` page links are rewritten to
      the ``/api/file/<id>?download`` direct-stream endpoint (same unwrap as
      ``fast_fetch.unwrap_pixeldrain``; ``?download`` is the media URL — the
      bare form is served for inline rendering and the bank's media-bytes
      probe refuses it), and a foreign ``Referer``/``Origin``
      is stripped: a non-pixeldrain Referer is exactly what triggers the
      ``hotlink_detected`` answer. A Referer already pointing at
      pixeldrain.com is kept, since PixelDrain serves its own pages.
    * **Vidrift (direct or modiplay-bingr)** — ``Referer`` is forced to
      ``https://embed.vidrift.net/``; every other value (including none)
      403s on the master/file fetch.
    """
    out = dict(headers or {})
    result = classify(url, service)

    if result.backend == "pixeldrain":
        file_id = pixeldrain_file_id(url)
        if file_id:
            url = f"https://pixeldrain.com/api/file/{file_id}?download"
        referer = _pop_case_insensitive(out, "Referer")
        _pop_case_insensitive(out, "Origin")
        if referer and "pixeldrain" in _hostname(referer):
            out["Referer"] = referer

    elif result.backend == "vidrift":
        _pop_case_insensitive(out, "Referer")
        _pop_case_insensitive(out, "Origin")
        out["Referer"] = _VIDRIFT_REFERER

    return url, out


def strip_hotlink_headers(headers: Dict[str, str]) -> Dict[str, str]:
    """Return ``headers`` without ``Referer``/``Origin`` — the PixelDrain
    hotlink fix on its own, for callers that already hold a direct
    ``/api/file/`` URL."""
    out = dict(headers)
    _pop_case_insensitive(out, "Referer")
    _pop_case_insensitive(out, "Origin")
    return out


# ---------------------------------------------------------------------------
# Storage predicates (Phase-1 integration ruling, item 2)
#
# These bools — never the CATEGORY_LABELS letters — are the gate that decides
# whether a URL may enter a playable cache row. Both return False for
# CATEGORY_BRIDGE and CATEGORY_UNKNOWN, so a bridge/HTML landing page or an
# unrecognised host can never be stored as a cached playable row.
# ---------------------------------------------------------------------------


def _to_classification(url_or_class, service: str = "") -> Classification:
    if isinstance(url_or_class, Classification):
        return url_or_class
    return classify(str(url_or_class or ""), service)


#: URL path segments that name an HTML viewer/player PAGE, never bytes.
_VIEWER_SEGMENTS = frozenset({"view", "preview", "edit", "folder", "folders"})

#: Hosts that serve BOTH human pages and file bytes, so the path decides.
#: Pure object stores (r2.cloudflarestorage, firebasestorage, CDNs) serve any
#: key as bytes — rejecting a segment like "folder" there would kill
#: legitimate 24 h files over an object-name coincidence (measured blowback:
#: bucket.r2.dev/folder/clip.mp4). pixeldrain's /u/ page-form stays trusted
#: because prepare_request rewrites it to /api/file/ BEFORE any banking, and
#: stage-2 probe acceptance gates the rest.
_PAGE_CAPABLE_HOSTS = ("drive.google.com", "docs.google.com", "mega.nz")


def _direct_file_shape_ok(url: str) -> bool:
    """Shape gate for the horizon: does this URL NAME a GET that yields bytes?

    A trusted direct-file HOST is necessary but not sufficient — the same host
    serves player pages and client-side-encrypted shares, and banking those
    buys a landing page the permanent-file trust (Crown order qoder14_viewerA,
    after the hubcloud HIGH class: drive ``/file/d/<id>/view`` and mega
    ``/file/<id>#key`` were earning category A + kind 'file').

    Decisions, each justified:
      * ANY fragment → False, on EVERY host. The fragment is never sent to the
        server, so a URL whose payload needs one (mega's AES key after '#')
        cannot replay to bytes under any header set, and a fragment-bearing
        cache row also risks leaking the key through a public play_url.
      * mega.nz → False for every path: all mega downloads require the
        fragment key; the host can NEVER serve a naive byte GET.
      * viewer segments (view/preview/edit/folder) → False, but ONLY on
        page-capable hosts (see _PAGE_CAPABLE_HOSTS). ``drive…/file/d/x/view``
        is a player page by definition.
      * drive.google.com/uc?export=download&id= → KEPT True: unlike /view it
        returns bytes (200 or a 302 to them); the large-file confirmation
        interstitial is HTML, but stage-2 probe acceptance runs before any
        banking, so a non-answering uc URL never enters the cache at all.
        (``/open?id=`` judged the same way — both are legacy byte-redirect
        endpoints, unlike the /view player surface.)
    Empty url (label-only checks, e.g. resolved_cache's service half of the
    AND rule) passes — this gate is about URL shape, not the label.
    """
    if not url:
        return True
    try:
        split = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if split.fragment:
        return False
    host = (split.hostname or "").lower()
    if host == "mega.nz" or host.endswith(".mega.nz"):
        return False   # every mega download needs the fragment key; no naive
                       # byte GET exists on this host, with ANY path (§ above)
    if any(host == d or host.endswith("." + d) for d in _PAGE_CAPABLE_HOSTS):
        segments = {s for s in split.path.lower().split("/") if s}
        # folderview/galleryview/fileview are the same HTML surface as /view
        if segments & _VIEWER_SEGMENTS or any(
                s.endswith("view") or s.endswith("preview") for s in segments):
            return False
    return True


def is_direct_file(url_or_class, service: str = "") -> bool:
    """True only for Category A: the URL names a direct-file host AND its
    shape is a replayable byte GET (see _direct_file_shape_ok)."""
    cls = _to_classification(url_or_class, service)
    if cls.category != CATEGORY_DIRECT_FILE:
        return False
    return _direct_file_shape_ok(cls.url or "")


def is_playable_category(url_or_class, service: str = "") -> bool:
    """True for Category A and B (direct file or HLS/embed chain); False for
    Category C (bridge) and for unknown hosts.

    A False answer means: do NOT write this link into a playable cache row and
    do NOT 302 a player at it — unwrap (bridge) or refuse (unknown) first.
    """
    return _to_classification(url_or_class, service).category in (
        CATEGORY_DIRECT_FILE, CATEGORY_HLS_EMBED)


def is_bridge_category(url_or_class, service: str = "") -> bool:
    """True only for Category C — the URL is an HTML landing page that must
    be unwrapped before it means anything."""
    return _to_classification(url_or_class, service).category == CATEGORY_BRIDGE


# ---------------------------------------------------------------------------
# site_scout bridge — host_classifier is the SINGLE AUTHORITY for hoster
# classification (Crown-Prince order qoder14, Task A). site_scout keeps its
# own vocabulary ('direct'/'embed'/'bridge') and its legacy table for
# historical reasons; both are now derived from this table instead of
# drifting beside it. Legacy rows are never deleted (AGENTS.md rule 4) —
# site_scout appends them after these rows, and first-match-wins ordering
# makes the authority decisive.
# ---------------------------------------------------------------------------

#: This module's categories -> site_scout's kind words. ``unknown`` maps to
#: nothing: site_scout answers "unknown" only for hosts neither table knows.
SITE_SCOUT_KINDS = {
    CATEGORY_DIRECT_FILE: "direct",
    CATEGORY_HLS_EMBED: "embed",
    CATEGORY_BRIDGE: "bridge",
}

#: Resolved semantic disagreement (order qoder14): ``vcloud`` was
#: ``("vcloud", "embed")`` in site_scout's legacy table, but
#: host-power-weakness.md records VCloud as "Bridge -> Generate -> servers"
#: — a landing page whose server list is minted by a generate step, exactly
#: this table's Category C. The authority row (bridge) outranks the legacy
#: row; the legacy row stays in place, shadowed, un-deleted. The same logic
#: refined ``fastdl``: the family was SPLIT on evidence (fastdl.beer is a
#: direct file host; fastdlserver.site samples 404), so the authority names
#: only fastdl.beer direct and the legacy generic ``fastdl`` -> embed row
#: survives as fallback for the rest of the family.


def as_scout_hoster_kinds() -> Tuple[Tuple[str, str], ...]:
    """The authority table rendered in site_scout's ``(token, kind)``
    vocabulary, in decisive first-match order."""
    rows = []
    for marker, category, _backend in _HOST_TABLE:
        kind = SITE_SCOUT_KINDS.get(category)
        if kind is not None:
            rows.append((marker, kind))
    return tuple(rows)
